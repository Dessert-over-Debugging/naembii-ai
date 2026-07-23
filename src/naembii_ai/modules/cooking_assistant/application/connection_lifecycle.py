"""요리비서 v1 연결 하나의 인증부터 종료까지를 실행합니다."""

import asyncio
import hashlib
import logging
from contextlib import suppress
from enum import StrEnum
from typing import Final
from uuid import uuid4

from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from naembii_ai.config import RealtimeSettings
from naembii_ai.modules.cooking_assistant.api.v1.protocol import (
    ClientAudioChunk,
    ClientTextEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.client_events import (
    AssistantCloseEvent,
    InputAudioEndedEvent,
    InputAudioStartedEvent,
    SessionAttachEvent,
    ToolResultEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.server_events import (
    AssistantClosedEvent,
    AssistantReadyEvent,
    AssistantReadyPayload,
    SessionAttachedEvent,
    SessionAttachedPayload,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.shared import (
    AssistantClosePayload,
    AssistantCloseReason,
    ClientContext,
)
from naembii_ai.modules.cooking_assistant.api.v1.websocket import FrameTooLargeError
from naembii_ai.modules.cooking_assistant.domain import (
    ClientCookingContext,
    ClientTimerState,
    PromptContext,
)

from .ports import (
    AccessTokenVerifier,
    AgentSession,
    AgentSessionFactory,
    RealtimeConnection,
    SessionBootstrap,
    SessionBootstrapError,
    TokenVerificationError,
)
from .registry import ConnectionRegistry, ConnectionSlot
from .session_runtime import (
    RuntimeClosedError,
    SessionRuntime,
    SessionRuntimeFailure,
)

logger = logging.getLogger(__name__)

# 공개 계약은 오류 이벤트를 의도적으로 생략했으며 이 종료 코드 매핑은 추후 합의가 필요합니다.
NORMAL_CLOSE_CODE: Final = 1000
AUTH_OR_PROTOCOL_CLOSE_CODE: Final = 1008
MESSAGE_TOO_BIG_CLOSE_CODE: Final = 1009
INTERNAL_ERROR_CLOSE_CODE: Final = 1011
OVER_CAPACITY_CLOSE_CODE: Final = 1013

_NO_ERROR: Final = "NONE"
_AUTHORIZATION_MISSING: Final = "AUTHORIZATION_MISSING"
_TOKEN_VERIFICATION_FAILED: Final = "TOKEN_VERIFICATION_FAILED"
_CONNECTION_LIMIT_EXCEEDED: Final = "CONNECTION_LIMIT_EXCEEDED"
_ATTACH_TIMEOUT: Final = "ATTACH_TIMEOUT"
_PROTOCOL_VIOLATION: Final = "PROTOCOL_VIOLATION"
_SESSION_BOOTSTRAP_FAILED: Final = "SESSION_BOOTSTRAP_FAILED"
_AGENT_SESSION_START_FAILED: Final = "AGENT_SESSION_START_FAILED"
_AGENT_SESSION_CLOSE_FAILED: Final = "AGENT_SESSION_CLOSE_FAILED"
_CLIENT_DISCONNECTED: Final = "CLIENT_DISCONNECTED"
_CONNECTION_CANCELLED: Final = "CONNECTION_CANCELLED"
_CONNECTION_CLOSE_FAILED: Final = "CONNECTION_CLOSE_FAILED"
_UNEXPECTED_LIFECYCLE_FAILURE: Final = "UNEXPECTED_LIFECYCLE_FAILURE"
_SESSION_RUNTIME_FAILED: Final = "SESSION_RUNTIME_FAILED"
_FRAME_TOO_LARGE: Final = "FRAME_TOO_LARGE"
_DEFERRED_READY_EVENT: Final = "DEFERRED_READY_EVENT"


class ConnectionState(StrEnum):
    """요리비서 연결 수명주기의 허용된 상태를 정의합니다."""

    AWAITING_ATTACH = "AWAITING_ATTACH"
    SESSION_ATTACHED = "SESSION_ATTACHED"
    UPSTREAM_CONNECTING = "UPSTREAM_CONNECTING"
    READY = "READY"
    CLOSING = "CLOSING"
    CLOSED = "CLOSED"


class ConnectionLifecycleHandler:
    """인증된 연결에 격리된 요리비서 세션을 준비하고 정리합니다."""

    def __init__(
        self,
        *,
        settings: RealtimeSettings,
        token_verifier: AccessTokenVerifier,
        session_bootstrap: SessionBootstrap,
        agent_session_factory: AgentSessionFactory,
        registry: ConnectionRegistry,
    ) -> None:
        self._settings = settings
        self._token_verifier = token_verifier
        self._session_bootstrap = session_bootstrap
        self._agent_session_factory = agent_session_factory
        self._registry = registry

    async def __call__(self, connection: RealtimeConnection) -> None:
        """연결 하나의 상태 전이와 단일 정리 경로를 실행합니다."""
        state = ConnectionState.AWAITING_ATTACH
        correlation_id: str | None = None
        user_id_hash: str | None = None
        slot: ConnectionSlot | None = None
        agent_session: AgentSession | None = None
        runtime: SessionRuntime | None = None
        accepted = False
        should_close_connection = True
        close_code = INTERNAL_ERROR_CLOSE_CODE
        closed_reason: AssistantCloseReason | None = None

        try:
            authorization_header = connection.authorization_header
            if not authorization_header:
                close_code = AUTH_OR_PROTOCOL_CLOSE_CODE
                self._log(
                    logging.WARNING,
                    state=state,
                    correlation_id=correlation_id,
                    user_id_hash=user_id_hash,
                    error_code=_AUTHORIZATION_MISSING,
                )
                return

            try:
                principal = await self._token_verifier.verify(authorization_header)
            except TokenVerificationError:
                close_code = AUTH_OR_PROTOCOL_CLOSE_CODE
                self._log(
                    logging.WARNING,
                    state=state,
                    correlation_id=correlation_id,
                    user_id_hash=user_id_hash,
                    error_code=_TOKEN_VERIFICATION_FAILED,
                )
                return

            user_id_hash = self._hash_user_id(principal.user_id)
            slot = await self._registry.acquire(principal.user_id)
            if slot is None:
                close_code = OVER_CAPACITY_CLOSE_CODE
                self._log(
                    logging.WARNING,
                    state=state,
                    correlation_id=correlation_id,
                    user_id_hash=user_id_hash,
                    error_code=_CONNECTION_LIMIT_EXCEEDED,
                )
                return

            await connection.accept()
            accepted = True
            runtime = SessionRuntime(
                connection=connection,
                inbound_queue_capacity=self._settings.inbound_queue_capacity,
                outbound_queue_capacity=self._settings.outbound_queue_capacity,
                shutdown_grace_seconds=self._settings.shutdown_grace_seconds,
            )
            self._log(
                logging.INFO,
                state=state,
                correlation_id=correlation_id,
                user_id_hash=user_id_hash,
                error_code=_NO_ERROR,
            )

            try:
                async with asyncio.timeout(self._settings.attach_timeout_seconds):
                    first_event = await self._receive(connection, runtime)
            except TimeoutError:
                close_code = AUTH_OR_PROTOCOL_CLOSE_CODE
                self._log(
                    logging.WARNING,
                    state=state,
                    correlation_id=correlation_id,
                    user_id_hash=user_id_hash,
                    error_code=_ATTACH_TIMEOUT,
                )
                return

            if isinstance(first_event, AssistantCloseEvent):
                close_code = NORMAL_CLOSE_CODE
                closed_reason = first_event.payload.reason
                return
            if not isinstance(first_event, SessionAttachEvent):
                close_code = AUTH_OR_PROTOCOL_CLOSE_CODE
                self._log(
                    logging.WARNING,
                    state=state,
                    correlation_id=correlation_id,
                    user_id_hash=user_id_hash,
                    error_code=_PROTOCOL_VIOLATION,
                )
                return

            correlation_id = str(uuid4())
            client_context = self._translate_client_context(first_event.payload.client_context)
            try:
                bootstrap_context = await self._session_bootstrap.bootstrap(
                    cooking_session_id=str(first_event.payload.cooking_session_id),
                    verified_user_id=principal.user_id,
                    correlation_id=correlation_id,
                )
            except SessionBootstrapError:
                close_code = INTERNAL_ERROR_CLOSE_CODE
                self._log(
                    logging.ERROR,
                    state=state,
                    correlation_id=correlation_id,
                    user_id_hash=user_id_hash,
                    error_code=_SESSION_BOOTSTRAP_FAILED,
                )
                return

            prompt_context = PromptContext(
                bootstrap_context=bootstrap_context,
                initial_client_context=client_context,
            )
            state = ConnectionState.SESSION_ATTACHED
            self._log(
                logging.INFO,
                state=state,
                correlation_id=correlation_id,
                user_id_hash=user_id_hash,
                error_code=_NO_ERROR,
            )
            await runtime.send_event(
                SessionAttachedEvent(
                    type="session.attached",
                    payload=SessionAttachedPayload(accepting_audio=False),
                )
            )

            state = ConnectionState.UPSTREAM_CONNECTING
            self._log(
                logging.INFO,
                state=state,
                correlation_id=correlation_id,
                user_id_hash=user_id_hash,
                error_code=_NO_ERROR,
            )
            try:
                agent_session = await self._agent_session_factory.start(
                    prompt_context=prompt_context
                )
            except Exception:
                close_code = INTERNAL_ERROR_CLOSE_CODE
                self._log(
                    logging.ERROR,
                    state=state,
                    correlation_id=correlation_id,
                    user_id_hash=user_id_hash,
                    error_code=_AGENT_SESSION_START_FAILED,
                )
                return

            state = ConnectionState.READY
            self._log(
                logging.INFO,
                state=state,
                correlation_id=correlation_id,
                user_id_hash=user_id_hash,
                error_code=_NO_ERROR,
            )
            await runtime.send_event(
                AssistantReadyEvent(
                    type="assistant.ready",
                    payload=AssistantReadyPayload(accepting_audio=True),
                )
            )

            while True:
                event = await self._receive(connection, runtime)
                if isinstance(event, AssistantCloseEvent):
                    close_code = NORMAL_CLOSE_CODE
                    closed_reason = event.payload.reason
                    return
                if isinstance(event, SessionAttachEvent):
                    close_code = AUTH_OR_PROTOCOL_CLOSE_CODE
                    self._log(
                        logging.WARNING,
                        state=state,
                        correlation_id=correlation_id,
                        user_id_hash=user_id_hash,
                        error_code=_PROTOCOL_VIOLATION,
                    )
                    return
                if isinstance(
                    event,
                    (
                        ClientAudioChunk,
                        InputAudioStartedEvent,
                        InputAudioEndedEvent,
                        ToolResultEvent,
                    ),
                ):
                    # TODO(T-008/T-009): 계약상 유효한 입력은 후속 스트리밍 작업에서 처리합니다.
                    self._log(
                        logging.DEBUG,
                        state=state,
                        correlation_id=correlation_id,
                        user_id_hash=user_id_hash,
                        error_code=_DEFERRED_READY_EVENT,
                    )
        except FrameTooLargeError:
            close_code = MESSAGE_TOO_BIG_CLOSE_CODE
            self._log(
                logging.WARNING,
                state=state,
                correlation_id=correlation_id,
                user_id_hash=user_id_hash,
                error_code=_FRAME_TOO_LARGE,
            )
        except ValidationError:
            close_code = AUTH_OR_PROTOCOL_CLOSE_CODE
            self._log(
                logging.WARNING,
                state=state,
                correlation_id=correlation_id,
                user_id_hash=user_id_hash,
                error_code=_PROTOCOL_VIOLATION,
            )
        except SessionRuntimeFailure:
            close_code = INTERNAL_ERROR_CLOSE_CODE
            self._log(
                logging.ERROR,
                state=state,
                correlation_id=correlation_id,
                user_id_hash=user_id_hash,
                error_code=_SESSION_RUNTIME_FAILED,
            )
        except RuntimeClosedError:
            close_code = INTERNAL_ERROR_CLOSE_CODE
            self._log(
                logging.ERROR,
                state=state,
                correlation_id=correlation_id,
                user_id_hash=user_id_hash,
                error_code=_SESSION_RUNTIME_FAILED,
            )
        except WebSocketDisconnect:
            should_close_connection = False
            self._log(
                logging.INFO,
                state=state,
                correlation_id=correlation_id,
                user_id_hash=user_id_hash,
                error_code=_CLIENT_DISCONNECTED,
            )
        except asyncio.CancelledError:
            close_code = INTERNAL_ERROR_CLOSE_CODE
            self._log(
                logging.INFO,
                state=state,
                correlation_id=correlation_id,
                user_id_hash=user_id_hash,
                error_code=_CONNECTION_CANCELLED,
            )
            raise
        except Exception:
            close_code = INTERNAL_ERROR_CLOSE_CODE
            self._log(
                logging.ERROR,
                state=state,
                correlation_id=correlation_id,
                user_id_hash=user_id_hash,
                error_code=_UNEXPECTED_LIFECYCLE_FAILURE,
            )
        finally:
            state = ConnectionState.CLOSING
            self._log(
                logging.INFO,
                state=state,
                correlation_id=correlation_id,
                user_id_hash=user_id_hash,
                error_code=_NO_ERROR,
            )

            try:
                if agent_session is not None:
                    try:
                        await agent_session.close()
                    except Exception:
                        self._log(
                            logging.ERROR,
                            state=state,
                            correlation_id=correlation_id,
                            user_id_hash=user_id_hash,
                            error_code=_AGENT_SESSION_CLOSE_FAILED,
                        )

                flush_runtime = accepted and closed_reason is not None
                if runtime is not None and closed_reason is not None:
                    try:
                        await runtime.send_event(
                            AssistantClosedEvent(
                                type="assistant.closed",
                                payload=AssistantClosePayload(reason=closed_reason),
                            )
                        )
                        await runtime.close(flush=True)
                    except (SessionRuntimeFailure, RuntimeClosedError):
                        close_code = INTERNAL_ERROR_CLOSE_CODE
                        flush_runtime = False
                        self._log(
                            logging.ERROR,
                            state=state,
                            correlation_id=correlation_id,
                            user_id_hash=user_id_hash,
                            error_code=_SESSION_RUNTIME_FAILED,
                        )

                if runtime is not None and not flush_runtime:
                    await runtime.close(flush=False)

                if should_close_connection:
                    try:
                        await connection.close(code=close_code)
                    except Exception:
                        self._log(
                            logging.WARNING,
                            state=state,
                            correlation_id=correlation_id,
                            user_id_hash=user_id_hash,
                            error_code=_CONNECTION_CLOSE_FAILED,
                        )
            finally:
                try:
                    # 정리 중 재취소돼도 독립 close 작업을 다시 호출해 중단 전환을 보장합니다.
                    if runtime is not None:
                        with suppress(SessionRuntimeFailure):
                            await runtime.close(flush=False)
                finally:
                    # 정리 중 재취소가 발생해도 레지스트리 슬롯 반환은 항상 보장합니다.
                    if slot is not None:
                        await slot.release()

                    state = ConnectionState.CLOSED
                    self._log(
                        logging.INFO,
                        state=state,
                        correlation_id=correlation_id,
                        user_id_hash=user_id_hash,
                        error_code=_NO_ERROR,
                    )

    @staticmethod
    async def _receive(
        connection: RealtimeConnection,
        runtime: SessionRuntime,
    ) -> ClientTextEvent | ClientAudioChunk:
        """socket 입력을 기다리는 동안 writer 실패도 즉시 수명주기에 전달합니다."""
        receive_task = asyncio.create_task(
            connection.receive(),
            name="cooking-assistant-socket-receive",
        )
        failure_task = asyncio.create_task(
            runtime.wait_for_failure(),
            name="cooking-assistant-runtime-failure",
        )
        try:
            done, _ = await asyncio.wait(
                {receive_task, failure_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if failure_task in done:
                await failure_task
            return await receive_task
        finally:
            for task in (receive_task, failure_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(receive_task, failure_task, return_exceptions=True)

    @staticmethod
    def _translate_client_context(client_context: ClientContext) -> ClientCookingContext:
        """공개 v1 모델을 transport 독립적인 도메인 문맥으로 복사합니다."""
        timer = client_context.timer
        domain_timer = (
            ClientTimerState(
                state=timer.state,
                remaining_ms=timer.remaining_ms,
            )
            if timer is not None
            else None
        )
        return ClientCookingContext(
            current_step_index=client_context.current_step_index,
            video_position_ms=client_context.video_position_ms,
            playback_state=client_context.playback_state,
            timer=domain_timer,
        )

    @staticmethod
    def _hash_user_id(user_id: str) -> str:
        """로그에서 원본 사용자 식별자를 복구하기 어렵게 줄입니다."""
        return hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _log(
        level: int,
        *,
        state: ConnectionState,
        correlation_id: str | None,
        user_id_hash: str | None,
        error_code: str,
    ) -> None:
        """민감한 본문 없이 정해진 운영 필드만 로그에 추가합니다."""
        logger.log(
            level,
            "cooking_assistant_connection_lifecycle",
            extra={
                "correlation_id": correlation_id,
                "user_id_hash": user_id_hash,
                "state": state.value,
                "error_code": error_code,
            },
        )


__all__ = [
    "AUTH_OR_PROTOCOL_CLOSE_CODE",
    "INTERNAL_ERROR_CLOSE_CODE",
    "MESSAGE_TOO_BIG_CLOSE_CODE",
    "NORMAL_CLOSE_CODE",
    "OVER_CAPACITY_CLOSE_CODE",
    "ConnectionLifecycleHandler",
    "ConnectionState",
]
