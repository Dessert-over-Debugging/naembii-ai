"""구조화 로깅이 운영 필드는 남기고 민감한 값은 지우는지 확인합니다."""

import asyncio
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest

from naembii_ai.config import LogLevel, ObservabilitySettings
from naembii_ai.core.logging import (
    bind_log_context,
    configure_logging,
    get_logger,
    log_event,
    scoped_log_context,
)


@pytest.fixture(autouse=True)
def reset_root_logger() -> Iterator[None]:
    """테스트마다 루트 로거 상태를 원래대로 되돌립니다."""
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    yield
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in saved_handlers:
        root.addHandler(handler)
    root.setLevel(saved_level)


def read_lines(captured: str) -> list[dict[str, Any]]:
    """출력된 각 줄을 JSON으로 해석합니다."""
    return [json.loads(line) for line in captured.splitlines() if line.strip()]


def test_stdlib_extra_survives_as_json_fields(capsys: pytest.CaptureFixture[str]) -> None:
    """기존 stdlib 호출부의 extra가 그대로 JSON 필드로 남아야 합니다."""
    configure_logging(ObservabilitySettings())

    logging.getLogger("probe").error(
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
    assert record["logger"] == "probe"
    assert record["correlation_id"] == "abc-123"
    assert record["user_id_hash"] == "u_deadbeef"
    assert record["state"] == "UPSTREAM_CONNECTING"
    assert record["error_code"] == "SESSION_BOOTSTRAP_FAILED"
    assert "timestamp" in record


def test_sensitive_fields_are_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    """토큰·전사·오디오는 값이 남지 않아야 합니다."""
    configure_logging(ObservabilitySettings())

    logging.getLogger("probe").info(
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
    configure_logging(ObservabilitySettings())

    logging.getLogger("probe").info("probe", extra={"frame": b"\x01\x02\x03"})

    (record,) = read_lines(capsys.readouterr().out)
    assert record["frame"] == "<3 bytes>"


def test_exception_summary_keeps_type_and_drops_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """예외 요약에 타입·원인은 남고 메시지는 남지 않아야 합니다."""
    configure_logging(ObservabilitySettings())

    try:
        try:
            raise TimeoutError("upstream url with ?token=leak")
        except TimeoutError as cause:
            raise RuntimeError("message must not be logged") from cause
    except RuntimeError:
        logging.getLogger("probe").error("unexpected", exc_info=True)

    (record,) = read_lines(capsys.readouterr().out)
    assert record["exception"]["type"] == "RuntimeError"
    assert record["exception"]["causes"] == ["TimeoutError"]
    assert record["exception"]["frames"], "발생 위치는 남아야 합니다"
    rendered = json.dumps(record)
    assert "message must not be logged" not in rendered
    assert "token=leak" not in rendered


def test_log_event_places_operational_fields(capsys: pytest.CaptureFixture[str]) -> None:
    """log_event가 정해진 운영 필드를 채워야 합니다."""
    configure_logging(ObservabilitySettings())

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
    configure_logging(ObservabilitySettings())
    logger = get_logger("probe")

    with scoped_log_context(capability="cooking_assistant"):
        bind_log_context(correlation_id="outer")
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
    configure_logging(ObservabilitySettings())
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
    configure_logging(ObservabilitySettings())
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
    configure_logging(ObservabilitySettings())
    configure_logging(ObservabilitySettings())

    logging.getLogger("probe").info("once")

    assert len(read_lines(capsys.readouterr().out)) == 1


def test_dependency_loggers_are_capped(capsys: pytest.CaptureFixture[str]) -> None:
    """의존성 로거는 서비스 레벨과 무관하게 상한을 지켜야 합니다."""
    configure_logging(
        ObservabilitySettings(log_level=LogLevel.DEBUG, dependency_log_level=LogLevel.WARNING)
    )

    logging.getLogger("google_genai").info("raw audio would appear here")
    logging.getLogger("naembii_ai.probe").info("service log stays")

    records = read_lines(capsys.readouterr().out)
    assert [record["logger"] for record in records] == ["naembii_ai.probe"]
