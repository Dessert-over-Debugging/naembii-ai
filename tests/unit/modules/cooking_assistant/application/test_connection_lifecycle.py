"""요리비서 연결 수명주기의 포트 호출과 정리를 확인합니다."""

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from typing import Any, NoReturn
from uuid import UUID, uuid4

import pytest
from starlette.websockets import WebSocketDisconnect

from naembii_ai.config import AppEnvironment, ObservabilitySettings, RealtimeSettings
from naembii_ai.core.logging import configure_logging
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
    ToolResultEvent,
    ToolResultPayload,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.server_events import (
    AssistantReadyEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.shared import (
    AssistantClosePayload,
    ClientContext,
    EmptyPayload,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.tool_events import (
    ToolExecutionFailed,
    ToolExecutionSucceeded,
)
from naembii_ai.modules.cooking_assistant.application.client_commands import (
    ClientCommandBridge,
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
    AgentTokenUsage,
    AgentTranscript,
    AgentTurnCompleted,
    AgentTurnInterrupted,
    AgentTurnStarted,
    ClientCommandExecutor,
    NullCookingAssistantTelemetry,
    SessionBootstrapError,
)
from naembii_ai.modules.cooking_assistant.application.registry import (
    ConnectionRegistry,
)
from naembii_ai.modules.cooking_assistant.application.session_runtime import (
    SessionRuntime,
)
from naembii_ai.modules.cooking_assistant.domain import (
    BootstrapContext,
    BootstrapSession,
    ClientCookingContext,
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
        fail_send_event_type: str | None = None,
        authorization_header: str | None = "present",
    ) -> None:
        self._authorization_header = authorization_header
        self._events = events
        self._events_available = asyncio.Event()
        self._blocked_event_type = blocked_event_type
        self._fail_send_event_type = fail_send_event_type
        # 설정하면 다음 수신에서 이 예외를 던져 소켓 실패를 재현합니다.
        self.fail_receive_with: Exception | None = None
        self.receive_failed = asyncio.Event()
        # 설정하면 프레임을 꺼낸 뒤 반환 직전에 멈춰, 취소 시 프레임이
        # 사라지는 조건(수신 작업 인계가 필요한 이유)을 재현합니다.
        self.hold_after_pop: asyncio.Event | None = None
        self.frame_popped = asyncio.Event()
        self.receive_calls = 0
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
    def authorization_header(self) -> str | None:
        return self._authorization_header

    async def accept(self) -> None:
        self.accepted = True

    def push_event(self, event: ClientTextEvent | ClientAudioChunk) -> None:
        """실행 중 테스트가 다음 클라이언트 이벤트를 추가합니다."""
        self._events.append(event)
        self._events_available.set()

    async def receive(self) -> ClientTextEvent | ClientAudioChunk:
        self.receive_calls += 1
        while not self._events:
            await self._events_available.wait()
            self._events_available.clear()
        if self.fail_receive_with is not None:
            self.receive_failed.set()
            raise self.fail_receive_with
        event = self._events.pop(0)
        if self.hold_after_pop is not None:
            self.frame_popped.set()
            await self.hold_after_pop.wait()
        return event

    async def send_event(self, event: ServerTextEvent) -> None:
        if event.type == self._fail_send_event_type:
            raise RuntimeError("stub send failure")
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
        # 모델 대화에 반영된 클라이언트 진행 상태의 기록입니다.
        self.context_updates: list[ClientCookingContext] = []
        # 업스트림으로 나간 모든 입력의 순서입니다. 문맥이 발화 경계 안에서
        # 첫 오디오보다 앞서 나갔는지 확인하는 근거입니다.
        self.input_order: list[str] = []
        self.activity_started = asyncio.Event()
        self.activity_ended = asyncio.Event()
        # 출력 펌프가 시작됐다는 신호입니다(수명주기가 READY 루프에 들어간 시점).
        self.outputs_started = asyncio.Event()

    async def outputs(self) -> AsyncIterator[AgentOutput]:
        self.outputs_started.set()
        while True:
            item = await self.output_feed.get()
            try:
                if item is None:
                    return
                yield item
            finally:
                # 소비가 끝난 뒤에 완료 처리해, 테스트가 join()으로 펌프 처리
                # 완료 시점을 sleep 없이 기다릴 수 있게 합니다.
                self.output_feed.task_done()

    def send_audio_chunk(self, data: bytes) -> None:
        self.sent_audio.append(data)
        self.input_order.append("audio")

    def update_client_context(self, context: ClientCookingContext) -> None:
        self.context_updates.append(context)
        self.input_order.append("context")

    def start_user_activity(self) -> None:
        self.activity_signals.append("start")
        self.input_order.append("start")
        self.activity_started.set()

    def end_user_activity(self) -> None:
        self.activity_signals.append("end")
        self.input_order.append("end")
        self.activity_ended.set()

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
        # 수명주기가 만든 연결별 도구 브리지입니다. 테스트가 모델 대신 명령을
        # 발행해 실제 펌프·런타임을 통과하는 순서를 확인할 때 씁니다.
        self.client_commands: list[ClientCommandExecutor] = []
        self.session_created = asyncio.Event()

    async def start(
        self,
        *,
        principal: VerifiedPrincipal,
        prompt_context: PromptContext,
        client_commands: ClientCommandExecutor,
    ) -> StubAgentSession:
        self.principals.append(principal)
        self.prompt_contexts.append(prompt_context)
        self.client_commands.append(client_commands)
        if self.failure is not None:
            raise self.failure
        if self.fail:
            raise AgentSessionError
        session = StubAgentSession(
            final_transcript_on_close=self.final_transcript_on_close,
            final_audio_on_close=self.final_audio_on_close,
        )
        self.sessions.append(session)
        self.session_created.set()
        return session


class BlockingAgentSessionFactory(StubAgentSessionFactory):
    """업스트림 준비가 늦어 시작이 몇 초 걸리는 상황을 재현합니다."""

    def __init__(self) -> None:
        super().__init__()
        self.start_entered = asyncio.Event()
        self.release_start = asyncio.Event()

    async def start(
        self,
        *,
        principal: VerifiedPrincipal,
        prompt_context: PromptContext,
        client_commands: ClientCommandExecutor,
    ) -> StubAgentSession:
        self.start_entered.set()
        await self.release_start.wait()
        return await super().start(
            principal=principal,
            prompt_context=prompt_context,
            client_commands=client_commands,
        )


class DisconnectDuringStartFactory(StubAgentSessionFactory):
    """시작이 성공하는 순간 소켓이 끊긴 경계를 결정적으로 재현합니다."""

    def __init__(self, connection: "StubConnection") -> None:
        super().__init__()
        self._connection = connection

    async def start(
        self,
        *,
        principal: VerifiedPrincipal,
        prompt_context: PromptContext,
        client_commands: ClientCommandExecutor,
    ) -> StubAgentSession:
        session = await super().start(
            principal=principal,
            prompt_context=prompt_context,
            client_commands=client_commands,
        )
        # 시작을 반환하기 전에 소켓 실패를 확정시켜, 두 작업이 같은 대기에서
        # 함께 완료된 상태로 수명주기가 재개되게 합니다.
        self._connection.fail_receive_with = WebSocketDisconnect(code=1001)
        self._connection.push_event(create_utterance_ended_event())
        await asyncio.wait_for(self._connection.receive_failed.wait(), timeout=1.0)
        return session


def create_bootstrap_context() -> BootstrapContext:
    """Swagger bootstrap 응답과 같은 최소 문맥을 만듭니다."""
    return BootstrapContext(
        session=BootstrapSession(
            cooking_session_id="01926abc-1234-7890-abcd-123456789001",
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
                video_end_ms=600_000,
            ),
        ),
        ingredients=(IngredientContext(name="재료"),),
    )


def create_attach_event() -> SessionAttachEvent:
    """연결 수명주기에 사용할 유효한 최초 이벤트를 만듭니다."""
    return SessionAttachEvent(
        type="session.attach",
        payload=SessionAttachPayload(
            cooking_session_id="01926abc-1234-7890-abcd-123456789001",
            client_context=ClientContext(
                current_step_index=1,
                video_position_ms=0,
                playback_state="PAUSED",
                timer=None,
            ),
        ),
    )


class RecordingTelemetry:
    """포트 호출을 도착 순서대로 기록하는 연결별 관측입니다."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def begin_connection(
        self,
        *,
        cooking_session_id: str,
        user_id: str,
        recipe_title: str,
        total_steps: int,
    ) -> None:
        self.calls.append(("begin_connection", (cooking_session_id, recipe_title, total_steps)))

    def begin_utterance(self, *, step_index: int, turn_number: int) -> None:
        self.calls.append(("begin_utterance", (step_index, turn_number)))

    def begin_interaction(self, *, interaction_id: UUID) -> None:
        self.calls.append(("begin_interaction", interaction_id))

    def record_transcript(self, transcript: AgentTranscript) -> None:
        self.calls.append(("record_transcript", (transcript.source, transcript.text)))

    def record_token_usage(self, usage: AgentTokenUsage) -> None:
        self.calls.append(("record_token_usage", usage.total_tokens))

    def record_tool_call(
        self,
        *,
        name: str,
        arguments: Mapping[str, Any],
        result: Mapping[str, Any],
        interaction_id: UUID | None,
        duration_seconds: float,
    ) -> None:
        del arguments, interaction_id, duration_seconds
        self.calls.append(("record_tool_call", (name, result.get("status"))))

    def end_interaction(self, *, outcome: str) -> None:
        self.calls.append(("end_interaction", outcome))

    def end_connection(self, *, outcome: str) -> None:
        self.calls.append(("end_connection", outcome))

    def names(self) -> list[str]:
        """기록된 호출 이름만 순서대로 반환합니다."""
        return [name for name, _ in self.calls]

    def values(self, name: str) -> list[object]:
        """이름이 같은 호출의 인자만 순서대로 반환합니다."""
        return [value for recorded, value in self.calls if recorded == name]


class RecordingTelemetryFactory:
    """연결마다 새 인스턴스를 만들고 만들어진 것을 모두 보관합니다."""

    def __init__(self) -> None:
        self.created: list[RecordingTelemetry] = []

    def __call__(self) -> RecordingTelemetry:
        telemetry = RecordingTelemetry()
        self.created.append(telemetry)
        return telemetry


def create_handler(
    *,
    bootstrap: StubBootstrap,
    factory: StubAgentSessionFactory,
    registry: ConnectionRegistry,
    outbound_queue_capacity: int = 2,
    max_binary_frame_bytes: int = 1024,
    max_utterance_bytes: int = 1024,
    telemetry_factory: RecordingTelemetryFactory | None = None,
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
            client_command_timeout_seconds=1.0,
            max_pending_client_commands=4,
        ),
        token_verifier=StubTokenVerifier(),
        session_bootstrap=bootstrap,
        agent_session_factory=factory,
        registry=registry,
        telemetry_factory=telemetry_factory or NullCookingAssistantTelemetry,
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


async def test_sanitized_transcript_serializes_without_any_guard_field() -> None:
    """가드가 만든 빈 완료 전사는 공개 이벤트로는 평범한 빈 완료 조각입니다."""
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
        AgentTranscript(source="assistant", text="", finished=True, sanitized=True)
    )
    await session.output_feed.put(None)

    def transcript_events() -> list[ServerTextEvent]:
        return [event for event in connection.sent_events if event.type == "response.transcript"]

    while len(transcript_events()) < 1:
        connection.transcript_signal.clear()
        await asyncio.wait_for(connection.transcript_signal.wait(), timeout=1.0)

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await asyncio.wait_for(handler_task, timeout=1.0)

    event = transcript_events()[0]
    assert event.payload.text == ""
    assert event.payload.finished is True
    # 내부 sanitized 표식은 공개 직렬화에 어떤 형태로도 실리지 않습니다.
    dumped = event.model_dump()
    assert "sanitized" not in dumped
    assert "sanitized" not in dumped["payload"]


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
        [create_attach_event()],
        blocked_event_type="session.attached",
    )
    handler = create_handler(
        bootstrap=bootstrap,
        factory=factory,
        registry=registry,
        outbound_queue_capacity=1,
    )

    handler_task = asyncio.create_task(handler(connection))
    # assistant.ready가 하나뿐인 자리를 차지한 뒤(=출력 펌프 시작) 종료를 요청해,
    # 정리 경로의 assistant.closed가 큐 한도를 넘게 만듭니다.
    await asyncio.wait_for(factory.session_created.wait(), timeout=1.0)
    await asyncio.wait_for(factory.sessions[0].outputs_started.wait(), timeout=1.0)
    connection.push_event(close_event)
    await asyncio.wait_for(handler_task, timeout=1.0)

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


async def start_connection_waiting_for_upstream() -> tuple[
    StubConnection,
    BlockingAgentSessionFactory,
    ConnectionRegistry,
    asyncio.Task[None],
]:
    """업스트림 준비를 기다리는 중(UPSTREAM_CONNECTING) 상태를 만듭니다."""
    registry = ConnectionRegistry(max_connections=2, max_connections_per_principal=1)
    factory = BlockingAgentSessionFactory()
    connection = StubConnection([create_attach_event()])
    handler = create_handler(
        bootstrap=StubBootstrap(),
        factory=factory,
        registry=registry,
        outbound_queue_capacity=8,
    )
    handler_task = asyncio.create_task(handler(connection))
    await asyncio.wait_for(factory.start_entered.wait(), timeout=1.0)
    return connection, factory, registry, handler_task


async def test_close_while_waiting_for_upstream_uses_normal_close_path() -> None:
    # 계약: assistant.close는 어느 상태에서든 받아들여 같은 정리 경로를 씁니다.
    connection, factory, registry, handler_task = await start_connection_waiting_for_upstream()

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert [event.type for event in connection.sent_events][-1] == "assistant.closed"
    assert connection.close_codes == [1000]
    # 준비 중이던 시작 작업은 취소되어 세션 소유권이 남지 않아야 합니다.
    assert factory.sessions == []
    assert registry.active_count == 0


async def test_client_audio_before_ready_is_protocol_violation() -> None:
    # ready 이전에는 오디오 프레임을 받지 않습니다.
    connection, factory, registry, handler_task = await start_connection_waiting_for_upstream()

    connection.push_event(ClientAudioChunk(data=b"\x01\x02"))
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert connection.close_codes == [AUTH_OR_PROTOCOL_CLOSE_CODE]
    assert factory.sessions == []
    assert registry.active_count == 0


async def test_frame_read_during_upstream_wait_is_handed_to_the_ready_loop() -> None:
    # 준비 대기 중 시작된 수신이 이미 프레임을 꺼낸 상태에서 준비가 끝나면,
    # 그 수신을 취소하면 프레임이 사라집니다. 같은 수신을 READY 루프가
    # 이어받아야 한다는 회귀 방지 테스트입니다.
    connection, factory, registry, handler_task = await start_connection_waiting_for_upstream()
    hold = asyncio.Event()
    connection.hold_after_pop = hold

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    # 수신이 프레임을 꺼내고 반환 직전에 멈춘 상태를 만듭니다.
    await asyncio.wait_for(connection.frame_popped.wait(), timeout=1.0)
    factory.release_start.set()
    # ready까지 갔다는 것은 시작이 race를 이겼고 수신이 인계되었다는 뜻입니다.
    await asyncio.wait_for(connection.ready.wait(), timeout=1.0)

    hold.set()
    await asyncio.wait_for(handler_task, timeout=1.0)

    # 꺼내둔 종료 요청이 유실되지 않고 정상 종료 경로로 처리되어야 합니다.
    assert [event.type for event in connection.sent_events][-1] == "assistant.closed"
    assert connection.close_codes == [1000]
    # 소켓 수신은 attach용과 준비 대기용 두 번만 시작됩니다. 인계 대신 취소 후
    # 재수신을 하면 세 번이 되고, 꺼내둔 프레임도 잃습니다.
    assert connection.receive_calls == 2
    assert registry.active_count == 0


async def test_runtime_failure_while_waiting_for_upstream_closes_with_internal_error() -> None:
    # 준비 대기 중 writer가 죽으면(느린/끊긴 소켓) 그 실패도 즉시 관측해야 합니다.
    registry = ConnectionRegistry(max_connections=2, max_connections_per_principal=1)
    factory = BlockingAgentSessionFactory()
    connection = StubConnection(
        [create_attach_event()],
        fail_send_event_type="session.attached",
    )
    handler = create_handler(
        bootstrap=StubBootstrap(),
        factory=factory,
        registry=registry,
        outbound_queue_capacity=8,
    )

    await asyncio.wait_for(handler(connection), timeout=1.0)

    assert connection.close_codes == [INTERNAL_ERROR_CLOSE_CODE]
    assert factory.sessions == []
    assert registry.active_count == 0


async def test_disconnect_during_successful_start_still_closes_the_session() -> None:
    # 시작 성공과 소켓 실패가 같은 대기에서 함께 확정되는 경계입니다. 세션
    # 소유권을 먼저 넘긴 뒤 실패를 전파해야 Provider 자원이 새지 않습니다.
    registry = ConnectionRegistry(max_connections=2, max_connections_per_principal=1)
    connection = StubConnection([create_attach_event()])
    factory = DisconnectDuringStartFactory(connection)
    handler = create_handler(
        bootstrap=StubBootstrap(),
        factory=factory,
        registry=registry,
        outbound_queue_capacity=8,
    )

    await asyncio.wait_for(handler(connection), timeout=1.0)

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
    blocked_event_type: str | None = None,
    telemetry_factory: RecordingTelemetryFactory | None = None,
) -> tuple[StubConnection, StubAgentSessionFactory, ConnectionRegistry, asyncio.Task[None]]:
    """READY 상태까지 진입한 연결과 관련 객체를 준비합니다."""
    registry = ConnectionRegistry(max_connections=2, max_connections_per_principal=1)
    bootstrap = StubBootstrap()
    factory = factory or StubAgentSessionFactory()
    connection = StubConnection([create_attach_event()], blocked_event_type=blocked_event_type)
    handler = create_handler(
        bootstrap=bootstrap,
        factory=factory,
        registry=registry,
        outbound_queue_capacity=outbound_queue_capacity,
        max_binary_frame_bytes=max_binary_frame_bytes,
        max_utterance_bytes=max_utterance_bytes,
        telemetry_factory=telemetry_factory,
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


async def test_utterance_context_update_precedes_first_audio_inside_activity() -> None:
    # 계약: 각 발화는 최신 진행 상태를 기준으로 합니다. 문맥은 발화 경계 안이면서
    # 첫 오디오보다 앞서 나가야 이 발화의 턴에 포함됩니다.
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]

    connection.push_event(create_utterance_started_event(step_index=3))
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

    assert session.input_order == ["start", "context", "audio", "audio", "end"]
    assert len(session.context_updates) == 1
    assert session.context_updates[0].current_step_index == 3
    assert registry.active_count == 0


async def test_utterance_without_audio_sends_no_context_update() -> None:
    # 오디오 없는 발화에서 문맥만 보내면 모델이 진행 상태 자체에 답할 수 있습니다.
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]

    connection.push_event(create_utterance_started_event())
    connection.push_event(create_utterance_ended_event())
    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert session.context_updates == []
    assert session.input_order == ["start", "end"]
    assert registry.active_count == 0


async def test_empty_audio_frame_does_not_consume_the_pending_context() -> None:
    # 빈 프레임을 첫 오디오로 세면 문맥만 담긴 턴이 만들어져, 사용자가 말하지
    # 않았는데 모델이 진행 상태에 답합니다. 프레임은 무시하고 문맥은 남깁니다.
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]

    connection.push_event(create_utterance_started_event())
    connection.push_event(ClientAudioChunk(data=b""))
    connection.push_event(ClientAudioChunk(data=b"\x01\x02"))
    connection.push_event(create_utterance_ended_event())
    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await asyncio.wait_for(handler_task, timeout=1.0)

    # 빈 프레임은 업스트림으로도 나가지 않고, 문맥은 실제 음성 앞에 한 번만 갑니다.
    assert session.input_order == ["start", "context", "audio", "end"]
    assert session.sent_audio == [b"\x01\x02"]
    assert registry.active_count == 0


async def test_utterance_with_only_empty_audio_frames_sends_no_context() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]

    connection.push_event(create_utterance_started_event())
    connection.push_event(ClientAudioChunk(data=b""))
    connection.push_event(create_utterance_ended_event())
    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert session.context_updates == []
    assert session.input_order == ["start", "end"]
    assert registry.active_count == 0


async def test_empty_audio_frames_still_consume_the_utterance_budget() -> None:
    # 빈 프레임을 예산에서 공짜로 두면 어떤 상한에도 걸리지 않는 프레임을 끝없이
    # 보낼 수 있습니다(1바이트 프레임은 이미 이 예산으로 막힙니다).
    connection, factory, registry, handler_task = await start_ready_connection(
        max_utterance_bytes=2,
    )

    connection.push_event(create_utterance_started_event())
    for _ in range(3):
        connection.push_event(ClientAudioChunk(data=b""))
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert connection.close_codes == [MESSAGE_TOO_BIG_CLOSE_CODE]
    assert factory.sessions[0].context_updates == []
    assert registry.active_count == 0


async def test_empty_only_utterance_does_not_leak_its_snapshot_into_the_next() -> None:
    # 소비되지 않은 스냅샷이 남아 다음 발화에서 옛 상태로 주입되면 안 됩니다.
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]

    connection.push_event(create_utterance_started_event(step_index=1))
    connection.push_event(ClientAudioChunk(data=b""))
    connection.push_event(create_utterance_ended_event())
    connection.push_event(create_utterance_started_event(step_index=4))
    connection.push_event(ClientAudioChunk(data=b"\x01\x02"))
    connection.push_event(create_utterance_ended_event())
    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert [context.current_step_index for context in session.context_updates] == [4]
    assert registry.active_count == 0


async def test_each_utterance_sends_its_own_context_update() -> None:
    # 중복 억제를 두지 않습니다. 모델이 실제로 무엇을 받았는지 확인할 방법이 없어
    # 기준선을 들고 있으면 갱신 실패가 영구적인 stale 상태로 굳습니다.
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]

    for step_index in (1, 2):
        connection.push_event(create_utterance_started_event(step_index=step_index))
        connection.push_event(ClientAudioChunk(data=b"\x01\x02"))
        connection.push_event(create_utterance_ended_event())
    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert [context.current_step_index for context in session.context_updates] == [1, 2]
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
    # 발화 시작 경로만 떼어 확인하려고 flow 상태를 직접 검증합니다.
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
            client_command_timeout_seconds=1.0,
            max_pending_client_commands=4,
        ),
        token_verifier=StubTokenVerifier(),
        session_bootstrap=StubBootstrap(),
        agent_session_factory=StubAgentSessionFactory(),
        registry=ConnectionRegistry(max_connections=2, max_connections_per_principal=1),
        connection=StubConnection([]),
    )
    session = StubAgentSession()
    runtime = SessionRuntime(
        connection=StubConnection([]),
        inbound_queue_capacity=2,
        outbound_queue_capacity=2,
        shutdown_grace_seconds=1.0,
    )
    flow.client_commands = ClientCommandBridge(
        runtime=runtime,
        allowed_step_indexes=frozenset({0}),
        max_seek_position_ms=600_000,
        timeout_seconds=1.0,
        max_pending_commands=4,
    )
    flow.utterance_bytes = 17  # 직전 발화의 누적치가 초기화되는지 확인용

    flow._begin_utterance(runtime, session, create_utterance_started_event(step_index=3))

    assert flow.current_client_context is not None
    assert flow.current_client_context.current_step_index == 3
    assert flow.current_client_context.video_position_ms == 1_000
    assert flow.current_client_context.playback_state == "PAUSED"
    assert flow.user_speaking is True
    assert flow.utterance_bytes == 0
    assert session.activity_signals == ["start"]
    await runtime.close(flush=False)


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


def audio_frames_of(connection: StubConnection) -> list[bytes]:
    """전송 기록에서 실제로 클라이언트에 나간 오디오만 추립니다."""
    return [item.data for item in connection.sent_stream if isinstance(item, AssistantAudioChunk)]


async def fill_outbound_with_open_turn_audio(
    connection: StubConnection,
    session: StubAgentSession,
    *,
    chunks: tuple[bytes, ...],
) -> None:
    """writer를 audio.started에서 멈춰 세운 뒤 응답 오디오를 큐에 쌓습니다."""
    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=chunks[0]))
    await asyncio.wait_for(connection.send_started.wait(), timeout=1.0)
    for chunk in chunks[1:]:
        await session.output_feed.put(AgentAudioChunk(data=chunk))


async def test_interrupted_turn_discards_its_queued_audio() -> None:
    # 계약: 중단된 interaction의 대기 중인 오디오는 폐기합니다. 느린 writer를
    # 재현해 폐기가 실제로 일어나는지(전송된 프레임으로) 확인합니다.
    connection, factory, registry, handler_task = await start_ready_connection(
        blocked_event_type="response.audio.started",
    )
    del registry
    session = factory.sessions[0]

    await fill_outbound_with_open_turn_audio(
        connection,
        session,
        chunks=(b"\x01", b"\x02"),
    )
    await session.output_feed.put(AgentTurnInterrupted())
    # 중단 처리(폐기)까지 끝난 뒤에 writer를 풀어줍니다.
    await asyncio.wait_for(session.output_feed.join(), timeout=1.0)
    connection.release_send.set()

    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=b"\x03"))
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

    # 중단된 턴의 오디오는 한 프레임도 나가지 않고, 새 턴만 전달됩니다.
    assert audio_frames_of(connection) == [b"\x03"]
    event_types = [event.type for event in connection.sent_events]
    assert event_types.count("response.audio.started") == 2
    assert event_types.count("response.audio.ended") == 1
    assert event_types.count("response.completed") == 1


async def test_utterance_start_discards_queued_audio_of_open_turn() -> None:
    # 계약 시퀀스: input_audio.started 시점에 대기 중인 응답 오디오를 폐기합니다.
    # 클라이언트도 이 신호 전에 재생과 버퍼를 정리하므로 재생될 수 없는 오디오입니다.
    connection, factory, registry, handler_task = await start_ready_connection(
        blocked_event_type="response.audio.started",
    )
    del registry
    session = factory.sessions[0]

    await fill_outbound_with_open_turn_audio(
        connection,
        session,
        chunks=(b"\x01", b"\x02"),
    )
    await asyncio.wait_for(session.output_feed.join(), timeout=1.0)

    connection.push_event(create_utterance_started_event())
    # 발화 시작 처리(폐기 포함)가 끝난 뒤에 writer를 풀어줍니다.
    await asyncio.wait_for(session.activity_started.wait(), timeout=1.0)
    connection.release_send.set()

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await session.output_feed.put(None)
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert audio_frames_of(connection) == []
    assert session.activity_signals == ["start"]


async def test_interrupted_turn_discards_its_queued_response_events() -> None:
    # 계약: 중단은 그 interaction의 "대기 중인 출력"을 무효화합니다. 아직 나가지
    # 않은 response.audio.started가 뒤늦게 도착하면 클라이언트가 끊었던 음성을
    # 다시 재생하게 되므로, 오디오와 함께 버려야 합니다.
    connection, factory, registry, handler_task = await start_ready_connection(
        blocked_event_type="response.started",
    )
    del registry
    session = factory.sessions[0]

    await session.output_feed.put(AgentTurnStarted())
    await asyncio.wait_for(connection.send_started.wait(), timeout=1.0)
    await session.output_feed.put(AgentAudioChunk(data=b"\x01"))
    await session.output_feed.put(AgentTurnInterrupted())
    await asyncio.wait_for(session.output_feed.join(), timeout=1.0)
    connection.release_send.set()

    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=b"\x02"))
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

    started_events = [event for event in connection.sent_events if event.type == "response.started"]
    audio_started_events = [
        event for event in connection.sent_events if event.type == "response.audio.started"
    ]
    # 중단된 턴은 이미 나간 response.started만 남고, 대기 중이던 audio.started와
    # 오디오는 사라집니다. 새 턴의 audio.started만 클라이언트에 도착합니다.
    assert len(started_events) == 2
    assert len(audio_started_events) == 1
    assert (
        audio_started_events[0].payload.interaction_id == started_events[1].payload.interaction_id
    )
    assert audio_frames_of(connection) == [b"\x02"]


async def test_utterance_start_discards_queued_response_events_of_open_turn() -> None:
    # 발화 시작 시점에도 같은 무효화가 필요합니다. Provider 중단 신호는 왕복
    # 지연만큼 늦게 오므로, 그 사이에 대기 중이던 응답 이벤트가 먼저 나가면
    # 클라이언트가 옛 음성 재생을 재개하게 됩니다.
    connection, factory, registry, handler_task = await start_ready_connection(
        blocked_event_type="response.started",
    )
    del registry
    session = factory.sessions[0]

    await session.output_feed.put(AgentTurnStarted())
    await asyncio.wait_for(connection.send_started.wait(), timeout=1.0)
    await session.output_feed.put(AgentAudioChunk(data=b"\x01"))
    await asyncio.wait_for(session.output_feed.join(), timeout=1.0)

    connection.push_event(create_utterance_started_event())
    await asyncio.wait_for(session.activity_started.wait(), timeout=1.0)
    connection.release_send.set()

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await session.output_feed.put(None)
    await asyncio.wait_for(handler_task, timeout=1.0)

    event_types = [event.type for event in connection.sent_events]
    assert "response.audio.started" not in event_types
    assert audio_frames_of(connection) == []


async def test_invalidation_drops_that_response_transcript_but_keeps_user_transcript() -> None:
    # 응답 전사에는 공개 식별자가 없지만, 내부 태그로 무효화 대상 응답의 것만
    # 정확히 버려야 합니다. 사용자 발화 전사는 응답과 무관하므로 남습니다.
    connection, factory, registry, handler_task = await start_ready_connection(
        blocked_event_type="response.started",
    )
    del registry
    session = factory.sessions[0]

    await session.output_feed.put(AgentTurnStarted())
    await asyncio.wait_for(connection.send_started.wait(), timeout=1.0)
    await session.output_feed.put(
        AgentTranscript(source="assistant", text="설명을 이어서", finished=False)
    )
    await session.output_feed.put(AgentTranscript(source="user", text="잠깐만요", finished=False))
    await asyncio.wait_for(session.output_feed.join(), timeout=1.0)

    connection.push_event(create_utterance_started_event())
    await asyncio.wait_for(session.activity_started.wait(), timeout=1.0)
    connection.release_send.set()

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await session.output_feed.put(None)
    await asyncio.wait_for(handler_task, timeout=1.0)

    event_types = [event.type for event in connection.sent_events]
    assert "response.transcript" not in event_types
    assert "input_audio.transcript" in event_types


async def test_completion_consumed_after_invalidation_sends_no_terminal_events() -> None:
    # 무효화 시점에는 진행 중이었지만, Provider 완료 신호가 그 뒤에 소비되는
    # 순서입니다. 시작 이벤트를 이미 버렸으므로 종단 이벤트만 따로 나가면
    # started 없는 completed가 되어 계약 순서가 깨집니다.
    connection, factory, registry, handler_task = await start_ready_connection(
        blocked_event_type="response.started",
    )
    del registry
    session = factory.sessions[0]

    await session.output_feed.put(AgentTurnStarted())
    await asyncio.wait_for(connection.send_started.wait(), timeout=1.0)
    await session.output_feed.put(AgentAudioChunk(data=b"\x01"))
    # 펌프가 여기까지만 처리하고 다음 출력을 기다리는 상태를 만듭니다.
    await asyncio.wait_for(session.output_feed.join(), timeout=1.0)

    connection.push_event(create_utterance_started_event())
    await asyncio.wait_for(session.activity_started.wait(), timeout=1.0)

    # 무효화 이후에 완료 신호가 소비됩니다.
    await session.output_feed.put(AgentTurnCompleted())
    await asyncio.wait_for(session.output_feed.join(), timeout=1.0)
    connection.release_send.set()

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await session.output_feed.put(None)
    await asyncio.wait_for(handler_task, timeout=1.0)

    event_types = [event.type for event in connection.sent_events]
    assert "response.audio.started" not in event_types
    assert "response.audio.ended" not in event_types
    assert "response.completed" not in event_types
    assert audio_frames_of(connection) == []


async def test_utterance_start_keeps_terminal_events_of_completed_turn() -> None:
    # Provider가 이미 완료한 턴은 클라이언트 발화 신호로 "중단"으로 바뀌지
    # 않습니다(중단 판단의 근거는 Provider 스트림). 재생되지 않을 대기 오디오만
    # 사라지고 종단 이벤트는 그대로 전달됩니다.
    connection, factory, registry, handler_task = await start_ready_connection(
        blocked_event_type="response.audio.started",
    )
    del registry
    session = factory.sessions[0]

    await fill_outbound_with_open_turn_audio(connection, session, chunks=(b"\x01",))
    await session.output_feed.put(AgentTurnCompleted())
    await asyncio.wait_for(session.output_feed.join(), timeout=1.0)

    connection.push_event(create_utterance_started_event())
    await asyncio.wait_for(session.activity_started.wait(), timeout=1.0)
    connection.release_send.set()

    connection.push_event(
        AssistantCloseEvent(
            type="assistant.close",
            payload=AssistantClosePayload(reason="user_closed"),
        )
    )
    await session.output_feed.put(None)
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert audio_frames_of(connection) == []
    event_types = [event.type for event in connection.sent_events]
    assert "response.audio.ended" in event_types
    assert "response.completed" in event_types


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


def create_tool_result_event(command_id: UUID, *, step_index: int = 1) -> ToolResultEvent:
    """클라이언트가 UI 명령 실행 결과를 회신한 이벤트를 만듭니다."""
    return ToolResultEvent(
        type="tool.result",
        payload=ToolResultPayload(
            command_id=command_id,
            result=ToolExecutionSucceeded(status="SUCCEEDED", error_code=None),
            client_context=ClientContext(
                current_step_index=step_index,
                video_position_ms=2_000,
                playback_state="PLAYING",
                timer=None,
            ),
        ),
    )


def create_close_event() -> AssistantCloseEvent:
    return AssistantCloseEvent(
        type="assistant.close",
        payload=AssistantClosePayload(reason="user_closed"),
    )


async def test_tool_call_is_sent_after_response_started_of_the_open_turn() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]
    await asyncio.wait_for(session.outputs_started.wait(), timeout=1.0)
    bridge = factory.client_commands[0]

    # 응답이 열리기 전에는 계약 순서를 지킬 수 없어 발행하지 않습니다.
    bridge.observe_pending_calls(["call-1"])
    command = asyncio.create_task(
        bridge.execute(call_id="call-1", name="player.play", arguments={})
    )
    await asyncio.sleep(0)
    assert [event for event in connection.sent_events if event.type == "tool.call"] == []

    await session.output_feed.put(AgentTurnStarted())
    await connection.wait_for_stream(
        lambda stream: any(getattr(event, "type", None) == "tool.call" for event in stream)
    )
    sent_types = [getattr(event, "type", None) for event in connection.sent_stream]
    assert sent_types.index("response.started") < sent_types.index("tool.call")

    tool_call = next(event for event in connection.sent_events if event.type == "tool.call")
    connection.push_event(create_tool_result_event(tool_call.payload.command_id, step_index=2))
    outcome = await asyncio.wait_for(command, timeout=1.0)
    assert outcome["status"] == "SUCCEEDED"
    assert outcome["client_state"]["current_step_index"] == 2

    connection.push_event(create_close_event())
    await asyncio.wait_for(handler_task, timeout=1.0)
    assert registry.active_count == 0


async def test_uncorrelated_tool_result_does_not_close_the_connection() -> None:
    connection, _, registry, handler_task = await start_ready_connection()

    # 시간 초과 뒤 도착한 회신은 정상적인 경합 결과이므로 계약 위반이 아닙니다.
    connection.push_event(create_tool_result_event(uuid4()))
    connection.push_event(create_close_event())
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert connection.close_codes == [1000]
    assert [event for event in connection.sent_events if event.type == "assistant.closed"]
    assert registry.active_count == 0


async def test_close_cancels_pending_command_and_recalls_its_queued_call() -> None:
    connection, factory, registry, handler_task = await start_ready_connection(
        blocked_event_type="response.started",
    )
    session = factory.sessions[0]
    await asyncio.wait_for(session.outputs_started.wait(), timeout=1.0)
    bridge = factory.client_commands[0]

    # writer를 response.started에 붙잡아 두어 tool.call이 큐에 남게 만듭니다.
    await session.output_feed.put(AgentTurnStarted())
    await asyncio.wait_for(connection.send_started.wait(), timeout=1.0)
    bridge.observe_pending_calls(["call-1"])
    command = asyncio.create_task(
        bridge.execute(call_id="call-1", name="player.play", arguments={})
    )
    await asyncio.sleep(0)

    connection.push_event(create_close_event())
    connection.release_send.set()
    outcome = await asyncio.wait_for(command, timeout=1.0)
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert outcome["error_code"] == "ASSISTANT_CLOSING"
    # 종료 뒤에는 어떤 UI 명령도 나가지 않아야 합니다. writer가 이미 꺼낸 명령은
    # 되돌릴 수 없지만, 그 경우에도 assistant.closed보다 뒤에 놓이면 안 됩니다.
    sent_types = [event.type for event in connection.sent_events]
    closed_index = sent_types.index("assistant.closed")
    assert all(index < closed_index for index, name in enumerate(sent_types) if name == "tool.call")
    assert registry.active_count == 0


async def test_barge_in_recalls_the_queued_tool_call_of_the_interrupted_turn() -> None:
    connection, factory, registry, handler_task = await start_ready_connection(
        blocked_event_type="response.started",
    )
    session = factory.sessions[0]
    await asyncio.wait_for(session.outputs_started.wait(), timeout=1.0)
    bridge = factory.client_commands[0]

    await session.output_feed.put(AgentTurnStarted())
    await asyncio.wait_for(connection.send_started.wait(), timeout=1.0)
    bridge.observe_pending_calls(["call-1"])
    command = asyncio.create_task(
        bridge.execute(call_id="call-1", name="player.play", arguments={})
    )
    await asyncio.sleep(0)

    # 사용자가 말을 시작하면 그 응답의 대기 출력과 함께 UI 명령도 무효가 됩니다.
    connection.push_event(create_utterance_started_event())
    outcome = await asyncio.wait_for(command, timeout=1.0)
    connection.release_send.set()

    connection.push_event(create_close_event())
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert outcome["error_code"] == "INTERRUPTED_BY_USER"
    assert [event for event in connection.sent_events if event.type == "tool.call"] == []
    assert registry.active_count == 0


def create_failed_tool_result_event(command_id: UUID, *, error_code: str) -> ToolResultEvent:
    """클라이언트가 명령을 실행하지 못했다고 회신한 이벤트를 만듭니다."""
    return ToolResultEvent(
        type="tool.result",
        payload=ToolResultPayload(
            command_id=command_id,
            result=ToolExecutionFailed(status="FAILED", error_code=error_code),
            client_context=ClientContext(
                current_step_index=1,
                video_position_ms=2_000,
                playback_state="PLAYING",
                timer=None,
            ),
        ),
    )


def stream_types_of(connection: StubConnection) -> list[str]:
    """전송 기록을 이벤트 이름과 binary_audio 표시로 바꿉니다."""
    return [getattr(item, "type", "binary_audio") for item in connection.sent_stream]


def count_sent(connection: StubConnection, event_type: str) -> int:
    return sum(getattr(item, "type", None) == event_type for item in connection.sent_stream)


async def issue_standby_in_open_turn(
    connection: StubConnection,
    factory: StubAgentSessionFactory,
    *,
    error_code: str | None = None,
) -> Mapping[str, Any]:
    """열린 응답에서 대기 전환을 발행하고 클라이언트 회신까지 마칩니다."""
    session = factory.sessions[0]
    await asyncio.wait_for(session.outputs_started.wait(), timeout=1.0)
    bridge = factory.client_commands[0]
    await session.output_feed.put(AgentTurnStarted())
    bridge.observe_pending_calls(["standby-1"])
    command = asyncio.create_task(
        bridge.execute(call_id="standby-1", name="assistant.standby", arguments={})
    )
    await connection.wait_for_stream(
        lambda stream: any(getattr(event, "type", None) == "tool.call" for event in stream)
    )
    tool_call = next(event for event in connection.sent_events if event.type == "tool.call")
    if error_code is None:
        connection.push_event(create_tool_result_event(tool_call.payload.command_id))
    else:
        connection.push_event(
            create_failed_tool_result_event(tool_call.payload.command_id, error_code=error_code)
        )
    return await asyncio.wait_for(command, timeout=1.0)


async def close_ready_connection(
    connection: StubConnection,
    session: StubAgentSession,
    handler_task: asyncio.Task[None],
) -> None:
    connection.push_event(create_close_event())
    await session.output_feed.put(None)
    await asyncio.wait_for(handler_task, timeout=1.0)


async def test_standby_turn_sends_no_assistant_audio_or_transcript_after_the_call() -> None:
    telemetry_factory = RecordingTelemetryFactory()
    connection, factory, registry, handler_task = await start_ready_connection(
        telemetry_factory=telemetry_factory,
    )
    session = factory.sessions[0]

    outcome = await issue_standby_in_open_turn(connection, factory)
    # 모델이 도구 결과를 받은 뒤 작별 인사를 해도 클라이언트로는 나가지 않습니다.
    await session.output_feed.put(AgentAudioChunk(data=b"\x0a\x0b"))
    await session.output_feed.put(
        AgentTranscript(source="assistant", text="다음에 또 불러 주세요.", finished=True)
    )
    await session.output_feed.put(AgentTranscript(source="user", text="알았어 종료", finished=True))
    await session.output_feed.put(AgentTurnCompleted())
    await connection.wait_for_stream(
        lambda stream: any(getattr(item, "type", None) == "response.completed" for item in stream)
    )
    await close_ready_connection(connection, session, handler_task)

    assert outcome["status"] == "SUCCEEDED"
    stream_types = stream_types_of(connection)
    started_index = stream_types.index("response.started")
    # 계약이 이미 허용하는 도구 전용 턴 모양입니다. 사용자 전사는 그대로 나갑니다.
    assert stream_types[started_index : started_index + 4] == [
        "response.started",
        "tool.call",
        "input_audio.transcript",
        "response.completed",
    ]
    assert "binary_audio" not in stream_types
    assert "response.audio.started" not in stream_types
    assert "response.transcript" not in stream_types
    # 클라이언트로 보내지 않은 자막도 관측에는 남깁니다.
    assert ("assistant", "다음에 또 불러 주세요.") in telemetry_factory.created[0].values(
        "record_transcript"
    )
    assert registry.active_count == 0


async def test_speech_before_standby_stops_at_the_tool_call() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]
    await asyncio.wait_for(session.outputs_started.wait(), timeout=1.0)
    bridge = factory.client_commands[0]

    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=b"\x01\x01"))
    await connection.wait_for_stream(
        lambda stream: any(isinstance(item, AssistantAudioChunk) for item in stream)
    )
    bridge.observe_pending_calls(["standby-1"])
    command = asyncio.create_task(
        bridge.execute(call_id="standby-1", name="assistant.standby", arguments={})
    )
    await connection.wait_for_stream(
        lambda stream: any(getattr(event, "type", None) == "tool.call" for event in stream)
    )
    tool_call = next(event for event in connection.sent_events if event.type == "tool.call")
    connection.push_event(create_tool_result_event(tool_call.payload.command_id))
    await asyncio.wait_for(command, timeout=1.0)
    await session.output_feed.put(AgentAudioChunk(data=b"\x02\x02"))
    await session.output_feed.put(AgentTurnCompleted())
    await connection.wait_for_stream(
        lambda stream: any(getattr(item, "type", None) == "response.completed" for item in stream)
    )
    await close_ready_connection(connection, session, handler_task)

    stream_types = stream_types_of(connection)
    tool_call_index = stream_types.index("tool.call")
    # 이미 나간 앞부분 음성은 되돌릴 수 없지만, tool.call 뒤로는 한 프레임도 나가지 않습니다.
    assert audio_frames_of(connection) == [b"\x01\x01"]
    assert "binary_audio" not in stream_types[tool_call_index:]
    # 이미 시작한 오디오는 계약대로 끝을 알린 뒤 응답을 완료합니다.
    assert stream_types[tool_call_index + 1 : tool_call_index + 3] == [
        "response.audio.ended",
        "response.completed",
    ]
    assert registry.active_count == 0


async def test_old_app_failure_still_keeps_the_standby_turn_silent() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]

    outcome = await issue_standby_in_open_turn(
        connection, factory, error_code="UNSUPPORTED_COMMAND"
    )
    # 모델이 실패를 안내해도 그 음성과 자막은 나가지 않습니다.
    await session.output_feed.put(AgentAudioChunk(data=b"\x0c\x0d"))
    await session.output_feed.put(
        AgentTranscript(source="assistant", text="화면에서 직접 닫아 주세요.", finished=True)
    )
    await session.output_feed.put(AgentTurnCompleted())
    await connection.wait_for_stream(
        lambda stream: any(getattr(item, "type", None) == "response.completed" for item in stream)
    )
    await close_ready_connection(connection, session, handler_task)

    assert outcome["error_code"] == "UNSUPPORTED_COMMAND"
    stream_types = stream_types_of(connection)
    assert "binary_audio" not in stream_types
    assert "response.audio.started" not in stream_types
    assert "response.transcript" not in stream_types
    assert count_sent(connection, "response.completed") == 1
    assert registry.active_count == 0


async def test_split_turn_after_standby_stays_silent_until_the_next_utterance() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]

    await issue_standby_in_open_turn(connection, factory)
    await session.output_feed.put(AgentTurnCompleted())
    # Provider가 사용자 발화 없이 말 턴을 따로 보내는 경우입니다.
    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=b"\x05\x05"))
    await session.output_feed.put(
        AgentTranscript(source="assistant", text="네, 쉬고 있을게요.", finished=True)
    )
    await session.output_feed.put(AgentTurnCompleted())
    await connection.wait_for_stream(
        lambda stream: (
            sum(getattr(item, "type", None) == "response.completed" for item in stream) == 2
        )
    )
    await close_ready_connection(connection, session, handler_task)

    stream_types = stream_types_of(connection)
    # 응답 경계는 나가지만 음성과 자막은 다음 사용자 발화 전까지 나가지 않습니다.
    assert count_sent(connection, "response.started") == 2
    assert "binary_audio" not in stream_types
    assert "response.transcript" not in stream_types
    assert registry.active_count == 0


async def test_next_utterance_after_standby_is_heard_again() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]

    await issue_standby_in_open_turn(connection, factory)
    await session.output_feed.put(AgentTurnCompleted())
    await connection.wait_for_stream(
        lambda stream: any(getattr(item, "type", None) == "response.completed" for item in stream)
    )
    # 호출어로 다시 부른 다음 발화의 응답은 평소처럼 들려야 합니다.
    connection.push_event(create_utterance_started_event())
    await asyncio.wait_for(session.activity_started.wait(), timeout=1.0)
    connection.push_event(create_utterance_ended_event())
    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=b"\x03\x03"))
    await session.output_feed.put(
        AgentTranscript(source="assistant", text="네, 말씀하세요.", finished=True)
    )
    await session.output_feed.put(AgentTurnCompleted())
    await connection.wait_for_stream(
        lambda stream: (
            sum(getattr(item, "type", None) == "response.completed" for item in stream) == 2
        )
    )
    await close_ready_connection(connection, session, handler_task)

    assert audio_frames_of(connection) == [b"\x03\x03"]
    assert count_sent(connection, "response.audio.started") == 1
    assert count_sent(connection, "response.transcript") == 1
    started = [
        item for item in connection.sent_stream if getattr(item, "type", None) == "response.started"
    ]
    assert started[0].payload.interaction_id != started[1].payload.interaction_id
    assert registry.active_count == 0


async def test_standby_observed_while_the_user_speaks_is_not_sent() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]
    await asyncio.wait_for(session.outputs_started.wait(), timeout=1.0)
    bridge = factory.client_commands[0]

    # 사용자가 말하는 동안, 말을 시작하기 전 턴의 대기 전환이 늦게 관측됩니다.
    connection.push_event(create_utterance_started_event())
    await asyncio.wait_for(session.activity_started.wait(), timeout=1.0)
    bridge.observe_pending_calls(["standby-old"])
    await session.output_feed.put(AgentTurnStarted())
    outcome = await asyncio.wait_for(
        bridge.execute(call_id="standby-old", name="assistant.standby", arguments={}),
        timeout=1.0,
    )
    connection.push_event(create_utterance_ended_event())
    await session.output_feed.put(AgentAudioChunk(data=b"\x04\x04"))
    await session.output_feed.put(AgentTurnCompleted())
    await connection.wait_for_stream(
        lambda stream: any(getattr(item, "type", None) == "response.completed" for item in stream)
    )
    await close_ready_connection(connection, session, handler_task)

    assert outcome["error_code"] == "INTERRUPTED_BY_USER"
    assert count_sent(connection, "tool.call") == 0
    # 방금 시작한 발화의 응답은 무음이 되지 않습니다.
    assert audio_frames_of(connection) == [b"\x04\x04"]
    assert registry.active_count == 0


async def test_standby_after_a_finished_utterance_is_sent_and_silences_the_turn() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]
    await asyncio.wait_for(session.outputs_started.wait(), timeout=1.0)
    bridge = factory.client_commands[0]

    # 실제 흐름입니다. 사용자가 "알았어 종료"를 말하고 발화를 닫은 뒤 모델이 호출합니다.
    connection.push_event(create_utterance_started_event())
    connection.push_event(ClientAudioChunk(data=b"\x01\x02"))
    connection.push_event(create_utterance_ended_event())
    await asyncio.wait_for(session.activity_ended.wait(), timeout=1.0)
    await session.output_feed.put(AgentTurnStarted())
    bridge.observe_pending_calls(["standby-1"])
    command = asyncio.create_task(
        bridge.execute(call_id="standby-1", name="assistant.standby", arguments={})
    )
    await connection.wait_for_stream(
        lambda stream: any(getattr(event, "type", None) == "tool.call" for event in stream)
    )
    tool_call = next(event for event in connection.sent_events if event.type == "tool.call")
    connection.push_event(create_tool_result_event(tool_call.payload.command_id))
    outcome = await asyncio.wait_for(command, timeout=1.0)
    await session.output_feed.put(AgentAudioChunk(data=b"\x0a\x0b"))
    await session.output_feed.put(AgentTurnCompleted())
    await connection.wait_for_stream(
        lambda stream: any(getattr(item, "type", None) == "response.completed" for item in stream)
    )
    await close_ready_connection(connection, session, handler_task)

    # 발화 종료가 브리지에 전달돼야 이 정상 호출이 발화 중 관측으로 거절되지 않습니다.
    assert outcome["status"] == "SUCCEEDED"
    assert "binary_audio" not in stream_types_of(connection)
    assert registry.active_count == 0


async def test_frames_after_a_yield_inside_one_chunk_stop_at_the_tool_call() -> None:
    connection, factory, registry, handler_task = await start_ready_connection(
        max_binary_frame_bytes=2,
    )
    session = factory.sessions[0]
    await asyncio.wait_for(session.outputs_started.wait(), timeout=1.0)
    bridge = factory.client_commands[0]

    # 대기 전환이 response.started를 기다리게 둡니다.
    bridge.observe_pending_calls(["standby-1"])
    command = asyncio.create_task(
        bridge.execute(call_id="standby-1", name="assistant.standby", arguments={})
    )
    await asyncio.sleep(0)
    # 펌프가 두 출력을 연달아 처리하게 넣습니다. response.audio.started를 넣고 양보하는
    # 사이에 대기 전환이 나가므로, 같은 조각의 프레임은 프레임마다 다시 확인해야 막힙니다.
    session.output_feed.put_nowait(AgentTurnStarted())
    session.output_feed.put_nowait(AgentAudioChunk(data=b"\x01\x01\x02\x02\x03\x03"))
    await connection.wait_for_stream(
        lambda stream: any(getattr(event, "type", None) == "tool.call" for event in stream)
    )
    tool_call = next(event for event in connection.sent_events if event.type == "tool.call")
    connection.push_event(create_tool_result_event(tool_call.payload.command_id))
    await asyncio.wait_for(command, timeout=1.0)
    await session.output_feed.put(AgentTurnCompleted())
    await connection.wait_for_stream(
        lambda stream: any(getattr(item, "type", None) == "response.completed" for item in stream)
    )
    await close_ready_connection(connection, session, handler_task)

    stream_types = stream_types_of(connection)
    assert "binary_audio" not in stream_types[stream_types.index("tool.call") :]
    assert registry.active_count == 0


async def test_hidden_split_turn_stays_silent_after_a_wake_word_barge_in() -> None:
    connection, factory, registry, handler_task = await start_ready_connection()
    session = factory.sessions[0]

    await issue_standby_in_open_turn(connection, factory)
    await session.output_feed.put(AgentTurnCompleted())
    # Provider가 따로 보낸 말 턴(숨겨야 하는 작별 인사)이 흐르는 중입니다.
    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=b"\x05\x05"))
    await session.output_feed.join()
    # 앱이 대기 화면에서 호출어를 듣고 새 발화를 시작합니다.
    connection.push_event(create_utterance_started_event())
    await asyncio.wait_for(session.activity_started.wait(), timeout=1.0)
    barge_in_index = len(connection.sent_stream)
    # Provider가 새 발화를 처리하기 전까지 흘러온 작별 인사의 나머지입니다.
    await session.output_feed.put(AgentAudioChunk(data=b"\x06\x06"))
    await session.output_feed.put(
        AgentTranscript(source="assistant", text="네, 쉬고 있을게요.", finished=True)
    )
    await session.output_feed.put(AgentTurnInterrupted())
    connection.push_event(create_utterance_ended_event())
    # 새 발화의 답은 평소처럼 들립니다.
    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentAudioChunk(data=b"\x07\x07"))
    await session.output_feed.put(AgentTurnCompleted())
    await connection.wait_for_stream(
        lambda stream: (
            sum(getattr(item, "type", None) == "response.completed" for item in stream) == 2
        )
    )
    await close_ready_connection(connection, session, handler_task)

    after_barge_in = stream_types_of(connection)[barge_in_index:]
    assert audio_frames_of(connection) == [b"\x07\x07"]
    assert after_barge_in.count("response.audio.started") == 1
    assert "response.transcript" not in after_barge_in
    assert registry.active_count == 0


async def test_correlated_tool_result_updates_the_stored_client_context() -> None:
    # 저장된 스냅샷은 외부로 드러나지 않으므로 flow 상태를 직접 검증합니다.
    runtime_connection = StubConnection([])
    runtime = SessionRuntime(
        connection=runtime_connection,
        inbound_queue_capacity=2,
        outbound_queue_capacity=4,
        shutdown_grace_seconds=1.0,
    )
    flow = _ConnectionFlow(
        settings=RealtimeSettings(
            attach_timeout_seconds=1.0,
            shutdown_grace_seconds=1.0,
            max_text_frame_bytes=1024,
            max_binary_frame_bytes=1024,
            max_utterance_bytes=1024,
            inbound_queue_capacity=2,
            outbound_queue_capacity=4,
            max_connections=2,
            max_connections_per_principal=1,
            client_command_timeout_seconds=1.0,
            max_pending_client_commands=4,
        ),
        token_verifier=StubTokenVerifier(),
        session_bootstrap=StubBootstrap(),
        agent_session_factory=StubAgentSessionFactory(),
        registry=ConnectionRegistry(max_connections=2, max_connections_per_principal=1),
        connection=StubConnection([]),
    )
    bridge = ClientCommandBridge(
        runtime=runtime,
        allowed_step_indexes=frozenset({0, 1, 2}),
        max_seek_position_ms=600_000,
        timeout_seconds=1.0,
        max_pending_commands=4,
    )
    flow.client_commands = bridge
    bridge.observe_pending_calls(["call-1"])
    bridge.notify_interaction_open(uuid4())
    command = asyncio.create_task(
        bridge.execute(call_id="call-1", name="player.play", arguments={})
    )
    await runtime_connection.wait_for_stream(
        lambda stream: any(getattr(event, "type", None) == "tool.call" for event in stream)
    )
    tool_call = next(event for event in runtime_connection.sent_events if event.type == "tool.call")

    # 상관되지 않는 결과는 신뢰 상태를 바꾸지 않습니다.
    flow._apply_tool_result(create_tool_result_event(uuid4(), step_index=7))
    assert flow.current_client_context is None

    flow._apply_tool_result(create_tool_result_event(tool_call.payload.command_id, step_index=2))
    assert flow.current_client_context is not None
    assert flow.current_client_context.current_step_index == 2

    await asyncio.wait_for(command, timeout=1.0)
    await runtime.close(flush=False)


async def test_wired_seek_bound_is_the_maximum_video_end_across_steps() -> None:
    # 상한이 마지막 단계의 끝이 아니라 모든 단계 video_end_ms의 최댓값임을
    # 프로덕션 배선(_create_client_command_bridge)으로 고정합니다.
    runtime_connection = StubConnection([])
    runtime = SessionRuntime(
        connection=runtime_connection,
        inbound_queue_capacity=2,
        outbound_queue_capacity=4,
        shutdown_grace_seconds=1.0,
    )
    flow = _ConnectionFlow(
        settings=RealtimeSettings(
            attach_timeout_seconds=1.0,
            shutdown_grace_seconds=1.0,
            max_text_frame_bytes=1024,
            max_binary_frame_bytes=1024,
            max_utterance_bytes=1024,
            inbound_queue_capacity=2,
            outbound_queue_capacity=4,
            max_connections=2,
            max_connections_per_principal=1,
            client_command_timeout_seconds=1.0,
            max_pending_client_commands=4,
        ),
        token_verifier=StubTokenVerifier(),
        session_bootstrap=StubBootstrap(),
        agent_session_factory=StubAgentSessionFactory(),
        registry=ConnectionRegistry(max_connections=2, max_connections_per_principal=1),
        connection=StubConnection([]),
    )
    flow.runtime = runtime
    prompt_context = PromptContext(
        bootstrap_context=BootstrapContext(
            session=BootstrapSession(
                cooking_session_id="01926abc-1234-7890-abcd-123456789001",
                recipe_id="recipe-a",
                status="ACTIVE",
                started_at=datetime(2026, 7, 23, tzinfo=UTC),
            ),
            recipe=RecipeContext(recipe_id="recipe-a", name="테스트 요리", summary=None),
            steps=(
                # 최댓값을 가운데 단계에 둬, 첫 단계·마지막 단계·최솟값 어느
                # 하나를 상한으로 잘못 배선해도 이 테스트가 실패하게 합니다.
                RecipeStepContext(
                    step_index=0, instruction="첫 단계를 진행합니다.", video_end_ms=480_000
                ),
                RecipeStepContext(
                    step_index=1, instruction="둘째 단계를 진행합니다.", video_end_ms=600_000
                ),
                RecipeStepContext(
                    step_index=2, instruction="셋째 단계를 진행합니다.", video_end_ms=300_000
                ),
            ),
            ingredients=(IngredientContext(name="재료"),),
        ),
        initial_client_context=ClientCookingContext(
            current_step_index=0,
            video_position_ms=0,
            playback_state="PAUSED",
            timer=None,
        ),
    )

    flow._create_client_command_bridge(prompt_context)
    bridge = flow.client_commands
    assert bridge is not None
    bridge.notify_interaction_open(uuid4())

    bridge.observe_pending_calls(["call-1"])
    exceeded = await asyncio.wait_for(
        bridge.execute(call_id="call-1", name="player.seek", arguments={"position_ms": 600_001}),
        timeout=1.0,
    )
    bridge.observe_pending_calls(["call-2"])
    at_max = asyncio.create_task(
        bridge.execute(call_id="call-2", name="player.seek", arguments={"position_ms": 600_000})
    )
    await runtime_connection.wait_for_stream(
        lambda stream: any(getattr(event, "type", None) == "tool.call" for event in stream)
    )
    tool_call = next(event for event in runtime_connection.sent_events if event.type == "tool.call")
    bridge.resolve(create_tool_result_event(tool_call.payload.command_id).payload)
    outcome = await asyncio.wait_for(at_max, timeout=1.0)

    assert exceeded["error_code"] == "SEEK_POSITION_OUT_OF_RANGE"
    assert tool_call.payload.name == "player.seek"
    assert tool_call.payload.arguments.position_ms == 600_000
    assert outcome["status"] == "SUCCEEDED"
    await runtime.close(flush=False)


def lifecycle_records(captured: str) -> list[dict[str, object]]:
    """구조화 로그에서 수명주기 이벤트만 골라냅니다."""
    records = [json.loads(line) for line in captured.splitlines() if line.strip()]
    return [
        record
        for record in records
        if record.get("event") == "cooking_assistant_connection_lifecycle"
    ]


@pytest.mark.usefixtures("isolated_logging")
async def test_close_decision_logs_correlation_and_diagnostic(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """종료 결정이 상관 식별자와 고정 진단 문구를 함께 남겨야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)
    connection = StubConnection([create_attach_event()])
    handler = create_handler(
        bootstrap=StubBootstrap(fail=True),
        factory=StubAgentSessionFactory(),
        registry=ConnectionRegistry(max_connections=2, max_connections_per_principal=1),
    )

    await handler(connection)

    failures = [
        record
        for record in lifecycle_records(capsys.readouterr().out)
        if record.get("error_code") == "SESSION_BOOTSTRAP_FAILED"
    ]
    assert len(failures) == 1
    (failure,) = failures
    assert failure["diagnostic_message"] == "Backend did not return cooking session context."
    # attach 이후에 발급되므로 이 시점에는 반드시 값이 있어야 합니다.
    assert failure["correlation_id"]
    assert failure["user_id_hash"]
    # session.attached를 아직 보내기 전이라 상태는 attach 대기 그대로입니다.
    assert failure["state"] == "AWAITING_ATTACH"


@pytest.mark.usefixtures("isolated_logging")
async def test_concurrent_connections_log_distinct_correlation_ids(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """동시에 처리한 두 연결의 상관 식별자가 섞이면 안 됩니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)
    registry = ConnectionRegistry(max_connections=4, max_connections_per_principal=2)
    handler = create_handler(
        bootstrap=StubBootstrap(fail=True),
        factory=StubAgentSessionFactory(),
        registry=registry,
    )

    await asyncio.gather(
        handler(StubConnection([create_attach_event()])),
        handler(StubConnection([create_attach_event()])),
    )

    failures = [
        record
        for record in lifecycle_records(capsys.readouterr().out)
        if record.get("error_code") == "SESSION_BOOTSTRAP_FAILED"
    ]
    correlation_ids = {record["correlation_id"] for record in failures}
    assert len(failures) == 2
    assert len(correlation_ids) == 2


@pytest.mark.usefixtures("isolated_logging")
async def test_authorization_failure_logs_before_identifiers_exist(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """식별자가 정해지기 전 실패도 진단 문구는 남겨야 합니다."""
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)
    connection = StubConnection([], authorization_header=None)

    handler = create_handler(
        bootstrap=StubBootstrap(),
        factory=StubAgentSessionFactory(),
        registry=ConnectionRegistry(max_connections=2, max_connections_per_principal=1),
    )

    await handler(connection)

    (failure,) = [
        record
        for record in lifecycle_records(capsys.readouterr().out)
        if record.get("error_code") == "AUTHORIZATION_MISSING"
    ]
    assert failure["diagnostic_message"] == "Authorization header was missing."
    assert failure["correlation_id"] is None
    assert failure["state"] == "AWAITING_ATTACH"


async def test_each_connection_gets_its_own_telemetry_instance() -> None:
    # 핸들러는 모든 연결이 공유하므로, 관측 상태를 핸들러에 두면 동시 접속자의
    # 기록이 서로 섞입니다. 연결마다 새로 만들어지는지가 그 방지책입니다.
    telemetry_factory = RecordingTelemetryFactory()
    registry = ConnectionRegistry(max_connections=4, max_connections_per_principal=2)
    handler = create_handler(
        bootstrap=StubBootstrap(),
        factory=StubAgentSessionFactory(),
        registry=registry,
        outbound_queue_capacity=8,
        telemetry_factory=telemetry_factory,
    )

    connections = [StubConnection([create_attach_event()]) for _ in range(2)]
    tasks = [asyncio.create_task(handler(connection)) for connection in connections]
    for connection in connections:
        await asyncio.wait_for(connection.ready.wait(), timeout=1.0)

    # 두 연결이 살아 있는 동안 서로 다른 전사를 흘려보냅니다. 관측 상태를
    # 공유하면 여기서 상대의 발화가 섞여 들어옵니다.
    agent_factory = handler._agent_session_factory
    assert isinstance(agent_factory, StubAgentSessionFactory)
    first_session, second_session = agent_factory.sessions
    await first_session.output_feed.put(
        AgentTranscript(source="user", text="첫 번째 연결", finished=True)
    )
    await second_session.output_feed.put(
        AgentTranscript(source="user", text="두 번째 연결", finished=True)
    )
    await asyncio.wait_for(first_session.output_feed.join(), timeout=1.0)
    await asyncio.wait_for(second_session.output_feed.join(), timeout=1.0)

    for connection, session in zip(connections, (first_session, second_session), strict=True):
        connection.push_event(create_close_event())
        await session.output_feed.put(None)
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=1.0)

    first, second = telemetry_factory.created
    assert first is not second
    assert first.values("record_transcript") == [("user", "첫 번째 연결")]
    assert second.values("record_transcript") == [("user", "두 번째 연결")]


async def test_utterance_and_response_boundaries_reach_telemetry_in_order() -> None:
    # 사용자 발화가 응답보다 먼저 열려야 사용자 전사가 응답이 아니라 발화에
    # 묶입니다. 그 순서를 배선이 지키는지 확인합니다.
    telemetry_factory = RecordingTelemetryFactory()
    connection, factory, registry, handler_task = await start_ready_connection(
        telemetry_factory=telemetry_factory,
    )
    del registry
    session = factory.sessions[0]

    connection.push_event(create_utterance_started_event(step_index=3))
    await asyncio.wait_for(session.activity_started.wait(), timeout=1.0)
    await session.output_feed.put(AgentTranscript(source="user", text="다음", finished=True))
    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(
        AgentTokenUsage(
            prompt_tokens=8,
            response_tokens=2,
            total_tokens=10,
            cached_tokens=None,
            thoughts_tokens=None,
            tool_use_prompt_tokens=None,
            prompt_tokens_by_modality={},
            response_tokens_by_modality={},
        )
    )
    await session.output_feed.put(AgentTurnCompleted())
    await asyncio.wait_for(session.output_feed.join(), timeout=1.0)

    connection.push_event(create_close_event())
    await session.output_feed.put(None)
    await asyncio.wait_for(handler_task, timeout=1.0)

    telemetry = telemetry_factory.created[0]
    assert telemetry.names() == [
        "begin_connection",
        "begin_utterance",
        "record_transcript",
        "begin_interaction",
        "record_token_usage",
        "end_interaction",
        "end_connection",
    ]
    assert telemetry.values("begin_utterance") == [(3, 1)]
    assert telemetry.values("record_token_usage") == [10]
    assert telemetry.values("end_interaction") == ["completed"]
    assert telemetry.values("end_connection") == ["completed"]


async def test_interrupted_turn_is_recorded_as_interrupted() -> None:
    telemetry_factory = RecordingTelemetryFactory()
    connection, factory, registry, handler_task = await start_ready_connection(
        telemetry_factory=telemetry_factory,
    )
    del registry
    session = factory.sessions[0]

    await session.output_feed.put(AgentTurnStarted())
    await session.output_feed.put(AgentTurnInterrupted())
    await asyncio.wait_for(session.output_feed.join(), timeout=1.0)

    connection.push_event(create_close_event())
    await session.output_feed.put(None)
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert telemetry_factory.created[0].values("end_interaction") == ["interrupted"]


async def test_completion_after_invalidation_is_recorded_as_interrupted() -> None:
    # 계약상 이 턴은 종단 이벤트 없이 폐기되어 사용자에게 닿지 않습니다.
    # Provider 신호만 보고 완료로 적으면 실제로 들리지 않은 응답이 정상 완료로
    # 남습니다.
    telemetry_factory = RecordingTelemetryFactory()
    connection, factory, registry, handler_task = await start_ready_connection(
        blocked_event_type="response.started",
        telemetry_factory=telemetry_factory,
    )
    del registry
    session = factory.sessions[0]

    await session.output_feed.put(AgentTurnStarted())
    await asyncio.wait_for(connection.send_started.wait(), timeout=1.0)
    await session.output_feed.put(AgentAudioChunk(data=b"\x01"))
    await asyncio.wait_for(session.output_feed.join(), timeout=1.0)

    connection.push_event(create_utterance_started_event())
    await asyncio.wait_for(session.activity_started.wait(), timeout=1.0)

    # 무효화 이후에 완료 신호가 소비됩니다.
    await session.output_feed.put(AgentTurnCompleted())
    await asyncio.wait_for(session.output_feed.join(), timeout=1.0)
    connection.release_send.set()

    connection.push_event(create_close_event())
    await session.output_feed.put(None)
    await asyncio.wait_for(handler_task, timeout=1.0)

    event_types = [event.type for event in connection.sent_events]
    assert "response.completed" not in event_types
    # 공개 이벤트와 관측이 같은 판정을 써야 합니다.
    assert telemetry_factory.created[0].values("end_interaction") == ["interrupted"]


async def test_client_disconnect_is_recorded_as_its_own_outcome() -> None:
    telemetry_factory = RecordingTelemetryFactory()
    connection, factory, registry, handler_task = await start_ready_connection(
        telemetry_factory=telemetry_factory,
    )
    del registry, factory

    # 클라이언트가 종료 이벤트 없이 소켓을 끊은 경우입니다.
    connection.fail_receive_with = WebSocketDisconnect(code=1001)
    connection.push_event(create_utterance_ended_event())
    await asyncio.wait_for(handler_task, timeout=1.0)

    assert telemetry_factory.created[0].values("end_connection") == ["client_disconnected"]


async def test_failure_to_deliver_assistant_closed_is_not_recorded_as_completed() -> None:
    # 종료 요청 자체는 정상이었지만 `assistant.closed`가 클라이언트에 닿지
    # 못한 경우입니다. 결말을 "completed"로 남기면 관측이 사실과 달라져,
    # 실제로 끊긴 세션이 정상 종료로 집계됩니다.
    telemetry_factory = RecordingTelemetryFactory()
    connection = StubConnection(
        [create_attach_event(), create_close_event()],
        fail_send_event_type="assistant.closed",
    )
    handler = create_handler(
        bootstrap=StubBootstrap(),
        factory=StubAgentSessionFactory(),
        registry=ConnectionRegistry(max_connections=2, max_connections_per_principal=1),
        outbound_queue_capacity=8,
        telemetry_factory=telemetry_factory,
    )

    await asyncio.wait_for(handler(connection), timeout=1.0)

    assert connection.close_codes == [INTERNAL_ERROR_CLOSE_CODE]
    assert telemetry_factory.created[0].values("end_connection") == ["runtime_failed"]
