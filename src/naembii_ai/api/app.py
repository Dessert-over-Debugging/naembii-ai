"""서비스 API와 요리비서 application 어댑터를 조합합니다."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Literal, TypeAlias

from fastapi import FastAPI, Response, status
from pydantic import BaseModel, ConfigDict

from naembii_ai.config import AppEnvironment, Settings
from naembii_ai.core.logging import get_logger, log_event
from naembii_ai.modules.cooking_assistant.api.router import (
    router as cooking_assistant_router,
)
from naembii_ai.modules.cooking_assistant.api.v1.websocket import (
    configure_connection_handler,
)
from naembii_ai.modules.cooking_assistant.application.connection_lifecycle import (
    ConnectionLifecycleHandler,
)
from naembii_ai.modules.cooking_assistant.application.ports import (
    AccessTokenVerifier,
    AgentSessionFactory,
    CookingAssistantTelemetryFactory,
    NullCookingAssistantTelemetry,
    SessionBootstrap,
)
from naembii_ai.modules.cooking_assistant.application.registry import ConnectionRegistry

logger = get_logger(__name__)

_REGISTRY_STATE_KEY = "cooking_assistant_connection_registry"
_READINESS_STATE_KEY = "cooking_assistant_ready"

# 조립 시점에 주입하는 어댑터 자원 정리 함수입니다.
ShutdownHook: TypeAlias = Callable[[], Awaitable[None]]


class _StatusModel(BaseModel):
    """상태 응답에 계약 밖 필드가 섞이지 않도록 제한합니다."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class HealthResponse(_StatusModel):
    """프로세스가 요청을 처리할 수 있음을 나타냅니다."""

    status: Literal["ok"] = "ok"


class ReadinessResponse(_StatusModel):
    """요리비서 연결 처리 준비 여부를 나타냅니다."""

    status: Literal["ready", "not_ready"]


@dataclass(frozen=True)
class CookingAssistantAdapters:
    """요리비서 application에 배포 시 주입할 외부 어댑터입니다."""

    token_verifier: AccessTokenVerifier
    session_bootstrap: SessionBootstrap
    agent_session_factory: AgentSessionFactory
    # 추적은 선택 기능이라 꺼 둔 배포는 아무 일도 하지 않는 구현을 씁니다.
    # 연결마다 새 인스턴스여야 해서 인스턴스가 아닌 팩토리를 받습니다.
    telemetry_factory: CookingAssistantTelemetryFactory = NullCookingAssistantTelemetry


def create_app(
    settings: Settings,
    adapters: CookingAssistantAdapters,
    *,
    shutdown_hooks: Sequence[ShutdownHook] = (),
    connection_protection: Callable[[bool], Awaitable[None]] | None = None,
    connection_metrics: Callable[[int], None] | None = None,
) -> FastAPI:
    """검증된 설정과 어댑터로 배포 가능한 FastAPI 앱을 구성합니다."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        registry = ConnectionRegistry(
            max_connections=settings.realtime.max_connections,
            max_connections_per_principal=(settings.realtime.max_connections_per_principal),
            connection_protection=connection_protection,
        )
        maintenance_task: asyncio.Task[None] | None = None

        async def report_capacity() -> None:
            # 보호 해제·첫 연결 수락을 직렬화해 사용 중 태스크가 축소되지 않게 합니다.
            await registry.refresh_protection()
            if connection_metrics is not None:
                connection_metrics(registry.active_count)

        async def maintain_capacity() -> None:
            while True:
                await asyncio.sleep(settings.autoscaling.interval_seconds)
                try:
                    await report_capacity()
                except Exception:
                    # 실패를 0명으로 보고하지 않습니다. 기존 대화와 보호 TTL은 유지합니다.
                    log_event(
                        logger,
                        logging.ERROR,
                        "ecs_capacity_report_failed",
                        error_code="ECS_CAPACITY_REPORT_FAILED",
                        diagnostic_message="Task protection or connection reporting failed.",
                    )

        if connection_protection is not None or connection_metrics is not None:
            # IAM·에이전트 설정 오류를 트래픽 수락 전에 확인합니다.
            await report_capacity()
            maintenance_task = asyncio.create_task(maintain_capacity())
        handler = ConnectionLifecycleHandler(
            settings=settings.realtime,
            token_verifier=adapters.token_verifier,
            session_bootstrap=adapters.session_bootstrap,
            agent_session_factory=adapters.agent_session_factory,
            registry=registry,
            telemetry_factory=adapters.telemetry_factory,
        )
        setattr(app.state, _REGISTRY_STATE_KEY, registry)
        configure_connection_handler(
            app,
            handler,
            max_text_frame_bytes=settings.realtime.max_text_frame_bytes,
            max_binary_frame_bytes=settings.realtime.max_binary_frame_bytes,
        )
        setattr(app.state, _READINESS_STATE_KEY, True)

        try:
            yield
        finally:
            setattr(app.state, _READINESS_STATE_KEY, False)
            if maintenance_task is not None:
                maintenance_task.cancel()
                with suppress(asyncio.CancelledError):
                    await maintenance_task
            try:
                async with asyncio.timeout(settings.realtime.shutdown_grace_seconds):
                    await registry.close_all()
                    await registry.drain()
            except TimeoutError:
                # 종료 제한을 넘긴 연결은 서버가 남은 ASGI 작업과 함께 취소합니다.
                log_event(
                    logger,
                    logging.ERROR,
                    "cooking_assistant_shutdown_drain",
                    error_code="SHUTDOWN_DRAIN_TIMEOUT",
                    diagnostic_message="Connections did not drain within the grace period.",
                )
            finally:
                # 연결 정리가 끝난 뒤에만 어댑터 공유 자원을 닫습니다.
                # 멈춘 훅 하나가 프로세스 종료를 막지 않도록 훅마다 제한을 겁니다.
                for shutdown_hook in shutdown_hooks:
                    try:
                        async with asyncio.timeout(settings.realtime.shutdown_grace_seconds):
                            await shutdown_hook()
                    except Exception:
                        log_event(
                            logger,
                            logging.ERROR,
                            "cooking_assistant_shutdown_hook",
                            error_code="SHUTDOWN_HOOK_FAILED",
                            diagnostic_message="Adapter shutdown hook raised or timed out.",
                            exc_info=True,
                        )

    # 협업용 공개 계약은 저장소 AsyncAPI가 소유합니다. production에서는 핵심
    # WebSocket을 표현하지 못하는 FastAPI 문서 라우트를 불필요하게 노출하지 않습니다.
    http_docs_enabled = settings.environment is not AppEnvironment.PRODUCTION
    app = FastAPI(
        lifespan=lifespan,
        docs_url="/docs" if http_docs_enabled else None,
        redoc_url="/redoc" if http_docs_enabled else None,
        openapi_url="/openapi.json" if http_docs_enabled else None,
    )
    app.include_router(cooking_assistant_router)

    @app.get("/healthz", response_model=HealthResponse)
    async def health() -> HealthResponse:
        """프로세스 생존 여부를 외부 상태와 무관하게 반환합니다."""

        # ALB,ECS 용
        """살아있는가? -> 아니라면 컨테이너 죽이고 재시작"""
        return HealthResponse()

    # ALB,ECS 용: 웹소켓이 준비되었는가.
    @app.get(
        "/readyz",
        response_model=ReadinessResponse,
        responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
    )
    async def readiness(response: Response) -> ReadinessResponse:
        """연결 처리기와 필수 어댑터가 준비된 경우에만 준비 상태를 반환합니다."""
        adapters_present = all(
            adapter is not None
            for adapter in (
                adapters.token_verifier,
                adapters.session_bootstrap,
                adapters.agent_session_factory,
            )
        )
        handler_registered = bool(getattr(app.state, _READINESS_STATE_KEY, False))
        if handler_registered and adapters_present:
            return ReadinessResponse(status="ready")

        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return ReadinessResponse(status="not_ready")

    return app


__all__ = [
    "CookingAssistantAdapters",
    "HealthResponse",
    "ReadinessResponse",
    "ShutdownHook",
    "create_app",
]
