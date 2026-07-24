"""요리비서 연결 수명주기의 포트 호출과 정리를 확인합니다."""

import asyncio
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
    SessionAttachEvent,
    SessionAttachPayload,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.server_events import (
    AssistantReadyEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.shared import (
    AssistantClosePayload,
    ClientContext,
)
from naembii_ai.modules.cooking_assistant.application.connection_lifecycle import (
    INTERNAL_ERROR_CLOSE_CODE,
    ConnectionLifecycleHandler,
)
from naembii_ai.modules.cooking_assistant.application.ports import (
    AgentSessionError,
    AgentSessionStreamError,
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
        self._blocked = asyncio.Event()
        self._blocked_event_type = blocked_event_type
        self.release_send = asyncio.Event()
        self.send_started = asyncio.Event()
        self.ready = asyncio.Event()
        self.accepted = False
        self.sent_events: list[ServerTextEvent] = []
        self.close_codes: list[int] = []

    @property
    def authorization_header(self) -> str:
        return "present"

    async def accept(self) -> None:
        self.accepted = True

    async def receive(self) -> ClientTextEvent | ClientAudioChunk:
        if self._events:
            return self._events.pop(0)
        await self._blocked.wait()
        raise AssertionError("도달할 수 없는 수신 경로입니다.")

    async def send_event(self, event: ServerTextEvent) -> None:
        if event.type == self._blocked_event_type:
            self.send_started.set()
            await self.release_send.wait()
        self.sent_events.append(event)
        if isinstance(event, AssistantReadyEvent):
            self.ready.set()

    async def send_audio(self, chunk: AssistantAudioChunk) -> None:
        del chunk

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
    """종료 호출 횟수를 기록하고 실패 신호를 재현합니다."""

    def __init__(self) -> None:
        self.close_calls = 0
        self._failure_event = asyncio.Event()
        self._failure: AgentSessionError | None = None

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


class StubAgentSessionFactory:
    """시작 호출을 기록하고 연결별 stub 세션을 만듭니다."""

    def __init__(
        self,
        *,
        fail: bool = False,
        failure: Exception | None = None,
    ) -> None:
        self.fail = fail
        self.failure = failure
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
        session = StubAgentSession()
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
) -> ConnectionLifecycleHandler:
    """작은 운영 제한으로 연결 처리기를 구성합니다."""
    return ConnectionLifecycleHandler(
        settings=RealtimeSettings(
            attach_timeout_seconds=1.0,
            shutdown_grace_seconds=1.0,
            max_text_frame_bytes=1024,
            max_binary_frame_bytes=1024,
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
