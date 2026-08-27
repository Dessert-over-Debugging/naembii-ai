"""프로덕션 엔트리포인트가 실어댑터로 앱을 조립하는지 확인합니다."""

import time
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from naembii_ai.main import create_production_app, main
from naembii_ai.modules.cooking_assistant.api.v1.contract import (
    COOKING_ASSISTANT_WEBSOCKET_PATH,
)
from naembii_ai.modules.cooking_assistant.application.connection_lifecycle import (
    AUTH_OR_PROTOCOL_CLOSE_CODE,
)

# 외부 네트워크 없이 조립만 검증하는 데 필요한 설정입니다.
# 이 모듈의 테스트는 앱을 조립하며 프로세스 전역 로깅을 구성하므로,
# 뒤 테스트에 핸들러와 로거 레벨을 남기지 않게 격리합니다.
pytestmark = pytest.mark.usefixtures("isolated_logging")

REQUIRED_ENVIRONMENT = {
    "NAEMBII_AI_ENVIRONMENT": "test",
    "NAEMBII_AI_AUTH__JWT_SECRET": "test-user-jwt-secret-0123456789abcdef",
    "NAEMBII_AI_BACKEND__BASE_URL": "https://backend.example.test",
    "NAEMBII_AI_BACKEND__SERVICE_CREDENTIAL": "test-service-credential",
    "NAEMBII_AI_BACKEND__CONNECT_TIMEOUT_SECONDS": "1.5",
    "NAEMBII_AI_BACKEND__REQUEST_TIMEOUT_SECONDS": "3.0",
    "NAEMBII_AI_REALTIME__ATTACH_TIMEOUT_SECONDS": "5.0",
    "NAEMBII_AI_REALTIME__SHUTDOWN_GRACE_SECONDS": "15.0",
    "NAEMBII_AI_REALTIME__MAX_TEXT_FRAME_BYTES": "65536",
    "NAEMBII_AI_REALTIME__MAX_BINARY_FRAME_BYTES": "65536",
    "NAEMBII_AI_REALTIME__MAX_UTTERANCE_BYTES": "1048576",
    "NAEMBII_AI_REALTIME__INBOUND_QUEUE_CAPACITY": "32",
    "NAEMBII_AI_REALTIME__OUTBOUND_QUEUE_CAPACITY": "32",
    "NAEMBII_AI_REALTIME__MAX_CONNECTIONS": "100",
    "NAEMBII_AI_REALTIME__MAX_CONNECTIONS_PER_PRINCIPAL": "1",
    "NAEMBII_AI_REALTIME__CLIENT_COMMAND_TIMEOUT_SECONDS": "3.0",
    "NAEMBII_AI_REALTIME__MAX_PENDING_CLIENT_COMMANDS": "4",
    "NAEMBII_AI_AGENT__MODEL": "gemini-3.1-flash-live-test",
}


def set_required_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in REQUIRED_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """저장소의 config.yaml·config.local.yaml이 테스트 결과에 섞이지 않게 합니다."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_production_app_assembles_and_reports_ready(
    isolated_cwd: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_required_environment(monkeypatch)

    app = create_production_app()

    with TestClient(app) as client:
        health_response = client.get("/healthz")
        readiness_response = client.get("/readyz")

    assert health_response.status_code == 200
    assert readiness_response.status_code == 200
    assert readiness_response.json() == {"status": "ready"}


def test_production_app_serves_realtime_route_with_real_verifier(
    isolated_cwd: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_required_environment(monkeypatch)

    app = create_production_app()

    # 헤더 없는 거부는 검증기 호출 전에 끝나므로, 조립된 진짜 검증기를
    # 지나게 하려면 서명은 유효하지만 정책상 거부되는(ADMIN) 토큰이 필요합니다.
    now = int(time.time())
    admin_token = jwt.encode(
        {
            "sub": "3f2c8a54-9d1e-4c6b-8a52-7b1f9e2d4c60",
            "role": "ADMIN",
            "iat": now,
            "exp": now + 60,
        },
        REQUIRED_ENVIRONMENT["NAEMBII_AI_AUTH__JWT_SECRET"],
        algorithm="HS256",
    )

    with (
        TestClient(app) as client,
        pytest.raises(WebSocketDisconnect) as closed,
        client.websocket_connect(
            COOKING_ASSISTANT_WEBSOCKET_PATH,
            headers={"Authorization": f"Bearer {admin_token}"},
        ),
    ):
        pass

    assert closed.value.code == AUTH_OR_PROTOCOL_CLOSE_CODE


def test_main_pins_server_limits_to_configured_values(
    isolated_cwd: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_required_environment(monkeypatch)
    monkeypatch.setenv("NAEMBII_AI_REALTIME__MAX_TEXT_FRAME_BYTES", "20000")
    monkeypatch.setenv("NAEMBII_AI_REALTIME__MAX_BINARY_FRAME_BYTES", "40000")
    monkeypatch.setenv("NAEMBII_AI_SERVER__GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS", "45")

    recorded: dict[str, object] = {}

    def record_run(app: object, **options: object) -> None:
        recorded.update(options)

    monkeypatch.setattr("naembii_ai.main.uvicorn.run", record_run)

    main()

    # 전송 계층 상한을 공개 프레임 상한에 맞추지 않으면, uvicorn 기본값(16MiB)
    # 아래의 큰 프레임이 메모리에 다 조립된 뒤에야 애플리케이션이 거부합니다.
    assert recorded["ws_max_size"] == 40000
    assert recorded["timeout_graceful_shutdown"] == 45
