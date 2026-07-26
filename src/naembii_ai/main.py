"""프로덕션 프로세스 엔트리포인트입니다.

시작 시 typed 설정을 검증하고, WebSocket 전송·JWT 검증·Backend
bootstrap·ADK 에이전트 어댑터를 실제 구현으로 조립합니다.
Gemini 인증(GOOGLE_API_KEY 또는 Vertex 환경변수)은 배포 환경이
주입하며 google-genai 클라이언트가 직접 읽습니다.
"""

import logging

import uvicorn
from fastapi import FastAPI

from naembii_ai.api.app import CookingAssistantAdapters, create_app
from naembii_ai.config import Settings, load_settings
from naembii_ai.modules.cooking_assistant.adapters import (
    AdkAgentSessionFactory,
    BackendSessionBootstrap,
    JwksSigningKeyResolver,
    JwtAccessTokenVerifier,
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

# DEBUG/INFO에서 원본 오디오·전사·세션 재개 핸들을 로그로 내보내는 의존성입니다.
# 서비스 로그 레벨과 무관하게 dependency_log_level 상한을 강제합니다.
_SENSITIVE_DEPENDENCY_LOGGERS = ("google_adk", "google_genai", "websockets")


def _create_app_with(settings: Settings) -> FastAPI:
    """검증된 설정 하나로 실어댑터와 서비스 앱을 조립합니다."""
    # TODO(T-011): 구조화(JSON) 로깅으로 교체 전까지의 최소 로그 구성입니다.
    logging.basicConfig(level=settings.observability.log_level.value)
    for dependency_logger_name in _SENSITIVE_DEPENDENCY_LOGGERS:
        logging.getLogger(dependency_logger_name).setLevel(
            settings.observability.dependency_log_level.value
        )

    token_verifier = JwtAccessTokenVerifier(
        settings.auth,
        JwksSigningKeyResolver(settings.auth),
    )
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
    )
    return create_app(
        settings,
        CookingAssistantAdapters(
            token_verifier=token_verifier,
            session_bootstrap=session_bootstrap,
            agent_session_factory=agent_session_factory,
        ),
        # 연결 drain 이후 어댑터가 소유한 HTTP 클라이언트를 닫습니다.
        shutdown_hooks=(session_bootstrap.aclose,),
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
    )


if __name__ == "__main__":
    main()
