"""시작 설정의 로딩과 유효성 검사를 확인합니다."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from naembii_ai.config import (
    AgentSettings,
    AppEnvironment,
    AuthSettings,
    LogLevel,
    ServerSettings,
    Settings,
)

# 설정 로딩 테스트에 필요한 환경변수입니다.
REQUIRED_ENVIRONMENT = {
    "NAEMBII_AI_ENVIRONMENT": "development",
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
    "NAEMBII_AI_AGENT__MODEL": "gemini-live-test-model",
}


def set_required_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """테스트에 필요한 비운영 설정을 환경변수로 구성합니다."""
    for name, value in REQUIRED_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """저장소의 config.yaml·config.local.yaml이 테스트 결과에 섞이지 않게 합니다."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_settings_load_nested_environment_variables(
    isolated_cwd: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_required_environment(monkeypatch)
    monkeypatch.setenv("NAEMBII_AI_OBSERVABILITY__LOG_LEVEL", "DEBUG")

    settings = Settings()

    assert settings.environment is AppEnvironment.DEVELOPMENT
    assert settings.observability.log_level is LogLevel.DEBUG
    assert settings.realtime.max_connections == 100
    assert settings.backend.service_credential.get_secret_value() == ("test-service-credential")
    assert "test-service-credential" not in str(settings.backend.service_credential)


def test_settings_fail_when_required_configuration_is_missing(
    isolated_cwd: Path,
) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_prefix="NAEMBII_AI_MISSING_TEST_")


def test_auth_settings_reject_empty_jwt_secret() -> None:
    # 빈 비밀로도 HMAC 검증은 그럴듯하게 동작하므로 기동 시점에 걸러야 합니다.
    with pytest.raises(ValidationError):
        AuthSettings(jwt_secret="")


def test_auth_settings_reject_jwt_secret_shorter_than_backend_minimum() -> None:
    # Backend(jjwt)는 256비트 미만 키로 기동하지 못합니다. AI만 짧은 비밀로
    # 뜨면 전수 대입 가능한 키가 조용히 배포되므로 같은 하한을 겁니다.
    with pytest.raises(ValidationError):
        AuthSettings(jwt_secret="short-secret")


@pytest.mark.parametrize("leeway", ["inf", "301"])
def test_auth_settings_reject_unbounded_clock_skew_leeway(leeway: str) -> None:
    # 상한 없는 leeway는 만료 검증을 사실상 끄는 값(무한대 포함)을 허용합니다.
    with pytest.raises(ValidationError):
        AuthSettings(
            jwt_secret="test-user-jwt-secret-0123456789abcdef",
            clock_skew_leeway_seconds=float(leeway),
        )


def test_auth_jwt_secret_is_not_exposed_in_repr(
    isolated_cwd: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_required_environment(monkeypatch)

    settings = Settings()

    secret_value = REQUIRED_ENVIRONMENT["NAEMBII_AI_AUTH__JWT_SECRET"]
    assert settings.auth.jwt_secret.get_secret_value() == secret_value
    assert secret_value not in str(settings.auth)


def test_local_yaml_deep_merges_over_shared_defaults(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "config.yaml").write_text(
        "\n".join(
            [
                "backend:",
                "  connect_timeout_seconds: 1.5",
                "  request_timeout_seconds: 3.0",
                "realtime:",
                "  attach_timeout_seconds: 5.0",
                "  shutdown_grace_seconds: 15.0",
                "  max_text_frame_bytes: 65536",
                "  max_binary_frame_bytes: 65536",
                "  max_utterance_bytes: 1048576",
                "  inbound_queue_capacity: 32",
                "  outbound_queue_capacity: 32",
                "  max_connections: 100",
                "  max_connections_per_principal: 1",
                "  client_command_timeout_seconds: 3.0",
                "  max_pending_client_commands: 4",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.local.yaml").write_text(
        "\n".join(
            [
                "environment: local",
                "auth:",
                "  jwt_secret: local-test-jwt-secret-0123456789abcdef",
                "backend:",
                "  base_url: https://backend.example.test",
                "  service_credential: local-dev-credential",
                "agent:",
                "  model: local-test-model",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    settings = Settings()

    assert settings.environment is AppEnvironment.LOCAL
    assert settings.agent.model == "local-test-model"
    # 로컬 파일이 backend 섹션 일부만 채워도 공유 기본값이 유지되어야 합니다.
    assert settings.backend.connect_timeout_seconds == 1.5
    assert settings.realtime.max_connections == 100


def test_settings_fail_without_local_overrides_when_shared_defaults_incomplete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "config.yaml").write_text(
        "backend:\n  connect_timeout_seconds: 1.5\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValidationError):
        Settings()


def test_agent_settings_use_safe_defaults_with_explicit_model() -> None:
    settings = AgentSettings(model="gemini-live-test-model")

    assert settings.voice_name is None
    assert settings.language_code == "ko-KR"
    assert settings.session_resumption_enabled is True
    assert settings.context_window_compression_enabled is True
    # 전사 가드는 유출 사고 재발을 막는 안전장치라 기본이 켬이어야 합니다.
    assert settings.transcript_guard_enabled is True


def test_agent_settings_reject_input_queue_that_cannot_hold_one_utterance() -> None:
    # 발화 하나는 활동 시작·진행 상태·첫 오디오·활동 종료 4건으로 이뤄지고 그
    # 사이에 소비자가 돌지 않을 수 있습니다. 그보다 작은 큐는 정상 발화를 무조건
    # 실패시키므로 기동 시점에 걸러야 합니다.
    with pytest.raises(ValidationError):
        AgentSettings(model="gemini-live-test-model", live_input_queue_capacity=3)


def test_server_settings_reject_out_of_range_port() -> None:
    with pytest.raises(ValidationError):
        ServerSettings(port=0)


def test_server_settings_use_bounded_graceful_shutdown_by_default() -> None:
    # 종료 대기에 상한이 없으면 배포 플랫폼이 컨테이너를 강제로 죽이는 시점까지
    # 프로세스가 남을 수 있어, 기본값을 두고 배포에서 조정하게 합니다.
    assert ServerSettings().graceful_shutdown_timeout_seconds == 30


def test_server_settings_reject_non_positive_graceful_shutdown() -> None:
    with pytest.raises(ValidationError):
        ServerSettings(graceful_shutdown_timeout_seconds=0)


def test_settings_reject_principal_limit_above_process_limit(
    isolated_cwd: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_required_environment(monkeypatch)
    monkeypatch.setenv("NAEMBII_AI_REALTIME__MAX_CONNECTIONS", "10")
    monkeypatch.setenv("NAEMBII_AI_REALTIME__MAX_CONNECTIONS_PER_PRINCIPAL", "11")

    with pytest.raises(
        ValidationError,
        match="max_connections_per_principal cannot exceed max_connections",
    ):
        Settings()
