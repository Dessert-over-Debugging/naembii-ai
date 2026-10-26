"""모델 UI 명령을 클라이언트 실행으로 위임하는 브리지 동작을 확인합니다."""

import asyncio
from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid4

import pytest

from naembii_ai.modules.cooking_assistant.api.v1.protocol import (
    AssistantAudioChunk,
    ServerTextEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.client_events import ToolResultPayload
from naembii_ai.modules.cooking_assistant.api.v1.protocol.server_events import (
    AssistantReadyEvent,
    AssistantReadyPayload,
    ToolCallEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.shared import ClientContext
from naembii_ai.modules.cooking_assistant.application.client_commands import ClientCommandBridge
from naembii_ai.modules.cooking_assistant.application.session_runtime import SessionRuntime


class StubConnection:
    """전송을 원하는 시점까지 붙잡아 큐에 남은 항목을 검증하게 해 줍니다."""

    def __init__(self) -> None:
        self.sent_events: list[ServerTextEvent] = []
        self.sent_audio: list[AssistantAudioChunk] = []
        self.block_sends: asyncio.Event | None = None
        self.send_attempted = asyncio.Event()
        self.tool_call_sent = asyncio.Event()
        self.marker_sent = asyncio.Event()

    @property
    def authorization_header(self) -> str:
        return "present"

    async def accept(self) -> None:
        return None

    async def receive(self) -> Any:
        # 브리지 테스트는 수신 경로를 쓰지 않습니다.
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def send_event(self, event: ServerTextEvent) -> None:
        self.send_attempted.set()
        if self.block_sends is not None:
            await self.block_sends.wait()
        self.sent_events.append(event)
        if isinstance(event, ToolCallEvent):
            self.tool_call_sent.set()
        if isinstance(event, AssistantReadyEvent):
            self.marker_sent.set()

    async def send_audio(self, chunk: AssistantAudioChunk) -> None:
        self.send_attempted.set()
        if self.block_sends is not None:
            await self.block_sends.wait()
        self.sent_audio.append(chunk)

    async def close(self, code: int = 1000) -> None:
        return None


def marker_event() -> AssistantReadyEvent:
    """writer가 특정 지점을 지났는지 확인하는 데만 쓰는 마커 이벤트입니다."""
    return AssistantReadyEvent(
        type="assistant.ready",
        payload=AssistantReadyPayload(accepting_audio=True),
    )


def create_runtime(connection: StubConnection) -> SessionRuntime:
    return SessionRuntime(
        connection=connection,
        inbound_queue_capacity=4,
        outbound_queue_capacity=8,
        shutdown_grace_seconds=1.0,
    )


class RecordingToolTelemetry:
    """도구 호출 기록만 붙잡아 두는 관측입니다."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, Any], Mapping[str, Any]]] = []
        self.interaction_ids: list[UUID | None] = []
        self.durations: list[float] = []

    def record_tool_call(
        self,
        *,
        name: str,
        arguments: Mapping[str, Any],
        result: Mapping[str, Any],
        interaction_id: UUID | None,
        duration_seconds: float,
    ) -> None:
        self.calls.append((name, dict(arguments), dict(result)))
        self.interaction_ids.append(interaction_id)
        self.durations.append(duration_seconds)

    def __getattr__(self, _name: str) -> Any:
        """이 테스트가 쓰지 않는 포트 메서드는 아무 일도 하지 않습니다."""
        return lambda *args, **kwargs: None

    def error_codes(self) -> list[str | None]:
        return [result.get("error_code") for _name, _args, result in self.calls]


def create_bridge(
    runtime: SessionRuntime,
    *,
    allowed_step_indexes: frozenset[int] = frozenset({0, 1, 2}),
    max_seek_position_ms: int = 600_000,
    timeout_seconds: float = 0.5,
    max_pending_commands: int = 2,
    telemetry: RecordingToolTelemetry | None = None,
) -> ClientCommandBridge:
    return ClientCommandBridge(
        runtime=runtime,
        allowed_step_indexes=allowed_step_indexes,
        max_seek_position_ms=max_seek_position_ms,
        timeout_seconds=timeout_seconds,
        max_pending_commands=max_pending_commands,
        telemetry=telemetry,
    )


def create_client_context(*, step_index: int = 1) -> ClientContext:
    return ClientContext(
        current_step_index=step_index,
        video_position_ms=1000,
        playback_state="paused",
        timer=None,
    )


def create_result_payload(command_id: UUID, *, step_index: int = 1) -> ToolResultPayload:
    return ToolResultPayload.model_validate(
        {
            "command_id": str(command_id),
            "result": {"status": "SUCCEEDED", "error_code": None},
            "client_context": create_client_context(step_index=step_index).model_dump(),
        }
    )


def only_tool_call(connection: StubConnection) -> ToolCallEvent:
    calls = [event for event in connection.sent_events if isinstance(event, ToolCallEvent)]
    assert len(calls) == 1
    return calls[0]


async def wait_for_tool_call(connection: StubConnection) -> ToolCallEvent:
    """발행된 tool.call이 실제로 소켓에 나갈 때까지 기다립니다."""
    await asyncio.wait_for(connection.tool_call_sent.wait(), timeout=1.0)
    return only_tool_call(connection)


async def test_successful_command_returns_client_result_and_state() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())

    task = asyncio.create_task(
        bridge.execute(call_id="call-1", name="player.seek", arguments={"position_ms": 4200})
    )
    tool_call = await wait_for_tool_call(connection)
    assert bridge.resolve(create_result_payload(tool_call.payload.command_id, step_index=2))
    outcome = await asyncio.wait_for(task, timeout=1.0)

    assert tool_call.payload.name == "player.seek"
    assert outcome["status"] == "SUCCEEDED"
    assert outcome["error_code"] is None
    # 상태의 주인은 클라이언트이므로 실행 후 스냅샷을 그대로 모델에 돌려줍니다.
    assert outcome["client_state"]["current_step_index"] == 2
    await runtime.close(flush=False)


async def test_server_issues_command_id_instead_of_trusting_the_model() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    model_supplied = uuid4()
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())

    task = asyncio.create_task(
        bridge.execute(
            call_id="call-1",
            name="timer.pause",
            # 모델이 식별자를 끼워 넣어도 계약 검증에서 걸러져야 합니다.
            arguments={"command_id": str(model_supplied)},
        )
    )
    outcome = await asyncio.wait_for(task, timeout=1.0)

    assert outcome["status"] == "FAILED"
    assert outcome["error_code"] == "INVALID_ARGUMENTS"
    assert connection.sent_events == []
    await runtime.close(flush=False)


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("player.seek", {"position_ms": -1}),
        ("player.seek", {}),
        ("timer.start", {"duration_ms": 0}),
        ("kitchen.explode", {}),
        ("player.play", {"unexpected": 1}),
    ],
)
async def test_invalid_model_arguments_are_rejected_without_publishing(
    name: str,
    arguments: dict[str, Any],
) -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())

    outcome = await asyncio.wait_for(
        bridge.execute(call_id="call-1", name=name, arguments=arguments),
        timeout=1.0,
    )

    assert outcome == {"status": "FAILED", "error_code": "INVALID_ARGUMENTS", "client_state": None}
    assert connection.sent_events == []
    await runtime.close(flush=False)


async def test_step_outside_the_recipe_is_rejected_by_membership_not_count() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    # 단계 번호가 연속이라는 보장이 없으므로 개수 비교로는 막을 수 없습니다.
    bridge = create_bridge(runtime, allowed_step_indexes=frozenset({0, 2}))
    bridge.notify_interaction_open(uuid4())

    bridge.observe_pending_calls(["call-1"])
    missing = await asyncio.wait_for(
        bridge.execute(call_id="call-1", name="cooking.step.go_to", arguments={"step_index": 1}),
        timeout=1.0,
    )
    bridge.observe_pending_calls(["call-2"])
    present_task = asyncio.create_task(
        bridge.execute(call_id="call-2", name="cooking.step.go_to", arguments={"step_index": 2})
    )
    tool_call = await wait_for_tool_call(connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    present = await asyncio.wait_for(present_task, timeout=1.0)

    assert missing["error_code"] == "STEP_NOT_IN_RECIPE"
    assert present["status"] == "SUCCEEDED"
    await runtime.close(flush=False)


async def test_timer_beyond_99m59s_is_rejected_without_publishing() -> None:
    # 9,000분 같은 초과 요청이 그대로 클라이언트 타이머로 만들어지던 회귀를
    # 막습니다. 상한(99분 59초)을 넘으면 발행하지 않고, 정확히 상한이면 발행합니다.
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.notify_interaction_open(uuid4())
    max_duration_ms = (99 * 60 + 59) * 1000

    bridge.observe_pending_calls(["call-1"])
    exceeded = await asyncio.wait_for(
        bridge.execute(
            call_id="call-1",
            name="timer.start",
            arguments={"duration_ms": max_duration_ms + 1},
        ),
        timeout=1.0,
    )
    bridge.observe_pending_calls(["call-2"])
    at_limit_task = asyncio.create_task(
        bridge.execute(
            call_id="call-2",
            name="timer.start",
            arguments={"duration_ms": max_duration_ms},
        )
    )
    # only_tool_call 검증으로 초과 호출이 발행되지 않았음도 함께 고정됩니다.
    tool_call = await wait_for_tool_call(connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    at_limit = await asyncio.wait_for(at_limit_task, timeout=1.0)

    assert exceeded == {
        "status": "FAILED",
        "error_code": "TIMER_DURATION_EXCEEDED",
        "client_state": None,
    }
    assert tool_call.payload.name == "timer.start"
    assert at_limit["status"] == "SUCCEEDED"
    await runtime.close(flush=False)


async def test_seek_beyond_recipe_video_end_is_rejected_without_publishing() -> None:
    # 모델이 밀리초·초 혼동 등으로 만든 범위 밖 위치가 그대로 클라이언트에
    # 전달되지 않게 막습니다. 상한을 넘으면 발행하지 않고, 정확히 상한이면
    # 발행합니다.
    connection = StubConnection()
    runtime = create_runtime(connection)
    max_position_ms = 600_000
    bridge = create_bridge(runtime, max_seek_position_ms=max_position_ms)
    bridge.notify_interaction_open(uuid4())

    bridge.observe_pending_calls(["call-1"])
    exceeded = await asyncio.wait_for(
        bridge.execute(
            call_id="call-1",
            name="player.seek",
            arguments={"position_ms": max_position_ms + 1},
        ),
        timeout=1.0,
    )
    bridge.observe_pending_calls(["call-2"])
    at_limit_task = asyncio.create_task(
        bridge.execute(
            call_id="call-2",
            name="player.seek",
            arguments={"position_ms": max_position_ms},
        )
    )
    tool_call = await wait_for_tool_call(connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    at_limit = await asyncio.wait_for(at_limit_task, timeout=1.0)

    assert exceeded == {
        "status": "FAILED",
        "error_code": "SEEK_POSITION_OUT_OF_RANGE",
        "client_state": None,
    }
    assert tool_call.payload.name == "player.seek"
    assert at_limit["status"] == "SUCCEEDED"
    await runtime.close(flush=False)


async def test_timeout_recalls_the_queued_call_without_touching_queued_audio() -> None:
    connection = StubConnection()
    connection.block_sends = asyncio.Event()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime, timeout_seconds=0.05)
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())
    # 첫 오디오로 writer를 붙잡고, 두 번째 오디오를 큐에 남겨 둡니다.
    await runtime.send_audio(AssistantAudioChunk(data=b"\x00\x01"))
    await asyncio.wait_for(connection.send_attempted.wait(), timeout=1.0)
    await runtime.send_audio(AssistantAudioChunk(data=b"\x02\x03"))

    outcome = await asyncio.wait_for(
        bridge.execute(call_id="call-1", name="player.play", arguments={}),
        timeout=1.0,
    )
    connection.block_sends.set()
    await runtime.close(flush=True)

    assert outcome["error_code"] == "CLIENT_TIMEOUT"
    # 아직 writer가 꺼내지 않은 명령이므로 회수되어 클라이언트로 나가지 않습니다.
    assert [event for event in connection.sent_events if isinstance(event, ToolCallEvent)] == []
    # 명령 회수가 진행 중인 응답의 대기 오디오까지 지우면 안 됩니다.
    assert [chunk.data for chunk in connection.sent_audio] == [b"\x00\x01", b"\x02\x03"]


async def test_timeout_cannot_recall_a_call_the_writer_already_dequeued() -> None:
    """회수 경계가 '소켓 전송 완료'가 아니라 'writer가 꺼낸 시점'임을 고정합니다."""
    connection = StubConnection()
    connection.block_sends = asyncio.Event()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime, timeout_seconds=0.05)
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())

    outcome = await asyncio.wait_for(
        bridge.execute(call_id="call-1", name="player.play", arguments={}),
        timeout=1.0,
    )
    # writer가 이미 꺼내 전송 중이던 명령은 되돌릴 수 없습니다(문서화된 한계).
    connection.block_sends.set()
    await wait_for_tool_call(connection)

    assert outcome["error_code"] == "CLIENT_TIMEOUT"
    await runtime.close(flush=False)


async def test_late_or_unknown_results_are_ignored() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime, timeout_seconds=0.05)
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())

    task = asyncio.create_task(bridge.execute(call_id="call-1", name="timer.cancel", arguments={}))
    tool_call = await wait_for_tool_call(connection)
    outcome = await asyncio.wait_for(task, timeout=1.0)

    assert outcome["error_code"] == "CLIENT_TIMEOUT"
    # 시간 초과 뒤 도착한 결과와 알 수 없는 식별자는 모두 상관되지 않습니다.
    assert bridge.resolve(create_result_payload(tool_call.payload.command_id)) is False
    assert bridge.resolve(create_result_payload(uuid4())) is False
    await runtime.close(flush=False)


async def test_duplicate_result_for_the_same_command_is_ignored() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())

    task = asyncio.create_task(bridge.execute(call_id="call-1", name="timer.resume", arguments={}))
    tool_call = await wait_for_tool_call(connection)
    assert bridge.resolve(create_result_payload(tool_call.payload.command_id)) is True
    assert bridge.resolve(create_result_payload(tool_call.payload.command_id)) is False
    await asyncio.wait_for(task, timeout=1.0)
    await runtime.close(flush=False)


async def test_pending_command_limit_rejects_further_commands() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime, max_pending_commands=1)
    bridge.notify_interaction_open(uuid4())
    bridge.observe_pending_calls(["call-1", "call-2"])

    first = asyncio.create_task(bridge.execute(call_id="call-1", name="player.play", arguments={}))
    await wait_for_tool_call(connection)
    second = await asyncio.wait_for(
        bridge.execute(call_id="call-2", name="player.pause", arguments={}),
        timeout=1.0,
    )

    assert second["error_code"] == "TOO_MANY_PENDING_COMMANDS"
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    await runtime.close(flush=False)


async def test_barge_in_cancels_pending_command_and_reports_its_tag() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())

    task = asyncio.create_task(bridge.execute(call_id="call-1", name="player.play", arguments={}))
    tool_call = await wait_for_tool_call(connection)
    cancelled_tags = bridge.begin_utterance(open_interaction_id=uuid4())
    outcome = await asyncio.wait_for(task, timeout=1.0)

    assert outcome["error_code"] == "INTERRUPTED_BY_USER"
    # 반환된 태그로 아직 나가지 않은 tool.call을 회수할 수 있어야 합니다.
    assert cancelled_tags == frozenset({tool_call.payload.command_id})
    await runtime.close(flush=False)


async def test_call_observed_before_barge_in_is_not_published_afterwards() -> None:
    """런타임이 관측 뒤에 도구 태스크를 만드는 순서를 재현합니다."""
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.notify_interaction_open(uuid4())
    # 어댑터가 함수 호출을 관측한 시점 — 아직 도구는 실행되지 않았습니다.
    bridge.observe_pending_calls(["call-1"])

    # 그 사이 사용자가 말을 시작합니다.
    bridge.begin_utterance(open_interaction_id=None)
    bridge.notify_interaction_open(uuid4())

    outcome = await asyncio.wait_for(
        bridge.execute(call_id="call-1", name="player.play", arguments={}),
        timeout=1.0,
    )

    assert outcome["error_code"] == "INTERRUPTED_BY_USER"
    assert connection.sent_events == []
    await runtime.close(flush=False)


async def test_calls_during_unresolved_barge_in_window_fail_closed() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.notify_interaction_open(uuid4())
    # 응답이 진행 중일 때의 발화 시작은 Provider 확인 전까지 창을 열어 둡니다.
    bridge.begin_utterance(open_interaction_id=uuid4())
    bridge.notify_interaction_open(uuid4())

    bridge.observe_pending_calls(["call-1"])
    suppressed = await asyncio.wait_for(
        bridge.execute(call_id="call-1", name="player.play", arguments={}),
        timeout=1.0,
    )

    # Provider가 중단을 확인해 주면 창이 닫히고 새 명령은 정상 발행됩니다.
    bridge.notify_response_interrupted()
    bridge.notify_interaction_open(uuid4())
    bridge.observe_pending_calls(["call-2"])
    allowed_task = asyncio.create_task(
        bridge.execute(call_id="call-2", name="player.play", arguments={})
    )
    tool_call = await wait_for_tool_call(connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    allowed = await asyncio.wait_for(allowed_task, timeout=1.0)

    assert suppressed["error_code"] == "INTERRUPTED_BY_USER"
    assert allowed["status"] == "SUCCEEDED"
    await runtime.close(flush=False)


async def test_command_waits_until_the_response_is_open() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.observe_pending_calls(["call-1"])

    task = asyncio.create_task(bridge.execute(call_id="call-1", name="player.play", arguments={}))
    await asyncio.sleep(0)
    # 명령보다 뒤에 넣은 마커가 먼저 나가면, 그 사이 tool.call은 큐에 없었다는 뜻입니다.
    # (발행됐다면 FIFO상 마커보다 앞서 나갔어야 합니다.)
    await runtime.send_event(marker_event())
    await asyncio.wait_for(connection.marker_sent.wait(), timeout=1.0)
    # 계약상 response.started보다 앞설 수 없으므로 아직 아무것도 나가지 않습니다.
    assert [event for event in connection.sent_events if isinstance(event, ToolCallEvent)] == []

    bridge.notify_interaction_open(uuid4())
    tool_call = await wait_for_tool_call(connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    outcome = await asyncio.wait_for(task, timeout=1.0)

    assert outcome["status"] == "SUCCEEDED"
    await runtime.close(flush=False)


async def test_completed_response_closes_the_gate_without_publishing() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.observe_pending_calls(["call-1"])

    task = asyncio.create_task(bridge.execute(call_id="call-1", name="player.play", arguments={}))
    await asyncio.sleep(0)
    bridge.notify_response_completed()
    outcome = await asyncio.wait_for(task, timeout=1.0)

    assert outcome["error_code"] == "RESPONSE_CLOSED"
    assert connection.sent_events == []
    await runtime.close(flush=False)


async def test_close_releases_waiters_and_blocks_new_commands() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.observe_pending_calls(["call-1", "call-2"])
    bridge.notify_interaction_open(uuid4())

    pending = asyncio.create_task(
        bridge.execute(call_id="call-1", name="player.play", arguments={})
    )
    tool_call = await wait_for_tool_call(connection)
    cancelled_tags = bridge.close()
    outcome = await asyncio.wait_for(pending, timeout=1.0)
    after_close = await asyncio.wait_for(
        bridge.execute(call_id="call-2", name="player.pause", arguments={}),
        timeout=1.0,
    )

    assert outcome["error_code"] == "ASSISTANT_CLOSING"
    assert cancelled_tags == frozenset({tool_call.payload.command_id})
    assert after_close["error_code"] == "ASSISTANT_CLOSING"
    await runtime.close(flush=False)


async def test_external_cancellation_is_not_converted_into_a_command_failure() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime, timeout_seconds=5.0)
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())

    task = asyncio.create_task(bridge.execute(call_id="call-1", name="player.play", arguments={}))
    await wait_for_tool_call(connection)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    await runtime.close(flush=False)


async def test_runtime_failure_while_publishing_fails_the_command() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())
    # 종료가 시작된 런타임은 새 이벤트를 받지 않습니다.
    await runtime.close(flush=False)

    outcome = await asyncio.wait_for(
        bridge.execute(call_id="call-1", name="player.play", arguments={}),
        timeout=1.0,
    )

    assert outcome["error_code"] == "COMMAND_TRANSPORT_FAILED"


async def test_call_without_an_observation_is_not_published() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.notify_interaction_open(uuid4())

    # 관측 기록이 없으면 어느 발화의 호출인지 확정할 수 없습니다.
    unseen = await asyncio.wait_for(
        bridge.execute(call_id="never-observed", name="player.play", arguments={}),
        timeout=1.0,
    )
    # 식별자 자체가 없는 호출도 같은 근거로 막습니다.
    unidentified = await asyncio.wait_for(
        bridge.execute(call_id=None, name="player.play", arguments={}),
        timeout=1.0,
    )

    assert unseen["error_code"] == "UNVERIFIED_CALL_ORIGIN"
    assert unidentified["error_code"] == "UNVERIFIED_CALL_ORIGIN"
    assert connection.sent_events == []
    await runtime.close(flush=False)


async def test_commands_waiting_on_the_gate_count_against_the_limit() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime, max_pending_commands=1)
    bridge.observe_pending_calls(["call-1", "call-2"])

    # 둘 다 게이트에서 대기하므로, 한도 검사가 대기 중인 명령을 세지 않으면
    # 두 개가 함께 발행됩니다.
    first = asyncio.create_task(bridge.execute(call_id="call-1", name="player.play", arguments={}))
    second = asyncio.create_task(
        bridge.execute(call_id="call-2", name="player.pause", arguments={})
    )
    await asyncio.sleep(0)
    bridge.notify_interaction_open(uuid4())
    tool_call = await wait_for_tool_call(connection)
    second_outcome = await asyncio.wait_for(second, timeout=1.0)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    await asyncio.wait_for(first, timeout=1.0)

    assert second_outcome["error_code"] == "TOO_MANY_PENDING_COMMANDS"
    assert len([e for e in connection.sent_events if isinstance(e, ToolCallEvent)]) == 1
    await runtime.close(flush=False)


async def test_response_completed_after_the_gate_opens_blocks_publication() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.observe_pending_calls(["call-1"])

    task = asyncio.create_task(bridge.execute(call_id="call-1", name="player.play", arguments={}))
    await asyncio.sleep(0)
    # 게이트를 연 직후, 대기하던 도구가 깨어나기 전에 그 응답이 끝난 경우입니다.
    bridge.notify_interaction_open(uuid4())
    bridge.notify_response_completed()
    outcome = await asyncio.wait_for(task, timeout=1.0)

    # 끝난 응답 뒤에 tool.call을 보내면 계약 순서가 깨집니다.
    assert outcome["error_code"] == "RESPONSE_CLOSED"
    assert connection.sent_events == []
    await runtime.close(flush=False)


async def test_cancelled_command_releases_its_slot_and_recalls_its_call() -> None:
    connection = StubConnection()
    connection.block_sends = asyncio.Event()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime, max_pending_commands=1, timeout_seconds=5.0)
    bridge.observe_pending_calls(["call-1", "call-2"])
    bridge.notify_interaction_open(uuid4())
    # writer를 붙잡아 취소 시점에 명령이 큐에 남아 있게 만듭니다.
    await runtime.send_audio(AssistantAudioChunk(data=b"\x00\x01"))
    await asyncio.wait_for(connection.send_attempted.wait(), timeout=1.0)

    first = asyncio.create_task(bridge.execute(call_id="call-1", name="player.play", arguments={}))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    # 취소가 자리를 반환하지 않으면 다음 명령이 한도에 걸립니다.
    second = asyncio.create_task(
        bridge.execute(call_id="call-2", name="player.pause", arguments={})
    )
    await asyncio.sleep(0)
    connection.block_sends.set()
    tool_call = await wait_for_tool_call(connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    outcome = await asyncio.wait_for(second, timeout=1.0)

    assert outcome["status"] == "SUCCEEDED"
    # 취소된 명령은 회수되어 클라이언트로 나가지 않습니다.
    assert tool_call.payload.name == "player.pause"
    assert len([e for e in connection.sent_events if isinstance(e, ToolCallEvent)]) == 1
    await runtime.close(flush=False)


async def test_client_failure_result_is_passed_through_with_its_state() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())

    task = asyncio.create_task(bridge.execute(call_id="call-1", name="timer.pause", arguments={}))
    tool_call = await wait_for_tool_call(connection)
    failure = ToolResultPayload.model_validate(
        {
            "command_id": str(tool_call.payload.command_id),
            "result": {"status": "FAILED", "error_code": "TIMER_NOT_FOUND"},
            "client_context": create_client_context(step_index=3).model_dump(),
        }
    )
    assert bridge.resolve(failure)
    outcome = await asyncio.wait_for(task, timeout=1.0)

    # 클라이언트 실패는 서버가 해석하지 않고 그대로 모델에 전달합니다.
    assert outcome["status"] == "FAILED"
    assert outcome["error_code"] == "TIMER_NOT_FOUND"
    assert outcome["client_state"]["current_step_index"] == 3
    await runtime.close(flush=False)


async def test_successful_command_is_recorded_with_its_arguments_and_result() -> None:
    # 이름만으로는 진단이 되지 않습니다. 무엇을 요청했고 무엇을 돌려받았는지가
    # 한 쌍으로 남아야 나중에 원인을 짚을 수 있습니다.
    connection = StubConnection()
    runtime = create_runtime(connection)
    telemetry = RecordingToolTelemetry()
    bridge = create_bridge(runtime, telemetry=telemetry)
    bridge.notify_interaction_open(uuid4())
    bridge.observe_pending_calls(["call-1"])

    task = asyncio.create_task(
        bridge.execute(call_id="call-1", name="player.seek", arguments={"position_ms": 42000})
    )
    tool_call = await wait_for_tool_call(connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id, step_index=2))
    await asyncio.wait_for(task, timeout=1.0)

    # 정확히 한 번만 기록되어야 합니다(중복 기록 회귀 방지).
    assert len(telemetry.calls) == 1
    (name, arguments, result) = telemetry.calls[0]
    assert name == "player.seek"
    assert arguments == {"position_ms": 42000}
    assert result["status"] == "SUCCEEDED"
    assert result["client_state"] is not None
    assert telemetry.durations[0] >= 0.0
    await runtime.close(flush=False)


async def test_rejections_before_publication_are_still_recorded() -> None:
    # 거절 사유는 지금까지 로그에만 있어 대화와 끊겨 있었습니다. 발행 전에
    # 막힌 호출일수록 프롬프트·도구 정책 문제라 관측에 남아야 합니다.
    connection = StubConnection()
    runtime = create_runtime(connection)
    telemetry = RecordingToolTelemetry()
    bridge = create_bridge(runtime, allowed_step_indexes=frozenset({0, 2}), telemetry=telemetry)
    bridge.notify_interaction_open(uuid4())

    # 관측 근거가 없는 호출
    await asyncio.wait_for(
        bridge.execute(call_id="unknown", name="player.play", arguments={}), timeout=1.0
    )
    # 계약을 벗어난 인자
    bridge.observe_pending_calls(["call-1"])
    await asyncio.wait_for(
        bridge.execute(call_id="call-1", name="player.seek", arguments={"position_ms": -5}),
        timeout=1.0,
    )
    # 레시피에 없는 단계
    bridge.observe_pending_calls(["call-2"])
    await asyncio.wait_for(
        bridge.execute(call_id="call-2", name="cooking.step.go_to", arguments={"step_index": 1}),
        timeout=1.0,
    )

    assert telemetry.error_codes() == [
        "UNVERIFIED_CALL_ORIGIN",
        "INVALID_ARGUMENTS",
        "STEP_NOT_IN_RECIPE",
    ]
    # 발행되지 않았다는 사실 자체는 그대로여야 합니다.
    assert connection.sent_events == []
    await runtime.close(flush=False)


async def test_barge_in_cancelled_command_is_recorded_with_its_reason() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    telemetry = RecordingToolTelemetry()
    bridge = create_bridge(runtime, telemetry=telemetry)
    bridge.notify_interaction_open(uuid4())
    bridge.observe_pending_calls(["call-1"])

    task = asyncio.create_task(bridge.execute(call_id="call-1", name="player.play", arguments={}))
    await wait_for_tool_call(connection)
    bridge.begin_utterance(open_interaction_id=uuid4())
    await asyncio.wait_for(task, timeout=1.0)

    assert telemetry.error_codes() == ["INTERRUPTED_BY_USER"]
    await runtime.close(flush=False)


async def test_external_cancellation_records_nothing() -> None:
    # 종료 중 취소는 결과 값이 없습니다. 없는 결말을 지어내지 않고, 그 사정은
    # 연결 결말이 설명합니다.
    connection = StubConnection()
    runtime = create_runtime(connection)
    telemetry = RecordingToolTelemetry()
    bridge = create_bridge(runtime, telemetry=telemetry)
    bridge.notify_interaction_open(uuid4())
    bridge.observe_pending_calls(["call-1"])

    task = asyncio.create_task(bridge.execute(call_id="call-1", name="player.play", arguments={}))
    await wait_for_tool_call(connection)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert telemetry.calls == []
    await runtime.close(flush=False)


async def test_timeout_is_recorded_with_the_response_that_issued_it() -> None:
    # 시간 초과는 발행된 뒤에 끝나므로 어느 응답이 낸 명령인지가 남아야 합니다.
    connection = StubConnection()
    runtime = create_runtime(connection)
    telemetry = RecordingToolTelemetry()
    bridge = create_bridge(runtime, timeout_seconds=0.05, telemetry=telemetry)
    interaction_id = uuid4()
    bridge.notify_interaction_open(interaction_id)
    bridge.observe_pending_calls(["call-1"])

    await asyncio.wait_for(
        bridge.execute(call_id="call-1", name="player.play", arguments={}), timeout=1.0
    )

    assert len(telemetry.calls) == 1
    assert telemetry.error_codes() == ["CLIENT_TIMEOUT"]
    assert telemetry.interaction_ids == [interaction_id]
    await runtime.close(flush=False)


async def test_pending_limit_and_closing_rejections_are_recorded() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    telemetry = RecordingToolTelemetry()
    bridge = create_bridge(runtime, max_pending_commands=1, telemetry=telemetry)
    bridge.notify_interaction_open(uuid4())

    bridge.observe_pending_calls(["call-1", "call-2"])
    holding = asyncio.create_task(
        bridge.execute(call_id="call-1", name="player.play", arguments={})
    )
    await wait_for_tool_call(connection)
    # 자리를 이미 다 쓴 상태에서 들어온 두 번째 명령입니다.
    await asyncio.wait_for(
        bridge.execute(call_id="call-2", name="player.pause", arguments={}), timeout=1.0
    )
    bridge.close()
    await asyncio.wait_for(holding, timeout=1.0)

    # 종료가 시작된 뒤 도착한 호출입니다.
    bridge.observe_pending_calls(["call-3"])
    await asyncio.wait_for(
        bridge.execute(call_id="call-3", name="player.play", arguments={}), timeout=1.0
    )

    assert telemetry.error_codes() == [
        "TOO_MANY_PENDING_COMMANDS",
        "ASSISTANT_CLOSING",
        "ASSISTANT_CLOSING",
    ]
    await runtime.close(flush=False)


async def test_rejection_before_publication_has_no_issuing_response() -> None:
    # 발행되지 않은 호출은 어떤 응답에도 속하지 않습니다. 여기에 응답을 붙이면
    # 관측에서 나가지도 않은 명령이 그 응답의 것으로 읽힙니다.
    connection = StubConnection()
    runtime = create_runtime(connection)
    telemetry = RecordingToolTelemetry()
    bridge = create_bridge(runtime, telemetry=telemetry)
    bridge.notify_interaction_open(uuid4())
    bridge.observe_pending_calls(["call-1"])

    await asyncio.wait_for(
        bridge.execute(call_id="call-1", name="player.seek", arguments={"position_ms": -1}),
        timeout=1.0,
    )

    assert telemetry.error_codes() == ["INVALID_ARGUMENTS"]
    assert telemetry.interaction_ids == [None]
    await runtime.close(flush=False)


async def test_response_closed_rejection_carries_no_issuing_response() -> None:
    # 게이트는 통과했지만 그 응답이 이미 끝나 발행되지 않은 경우입니다.
    # 나가지도 않은 명령에 응답을 붙이면 관측에서 그 응답의 것으로 읽힙니다.
    connection = StubConnection()
    runtime = create_runtime(connection)
    telemetry = RecordingToolTelemetry()
    bridge = create_bridge(runtime, telemetry=telemetry)
    bridge.observe_pending_calls(["call-1"])

    task = asyncio.create_task(bridge.execute(call_id="call-1", name="player.play", arguments={}))
    await asyncio.sleep(0)
    bridge.notify_interaction_open(uuid4())
    bridge.notify_response_completed()
    await asyncio.wait_for(task, timeout=1.0)

    assert len(telemetry.calls) == 1
    assert telemetry.error_codes() == ["RESPONSE_CLOSED"]
    assert telemetry.interaction_ids == [None]
    await runtime.close(flush=False)


async def test_transport_failure_keeps_the_issuing_response() -> None:
    # 전송 실패는 이미 그 응답에 귀속된 뒤에 일어납니다. 발행 시도까지 갔으므로
    # 어느 응답이 낸 명령인지가 남아야 원인을 짚을 수 있습니다.
    connection = StubConnection()
    runtime = create_runtime(connection)
    telemetry = RecordingToolTelemetry()
    bridge = create_bridge(runtime, telemetry=telemetry)
    bridge.observe_pending_calls(["call-1"])
    interaction_id = uuid4()
    bridge.notify_interaction_open(interaction_id)
    # 종료가 시작된 런타임은 새 이벤트를 받지 않습니다.
    await runtime.close(flush=False)

    await asyncio.wait_for(
        bridge.execute(call_id="call-1", name="player.play", arguments={}),
        timeout=1.0,
    )

    assert len(telemetry.calls) == 1
    assert telemetry.error_codes() == ["COMMAND_TRANSPORT_FAILED"]
    assert telemetry.interaction_ids == [interaction_id]


## 대기 전환(assistant.standby)


async def issue_standby(
    bridge: ClientCommandBridge,
    connection: StubConnection,
    *,
    call_id: str = "standby-1",
) -> tuple["asyncio.Task[Mapping[str, Any]]", ToolCallEvent]:
    """대기 전환 명령을 발행하고 그 tool.call이 소켓에 나갈 때까지 기다립니다."""
    bridge.observe_pending_calls([call_id])
    task = asyncio.create_task(
        bridge.execute(call_id=call_id, name="assistant.standby", arguments={})
    )
    return task, await wait_for_tool_call(connection)


def create_failed_result_payload(command_id: UUID, *, error_code: str) -> ToolResultPayload:
    return ToolResultPayload.model_validate(
        {
            "command_id": str(command_id),
            "result": {"status": "FAILED", "error_code": error_code},
            "client_context": create_client_context().model_dump(),
        }
    )


async def test_standby_silences_its_response_before_the_result_arrives() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    response_id = uuid4()
    bridge.notify_interaction_open(response_id)

    task, tool_call = await issue_standby(bridge, connection)

    # 회신을 기다리는 동안 이미 그 응답과 응답 밖 자막이 모두 무음입니다.
    assert tool_call.payload.name == "assistant.standby"
    assert bridge.is_output_silenced(response_id)
    assert bridge.is_output_silenced(None)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    outcome = await asyncio.wait_for(task, timeout=1.0)
    assert outcome["status"] == "SUCCEEDED"
    await runtime.close(flush=False)


async def test_other_commands_do_not_silence_output() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    response_id = uuid4()
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(response_id)

    task = asyncio.create_task(bridge.execute(call_id="call-1", name="player.pause", arguments={}))
    tool_call = await wait_for_tool_call(connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    await asyncio.wait_for(task, timeout=1.0)

    assert not bridge.is_output_silenced(response_id)
    # 열린 응답이 없는 자막도 대기 전환이 없으면 그대로 나가야 합니다.
    assert not bridge.is_output_silenced(None)
    await runtime.close(flush=False)


async def test_standby_silence_holds_after_an_old_app_failure_result() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    response_id = uuid4()
    bridge.notify_interaction_open(response_id)

    task, tool_call = await issue_standby(bridge, connection)
    # 구버전 앱은 모르는 명령을 실패로 회신합니다.
    bridge.resolve(
        create_failed_result_payload(tool_call.payload.command_id, error_code="UNSUPPORTED_COMMAND")
    )
    outcome = await asyncio.wait_for(task, timeout=1.0)

    assert outcome["error_code"] == "UNSUPPORTED_COMMAND"
    # 실패 안내 음성도 나가지 않도록 무음이 그대로 남습니다.
    assert bridge.is_output_silenced(response_id)
    await runtime.close(flush=False)


async def test_standby_silence_holds_after_a_client_timeout() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime, timeout_seconds=0.05)
    response_id = uuid4()
    bridge.observe_pending_calls(["standby-1"])
    bridge.notify_interaction_open(response_id)

    outcome = await asyncio.wait_for(
        bridge.execute(call_id="standby-1", name="assistant.standby", arguments={}),
        timeout=1.0,
    )

    assert outcome["error_code"] == "CLIENT_TIMEOUT"
    assert bridge.is_output_silenced(response_id)
    await runtime.close(flush=False)


async def test_standby_rejected_before_publication_does_not_silence() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    response_id = uuid4()
    bridge.observe_pending_calls(["standby-1"])
    bridge.notify_interaction_open(response_id)

    # 인자를 붙인 호출은 계약 위반이라 발행 전에 거절되고, 무음도 걸리지 않습니다.
    outcome = await asyncio.wait_for(
        bridge.execute(call_id="standby-1", name="assistant.standby", arguments={"why": 1}),
        timeout=1.0,
    )

    assert outcome["error_code"] == "INVALID_ARGUMENTS"
    assert connection.sent_events == []
    assert not bridge.is_output_silenced(response_id)
    await runtime.close(flush=False)


async def test_next_utterance_lifts_silence_except_for_the_standby_response() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    standby_response = uuid4()
    bridge.notify_interaction_open(standby_response)
    task, tool_call = await issue_standby(bridge, connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    await asyncio.wait_for(task, timeout=1.0)

    bridge.begin_utterance(open_interaction_id=standby_response)

    # 사용자가 다시 말하면 새 응답은 들리고, 대기 전환을 낸 응답의 남은 출력은
    # 그 응답이 끝날 때까지 계속 막습니다.
    assert not bridge.is_output_silenced(uuid4())
    assert not bridge.is_output_silenced(None)
    assert bridge.is_output_silenced(standby_response)
    bridge.notify_response_interrupted()
    assert not bridge.is_output_silenced(standby_response)
    await runtime.close(flush=False)


async def test_split_turn_after_standby_stays_silent_until_the_next_utterance() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.notify_interaction_open(uuid4())
    task, tool_call = await issue_standby(bridge, connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    await asyncio.wait_for(task, timeout=1.0)
    bridge.notify_response_completed()

    # Provider가 사용자 발화 없이 뒤 턴을 이어 보내도 그 출력은 막습니다.
    split_turn = uuid4()
    bridge.notify_interaction_open(split_turn)
    assert bridge.is_output_silenced(split_turn)
    bridge.notify_response_completed()

    bridge.begin_utterance(open_interaction_id=None)
    assert not bridge.is_output_silenced(uuid4())
    await runtime.close(flush=False)


async def test_wake_word_during_a_hidden_split_turn_keeps_that_turn_silent() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.notify_interaction_open(uuid4())
    task, tool_call = await issue_standby(bridge, connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    await asyncio.wait_for(task, timeout=1.0)
    bridge.notify_response_completed()
    # Provider가 따로 보낸 말 턴이 아직 흐르는 중에 사용자가 호출어로 다시 말합니다.
    split_turn = uuid4()
    bridge.notify_interaction_open(split_turn)

    bridge.begin_utterance(open_interaction_id=split_turn)

    # 숨긴 작별 인사의 남은 출력은 그 턴이 끝날 때까지 막고, 새 응답은 들립니다.
    assert bridge.is_output_silenced(split_turn)
    assert not bridge.is_output_silenced(uuid4())
    bridge.notify_response_interrupted()
    assert not bridge.is_output_silenced(split_turn)
    await runtime.close(flush=False)


async def test_standby_observed_while_the_user_speaks_is_not_published() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    # 호출이 첫 출력인 옛 턴은 사용자가 말을 시작할 때 열린 응답이 없어서,
    # 끼어들기 구간 없이 새 세대로 관측됩니다.
    bridge.begin_utterance(open_interaction_id=None)
    bridge.observe_pending_calls(["standby-old"])
    bridge.notify_interaction_open(uuid4())

    stale = await asyncio.wait_for(
        bridge.execute(call_id="standby-old", name="assistant.standby", arguments={}),
        timeout=1.0,
    )

    assert stale["error_code"] == "INTERRUPTED_BY_USER"
    assert connection.sent_events == []
    assert not bridge.is_output_silenced(None)

    # 발화가 끝난 뒤 관측된 대기 전환은 이 발화에 대한 응답이라 그대로 나갑니다.
    bridge.end_utterance()
    task, tool_call = await issue_standby(bridge, connection, call_id="standby-new")
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    fresh = await asyncio.wait_for(task, timeout=1.0)
    assert fresh["status"] == "SUCCEEDED"
    await runtime.close(flush=False)


async def test_other_commands_observed_while_the_user_speaks_keep_the_existing_rule() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.begin_utterance(open_interaction_id=None)
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())

    # 발화 중 관측 거절은 대기 전환에만 적용합니다. 다른 명령의 판단은 바꾸지 않습니다.
    task = asyncio.create_task(bridge.execute(call_id="call-1", name="player.pause", arguments={}))
    tool_call = await wait_for_tool_call(connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    outcome = await asyncio.wait_for(task, timeout=1.0)

    assert outcome["status"] == "SUCCEEDED"
    await runtime.close(flush=False)


async def test_standby_discards_queued_audio_but_keeps_queued_events() -> None:
    connection = StubConnection()
    connection.block_sends = asyncio.Event()
    runtime = create_runtime(connection)
    bridge = create_bridge(runtime)
    bridge.observe_pending_calls(["standby-1"])
    bridge.notify_interaction_open(uuid4())
    # 첫 오디오로 writer를 붙잡고, 이벤트 하나와 두 번째 오디오를 큐에 남겨 둡니다.
    await runtime.send_audio(AssistantAudioChunk(data=b"\x00\x01"))
    await asyncio.wait_for(connection.send_attempted.wait(), timeout=1.0)
    await runtime.send_event(marker_event())
    await runtime.send_audio(AssistantAudioChunk(data=b"\x02\x03"))

    task = asyncio.create_task(
        bridge.execute(call_id="standby-1", name="assistant.standby", arguments={})
    )
    # 게이트가 이미 열려 있어 첫 양보 전에 무장과 큐 삽입이 끝납니다.
    await asyncio.sleep(0)
    assert bridge.is_output_silenced(None)
    connection.block_sends.set()
    tool_call = await wait_for_tool_call(connection)
    bridge.resolve(create_result_payload(tool_call.payload.command_id))
    await asyncio.wait_for(task, timeout=1.0)
    await runtime.close(flush=True)

    # writer가 이미 꺼낸 첫 오디오만 나가고, 큐에 남아 있던 오디오는 버립니다.
    assert [chunk.data for chunk in connection.sent_audio] == [b"\x00\x01"]
    # 이벤트는 버리지 않고 원래 순서대로 나갑니다.
    assert [event.type for event in connection.sent_events] == ["assistant.ready", "tool.call"]
