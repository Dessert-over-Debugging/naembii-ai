"""연결별 SessionRuntime의 큐, writer, 작업 정리 정책을 확인합니다."""

import asyncio
from collections.abc import Awaitable
from typing import NoReturn
from uuid import uuid4

import pytest

from naembii_ai.modules.cooking_assistant.api.v1.protocol import (
    AssistantAudioChunk,
    ClientAudioChunk,
    ClientTextEvent,
    ServerTextEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.server_events import (
    AssistantReadyEvent,
    AssistantReadyPayload,
    SessionAttachedEvent,
    SessionAttachedPayload,
)
from naembii_ai.modules.cooking_assistant.application.session_runtime import (
    OutboundOverflowError,
    RuntimeClosedError,
    RuntimeWriterError,
    SessionRuntime,
)

_SentItem = ServerTextEvent | AssistantAudioChunk


class StubConnection:
    """writer의 전송 진행과 실패를 명시적인 event로 제어합니다."""

    def __init__(
        self,
        *,
        send_gate: asyncio.Event | None = None,
        fail_send: bool = False,
    ) -> None:
        self.send_gate = send_gate
        self.fail_send = fail_send
        self.send_started = asyncio.Event()
        self.sent: list[_SentItem] = []

    @property
    def authorization_header(self) -> str:
        return "present"

    async def accept(self) -> None:
        pass

    async def receive(self) -> ClientTextEvent | ClientAudioChunk:
        raise AssertionError("Runtime writer 테스트는 입력을 받지 않습니다.")

    async def send_event(self, event: ServerTextEvent) -> None:
        await self._send(event)

    async def send_audio(self, chunk: AssistantAudioChunk) -> None:
        await self._send(chunk)

    async def close(self, code: int = 1000) -> None:
        del code

    async def _send(self, item: _SentItem) -> None:
        self.send_started.set()
        if self.send_gate is not None:
            await self.send_gate.wait()
        if self.fail_send:
            raise RuntimeError("stub send failure")
        self.sent.append(item)


def create_runtime(
    connection: StubConnection,
    *,
    inbound_capacity: int = 2,
    outbound_capacity: int = 4,
) -> SessionRuntime:
    """각 테스트가 독립적으로 소유하는 작은 Runtime을 만듭니다."""
    return SessionRuntime(
        connection=connection,
        inbound_queue_capacity=inbound_capacity,
        outbound_queue_capacity=outbound_capacity,
        shutdown_grace_seconds=1.0,
    )


def signal_on_blocking_put(runtime: SessionRuntime) -> asyncio.Event:
    """출력 큐에 대기 삽입(writer 종료 신호)이 일어나면 알리는 event를 답니다.

    폴링 대신 관찰하려는 삽입 자체에 신호를 걸어 순서를 확정합니다.
    """
    queued = asyncio.Event()
    original_put = runtime._outbound.put

    async def instrumented_put(item: object) -> None:
        await original_put(item)  # type: ignore[arg-type]
        queued.set()

    runtime._outbound.put = instrumented_put  # type: ignore[assignment, method-assign]
    return queued


def attached_event() -> SessionAttachedEvent:
    """FIFO 검증에 사용할 첫 번째 text event를 만듭니다."""
    return SessionAttachedEvent(
        type="session.attached",
        payload=SessionAttachedPayload(accepting_audio=False),
    )


def ready_event() -> AssistantReadyEvent:
    """FIFO 검증에 사용할 두 번째 text event를 만듭니다."""
    return AssistantReadyEvent(
        type="assistant.ready",
        payload=AssistantReadyPayload(accepting_audio=True),
    )


async def test_writer_sends_event_and_audio_in_fifo_order() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)
    first = attached_event()
    audio = AssistantAudioChunk(data=b"\x01\x02")
    last = ready_event()

    await runtime.send_event(first)
    await runtime.send_audio(audio)
    await runtime.send_event(last)
    await runtime.close(flush=True)

    assert connection.sent == [first, audio, last]


async def test_outbound_queue_overflow_raises_typed_failure() -> None:
    send_gate = asyncio.Event()
    connection = StubConnection(send_gate=send_gate)
    runtime = create_runtime(connection, outbound_capacity=1)

    await runtime.send_event(attached_event())
    await connection.send_started.wait()
    await runtime.send_event(ready_event())

    with pytest.raises(OutboundOverflowError):
        await runtime.send_audio(AssistantAudioChunk(data=b"\x00"))

    await runtime.close(flush=False)


async def test_graceful_close_flushes_every_queued_item() -> None:
    send_gate = asyncio.Event()
    connection = StubConnection(send_gate=send_gate)
    runtime = create_runtime(connection, outbound_capacity=2)
    first = attached_event()
    second = ready_event()
    third = AssistantAudioChunk(data=b"\x03")

    await runtime.send_event(first)
    await connection.send_started.wait()
    await runtime.send_event(second)
    await runtime.send_audio(third)
    close_task = asyncio.create_task(runtime.close(flush=True))

    assert close_task.done() is False
    send_gate.set()
    await close_task

    assert connection.sent == [first, second, third]


async def test_abort_close_discards_active_and_queued_items() -> None:
    send_gate = asyncio.Event()
    connection = StubConnection(send_gate=send_gate)
    runtime = create_runtime(connection, outbound_capacity=1)

    await runtime.send_event(attached_event())
    await connection.send_started.wait()
    await runtime.send_event(ready_event())
    await runtime.close(flush=False)

    assert connection.sent == []


async def test_send_after_close_raises_runtime_closed() -> None:
    runtime = create_runtime(StubConnection())
    await runtime.close(flush=False)
    await runtime.close(flush=True)

    with pytest.raises(RuntimeClosedError):
        await runtime.send_event(attached_event())
    with pytest.raises(RuntimeClosedError):
        await runtime.send_audio(AssistantAudioChunk(data=b"\x00"))


async def test_spawned_children_are_cancelled_on_close() -> None:
    runtime = create_runtime(StubConnection())
    child_started = asyncio.Event()
    child_cancelled = asyncio.Event()

    async def child() -> NoReturn:
        child_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            child_cancelled.set()
        raise AssertionError("도달할 수 없는 자식 작업 경로입니다.")

    child_task = runtime.spawn(child(), "test-runtime-child")
    await child_started.wait()

    await runtime.close(flush=False)

    assert child_task.cancelled() is True
    assert child_cancelled.is_set() is True


async def test_two_runtimes_keep_failures_and_queues_isolated() -> None:
    blocked_gate = asyncio.Event()
    blocked_connection = StubConnection(send_gate=blocked_gate)
    healthy_connection = StubConnection()
    blocked_runtime = create_runtime(blocked_connection, outbound_capacity=1)
    healthy_runtime = create_runtime(healthy_connection, outbound_capacity=1)
    healthy_event = attached_event()

    await blocked_runtime.send_event(attached_event())
    await blocked_connection.send_started.wait()
    await blocked_runtime.send_event(ready_event())
    with pytest.raises(OutboundOverflowError):
        await blocked_runtime.send_audio(AssistantAudioChunk(data=b"\x00"))

    await healthy_runtime.send_event(healthy_event)
    await healthy_runtime.close(flush=True)
    await blocked_runtime.close(flush=False)

    assert healthy_connection.sent == [healthy_event]
    assert blocked_connection.sent == []


async def test_writer_failure_surfaces_through_awaitable() -> None:
    connection = StubConnection(fail_send=True)
    runtime = create_runtime(connection)

    await runtime.send_event(attached_event())

    with pytest.raises(RuntimeWriterError) as raised:
        await runtime.wait_for_failure()

    assert isinstance(raised.value.cause, RuntimeError)
    await runtime.close(flush=False)


async def test_discard_interrupted_output_drops_audio_and_keeps_event_order() -> None:
    send_gate = asyncio.Event()
    connection = StubConnection(send_gate=send_gate)
    runtime = create_runtime(connection, outbound_capacity=8)
    first = attached_event()
    second = ready_event()

    # writer가 첫 항목을 붙잡고 있는 동안 오디오와 이벤트가 큐에 쌓입니다.
    await runtime.send_event(first)
    await connection.send_started.wait()
    await runtime.send_audio(AssistantAudioChunk(data=b"\x01"))
    await runtime.send_event(second)
    await runtime.send_audio(AssistantAudioChunk(data=b"\x02"))

    assert runtime.discard_interrupted_output(invalidated_tags=frozenset()) == 2

    send_gate.set()
    await runtime.close(flush=True)

    # 오디오만 사라지고 텍스트 이벤트는 원래 순서를 유지해야 합니다.
    assert connection.sent == [first, second]


async def test_discard_interrupted_output_drops_only_the_tagged_interaction() -> None:
    send_gate = asyncio.Event()
    connection = StubConnection(send_gate=send_gate)
    runtime = create_runtime(connection, outbound_capacity=8)
    invalidated = uuid4()
    other = uuid4()
    first = attached_event()
    dropped = ready_event()
    kept_other_interaction = attached_event()
    kept_untagged = ready_event()

    await runtime.send_event(first)
    await connection.send_started.wait()
    await runtime.send_event(dropped, tag=invalidated)
    await runtime.send_event(kept_other_interaction, tag=other)
    await runtime.send_event(kept_untagged)

    discarded = runtime.discard_interrupted_output(invalidated_tags=frozenset({invalidated}))

    send_gate.set()
    await runtime.close(flush=True)

    # 태그가 일치하는 이벤트만 사라지고, 다른 응답·태그 없는 이벤트는 남습니다.
    assert discarded == 1
    assert connection.sent == [first, kept_other_interaction, kept_untagged]


async def test_discard_interrupted_output_keeps_queued_writer_stop_signal() -> None:
    send_gate = asyncio.Event()
    connection = StubConnection(send_gate=send_gate)
    runtime = create_runtime(connection, outbound_capacity=8)
    first = attached_event()

    await runtime.send_event(first)
    await connection.send_started.wait()
    await runtime.send_audio(AssistantAudioChunk(data=b"\x01"))
    # 종료 신호가 실제로 큐에 들어간 뒤에만 폐기를 실행해야 이 회귀를 잡습니다.
    stop_queued = signal_on_blocking_put(runtime)
    close_task = asyncio.create_task(runtime.close(flush=True))
    await asyncio.wait_for(stop_queued.wait(), timeout=1.0)

    assert runtime.discard_interrupted_output(invalidated_tags=frozenset()) == 1

    send_gate.set()
    # 종료 신호가 폐기에 휩쓸렸다면 flush 종료가 제한 시간을 넘겨 실패합니다.
    await asyncio.wait_for(close_task, timeout=1.0)

    assert connection.sent == [first]


async def test_discard_interrupted_output_is_safe_after_recorded_failure() -> None:
    connection = StubConnection(fail_send=True)
    runtime = create_runtime(connection, outbound_capacity=8)

    await runtime.send_event(attached_event())
    with pytest.raises(RuntimeWriterError):
        await runtime.wait_for_failure()

    # 실패가 기록된 뒤의 폐기도 예외 없이 남은 항목만 비웁니다.
    assert runtime.discard_interrupted_output(invalidated_tags=frozenset()) == 0
    await runtime.close(flush=False)


async def test_discard_interrupted_output_returns_zero_without_queued_items() -> None:
    connection = StubConnection()
    runtime = create_runtime(connection)

    assert runtime.discard_interrupted_output(invalidated_tags=frozenset()) == 0
    await runtime.close(flush=True)


async def test_inbound_put_waits_for_capacity_and_preserves_items() -> None:
    runtime = create_runtime(StubConnection(), inbound_capacity=1)
    first = ClientAudioChunk(data=b"\x01")
    second = ClientAudioChunk(data=b"\x02")
    put_started = asyncio.Event()
    put_completed = asyncio.Event()

    async def put_second() -> None:
        put_started.set()
        await runtime.put_inbound(second)
        put_completed.set()

    await runtime.put_inbound(first)
    put_task: Awaitable[None] = asyncio.create_task(put_second())
    await put_started.wait()

    assert put_completed.is_set() is False
    assert await runtime.get_inbound() == first
    await put_task
    assert await runtime.get_inbound() == second
    await runtime.close(flush=False)
