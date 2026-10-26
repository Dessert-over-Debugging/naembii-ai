"""애플리케이션 조합을 통한 요리비서 연결과 상태 엔드포인트를 확인합니다."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import NoReturn

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from naembii_ai.api.app import CookingAssistantAdapters, create_app
from naembii_ai.config import (
    AgentSettings,
    AppEnvironment,
    AuthSettings,
    BackendSettings,
    RealtimeSettings,
    Settings,
)
from naembii_ai.modules.cooking_assistant.api.v1.contract import (
    COOKING_ASSISTANT_WEBSOCKET_PATH,
)
from naembii_ai.modules.cooking_assistant.application.connection_lifecycle import (
    AUTH_OR_PROTOCOL_CLOSE_CODE,
    INTERNAL_ERROR_CLOSE_CODE,
    MESSAGE_TOO_BIG_CLOSE_CODE,
    NORMAL_CLOSE_CODE,
    OVER_CAPACITY_CLOSE_CODE,
)
from naembii_ai.modules.cooking_assistant.application.ports import (
    AgentOutput,
    AgentSessionError,
    ClientCommandExecutor,
    SessionBootstrapError,
    TokenVerificationError,
)
from naembii_ai.modules.cooking_assistant.application.registry import (
    ConnectionRegistry,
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

WEBSOCKET_PATH = COOKING_ASSISTANT_WEBSOCKET_PATH
AUTHORIZATION_HEADERS = {"Authorization": "present"}
COOKING_SESSION_ID = "01926abc-1234-7890-abcd-123456789001"


def test_ecs_startup_reports_idle_and_protects_before_accepting_a_connection() -> None:
    states: list[bool] = []
    counts: list[int] = []

    async def protection(enabled: bool) -> None:
        states.append(enabled)

    adapters, _, _, _ = create_adapters()
    app = create_app(
        create_settings(),
        adapters,
        connection_protection=protection,
        connection_metrics=counts.append,
    )
    with TestClient(app) as client:
        assert client.get("/readyz").status_code == 200
        assert counts == [0]
        assert states == [False]
        with client.websocket_connect(WEBSOCKET_PATH, headers=AUTHORIZATION_HEADERS) as websocket:
            websocket.send_json(session_attach_event())
            assert websocket.receive_json()["type"] == "session.attached"
            assert states == [False, True]
            websocket.send_json(assistant_close_event())
            while websocket.receive_json()["type"] != "assistant.closed":
                pass


def test_ecs_protection_misconfiguration_prevents_startup() -> None:
    async def protection(enabled: bool) -> None:
        raise RuntimeError("protection unavailable")

    adapters, _, _, _ = create_adapters()
    app = create_app(create_settings(), adapters, connection_protection=protection)
    with pytest.raises(RuntimeError, match="protection unavailable"), TestClient(app):
        pass


class StubTokenVerifier:
    """인증 헤더 본문을 보관하지 않고 고정 주체를 반환합니다."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    async def verify(self, authorization_header: str) -> VerifiedPrincipal:
        del authorization_header
        self.calls += 1
        if self.fail:
            raise TokenVerificationError
        return VerifiedPrincipal(user_id="verified-principal")


class StubSessionBootstrap:
    """Backend 호출 인자만 기록하고 고정 문맥을 반환합니다."""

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
        # 실제 Backend처럼 요청받은 세션 ID를 그대로 문맥에 실어 돌려줍니다.
        return create_bootstrap_context(cooking_session_id=cooking_session_id)


class StubAgentSession:
    """에이전트 세션 정리 횟수와 입력 전달을 기록합니다."""

    def __init__(self) -> None:
        self.close_calls = 0
        self.sent_audio: list[bytes] = []
        self.activity_signals: list[str] = []
        self.context_updates: list[ClientCookingContext] = []

    async def outputs(self) -> AsyncIterator[AgentOutput]:
        # 통합 흐름 테스트에서는 출력을 방출하지 않고 즉시 스트림을 끝냅니다.
        return
        yield  # 이 함수가 async generator가 되기 위한 도달 불가 지점입니다.

    def send_audio_chunk(self, data: bytes) -> None:
        self.sent_audio.append(data)

    def update_client_context(self, context: ClientCookingContext) -> None:
        self.context_updates.append(context)

    def start_user_activity(self) -> None:
        self.activity_signals.append("start")

    def end_user_activity(self) -> None:
        self.activity_signals.append("end")

    async def wait_for_failure(self) -> NoReturn:
        # 통합 흐름 테스트에서는 Provider 실패를 재현하지 않습니다.
        await asyncio.Event().wait()
        raise AssertionError("도달할 수 없는 실패 경로입니다.")

    async def close(self) -> None:
        self.close_calls += 1


class StubAgentSessionFactory:
    """프롬프트 문맥을 기록하고 연결별 세션을 반환합니다."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.principals: list[VerifiedPrincipal] = []
        self.prompt_contexts: list[PromptContext] = []
        self.sessions: list[StubAgentSession] = []

    async def start(
        self,
        *,
        principal: VerifiedPrincipal,
        prompt_context: PromptContext,
        client_commands: ClientCommandExecutor,
    ) -> StubAgentSession:
        self.principals.append(principal)
        self.prompt_contexts.append(prompt_context)
        if self.fail:
            raise AgentSessionError
        session = StubAgentSession()
        self.sessions.append(session)
        return session


def create_settings(
    *,
    environment: AppEnvironment = AppEnvironment.TEST,
    attach_timeout_seconds: float = 1.0,
    shutdown_grace_seconds: float = 1.0,
    max_text_frame_bytes: int = 1024,
    max_binary_frame_bytes: int = 1024,
    max_connections: int = 4,
    max_connections_per_principal: int = 1,
) -> Settings:
    """외부 연결이 필요 없는 완전한 테스트 설정을 만듭니다."""
    return Settings(
        environment=environment,
        auth=AuthSettings(jwt_secret="unused-test-value-0123456789abcdef"),
        backend=BackendSettings(
            base_url="https://backend.example.test",
            service_credential="unused-test-value",
            connect_timeout_seconds=1.0,
            request_timeout_seconds=1.0,
        ),
        realtime=RealtimeSettings(
            attach_timeout_seconds=attach_timeout_seconds,
            shutdown_grace_seconds=shutdown_grace_seconds,
            max_text_frame_bytes=max_text_frame_bytes,
            max_binary_frame_bytes=max_binary_frame_bytes,
            max_utterance_bytes=1024,
            inbound_queue_capacity=2,
            outbound_queue_capacity=2,
            max_connections=max_connections,
            max_connections_per_principal=max_connections_per_principal,
            client_command_timeout_seconds=1.0,
            max_pending_client_commands=4,
        ),
        agent=AgentSettings(model="gemini-3.1-flash-live-test"),
    )


def create_bootstrap_context(
    cooking_session_id: str = COOKING_SESSION_ID,
) -> BootstrapContext:
    """Swagger bootstrap 응답과 같은 최소 문맥을 만듭니다."""
    return BootstrapContext(
        session=BootstrapSession(
            cooking_session_id=cooking_session_id,
            recipe_id="recipe-a",
            status="ACTIVE",
            started_at=datetime(2026, 7, 23, tzinfo=UTC),
        ),
        recipe=RecipeContext(
            recipe_id="recipe-a",
            name="테스트 요리",
            summary="간단한 테스트 레시피",
        ),
        steps=(
            RecipeStepContext(
                step_index=0,
                instruction="첫 단계를 진행합니다.",
                video_start_ms=0,
                video_end_ms=1000,
            ),
        ),
        ingredients=(IngredientContext(name="재료", quantity_text="한 개"),),
    )


def create_adapters(
    *,
    verifier: StubTokenVerifier | None = None,
    bootstrap: StubSessionBootstrap | None = None,
    factory: StubAgentSessionFactory | None = None,
) -> tuple[
    CookingAssistantAdapters,
    StubTokenVerifier,
    StubSessionBootstrap,
    StubAgentSessionFactory,
]:
    """각 테스트가 독립적으로 소유하는 stub 어댑터를 묶습니다."""
    resolved_verifier = verifier or StubTokenVerifier()
    resolved_bootstrap = bootstrap or StubSessionBootstrap()
    resolved_factory = factory or StubAgentSessionFactory()
    return (
        CookingAssistantAdapters(
            token_verifier=resolved_verifier,
            session_bootstrap=resolved_bootstrap,
            agent_session_factory=resolved_factory,
        ),
        resolved_verifier,
        resolved_bootstrap,
        resolved_factory,
    )


def session_attach_event() -> dict[str, object]:
    """유효한 v1 세션 연결 이벤트를 반환합니다."""
    return {
        "type": "session.attach",
        "payload": {
            "cooking_session_id": COOKING_SESSION_ID,
            "client_context": {
                "current_step_index": 1,
                "video_position_ms": 250,
                "playback_state": "PAUSED",
                "timer": None,
            },
        },
    }


def assistant_close_event(reason: str = "user_closed") -> dict[str, object]:
    """정상 종료 v1 이벤트를 반환합니다."""
    return {
        "type": "assistant.close",
        "payload": {"reason": reason},
    }


def test_happy_attach_sends_events_in_order_and_echoes_close_reason() -> None:
    adapters, _, bootstrap, factory = create_adapters()
    app = create_app(create_settings(), adapters)

    with (
        TestClient(app) as client,
        client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ) as websocket,
    ):
        websocket.send_json(session_attach_event())

        assert websocket.receive_json() == {
            "type": "session.attached",
            "payload": {"accepting_audio": False},
        }
        assert websocket.receive_json() == {
            "type": "assistant.ready",
            "payload": {"accepting_audio": True},
        }

        websocket.send_json(assistant_close_event("cooking_completed"))
        assert websocket.receive_json() == {
            "type": "assistant.closed",
            "payload": {"reason": "cooking_completed"},
        }
        with pytest.raises(WebSocketDisconnect) as closed:
            websocket.receive_json()

    assert closed.value.code == NORMAL_CLOSE_CODE
    assert bootstrap.calls[0][0] == COOKING_SESSION_ID
    assert bootstrap.calls[0][1] == "verified-principal"
    assert len(factory.prompt_contexts) == 1
    assert factory.sessions[0].close_calls == 1


def test_numeric_string_session_id_attach_completes_full_round_trip() -> None:
    # 회귀: Backend PK가 Long으로 바뀌어 세션 ID가 "606" 같은 숫자 문자열이어도
    # attach → bootstrap → session.attached → 정상 종료까지 통과해야 합니다.
    adapters, _, bootstrap, factory = create_adapters()
    app = create_app(create_settings(), adapters)

    attach_event = session_attach_event()
    payload = attach_event["payload"]
    assert isinstance(payload, dict)
    payload["cooking_session_id"] = "606"

    with (
        TestClient(app) as client,
        client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ) as websocket,
    ):
        websocket.send_json(attach_event)

        assert websocket.receive_json() == {
            "type": "session.attached",
            "payload": {"accepting_audio": False},
        }
        assert websocket.receive_json() == {
            "type": "assistant.ready",
            "payload": {"accepting_audio": True},
        }

        websocket.send_json(assistant_close_event())
        assert websocket.receive_json() == {
            "type": "assistant.closed",
            "payload": {"reason": "user_closed"},
        }
        with pytest.raises(WebSocketDisconnect) as closed:
            websocket.receive_json()

    assert closed.value.code == NORMAL_CLOSE_CODE
    assert bootstrap.calls[0][0] == "606"
    assert len(factory.prompt_contexts) == 1
    assert factory.prompt_contexts[0].bootstrap_context.session.cooking_session_id == "606"


def test_binary_audio_before_attach_closes_with_protocol_code() -> None:
    adapters, _, _, factory = create_adapters()
    app = create_app(create_settings(), adapters)

    with (
        TestClient(app) as client,
        client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ) as websocket,
    ):
        websocket.send_bytes(bytes(2))
        with pytest.raises(WebSocketDisconnect) as closed:
            websocket.receive_json()

    assert closed.value.code == AUTH_OR_PROTOCOL_CLOSE_CODE
    assert factory.prompt_contexts == []


def test_oversized_text_frame_closes_before_bootstrap_side_effects() -> None:
    adapters, verifier, bootstrap, factory = create_adapters()
    app = create_app(
        create_settings(max_text_frame_bytes=4),
        adapters,
    )

    with (
        TestClient(app) as client,
        client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ) as websocket,
    ):
        websocket.send_text("가나")
        with pytest.raises(WebSocketDisconnect) as closed:
            websocket.receive_json()

    assert closed.value.code == MESSAGE_TOO_BIG_CLOSE_CODE
    assert verifier.calls == 1
    assert bootstrap.calls == []
    assert factory.prompt_contexts == []


def test_oversized_binary_frame_in_ready_closes_with_message_too_big() -> None:
    adapters, _, _, factory = create_adapters()
    app = create_app(
        create_settings(max_binary_frame_bytes=2),
        adapters,
    )

    with (
        TestClient(app) as client,
        client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ) as websocket,
    ):
        websocket.send_json(session_attach_event())
        assert websocket.receive_json()["type"] == "session.attached"
        assert websocket.receive_json()["type"] == "assistant.ready"

        websocket.send_bytes(b"\x00\x01\x02")
        with pytest.raises(WebSocketDisconnect) as closed:
            websocket.receive_json()

    assert closed.value.code == MESSAGE_TOO_BIG_CLOSE_CODE
    assert factory.sessions[0].close_calls == 1


def test_binary_frame_exactly_at_limit_is_accepted() -> None:
    adapters, _, _, _ = create_adapters()
    app = create_app(
        create_settings(max_binary_frame_bytes=2),
        adapters,
    )

    with (
        TestClient(app) as client,
        client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ) as websocket,
    ):
        websocket.send_json(session_attach_event())
        assert websocket.receive_json()["type"] == "session.attached"
        assert websocket.receive_json()["type"] == "assistant.ready"

        websocket.send_json(
            {
                "type": "input_audio.started",
                "payload": {
                    "client_context": {
                        "current_step_index": 1,
                        "video_position_ms": 250,
                        "playback_state": "PAUSED",
                        "timer": None,
                    }
                },
            }
        )
        websocket.send_bytes(b"\x00\x01")
        websocket.send_json({"type": "input_audio.ended", "payload": {}})
        websocket.send_json(assistant_close_event())
        assert websocket.receive_json()["type"] == "assistant.closed"
        with pytest.raises(WebSocketDisconnect) as closed:
            websocket.receive_json()

    assert closed.value.code == NORMAL_CLOSE_CODE


def test_missing_and_invalid_authorization_are_rejected_before_accept() -> None:
    valid_adapters, valid_verifier, _, _ = create_adapters()
    valid_app = create_app(create_settings(), valid_adapters)

    with (
        TestClient(valid_app) as client,
        pytest.raises(WebSocketDisconnect) as missing,
        client.websocket_connect(WEBSOCKET_PATH),
    ):
        pass

    assert missing.value.code == AUTH_OR_PROTOCOL_CLOSE_CODE
    assert valid_verifier.calls == 0

    invalid_verifier = StubTokenVerifier(fail=True)
    invalid_adapters, _, _, _ = create_adapters(verifier=invalid_verifier)
    invalid_app = create_app(create_settings(), invalid_adapters)

    with (
        TestClient(invalid_app) as client,
        pytest.raises(WebSocketDisconnect) as invalid,
        client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ),
    ):
        pass

    assert invalid.value.code == AUTH_OR_PROTOCOL_CLOSE_CODE
    assert invalid_verifier.calls == 1


def test_bootstrap_failure_closes_and_never_starts_agent() -> None:
    bootstrap = StubSessionBootstrap(fail=True)
    adapters, _, _, factory = create_adapters(bootstrap=bootstrap)
    app = create_app(create_settings(), adapters)

    with (
        TestClient(app) as client,
        client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ) as websocket,
    ):
        websocket.send_json(session_attach_event())
        with pytest.raises(WebSocketDisconnect) as closed:
            websocket.receive_json()

    registry = app.state.cooking_assistant_connection_registry
    assert isinstance(registry, ConnectionRegistry)
    assert closed.value.code == INTERNAL_ERROR_CLOSE_CODE
    assert bootstrap.calls[0][1] == "verified-principal"
    assert factory.prompt_contexts == []
    assert registry.active_count == 0


def test_attach_timeout_closes_connection() -> None:
    adapters, _, _, factory = create_adapters()
    app = create_app(
        create_settings(attach_timeout_seconds=0.01),
        adapters,
    )

    with (
        TestClient(app) as client,
        client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ) as websocket,
        pytest.raises(WebSocketDisconnect) as closed,
    ):
        websocket.receive_json()

    assert closed.value.code == AUTH_OR_PROTOCOL_CLOSE_CODE
    assert factory.prompt_contexts == []


def test_principal_limit_rejects_second_connection_and_releases_slot() -> None:
    adapters, _, _, factory = create_adapters()
    app = create_app(
        create_settings(
            max_connections=2,
            max_connections_per_principal=1,
        ),
        adapters,
    )

    with TestClient(app) as client:
        with client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ) as first:
            first.send_json(session_attach_event())
            assert first.receive_json()["type"] == "session.attached"
            assert first.receive_json()["type"] == "assistant.ready"

            with (
                pytest.raises(WebSocketDisconnect) as rejected,
                client.websocket_connect(
                    WEBSOCKET_PATH,
                    headers=AUTHORIZATION_HEADERS,
                ),
            ):
                pass
            assert rejected.value.code == OVER_CAPACITY_CLOSE_CODE

            first.send_json(assistant_close_event())
            assert first.receive_json() == {
                "type": "assistant.closed",
                "payload": {"reason": "user_closed"},
            }
            with pytest.raises(WebSocketDisconnect) as first_closed:
                first.receive_json()
            assert first_closed.value.code == NORMAL_CLOSE_CODE

        with client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ) as later:
            later.send_json(session_attach_event())
            assert later.receive_json()["type"] == "session.attached"
            assert later.receive_json()["type"] == "assistant.ready"
            later.send_json(assistant_close_event())
            assert later.receive_json()["type"] == "assistant.closed"
            with pytest.raises(WebSocketDisconnect) as later_closed:
                later.receive_json()
            assert later_closed.value.code == NORMAL_CLOSE_CODE

    assert len(factory.sessions) == 2
    assert all(session.close_calls == 1 for session in factory.sessions)


def test_agent_factory_failure_releases_registry_slot() -> None:
    factory = StubAgentSessionFactory(fail=True)
    adapters, _, _, _ = create_adapters(factory=factory)
    app = create_app(create_settings(), adapters)

    with (
        TestClient(app) as client,
        client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ) as websocket,
    ):
        websocket.send_json(session_attach_event())
        assert websocket.receive_json() == {
            "type": "session.attached",
            "payload": {"accepting_audio": False},
        }
        with pytest.raises(WebSocketDisconnect) as closed:
            websocket.receive_json()

    registry = app.state.cooking_assistant_connection_registry
    assert isinstance(registry, ConnectionRegistry)
    assert closed.value.code == INTERNAL_ERROR_CLOSE_CODE
    assert registry.active_count == 0


def test_client_disconnect_releases_slot_and_closes_agent_session() -> None:
    adapters, _, _, factory = create_adapters()
    app = create_app(create_settings(), adapters)

    with (
        TestClient(app) as client,
        client.websocket_connect(
            WEBSOCKET_PATH,
            headers=AUTHORIZATION_HEADERS,
        ) as websocket,
    ):
        websocket.send_json(session_attach_event())
        assert websocket.receive_json()["type"] == "session.attached"
        assert websocket.receive_json()["type"] == "assistant.ready"
        # 종료 이벤트 없이 컨텍스트를 벗어나 클라이언트 단절을 재현합니다.

    # lifespan 종료의 drain이 수명주기 정리 완료를 보장합니다.
    registry = app.state.cooking_assistant_connection_registry
    assert isinstance(registry, ConnectionRegistry)
    assert registry.active_count == 0
    assert factory.sessions[0].close_calls == 1


def test_shutdown_hooks_run_after_lifespan_and_failures_are_contained() -> None:
    adapters, _, _, _ = create_adapters()
    calls: list[str] = []

    async def failing_hook() -> None:
        calls.append("failing")
        raise RuntimeError("hook cleanup failed")

    async def closing_hook() -> None:
        calls.append("closing")

    app = create_app(
        create_settings(),
        adapters,
        shutdown_hooks=(failing_hook, closing_hook),
    )

    with TestClient(app):
        assert calls == []

    # 실패한 훅이 뒤따르는 훅 실행을 막지 않아야 합니다.
    assert calls == ["failing", "closing"]


def test_hanging_shutdown_hook_is_cut_off_after_grace_period() -> None:
    adapters, _, _, _ = create_adapters()
    calls: list[str] = []

    async def hanging_hook() -> None:
        calls.append("hanging")
        await asyncio.Event().wait()

    async def closing_hook() -> None:
        calls.append("closing")

    app = create_app(
        create_settings(shutdown_grace_seconds=0.05),
        adapters,
        shutdown_hooks=(hanging_hook, closing_hook),
    )

    with TestClient(app):
        pass

    # 멈춘 훅이 남은 정리와 프로세스 종료를 막지 않아야 합니다.
    assert calls == ["hanging", "closing"]


def test_health_and_readiness_are_available_with_adapters() -> None:
    adapters, _, _, _ = create_adapters()
    app = create_app(create_settings(), adapters)

    with TestClient(app) as client:
        health_response = client.get("/healthz")
        readiness_response = client.get("/readyz")

    assert health_response.status_code == 200
    assert health_response.json() == {"status": "ok"}
    assert readiness_response.status_code == 200
    assert readiness_response.json() == {"status": "ready"}
    assert str(app.url_path_for("cooking_assistant_realtime_v1")) == (
        COOKING_ASSISTANT_WEBSOCKET_PATH
    )


def test_http_api_docs_describe_health_endpoints_outside_production() -> None:
    adapters, _, _, _ = create_adapters()
    app = create_app(create_settings(environment=AppEnvironment.DEVELOPMENT), adapters)

    with TestClient(app) as client:
        docs_response = client.get("/docs")
        redoc_response = client.get("/redoc")
        openapi_response = client.get("/openapi.json")

    assert docs_response.status_code == 200
    assert redoc_response.status_code == 200
    assert openapi_response.status_code == 200
    assert set(openapi_response.json()["paths"]) == {"/healthz", "/readyz"}


def test_production_hides_http_docs_without_hiding_health_endpoints() -> None:
    adapters, _, _, _ = create_adapters()
    app = create_app(create_settings(environment=AppEnvironment.PRODUCTION), adapters)

    with TestClient(app) as client:
        docs_statuses = [
            client.get(path).status_code for path in ("/docs", "/redoc", "/openapi.json")
        ]
        health_response = client.get("/healthz")
        readiness_response = client.get("/readyz")

    assert docs_statuses == [404, 404, 404]
    assert health_response.status_code == 200
    assert health_response.json() == {"status": "ok"}
    assert readiness_response.status_code == 200
    assert readiness_response.json() == {"status": "ready"}
    assert str(app.url_path_for("cooking_assistant_realtime_v1")) == (
        COOKING_ASSISTANT_WEBSOCKET_PATH
    )
