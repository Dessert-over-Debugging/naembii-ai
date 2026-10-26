"""프로덕션 프로세스 엔트리포인트입니다.

시작 시 typed 설정을 검증하고, WebSocket 전송·JWT 검증·Backend
bootstrap·ADK 에이전트 어댑터를 실제 구현으로 조립합니다.
Gemini 인증(GOOGLE_API_KEY 또는 Vertex 환경변수)은 배포 환경이
주입하며 google-genai 클라이언트가 직접 읽습니다.
"""

import httpx
import uvicorn
from fastapi import FastAPI

from naembii_ai.api.app import CookingAssistantAdapters, ShutdownHook, create_app
from naembii_ai.config import Settings, load_settings
from naembii_ai.core.ecs_scaling import ConnectionMetrics, EcsTaskProtection
from naembii_ai.core.langfuse import LangfuseTelemetry, pseudonymize
from naembii_ai.core.logging import configure_logging
from naembii_ai.modules.cooking_assistant.adapters import (
    AdkAgentSessionFactory,
    BackendSessionBootstrap,
    IdentityPseudonymizer,
    JwtAccessTokenVerifier,
    LangfuseTelemetryFactory,
)
from naembii_ai.modules.cooking_assistant.agent.command_descriptions import (
    CLIENT_COMMAND_DESCRIPTIONS,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol import (
    ASSISTANT_OUTPUT_AUDIO_FORMAT,
    CLIENT_INPUT_AUDIO_FORMAT,
)
from naembii_ai.modules.cooking_assistant.api.v1.tool_catalog import (
    build_client_command_specs,
)
from naembii_ai.modules.cooking_assistant.application.ports import (
    CookingAssistantTelemetryFactory,
    NullCookingAssistantTelemetry,
)


def _build_identity_pseudonymizer(settings: Settings) -> IdentityPseudonymizer | None:
    """추적에 실리는 제품 식별자를 가명으로 바꾸는 함수를 만듭니다.

    Langfuse를 쓰지 않는 배포에서는 ADK 식별자가 프로세스 밖으로 나가지
    않으므로 원본을 그대로 둡니다.
    """
    langfuse_settings = settings.observability.langfuse
    pseudonym_key = langfuse_settings.session_pseudonym_key
    if not langfuse_settings.enabled or pseudonym_key is None:
        return None
    key = pseudonym_key.get_secret_value().encode("utf-8")
    return lambda value: pseudonymize(value, key=key, environment=settings.environment)


def _build_telemetry_factory(
    settings: Settings,
    telemetry: LangfuseTelemetry | None,
    identity_pseudonymizer: IdentityPseudonymizer | None,
) -> CookingAssistantTelemetryFactory:
    """추적 클라이언트와 가명화가 모두 준비됐을 때만 실제 기록기를 씁니다.

    초기화가 실패한 배포는 클라이언트가 없고, 가명화 없이 기록하면 원본 제품
    식별자가 국외로 나갑니다. 둘 중 하나라도 없으면 기록하지 않습니다.
    """
    if telemetry is None or identity_pseudonymizer is None:
        return NullCookingAssistantTelemetry
    return LangfuseTelemetryFactory(
        client=telemetry.client,
        settings=settings.observability.langfuse,
        pseudonymize=identity_pseudonymizer,
        # 모델을 바꾸면 단가도 달라지므로 실행 중인 값을 그대로 넘깁니다.
        model=settings.agent.model,
    )


def _create_app_with(settings: Settings) -> FastAPI:
    """검증된 설정 하나로 실어댑터와 서비스 앱을 조립합니다."""
    # 어댑터를 만들기 전에 구성해야 조립 중 발생한 로그도 JSON으로 남습니다.
    # 환경에 따라 진단 정보의 자세함이 달라집니다(로컬·테스트는 원인을 그대로,
    # 배포는 안전한지 판정할 수 없는 값을 빼고).
    configure_logging(settings.observability, environment=settings.environment)
    # 클라이언트를 만드는 순간 SDK가 전역 OTel provider를 설치하고, ADK가
    # 이미 만들고 있는 span이 그리로 흘러갑니다. 실패해도 None이라 서비스는
    # 그대로 뜹니다.
    telemetry = LangfuseTelemetry.create(
        settings.observability.langfuse,
        environment=settings.environment,
    )

    # ADK 자동 span과 우리가 만드는 추적이 같은 가명을 쓰도록 한 번만 만듭니다.
    identity_pseudonymizer = _build_identity_pseudonymizer(settings)

    token_verifier = JwtAccessTokenVerifier(settings.auth)
    # 백엔드 내부 API를 호출하는 HTTP 클라이언트입니다(서버가 아니라 호출자).
    session_bootstrap = BackendSessionBootstrap.create(settings.backend)
    agent_session_factory = AdkAgentSessionFactory(
        settings.agent,
        # 공개 오디오 계약은 전송 계층(protocol)이 소유하므로 조립 시점에 값으로 주입합니다.
        input_audio_mime_type=f"audio/pcm;rate={CLIENT_INPUT_AUDIO_FORMAT.sample_rate_hz}",
        output_audio_sample_rate_hz=ASSISTANT_OUTPUT_AUDIO_FORMAT.sample_rate_hz,
        # 명령 이름·인자 스키마는 공개 계약이, 모델용 설명은 에이전트가 소유하므로
        # 둘을 조립 시점에만 합쳐 어댑터와 계약이 서로를 모르게 유지합니다.
        client_command_specs=build_client_command_specs(CLIENT_COMMAND_DESCRIPTIONS),
        identity_pseudonymizer=identity_pseudonymizer,
    )
    # 연결 drain 이후 어댑터가 소유한 HTTP 클라이언트를 닫고, 추적은 마지막에
    # 내보냅니다. 종료 중 발생한 span까지 담기려면 순서가 뒤여야 합니다.
    shutdown_hooks: list[ShutdownHook] = [session_bootstrap.aclose]
    if telemetry is not None:
        shutdown_hooks.append(telemetry.aclose)
    protection: EcsTaskProtection | None = None
    metrics: ConnectionMetrics | None = None
    if settings.autoscaling.enabled:
        scaling = settings.autoscaling
        assert settings.ecs_agent_uri is not None
        assert scaling.cluster_name is not None and scaling.service_name is not None
        protection = EcsTaskProtection(
            httpx.AsyncClient(
                base_url=str(settings.ecs_agent_uri).rstrip("/") + "/",
                timeout=scaling.request_timeout_seconds,
                trust_env=False,
            ),
            expires_in_minutes=scaling.protection_minutes,
        )
        metrics = ConnectionMetrics(
            namespace=scaling.metric_namespace,
            cluster_name=scaling.cluster_name,
            service_name=scaling.service_name,
        )
        shutdown_hooks.append(protection.aclose)
    return create_app(
        settings,
        CookingAssistantAdapters(
            token_verifier=token_verifier,
            session_bootstrap=session_bootstrap,
            agent_session_factory=agent_session_factory,
            telemetry_factory=_build_telemetry_factory(settings, telemetry, identity_pseudonymizer),
        ),
        shutdown_hooks=tuple(shutdown_hooks),
        connection_protection=protection,
        connection_metrics=metrics,
    )


def create_production_app() -> FastAPI:
    """`uvicorn naembii_ai.main:create_production_app --factory`용 팩토리입니다."""
    # 앱만 만들어서 uvicorn이 실행하는 프로세스에서 설정을 읽도록 합니다.
    return _create_app_with(load_settings())


def main() -> None:
    """설정된 주소로 uvicorn 서버를 실행합니다."""
    settings = load_settings()
    uvicorn.run(
        _create_app_with(settings),
        host=settings.server.host,
        port=settings.server.port,
        # 공개 프레임 상한을 전송 계층에도 겁니다. uvicorn 기본값(16MiB)에
        # 맡기면 한도를 넘는 프레임을 메모리에 다 조립한 뒤에야 애플리케이션이
        # 거부하므로, 공개된 주소에서는 그 자체가 메모리 남용 통로가 됩니다.
        ws_max_size=max(
            settings.realtime.max_text_frame_bytes,
            settings.realtime.max_binary_frame_bytes,
        ),
        # SIGTERM 이후 정리에 쓰는 상한입니다. 이 시간을 넘기면 uvicorn이
        # 남은 작업을 취소하고 프로세스를 끝냅니다.
        timeout_graceful_shutdown=settings.server.graceful_shutdown_timeout_seconds,
        # uvicorn 기본 로그 설정은 자체 포매터를 다시 설치해 일부 로그를
        # 평문으로 되돌리므로, 우리가 구성한 JSON 핸들러만 쓰게 비활성화합니다.
        log_config=None,
        # 액세스 로그에는 클라이언트 IP와 요청 경로가 그대로 담깁니다.
        # 안전한 요청 로거를 따로 두기 전까지는 남기지 않습니다.
        access_log=False,
    )


if __name__ == "__main__":
    main()
