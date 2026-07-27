"""구조화 로깅이 운영 필드는 남기고 민감한 값은 지우는지 확인합니다."""

import asyncio
import json
import logging
from typing import Any

import pytest

from naembii_ai.config import AppEnvironment, LogLevel, ObservabilitySettings
from naembii_ai.core.logging import (
    configure_logging,
    get_logger,
    log_event,
    scoped_log_context,
)

# 이 모듈의 테스트는 모두 프로세스 전역 로깅을 구성하므로 격리가 필요합니다.
pytestmark = pytest.mark.usefixtures("isolated_logging")


def read_lines(captured: str) -> list[dict[str, Any]]:
    """출력된 각 줄을 JSON으로 해석합니다."""
    return [json.loads(line) for line in captured.splitlines() if line.strip()]


def test_stdlib_extra_survives_as_json_fields(capsys: pytest.CaptureFixture[str]) -> None:
    """기존 stdlib 호출부의 extra가 그대로 JSON 필드로 남아야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)

    logging.getLogger("naembii_ai.probe").error(
        "cooking_assistant_connection_lifecycle",
        extra={
            "correlation_id": "abc-123",
            "user_id_hash": "u_deadbeef",
            "state": "UPSTREAM_CONNECTING",
            "error_code": "SESSION_BOOTSTRAP_FAILED",
        },
    )

    (record,) = read_lines(capsys.readouterr().out)
    assert record["event"] == "cooking_assistant_connection_lifecycle"
    assert record["level"] == "error"
    assert record["logger"] == "naembii_ai.probe"
    assert record["correlation_id"] == "abc-123"
    assert record["user_id_hash"] == "u_deadbeef"
    assert record["state"] == "UPSTREAM_CONNECTING"
    assert record["error_code"] == "SESSION_BOOTSTRAP_FAILED"
    assert "timestamp" in record


def test_sensitive_fields_are_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    """토큰·전사·오디오는 값이 남지 않아야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)

    logging.getLogger("naembii_ai.probe").info(
        "probe",
        extra={
            "authorization": "Bearer super-secret",
            "access_token": "eyJhbGciOi",
            "transcript": "사용자가 말한 내용",
            "audio": b"\x00" * 1024,
            "prompt": "시스템 프롬프트 전문",
            # 개수 값은 민감하지 않으므로 그대로 남아야 합니다.
            "prompt_token_count": 1240,
        },
    )

    (record,) = read_lines(capsys.readouterr().out)
    for redacted_key in ("authorization", "access_token", "transcript", "audio", "prompt"):
        assert record[redacted_key] == "[REDACTED]"
    assert record["prompt_token_count"] == 1240
    assert "super-secret" not in json.dumps(record, ensure_ascii=False)
    assert "사용자가 말한 내용" not in json.dumps(record, ensure_ascii=False)


def test_binary_payload_leaves_only_its_size(capsys: pytest.CaptureFixture[str]) -> None:
    """민감 키가 아니어도 바이너리 원문은 길이만 남아야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)

    logging.getLogger("naembii_ai.probe").info("probe", extra={"frame": b"\x01\x02\x03"})

    (record,) = read_lines(capsys.readouterr().out)
    assert record["frame"] == "<3 bytes>"


def test_exception_summary_keeps_type_and_drops_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """예외 요약에 타입·원인은 남고 메시지는 남지 않아야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)

    try:
        try:
            raise TimeoutError("upstream url with ?token=leak")
        except TimeoutError as cause:
            raise RuntimeError("message must not be logged") from cause
    except RuntimeError:
        logging.getLogger("naembii_ai.probe").error("unexpected", exc_info=True)

    (record,) = read_lines(capsys.readouterr().out)
    assert record["exception"]["type"] == "RuntimeError"
    assert record["exception"]["causes"] == [{"type": "TimeoutError"}]
    assert record["exception"]["frames"], "발생 위치는 남아야 합니다"
    rendered = json.dumps(record)
    assert "message must not be logged" not in rendered
    assert "token=leak" not in rendered


def test_log_event_places_operational_fields(capsys: pytest.CaptureFixture[str]) -> None:
    """log_event가 정해진 운영 필드를 채워야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)

    log_event(
        get_logger("probe"),
        logging.WARNING,
        "cooking_assistant_connection_lifecycle",
        error_code="PROTOCOL_VIOLATION",
        diagnostic_message="First event was not session.attach.",
        state="AWAITING_ATTACH",
    )

    (record,) = read_lines(capsys.readouterr().out)
    assert record["error_code"] == "PROTOCOL_VIOLATION"
    assert record["diagnostic_message"] == "First event was not session.attach."
    assert record["state"] == "AWAITING_ATTACH"
    assert record["level"] == "warning"


def test_scoped_context_restores_previous_values(capsys: pytest.CaptureFixture[str]) -> None:
    """스코프를 빠져나가면 이전 문맥이 복원되어야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)
    logger = get_logger("probe")

    # 바깥 스코프가 두 필드를 모두 소유해야 빠져나갈 때 함께 복원됩니다.
    with scoped_log_context(capability="cooking_assistant", correlation_id="outer"):
        with scoped_log_context(correlation_id="inner"):
            log_event(logger, logging.INFO, "inside")
        log_event(logger, logging.INFO, "after")

    inside, after = read_lines(capsys.readouterr().out)
    assert inside["correlation_id"] == "inner"
    assert after["correlation_id"] == "outer"
    assert after["capability"] == "cooking_assistant"


def test_concurrent_connections_do_not_share_context(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """동시에 처리되는 두 연결의 문맥이 섞이면 안 됩니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)
    logger = get_logger("probe")
    barrier = asyncio.Barrier(2)

    async def connection(correlation_id: str) -> None:
        with scoped_log_context(correlation_id=correlation_id):
            # 두 연결이 확실히 겹쳐 실행되도록 서로를 기다립니다.
            await barrier.wait()
            log_event(logger, logging.INFO, "connection", state="READY")

    async def run_both() -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(connection("conn-a"))
            group.create_task(connection("conn-b"))

    asyncio.run(run_both())

    records = read_lines(capsys.readouterr().out)
    assert sorted(record["correlation_id"] for record in records) == ["conn-a", "conn-b"]


def test_child_task_inherits_context_bound_before_creation(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """자식 태스크는 생성 전에 바인딩한 문맥을 물려받아야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)
    logger = get_logger("probe")

    async def run() -> None:
        with scoped_log_context(correlation_id="conn-a"):

            async def child() -> None:
                log_event(logger, logging.INFO, "child")

            await asyncio.create_task(child())

    asyncio.run(run())

    (record,) = read_lines(capsys.readouterr().out)
    assert record["correlation_id"] == "conn-a"


def test_configure_is_idempotent(capsys: pytest.CaptureFixture[str]) -> None:
    """두 번 구성해도 같은 로그가 두 줄로 늘어나면 안 됩니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)

    logging.getLogger("naembii_ai.probe").info("once")

    assert len(read_lines(capsys.readouterr().out)) == 1


def test_dependency_loggers_are_capped(capsys: pytest.CaptureFixture[str]) -> None:
    """의존성 로거는 서비스 레벨과 무관하게 상한을 지켜야 합니다."""
    configure_logging(
        ObservabilitySettings(log_level=LogLevel.DEBUG, dependency_log_level=LogLevel.WARNING),
        environment=AppEnvironment.PRODUCTION,
    )

    logging.getLogger("google_genai").info("raw audio would appear here")
    logging.getLogger("naembii_ai.probe").info("service log stays")

    records = read_lines(capsys.readouterr().out)
    assert [record["logger"] for record in records] == ["naembii_ai.probe"]


def test_dependency_message_body_is_withheld(capsys: pytest.CaptureFixture[str]) -> None:
    """상한을 넘겨 올라온 의존성 로그도 본문을 남기면 안 됩니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)

    logging.getLogger("google_adk.google.adk.models").warning(
        "failed to send %s with handle %s",
        "사용자가 말한 원본 전사",
        "resume-handle-secret",
    )

    (record,) = read_lines(capsys.readouterr().out)
    rendered = json.dumps(record, ensure_ascii=False)
    assert "사용자가 말한 원본 전사" not in rendered
    assert "resume-handle-secret" not in rendered
    # 어느 로거에서 무슨 수준으로 났는지는 남아 운영자가 추적할 수 있습니다.
    assert record["logger"] == "google_adk.google.adk.models"
    assert record["level"] == "warning"


def test_third_party_message_body_is_withheld_entirely(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """서식으로 보이지 않는 본문도 통째로 버려야 합니다.

    라이브러리는 f-string으로 값을 이미 끼워 넣은 문자열을 넘기기도 해서
    (`httpcore`가 예외 repr까지 담아 debug로 보냅니다), 본문의 안전 여부를
    판정하려 하지 않고 남길 필드만 정합니다.
    """
    configure_logging(
        ObservabilitySettings(log_level=LogLevel.DEBUG), environment=AppEnvironment.PRODUCTION
    )

    logging.getLogger("httpcore.connection").debug(
        "connect_tcp.failed exception=ConnectionRefusedError('user@example.test')"
    )
    logging.getLogger("some_library").warning(
        "connection to %s failed", "secret-host", extra={"peer": "10.0.0.1"}
    )

    first, second = read_lines(capsys.readouterr().out)
    rendered = json.dumps([first, second])
    assert "user@example.test" not in rendered
    assert "secret-host" not in rendered
    # 서드파티가 붙인 extra도 남기지 않습니다.
    assert "10.0.0.1" not in rendered
    assert "peer" not in second
    assert first["logger"] == "httpcore.connection"
    assert second["logger"] == "some_library"


def test_third_party_exception_keeps_safe_summary(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """본문을 버려도 예외 종류와 위치는 남아야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)

    try:
        raise ConnectionRefusedError("host secret-host refused")
    except ConnectionRefusedError:
        logging.getLogger("some_library").error("failed", exc_info=True)

    (record,) = read_lines(capsys.readouterr().out)
    assert record["exception"]["type"] == "ConnectionRefusedError"
    assert record["exception"]["frames"]
    assert "secret-host" not in json.dumps(record)


def test_own_package_stdlib_logs_keep_their_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """우리 패키지가 stdlib으로 남긴 로그는 필드를 유지해야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)

    logging.getLogger("naembii_ai.probe").info(
        "cooking_assistant_probe", extra={"error_code": "NONE"}
    )

    (record,) = read_lines(capsys.readouterr().out)
    assert record["event"] == "cooking_assistant_probe"
    assert record["error_code"] == "NONE"


def test_foreign_root_handler_is_removed(capsys: pytest.CaptureFixture[str]) -> None:
    """다른 곳이 붙인 루트 핸들러는 원본을 그대로 내보내므로 제거해야 합니다."""
    root = logging.getLogger()
    # 기본 StreamHandler는 stderr로 나가므로 두 스트림을 모두 확인해야
    # 제거되지 않은 경우에 이 테스트가 실패합니다.
    root.addHandler(logging.StreamHandler())

    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)
    logging.getLogger("some_library").warning("raw %s", "secret-host")

    captured = capsys.readouterr()
    assert captured.err == ""
    assert len(captured.out.splitlines()) == 1
    assert "secret-host" not in captured.out
    assert len(root.handlers) == 1


def test_server_loggers_follow_the_configured_level(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """uvicorn 로거가 자체 INFO 고정을 넘겨 올라오면 안 됩니다."""
    logging.getLogger("uvicorn.error").setLevel(logging.INFO)

    configure_logging(
        ObservabilitySettings(log_level=LogLevel.ERROR), environment=AppEnvironment.PRODUCTION
    )
    logging.getLogger("uvicorn.error").info("startup complete")

    assert read_lines(capsys.readouterr().out) == []


def test_uvicorn_access_log_is_silenced(capsys: pytest.CaptureFixture[str]) -> None:
    """액세스 로그는 실행 경로와 무관하게 남지 않아야 합니다."""
    access_logger = logging.getLogger("uvicorn.access")
    # `--factory` 경로에서 uvicorn이 먼저 붙이는 평문 핸들러를 흉내 냅니다.
    access_logger.addHandler(logging.StreamHandler())
    access_logger.propagate = False

    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)
    access_logger.info('127.0.0.1:1 - "GET /healthz HTTP/1.1" 200')

    assert read_lines(capsys.readouterr().out) == []
    assert access_logger.handlers == []
    assert access_logger.propagate is True


def test_uvicorn_error_log_becomes_json(capsys: pytest.CaptureFixture[str]) -> None:
    """uvicorn 자체 로그도 우리 JSON 핸들러로 흘러야 합니다."""
    error_logger = logging.getLogger("uvicorn.error")
    error_logger.addHandler(logging.StreamHandler())
    error_logger.propagate = False

    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)
    error_logger.error("startup failed")

    (record,) = read_lines(capsys.readouterr().out)
    # 서드파티라 본문은 버리지만, 어느 로거에서 무슨 수준으로 났는지는 남습니다.
    assert record["logger"] == "uvicorn.error"
    assert record["level"] == "error"


def test_foreign_log_keeps_connection_context(capsys: pytest.CaptureFixture[str]) -> None:
    """서드파티 실패도 어느 연결에서 났는지 알 수 있어야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)

    with scoped_log_context(capability="cooking_assistant", correlation_id="conn-a"):
        logging.getLogger("httpcore.connection").warning("connect_tcp.failed secret-host")

    (record,) = read_lines(capsys.readouterr().out)
    assert record["correlation_id"] == "conn-a"
    assert record["capability"] == "cooking_assistant"
    assert "secret-host" not in json.dumps(record)


def test_foreign_extra_cannot_overwrite_trusted_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """서드파티 extra가 신뢰 필드나 판정 근거를 덮어써선 안 됩니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)

    logging.getLogger("some_library").warning(
        "raw body",
        extra={
            "logger": "naembii_ai.spoofed",
            "correlation_id": "spoofed",
            "leaked": "secret-host",
        },
    )

    (record,) = read_lines(capsys.readouterr().out)
    assert record["logger"] == "some_library"
    assert record.get("correlation_id") is None
    assert "leaked" not in record
    assert "secret-host" not in json.dumps(record)


def test_local_environment_keeps_third_party_bodies(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """로컬에서는 원인을 바로 볼 수 있게 본문을 남겨야 합니다."""
    configure_logging(
        ObservabilitySettings(log_level=LogLevel.DEBUG),
        environment=AppEnvironment.LOCAL,
    )

    logging.getLogger("httpcore.connection").debug(
        "connect_tcp.failed exception=ConnectTimeout('backend.internal:443')"
    )

    (record,) = read_lines(capsys.readouterr().out)
    assert "backend.internal:443" in record["event"]
    assert record["logger"] == "httpcore.connection"


def test_local_environment_keeps_third_party_extras(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """로컬에서는 라이브러리가 붙인 extra도 진단에 쓸 수 있어야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.LOCAL)

    logging.getLogger("some_library").warning("retrying", extra={"attempt": 3})

    (record,) = read_lines(capsys.readouterr().out)
    assert record["attempt"] == 3


def test_local_environment_keeps_the_exception_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """로컬에서는 예외 메시지가 원인 파악의 핵심이라 남겨야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.LOCAL)

    try:
        raise ConnectionRefusedError("backend.internal:443 refused")
    except ConnectionRefusedError:
        logging.getLogger("naembii_ai.probe").error("upstream", exc_info=True)

    (record,) = read_lines(capsys.readouterr().out)
    assert record["exception"]["message"] == "backend.internal:443 refused"
    assert record["exception"]["type"] == "ConnectionRefusedError"


def test_deployed_environment_still_drops_the_exception_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """배포 환경에서는 같은 예외라도 메시지가 남으면 안 됩니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.STAGING)

    try:
        raise ConnectionRefusedError("backend.internal:443 refused")
    except ConnectionRefusedError:
        logging.getLogger("naembii_ai.probe").error("upstream", exc_info=True)

    (record,) = read_lines(capsys.readouterr().out)
    assert "message" not in record["exception"]
    assert "backend.internal" not in json.dumps(record)


def test_local_environment_still_redacts_sensitive_keys(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """자세한 로그로 바뀌어도 비밀 값은 로컬에서도 남기지 않습니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.LOCAL)

    logging.getLogger("naembii_ai.probe").info(
        "probe", extra={"authorization": "Bearer super-secret"}
    )

    (record,) = read_lines(capsys.readouterr().out)
    assert record["authorization"] == "[REDACTED]"


@pytest.mark.parametrize(
    "environment",
    [
        AppEnvironment.TEST,
        AppEnvironment.DEVELOPMENT,
        AppEnvironment.STAGING,
        AppEnvironment.PRODUCTION,
    ],
)
def test_every_deployable_environment_withholds_foreign_bodies(
    capsys: pytest.CaptureFixture[str],
    environment: AppEnvironment,
) -> None:
    """배포될 수 있는 이름은 전부 보수적으로 동작해야 합니다.

    환경 값은 `NAEMBII_AI_ENVIRONMENT`로 외부에서 정해지므로, `test`라는
    이름의 공용 배포가 생겨도 로그가 수집기로 새면 안 됩니다.
    """
    configure_logging(ObservabilitySettings(log_level=LogLevel.DEBUG), environment=environment)

    logging.getLogger("httpcore.connection").debug("connect_tcp.failed host=backend.internal")
    try:
        raise ConnectionRefusedError("backend.internal:443 refused")
    except ConnectionRefusedError:
        logging.getLogger("naembii_ai.probe").error("upstream", exc_info=True)

    rendered = json.dumps(read_lines(capsys.readouterr().out))
    assert "backend.internal" not in rendered


def test_local_environment_keeps_chained_cause_messages(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """실제 원인이 사슬 안쪽에 있을 때 로컬에서는 그 메시지도 보여야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.LOCAL)

    try:
        try:
            raise ConnectionRefusedError("backend.internal:443 refused")
        except ConnectionRefusedError as cause:
            raise RuntimeError("bootstrap failed") from cause
    except RuntimeError:
        logging.getLogger("naembii_ai.probe").error("upstream", exc_info=True)

    (record,) = read_lines(capsys.readouterr().out)
    assert record["exception"]["message"] == "bootstrap failed"
    assert record["exception"]["causes"] == [
        {"type": "ConnectionRefusedError", "message": "backend.internal:443 refused"}
    ]


def test_deployed_environment_keeps_cause_types_without_messages(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """배포 환경은 원인 종류만 남기고 그 메시지는 남기지 않아야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)

    try:
        try:
            raise ConnectionRefusedError("backend.internal:443 refused")
        except ConnectionRefusedError as cause:
            raise RuntimeError("bootstrap failed") from cause
    except RuntimeError:
        logging.getLogger("naembii_ai.probe").error("upstream", exc_info=True)

    (record,) = read_lines(capsys.readouterr().out)
    assert record["exception"]["causes"] == [{"type": "ConnectionRefusedError"}]
    assert "message" not in record["exception"]
