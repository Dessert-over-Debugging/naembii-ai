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


def _create_app_with(settings: Settings) -> FastAPI:
    """검증된 설정 하나로 실어댑터와 서비스 앱을 조립합니다."""
    # TODO(T-011): 구조화(JSON) 로깅으로 교체 전까지의 최소 로그 구성입니다.
    logging.basicConfig(level=settings.observability.log_level.value)

    token_verifier = JwtAccessTokenVerifier(
        settings.auth,
        JwksSigningKeyResolver(settings.auth),
    )
    session_bootstrap = BackendSessionBootstrap.create(settings.backend)
    agent_session_factory = AdkAgentSessionFactory(settings.agent)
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
    return _create_app_with(load_settings())


def main() -> None:
    """설정된 주소로 uvicorn 서버를 실행합니다."""
    settings = load_settings()
    uvicorn.run(
        _create_app_with(settings),
        host=settings.server.host,
        port=settings.server.port,
    )


if __name__ == "__main__":
    main()
