"""승인된 요리비서 연결 하나의 큐와 작업 수명주기를 관리합니다."""

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, NoReturn, TypeVar
from uuid import UUID

from naembii_ai.modules.cooking_assistant.api.v1.protocol import (
    AssistantAudioChunk,
    ClientAudioChunk,
    ClientTextEvent,
    ServerTextEvent,
)

from .ports import RealtimeConnection

_TaskResult = TypeVar("_TaskResult")
_InboundItem = ClientTextEvent | ClientAudioChunk


class SessionRuntimeError(Exception):
    """연결별 Runtime이 요청을 수행할 수 없음을 나타냅니다."""


class SessionRuntimeFailure(SessionRuntimeError):
    """연결을 중단해야 하는 Runtime 내부 실패를 나타냅니다."""


class OutboundOverflowError(SessionRuntimeFailure):
    """느린 클라이언트 때문에 출력 큐 한도를 넘었음을 나타냅니다."""


class RuntimeWriterError(SessionRuntimeFailure):
    """단일 writer가 WebSocket 전송에 실패했음을 나타냅니다."""

    def __init__(self, cause: Exception) -> None:
        super().__init__("outbound writer failed")
        self.cause = cause


class RuntimeCloseTimeoutError(SessionRuntimeFailure):
    """정상 종료 제한 안에 출력 큐를 비우지 못했음을 나타냅니다."""


class RuntimeClosedError(SessionRuntimeError):
    """종료가 시작된 Runtime에 새 작업이 요청되었음을 나타냅니다."""


"""SessionRuntimeError
    ├─ SessionRuntimeFailure
    │  ├─ OutboundOverflowError
    │  ├─ RuntimeWriterError
    │  └─ RuntimeCloseTimeoutError
    └─ RuntimeClosedError"""


@dataclass(frozen=True, slots=True)
class _EventItem:
    event: ServerTextEvent
    # 이 이벤트가 어느 흐름에 속하는지 알려주는 내부 태그입니다. 공개 필드가 아니며,
    # 무효화 대상만 정확히 골라 버리는 데 씁니다. 응답 이벤트에는 interaction_id를,
    # tool.call에는 command_id를 답니다. 런타임은 태그의 의미를 알지 못하고
    # 같은지만 비교합니다.
    tag: UUID | None = None
    # 큐에 들어간 이벤트만 보고 어느 흐름인지 알 수 없어서, 아이디로 구분


@dataclass(frozen=True, slots=True)
class _AudioItem:
    chunk: AssistantAudioChunk


@dataclass(frozen=True, slots=True)
class _StopWriter:
    pass


_STOP_WRITER = _StopWriter()
_OutboundItem = _EventItem | _AudioItem | _StopWriter


class SessionRuntime:
    """연결 하나에 격리된 bounded queue와 자식 작업을 소유합니다."""

    def __init__(
        self,
        *,
        connection: RealtimeConnection,
        inbound_queue_capacity: int,
        outbound_queue_capacity: int,
        shutdown_grace_seconds: float,
    ) -> None:
        if inbound_queue_capacity <= 0:
            raise ValueError("inbound_queue_capacity must be positive")
        if outbound_queue_capacity <= 0:
            raise ValueError("outbound_queue_capacity must be positive")
        if shutdown_grace_seconds <= 0:
            raise ValueError("shutdown_grace_seconds must be positive")

        self._connection = connection

        # 각 사용자 별로 비동기 큐 생성
        self._inbound: asyncio.Queue[_InboundItem] = asyncio.Queue(maxsize=inbound_queue_capacity)
        self._outbound: asyncio.Queue[_OutboundItem] = asyncio.Queue(
            maxsize=outbound_queue_capacity
        )
        self._shutdown_grace_seconds = shutdown_grace_seconds
        self._failure: asyncio.Future[SessionRuntimeFailure] = (
            asyncio.get_running_loop().create_future()
        )
        self._children: set[asyncio.Task[Any]] = set()
        self._close_requested = False
        self._abort_requested = False
        self._closed = asyncio.Event()
        self._close_task: asyncio.Task[None] | None = None
        self._writer_task = asyncio.create_task(
            self._write_outbound(),
            name="cooking-assistant-outbound-writer",
        )

    async def send_event(
        self,
        event: ServerTextEvent,
        *,
        tag: UUID | None = None,
    ) -> None:
        """서버 이벤트를 기다리지 않고 단일 writer 큐에 추가합니다.

        tag는 이 이벤트가 어느 흐름에 속하는지 표시하는 내부 태그입니다.
        무효화 시 그 흐름의 대기 출력만 골라 버리는 근거가 됩니다.
        """
        self._enqueue_outbound(_EventItem(event, tag))
        await self._handoff_to_writer()

    async def send_audio(self, chunk: AssistantAudioChunk) -> None:
        """서버 오디오를 기다리지 않고 단일 writer 큐에 추가합니다."""
        self._enqueue_outbound(_AudioItem(chunk))
        await self._handoff_to_writer()

    def discard_interrupted_output(self, *, invalidated_tags: frozenset[UUID]) -> int:
        """끼어들기로 무효가 된 대기 출력을 버립니다.

        중단된 응답의 대기 출력을 무효화하라는 계약을 이행합니다. 어시스턴트
        오디오는 무조건 버리고(클라이언트도 이 시점에 재생과 버퍼를 비웁니다),
        텍스트 이벤트는 무효화 태그와 일치할 때만 버립니다.
        -> 새로 들어온 user transcript은 남겨야함

        동작 예시

        폐기 전 큐 (writer가 느려 쌓인 상태):
        [ started(A) , audio.started(A) , audio , audio , input_audio.transcript , STOP ]
        태그=A         태그=A          -        -         태그=None            -

        discard_interrupted_output(invalidated_tags={A}) 호출

        폐기 후 큐:
        [ input_audio.transcript , STOP ]        반환값 = 4
        """
        return self._discard(
            lambda item: (
                isinstance(item, _AudioItem)
                or (isinstance(item, _EventItem) and item.tag in invalidated_tags)
            )
        )

    def recall_queued_events(self, *, tags: frozenset[UUID]) -> int:
        """아직 나가지 않은 특정 이벤트만 큐에서 되가져옵니다.

        `discard_interrupted_output`과의 차이가 핵심입니다. 저쪽은 끼어들기로
        무효가 된 **출력 전체**(오디오 포함)를 버리고, 이쪽은 지목한 이벤트만
        빼며 **오디오는 그대로 둡니다**. 취소·시간초과된 `tool.call` 하나를
        회수할 때 쓰며, 진행 중인 응답의 음성을 건드리면 안 되기 때문에 두
        연산을 반드시 분리합니다.
        """
        if not tags:
            return 0
        return self._discard(lambda item: isinstance(item, _EventItem) and item.tag in tags)

    def _discard(self, should_discard: Callable[[_OutboundItem], bool]) -> int:
        """조건에 맞는 대기 항목만 빼고 나머지는 순서 그대로 되돌려 넣습니다.

        남기는 항목과 writer 종료 신호는 원래 상대 순서를 유지한 채 되돌려 넣어
        공개 이벤트 순서를 흔들지 않습니다. 꺼내기와 되넣기 사이에 await가 없어
        writer나 종료 경로가 중간에 끼어들 수 없습니다. 버린 항목 수를 반환합니다.
        -> 전체 꺼냈다가 다시 넣기
        """
        kept: list[_OutboundItem] = []
        discarded = 0
        while True:
            try:
                item = self._outbound.get_nowait()
            except asyncio.QueueEmpty:
                break
            # 되넣는 항목은 새로 계수되므로, 꺼낸 항목은 모두 완료 처리합니다.
            self._outbound.task_done()
            # 종료 신호는 어떤 폐기에서도 남겨야 writer가 정상 종료할 수 있습니다.
            if not isinstance(item, _StopWriter) and should_discard(item):
                discarded += 1
            else:
                kept.append(item)
        for item in kept:
            # 꺼낸 것의 부분집합이라 한도를 넘을 수 없습니다.
            self._outbound.put_nowait(item)
        return discarded

    async def put_inbound(self, item: _InboundItem) -> None:
        """입력 큐가 가득 차면 socket read 쪽에 자연스럽게 역압을 겁니다."""
        self._raise_if_unavailable()
        await self._inbound.put(item)

    async def get_inbound(self) -> _InboundItem:
        """후속 스트리밍 작업이 처리할 다음 입력을 반환합니다."""
        return await self._inbound.get()

    def spawn(
        self,
        coro: Coroutine[Any, Any, _TaskResult],
        name: str,
    ) -> asyncio.Task[_TaskResult]:
        """Runtime 종료가 함께 취소하고 회수할 자식 작업을 시작합니다."""
        try:
            self._raise_if_unavailable()
        except Exception:
            coro.close()
            raise

        task = asyncio.create_task(coro, name=name)  # 수행해야하는 작업 생성
        self._children.add(task)
        return task

    async def wait_for_failure(self) -> NoReturn:
        """writer 또는 queue 실패가 생길 때까지 기다린 뒤 typed 오류를 냅니다."""
        failure = await asyncio.shield(self._failure)
        raise failure

    async def close(self, *, flush: bool) -> None:
        """출력 정책에 맞춰 writer와 모든 자식 작업을 한 번만 정리합니다."""
        if self._closed.is_set():
            return

        if not self._close_requested:
            self._close_requested = True
            self._close_task = asyncio.create_task(
                self._finish_close(flush=flush),
                name="cooking-assistant-runtime-close",
            )
            # 호출자가 다시 취소돼도 독립 정리 작업의 예외는 반드시 회수합니다.
            self._close_task.add_done_callback(self._consume_close_exception)
        elif not flush:
            self._request_abort()

        close_task = self._close_task
        if close_task is None:
            raise RuntimeError("runtime close task was not created")
        await asyncio.shield(close_task)

    def _enqueue_outbound(self, item: _OutboundItem) -> None:
        self._raise_if_unavailable()
        try:
            # 이벤트나 오디오를 출력 큐에 넣음
            self._outbound.put_nowait(item)
        except asyncio.QueueFull as exc:
            # 실시간 오디오는 지연 누적보다 연결 중단을 택해 메모리 상한을 고정합니다.
            failure = OutboundOverflowError("outbound queue capacity exceeded")
            self._record_failure(failure)
            raise failure from exc

    async def _handoff_to_writer(self) -> None:
        """network 완료를 기다리지 않으면서 준비된 writer에 실행권을 넘깁니다."""

        # 현재 task 잠시 양보
        """1. 잠긴 Event 생성
            2. 다음 이벤트 루프 실행 시 Event를 열도록 예약
            3. Event가 열릴 때까지 현재 Task 중단
            4. 이벤트 루프가 writer 등 다른 Task 실행
            5. Event가 열리면 현재 Task 재개"""
        checkpoint = asyncio.Event()
        asyncio.get_running_loop().call_soon(checkpoint.set)
        await checkpoint.wait()

    def _raise_if_unavailable(self) -> None:
        # 새 작업을 받을 수 있는 런타임인가?
        if self._close_requested:
            raise RuntimeClosedError("session runtime is closing")
        if self._failure.done():
            raise self._failure.result()

    async def _write_outbound(self) -> None:
        try:
            while True:
                # 출력 큐 담당함
                item = await self._outbound.get()
                try:
                    if isinstance(item, _StopWriter):
                        return
                    if isinstance(item, _EventItem):
                        await self._connection.send_event(item.event)
                    else:
                        await self._connection.send_audio(item.chunk)
                finally:
                    self._outbound.task_done()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._record_failure(RuntimeWriterError(exc))
            self._discard_outbound()

    async def _finish_close(self, *, flush: bool) -> None:
        close_error: SessionRuntimeFailure | None = None
        try:
            # TODO: 논의사항 : 사용자가 정상 종료를 하더라도, 생성된 음성까지는 내보내야하는가 ?
            if flush and not self._abort_requested:
                try:
                    async with asyncio.timeout(self._shutdown_grace_seconds):
                        await self._stop_writer_after_queued_items()
                except TimeoutError:
                    close_error = RuntimeCloseTimeoutError(
                        "outbound queue did not drain before shutdown deadline"
                    )
                    self._record_failure(close_error)
                    self._request_abort()
            else:
                self._request_abort()

            if flush and self._failure.done():
                close_error = self._failure.result()
        finally:
            if self._abort_requested:
                self._request_abort()
            elif not self._writer_task.done():
                self._writer_task.cancel()

            await asyncio.gather(self._writer_task, return_exceptions=True)
            self._cancel_children()
            if self._children:
                await asyncio.gather(*self._children, return_exceptions=True)
                self._children.clear()
            if self._abort_requested:
                self._discard_outbound()
            self._closed.set()

        if close_error is not None:
            raise close_error

    async def _stop_writer_after_queued_items(self) -> None:

        # 현재 큐에 있는 내용을 모두 보낸 뒤 writer 정상 종료를 위함
        # flush 가 없으면 이 함수도 수정 필요
        stop_task = asyncio.create_task(
            self._outbound.put(_STOP_WRITER),
            name="cooking-assistant-writer-stop",
        )
        try:
            done, _ = await asyncio.wait(
                {stop_task, self._writer_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if self._writer_task in done and not stop_task.done():
                stop_task.cancel()
                await asyncio.gather(stop_task, return_exceptions=True)
                return

            await stop_task
            await self._writer_task
        finally:
            if not stop_task.done():
                stop_task.cancel()
                await asyncio.gather(stop_task, return_exceptions=True)

    def _request_abort(self) -> None:
        # 기다리지 않고 바로 취소
        self._abort_requested = True
        self._discard_outbound()
        if not self._writer_task.done():
            self._writer_task.cancel()
        self._cancel_children()

    def _cancel_children(self) -> None:
        # 자식 task 취소
        for child in self._children:
            if not child.done():
                child.cancel()

    def _discard_outbound(self) -> None:
        while True:
            try:
                self._outbound.get_nowait()
            except asyncio.QueueEmpty:
                return
            self._outbound.task_done()

    def _record_failure(self, failure: SessionRuntimeFailure) -> None:
        if not self._failure.done():
            self._failure.set_result(failure)

    @staticmethod
    def _consume_close_exception(task: asyncio.Task[None]) -> None:
        if not task.cancelled():
            task.exception()


__all__ = [
    "OutboundOverflowError",
    "RuntimeCloseTimeoutError",
    "RuntimeClosedError",
    "RuntimeWriterError",
    "SessionRuntime",
    "SessionRuntimeError",
    "SessionRuntimeFailure",
]
