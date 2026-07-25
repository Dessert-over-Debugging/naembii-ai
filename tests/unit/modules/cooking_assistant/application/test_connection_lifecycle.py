"""요리비서 연결 수명주기의 포트 호출과 정리를 확인합니다."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import NoReturn
from uuid import UUID

import pytest

from naembii_ai.config import RealtimeSettings
from naembii_ai.modules.cooking_assistant.api.v1.protocol import (
    AssistantAudioChunk,
    ClientAudioChunk,
    ClientTextEvent,
    ServerTextEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.client_events import (
    AssistantCloseEvent,
    InputAudioEndedEvent,
    InputAudioStartedEvent,
    InputAudioStartedPayload,
    SessionAttachEvent,
    SessionAttachPayload,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.server_events import (
    AssistantReadyEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.shared import (
    AssistantClosePayload,
    ClientContext,
    EmptyPayload,
)
from naembii_ai.modules.cooking_assistant.application.connection_lifecycle import (
    AUTH_OR_PROTOCOL_CLOSE_CODE,
    INTERNAL_ERROR_CLOSE_CODE,
    MESSAGE_TOO_BIG_CLOSE_CODE,
    ConnectionLifecycleHandler,
    _ConnectionFlow,
)
from naembii_ai.modules.cooking_assistant.application.ports import (
    AgentAudioChunk,
    AgentOutput,
    AgentSessionError,
    AgentSessionStreamError,
    AgentTranscript,
    AgentTurnCompleted,
    AgentTurnInterrupted,
    AgentTurnStarted,
    SessionBootstrapError,
)
from naembii_ai.modules.cooking_assistant.application.registry import (
    ConnectionRegistry,
)
from naembii_ai.modules.cooking_assistant.domain import (
    BootstrapContext,
    BootstrapSession,
    IngredientContext,
    PromptContext,
    RecipeContext,
    RecipeStepContext,
    VerifiedPrincipal,
)


class StubConnection:
    """테스트가 지정한 이벤트를 순서대로 전달하는 연결입니다."""

    def __init__(
        self,
        events: list[ClientTextEvent | ClientAudioChunk],
        *,
        blocked_event_type: str | None = None,
    ) -> None:
        self._events = events
        self._events_available = asyncio.Event()
        self._blocked_event_type = blocked_event_type
        self.release_send = asyncio.Event()
        self.send_started = asyncio.Event()
        self.ready = asyncio.Event()
        self.transcript_signal = asyncio.Event()
        self.accepted = False
        self.sent_events: list[ServerTextEvent] = []
        # 텍스트 이벤트와 binary 오디오의 상대 순서 검증용 통합 기록입니다.
        self.sent_stream: list[ServerTextEvent | AssistantAudioChunk] = []
        self.stream_signal = asyncio.Event()
        self.close_codes: list[int] = []

    @property
    def authorization_header(self) -> str:
        return "present"

    async def accept(self) -> None:
        self.accepted = True

    def push_event(self, event: ClientTextEvent | ClientAudioChunk) -> None:
        """실행 중 테스트가 다음 클라이언트 이벤트를 추가합니다."""
        self._events.append(event)
        self._events_available.set()

    async def receive(self) -> ClientTextEvent | ClientAudioChunk:
        while not self._events:
            await self._events_available.wait()
            self._events_available.clear()
        return self._events.pop(0)

    async def send_event(self, event: ServerTextEvent) -> None:
        if event.type == self._blocked_event_type:
            self.send_started.set()
            await self.release_send.wait()
        self.sent_events.append(event)
        self.sent_stream.append(event)
        self.stream_signal.set()
        if isinstance(event, AssistantReadyEvent):
            self.ready.set()
        if event.type in ("input_audio.transcript", "response.transcript"):
            self.transcript_signal.set()

    async def send_audio(self, chunk: AssistantAudioChunk) -> None:
        self.sent_stream.append(chunk)
        self.stream_signal.set()

    async def wait_for_stream(self, predicate) -> None:  # type: ignore[no-untyped-def]
        """통합 전송 기록이 조건을 만족할 때까지 기다립니다."""
        while not predicate(self.sent_stream):
            self.stream_signal.clear()
            await asyncio.wait_for(self.stream_signal.wait(), timeout=1.0)

    async def close(self, code: int = 1000) -> None:
        self.close_codes.append(code)


class StubTokenVerifier:
    """고정된 검증 주체를 반환합니다."""

    async def verify(self, authorization_header: str) -> VerifiedPrincipal:
        del authorization_header
        return VerifiedPrincipal(user_id="verified-principal")


class StubBootstrap:
    """호출 인자를 기록하고 필요할 때 typed 실패를 발생시킵니다."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, str, str]] = []

    async def bootstrap(
        self,
        *,
        cooking_session_id: str,
        verified_user_id: str,
        correlation_id: str,
    ) -> BootstrapContext:
        self.calls.append((cooking_session_id, verified_user_id, correlation_id))
        if self.fail:
            raise SessionBootstrapError
        return create_bootstrap_context()


class StubAgentSession:
    """종료 호출 횟수를 기록하고 실패·출력 신호와 입력 전달을 재현합니다."""

    def __init__(
        self,
        *,
        final_transcript_on_close: bool = False,
        final_audio_on_close: bool = False,
    ) -> None:
        self.close_calls = 0
        self.final_transcript_on_close = final_transcript_on_close
        self.final_audio_on_close = final_audio_on_close
        self._failure_event = asyncio.Event()
        self._failure: AgentSessionError | None = None
        # None을 넣으면 출력 스트림 종료를 뜻합니다.
        self.output_feed: asyncio.Queue[AgentOutput | None] = asyncio.Queue()
        # 수명주기가 전달한 사용자 오디오와 발화 경계 신호의 기록입니다.
        self.sent_audio: list[bytes] = []
        self.activity_signals: list[str] = []

    async def outputs(self) -> AsyncIterator[AgentOutput]:
        while True:
            item = await self.output_feed.get()
            if item is None:
                return
            yield item

    def send_audio_chunk(self, data: bytes) -> None:
        self.sent_audio.append(data)

    def start_user_activity(self) -> None:
        self.activity_signals.append("start")

    def end_user_activity(self) -> None:
        self.activity_signals.append("end")

    def trigger_failure(self, failure: AgentSessionError | None = None) -> None:
        """READY 이후 Provider 스트림 중단을 재현합니다."""
        self._failure = failure or AgentSessionStreamError("stream dropped")
        self._failure_event.set()

    async def wait_for_failure(self) -> NoReturn:
        await self._failure_event.wait()
        assert self._failure is not None
        raise self._failure

    async def close(self) -> None:
        self.close_calls += 1
        # 실제 어댑터처럼 종료 시 남은 출력(오디오·전사)을 내보내고 스트림을 끝냅니다.
        if self.final_audio_on_close:
            self.output_feed.put_nowait(AgentAudioChunk(data=b"\xfa\xfa"))
        if self.final_transcript_on_close:
            self.output_feed.put_nowait(
                AgentTranscript(source="assistant", text="마무리 안내입니다.", finished=True)
            )
        self.output_feed.put_nowait(None)


class StubAgentSessionFactory:
    """시작 호출을 기록하고 연결별 stub 세션을 만듭니다."""

    def __init__(
        self,
        *,
        fail: bool = False,
        failure: Exception | None = None,
        final_transcript_on_close: bool = False,
        final_audio_on_close: bool = False,
    ) -> None:
        self.fail = fail
        self.failure = failure
        self.final_transcript_on_close = final_transcript_on_close
        self.final_audio_on_close = final_audio_on_close
        self.principals: list[VerifiedPrincipal] = []
        self.prompt_contexts: list[PromptContext] = []
        self.sessions: list[StubAgentSession] = []

    async def start(
        self,
        *,
        principal: VerifiedPrincipal,
        prompt_context: PromptContext,
    ) -> StubAgentSession:
        self.principals.append(principal)
        self.prompt_contexts.append(prompt_context)
        if self.failure is not None:
            raise self.failure
        if self.fail:
            raise AgentSessionError
        session = StubAgentSession(
            final_transcript_on_close=self.final_transcript_on_close,
            final_audio_on_close=self.final_audio_on_close,
        )
        self.sessions.append(session)
        return session


def create_bootstrap_context() -> BootstrapContext:
    """Swagger bootstrap 응답과 같은 최소 문맥을 만듭니다."""
    return BootstrapContext(
        session=BootstrapSession(
            cooking_session_id=UUID("01926abc-1234-7890-abcd-123456789001"),
            recipe_id="recipe-a",
            status="ACTIVE",
            started_at=datetime(2026, 7, 23, tzinfo=UTC),
        ),
        recipe=RecipeContext(
            recipe_id="recipe-a",
            name="테스트 요리",
            summary=None,
        ),
        steps=(
            RecipeStepContext(
                step_index=0,
                instruction="첫 단계를 진행합니다.",
            ),
        ),
        ingredients=(IngredientContext(name="재료"),),
    )


def create_attach_event() -> SessionAttachEvent:
    """연결 수명주기에 사용할 유효한 최초 이벤트를 만듭니다."""
    return SessionAttachEvent(
        type="session.attach",
        payload=SessionAttachPayload(
            cooking_session_id=UUID("01926abc-1234-7890-abcd-123456789001"),
            client_context=ClientContext(
                current_step_index=1,
                video_position_ms=0,
                playback_state="PAUSED",
                timer=None,
            ),
        ),
    )


def create_handler(
    *,
    bootstrap: StubBootstrap,
    factory: StubAgentSessionFactory,
    registry: ConnectionRegistry,
    outbound_queue_capacity: int = 2,
    max_binary_frame_bytes: int = 1024,
    max_utterance_bytes: int = 1024,
) -> ConnectionLifecycleHandler:
    """작은 운영 제한으로 연결 처리기를 구성합니다."""
    return ConnectionLifecycleHandler(
        settings=RealtimeSettings(
            attach_timeout_seconds=1.0,
            shutdown_grace_seconds=1.0,
            max_text_frame_bytes=1024,
            max_binary_frame_bytes=max_binary_frame_bytes,
            max_utterance_bytes=max_utterance_bytes,
            inbound_queue_capacity=2,
            outbound_queue_capacity=outbound_queue_capacity,
            max_connections=2,
            max_connections_per_principal=1,
        ),
        token_verifier=StubTokenVerifier(),
        session_bootstrap=bootstrap,
        agent_session_factory=factory,
        registry=registry,
    )


async def test_bootstrap_failure_closes_without_starting_agent() -> None:
    registry = ConnectionRegistry(
        max_connections=2,
        max_connections_per_principal=1,
    )
    bootstrap = StubBootstrap(fail=True)
    factory = StubAgentSessionFactory()
    connection = StubConnection([create_attach_event()])
    handler = create_handler(
        bootstrap=bootstrap,
        factory=factory,
        registry=registry,
    )

    await handler(connection)

    assert connection.accepted is True
    assert connection.close_codes == [INTERNAL_ERROR_CLOSE_CODE]
    assert factory.prompt_contexts == []
    assert bootstrap.calls[0][1] == "verified-principal"
    assert registry.active_count == 0


async def test_factory_failure_releases_registry_slot() -> None:
    registry = ConnectionRegistry(
        max_connections=2,
        max_connections_per_principal=1,
    )
    bootstrap = StubBootstrap()
    factory = StubAgentSessionFactory(fail=True)
    connection = StubConnection([create_attach_event()])
    handler = create_handler(
        bootstrap=bootstrap,
        factory=factory,
        registry=registry,
    )

    await handler(connection)

    assert connection.close_codes == [INTERNAL_ERROR_CLOSE_CODE]
    assert len(factory.prompt_contexts) == 1
    assert factory.prompt_contexts[0].initial_client_context.current_step_index == 1
    assert factory.principals[0].user_id == "verified-principal"
    assert registry.active_count == 0


async def test_agent_transcripts_are_forwarded_as_public_events() -> None:
    registry = ConnectionRegistry(
        max_connections=2,
        max_connections_per_principal=1,
    )
    bootstrap = StubBootstrap()
    factory = StubAgentSessionFactory()
    connection = StubConnection([create_attach_event()])
    handler = create_handler(
        bootstrap=bootstrap,
        factory=factory,
        registry=registry,
        outbound_queue_capacity=8,
    )

    handler_task = asyncio.create_task(handler(connection))
    await asyncio.wait_for(connection.ready.wait(), timeout=1.0)
    session = factory.sessions[0]
    await session.output_feed.put(
        AgentTranscript(source="user", text="다음 단계 알려줘", finished=True)
    )
    await session.output_feed.put(
        AgentTranscript(source="assistant", text="다음은 두부를 넣는 단계예요.", finished=True)
    )
    await session.output_feed.put(None)

    # 전사 두 건이 실제 전송된 것을 확인한 뒤에 정상 종료를 요청합니다.
    def transcript_events() -> list[ServerTextEvent]:
        return [
            event
            for event in connection.sent_events
            if event.type in ("input_audio.transcript", "response.transcript")
        ]

    while len(transcript_events()) < 2:
        connection.transcript_signal.clear()
        await asyncio.wait_for(connection.transcript_signal.wait(), timeout=1.0)

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await asyncio.wait_for(handler_task, timeout=1.0)

    sent = transcript_events()
    assert sent[0].type == "input_audio.transcript"
    assert sent[0].payload.text == "다음 단계 알려줘"
    assert sent[1].type == "response.transcript"
    assert sent[1].payload.finished is True
    assert connection.close_codes == [1000]
    assert factory.sessions[0].close_calls == 1
    assert registry.active_count == 0


async def test_final_transcript_during_close_precedes_assistant_closed() -> None:
    registry = ConnectionRegistry(
        max_connections=2,
        max_connections_per_principal=1,
    )
    bootstrap = StubBootstrap()
    factory = StubAgentSessionFactory(final_transcript_on_close=True)
    connection = StubConnection([create_attach_event()])
    handler = create_handler(
        bootstrap=bootstrap,
        factory=factory,
        registry=registry,
        outbound_queue_capacity=8,
    )

    handler_task = asyncio.create_task(handler(connection))
    await asyncio.wait_for(connection.ready.wait(), timeout=1.0)
    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await asyncio.wait_for(handler_task, timeout=1.0)

    # 종료 과정에서 나온 마지막 전사가 assistant.closed보다 먼저 전달되어야 합니다.
    sent_types = [event.type for event in connection.sent_events]
    assert "response.transcript" in sent_types
    assert sent_types.index("response.transcript") < sent_types.index("assistant.closed")
    assert connection.close_codes == [1000]
    assert registry.active_count == 0


async def test_agent_stream_failure_after_ready_closes_with_internal_error() -> None:
    registry = ConnectionRegistry(
        max_connections=2,
        max_connections_per_principal=1,
    )
    bootstrap = StubBootstrap()
    factory = StubAgentSessionFactory()
    connection = StubConnection([create_attach_event()])
    handler = create_handler(
        bootstrap=bootstrap,
        factory=factory,
        registry=registry,
    )

    handler_task = asyncio.create_task(handler(connection))
    await asyncio.wait_for(connection.ready.wait(), timeout=1.0)
    factory.sessions[0].trigger_failure()
    await asyncio.wait_for(handler_task, timeout=1.0)

    # 죽은 Provider 연결이 READY 상태로 남지 않고 내부 오류로 종료되어야 합니다.
    assert connection.close_codes == [INTERNAL_ERROR_CLOSE_CODE]
    assert factory.sessions[0].close_calls == 1
    assert registry.active_count == 0


async def test_unexpected_factory_error_closes_internal_and_releases_slot() -> None:
    registry = ConnectionRegistry(
        max_connections=2,
        max_connections_per_principal=1,
    )
    bootstrap = StubBootstrap()
    # AgentSessionError 계층 밖의 예외도 연결 종료와 슬롯 반환을 보장해야 합니다.
    factory = StubAgentSessionFactory(failure=RuntimeError("unexpected adapter bug"))
    connection = StubConnection([create_attach_event()])
    handler = create_handler(
        bootstrap=bootstrap,
        factory=factory,
        registry=registry,
    )

    await handler(connection)

    assert connection.close_codes == [INTERNAL_ERROR_CLOSE_CODE]
    assert registry.active_count == 0


async def test_outbound_overflow_aborts_connection_with_internal_error() -> None:
    registry = ConnectionRegistry(
        max_connections=2,
        max_connections_per_principal=1,
    )
    bootstrap = StubBootstrap()
    factory = StubAgentSessionFactory()
    close_event = AssistantCloseEvent(
        type="assistant.close",
        payload=AssistantClosePayload(reason="user_closed"),
    )
    connection = StubConnection(
        [create_attach_event(), close_event],
        blocked_event_type="session.attached",
    )
    handler = create_handler(
        bootstrap=bootstrap,
        factory=factory,
        registry=registry,
        outbound_queue_capacity=1,
    )

    await handler(connection)

    assert connection.send_started.is_set() is True
    assert connection.sent_events == []
    assert connection.close_codes == [INTERNAL_ERROR_CLOSE_CODE]
    assert factory.sessions[0].close_calls == 1
    assert registry.active_count == 0


async def test_cancellation_propagates_after_agent_and_slot_cleanup() -> None:
    registry = ConnectionRegistry(
        max_connections=2,
        max_connections_per_principal=1,
    )
    bootstrap = StubBootstrap()
    factory = StubAgentSessionFactory()
    connection = StubConnection([create_attach_event()])
    handler = create_handler(
        bootstrap=bootstrap,
        factory=factory,
        registry=registry,
    )
    lifecycle_task = asyncio.create_task(handler(connection))
    await connection.ready.wait()

    lifecycle_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await lifecycle_task
    assert connection.close_codes == [INTERNAL_ERROR_CLOSE_CODE]
    assert factory.sessions[0].close_calls == 1
    assert registry.active_count == 0


def create_utterance_started_event(step_index: int = 2) -> InputAudioStartedEvent:
    """발화 시작 이벤트를 최신 client_context와 함께 만듭니다."""
    return InputAudioStartedEvent(
        type="input_audio.started",
        payload=InputAudioStartedPayload(
            client_context=ClientContext(
                current_step_index=step_index,
                video_position_ms=1_000,
                playback_state="PAUSED",
                timer=None,
            )
        ),
    )


def create_utterance_ended_event() -> InputAudioEndedEvent:
    return InputAudioEndedEvent(type="input_audio.ended", payload=EmptyPayload())


async def start_ready_connection(
    *,
    outbound_queue_capacity: int = 8,
    max_binary_frame_bytes: int = 1024,
    max_utterance_bytes: int = 1024,
    factory: StubAgentSessionFactory | None = None,
) -> tuple[StubConnection, StubAgentSessionFactory, ConnectionRegistry, asyncio.Task[None]]:
    """READY 상태까지 진입한 연결과 관련 객체를 준비합니다."""
    registry = ConnectionRegistry(max_connections=2, max_connections_per_principal=1)
    bootstrap = StubBootstrap()
    factory = factory or StubAgentSessionFactory()
    connection = StubConnection([create_attach_event()])
    handler = create_handler(
        bootstrap=bootstrap,
        factory=factory,
        registry=registry,
        outbound_queue_capacity=outbound_queue_capacity,
        max_binary_frame_bytes=max_binary_frame_bytes,
        max_utterance_bytes=max_utterance_bytes,
    )
    handler_task = asyncio.create_task(handler(connection))
    await asyncio.wait_for(connection.ready.wait(), timeout=1.0)
    return connection, factory, registry, handler_task


async def test_utterance_audio_is_forwarded_between_activity_signals() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]

    connection.push_event(create_utterance_started_event())
    connection.push_event(ClientAudioChunk(data=b"\x01\x02"))
    connection.push_event(ClientAudioChunk(data=b"\x03\x04"))
    connection.push_event(create_utterance_ended_event())
    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert session.activity_signals == ["start", "end"]
    assert session.sent_audio == [b"\x01\x02", b"\x03\x04"]
    assert connection.close_codes == [1000]
    assert registry.active_count == 0


async def test_audio_chunk_without_utterance_start_is_protocol_violation() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()

    connection.push_event(ClientAudioChunk(data=b"\x01\x02"))
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert connection.close_codes == [AUTH_OR_PROTOCOL_CLOSE_CODE]
    assert factory.sessions[0].sent_audio == []
    assert registry.active_count == 0


async def test_duplicate_utterance_start_is_protocol_violation() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()

    connection.push_event(create_utterance_started_event())
    connection.push_event(create_utterance_started_event())
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert connection.close_codes == [AUTH_OR_PROTOCOL_CLOSE_CODE]
    assert factory.sessions[0].activity_signals == ["start"]
    assert registry.active_count == 0


async def test_utterance_end_without_start_is_protocol_violation() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()

    connection.push_event(create_utterance_ended_event())
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert connection.close_codes == [AUTH_OR_PROTOCOL_CLOSE_CODE]
    assert factory.sessions[0].activity_signals == []
    assert registry.active_count == 0


async def test_utterance_over_byte_limit_closes_with_input_limit() -> None:
    connection, factory, registry, handler_task = await start_ready_connection(
        max_utterance_bytes=3,
    )

    connection.push_event(create_utterance_started_event())
    connection.push_event(ClientAudioChunk(data=b"\x01\x02"))
    connection.push_event(ClientAudioChunk(data=b"\x03\x04"))  # 누적 4 > 상한 3
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert connection.close_codes == [MESSAGE_TOO_BIG_CLOSE_CODE]
    # 상한을 넘긴 조각은 Provider로 전달되지 않아야 합니다.
    assert factory.sessions[0].sent_audio == [b"\x01\x02"]
    assert registry.active_count == 0


async def test_utterance_start_updates_current_client_context() -> None:
    # 저장된 스냅샷은 T-009 전까지 외부로 드러나지 않으므로 flow 상태를 직접 검증합니다.
    flow = _ConnectionFlow(
        settings=RealtimeSettings(
            attach_timeout_seconds=1.0,
            shutdown_grace_seconds=1.0,
            max_text_frame_bytes=1024,
            max_binary_frame_bytes=1024,
            max_utterance_bytes=1024,
            inbound_queue_capacity=2,
            outbound_queue_capacity=2,
            max_connections=2,
            max_connections_per_principal=1,
        ),
        token_verifier=StubTokenVerifier(),
        session_bootstrap=StubBootstrap(),
        agent_session_factory=StubAgentSessionFactory(),
        registry=ConnectionRegistry(max_connections=2, max_connections_per_principal=1),
        connection=StubConnection([]),
    )
    session = StubAgentSession()
    flow.utterance_bytes = 17  # 직전 발화의 누적치가 초기화되는지 확인용

    flow._begin_utterance(session, create_utterance_started_event(step_index=3))

    assert flow.current_client_context is not None
    assert flow.current_client_context.current_step_index == 3
    assert flow.current_client_context.video_position_ms == 1_000
    assert flow.current_client_context.playback_state == "PAUSED"
    assert flow.user_speaking is True
    assert flow.utterance_bytes == 0
    assert session.activity_signals == ["start"]


async def test_final_close_audio_precedes_assistant_closed() -> None:
    connection, factory, registry, handler_task = await start_ready_connection(
        factory=StubAgentSessionFactory(final_audio_on_close=True),
    )
    del factory, registry

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await asyncio.wait_for(handler_task, timeout=1.0)

    # 종료 과정에서 나온 마지막 오디오까지 assistant.closed보다 먼저 전달됩니다.
    stream_types = [getattr(item, "type", "binary_audio") for item in connection.sent_stream]
    assert "binary_audio" in stream_types
    assert stream_types.index("binary_audio") < stream_types.index("assistant.closed")
    assert connection.close_codes == [1000]


async def test_agent_turn_outputs_are_framed_as_public_interaction_events() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]

    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=b"\x0a\x0b"))
    await session.output_feed.put(
        AgentTranscript(source="assistant", text="네 알겠어요.", finished=True)
    )
    await session.output_feed.put(AgentTurnCompleted())

    await connection.wait_for_stream(
        lambda stream: any(getattr(item, "type", None) == "response.completed" for item in stream)
    )

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await session.output_feed.put(None)
    await asyncio.wait_for(handler_task, timeout=1.0)

    stream_types = [getattr(item, "type", "binary_audio") for item in connection.sent_stream]
    started_index = stream_types.index("response.started")
    assert stream_types[started_index : started_index + 5] == [
        "response.started",
        "response.audio.started",
        "binary_audio",
        "response.transcript",
        "response.audio.ended",
    ]
    assert stream_types[started_index + 5] == "response.completed"
    # 같은 interaction의 시작·오디오·완료 이벤트는 동일한 식별자를 공유합니다.
    started = connection.sent_stream[started_index]
    completed = next(
        item
        for item in connection.sent_stream
        if getattr(item, "type", None) == "response.completed"
    )
    assert started.payload.interaction_id == completed.payload.interaction_id
    assert registry.active_count == 0


async def test_interrupted_turn_omits_terminal_events_and_new_turn_gets_new_id() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    del registry
    session = factory.sessions[0]

    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=b"\x01\x01"))
    await session.output_feed.put(AgentTurnInterrupted())
    await session.output_feed.put(AgentTurnCompleted())  # 방어: 중단 뒤 잔여 완료
    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=b"\x02\x02"))
    await session.output_feed.put(AgentTurnCompleted())

    await connection.wait_for_stream(
        lambda stream: any(getattr(item, "type", None) == "response.completed" for item in stream)
    )

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await session.output_feed.put(None)
    await asyncio.wait_for(handler_task, timeout=1.0)

    started_events = [
        item for item in connection.sent_stream if getattr(item, "type", None) == "response.started"
    ]
    completed_events = [
        item
        for item in connection.sent_stream
        if getattr(item, "type", None) == "response.completed"
    ]
    ended_events = [
        item
        for item in connection.sent_stream
        if getattr(item, "type", None) == "response.audio.ended"
    ]
    # 중단된 첫 턴은 종단 이벤트가 없어야 하고, 두 번째 턴만 완료됩니다.
    assert len(started_events) == 2
    assert len(completed_events) == 1
    assert len(ended_events) == 1
    assert completed_events[0].payload.interaction_id == started_events[1].payload.interaction_id
    assert started_events[0].payload.interaction_id != started_events[1].payload.interaction_id


async def test_oversized_agent_audio_is_split_into_frame_limit_chunks() -> None:
    connection, factory, registry, handler_task = await start_ready_connection(
        max_binary_frame_bytes=2,
    )
    del registry
    session = factory.sessions[0]

    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=b"\x01\x02\x03\x04\x05"))
    await session.output_feed.put(AgentTurnCompleted())

    await connection.wait_for_stream(
        lambda stream: any(getattr(item, "type", None) == "response.completed" for item in stream)
    )

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await session.output_feed.put(None)
    await asyncio.wait_for(handler_task, timeout=1.0)

    audio_frames = [
        item.data for item in connection.sent_stream if isinstance(item, AssistantAudioChunk)
    ]
    assert audio_frames == [b"\x01\x02", b"\x03\x04", b"\x05"]


async def test_close_during_open_turn_still_ends_with_assistant_closed() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    del registry
    session = factory.sessions[0]

    # 턴이 열렸지만 완료되지 않은 상태에서 정상 종료를 요청합니다.
    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=b"\x01\x01"))
    await connection.wait_for_stream(
        lambda stream: any(isinstance(item, AssistantAudioChunk) for item in stream)
    )

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await asyncio.wait_for(handler_task, timeout=1.0)

    event_types = [event.type for event in connection.sent_events]
    # 미완료 턴은 assistant.closed가 암묵적으로 종료하며, closed 뒤에는
    # 어떤 텍스트 이벤트도 오지 않아야 합니다.
    assert event_types[-1] == "assistant.closed"
    assert "response.completed" not in event_types
    assert connection.close_codes == [1000]
