"""ADK 에이전트 세션 어댑터의 시작·정리·오류 변환을 확인합니다."""

import asyncio
import json
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

import pytest
from google.adk.agents import LiveRequestQueue
from google.adk.agents.run_config import RunConfig
from google.adk.models.gemini_llm_connection import GeminiLlmConnection
from google.adk.telemetry import ContentCapturingMode
from google.adk.tools.base_tool import BaseTool
from google.genai import errors as genai_errors
from google.genai import types

from naembii_ai.config import AgentSettings, AppEnvironment, ObservabilitySettings
from naembii_ai.core.logging import configure_logging
from naembii_ai.modules.cooking_assistant.adapters.adk_agent_session import (
    AdkAgentSessionFactory,
    AdkRuntimeBundle,
    supports_realtime_text_context,
)
from naembii_ai.modules.cooking_assistant.agent import render_client_context_update
from naembii_ai.modules.cooking_assistant.agent.command_descriptions import (
    CLIENT_COMMAND_DESCRIPTIONS,
)
from naembii_ai.modules.cooking_assistant.api.v1.tool_catalog import (
    build_client_command_specs,
    client_command_names,
)
from naembii_ai.modules.cooking_assistant.application.ports import (
    AgentAudioChunk,
    AgentOutput,
    AgentSessionCloseError,
    AgentSessionStartError,
    AgentSessionStreamError,
    AgentTokenUsage,
    AgentTranscript,
    AgentTurnCompleted,
    AgentTurnInterrupted,
    AgentTurnStarted,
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

COOKING_SESSION_ID = "01926abc-1234-7890-abcd-123456789001"

_RunnerBehavior = Literal[
    "normal",
    "ignore_close",
    "fail_on_first_event",
    "fail_on_trigger",
    "fail_before_reading_input",
    "read_input_on_trigger",
    "never_read_input",
    "end_without_close",
    "end_after_events",
]

# events_to_emit 안에서 이 지점부터 emit_trigger를 기다리게 하는 표식입니다.
WAIT_FOR_EMIT_TRIGGER = object()


class FakeSessionService:
    """ADK 세션 생성 인자를 기록하고 필요 시 실패·지연을 재현합니다."""

    def __init__(self, *, fail: bool = False, hang: bool = False) -> None:
        self.fail = fail
        self.hang = hang
        self.entered = asyncio.Event()
        self.calls: list[dict[str, str]] = []

    async def create_session(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> object:
        self.calls.append({"app_name": app_name, "user_id": user_id, "session_id": session_id})
        self.entered.set()
        if self.hang:
            await asyncio.Event().wait()
        if self.fail:
            raise RuntimeError("session storage unavailable")
        return object()


class FakeTranscription:
    """ADK Transcription과 같은 속성 모양의 전사 조각입니다."""

    def __init__(self, text: str | None, finished: bool | None) -> None:
        self.text = text
        self.finished = finished


class FakeInlineData:
    """genai Blob과 같은 속성 모양의 오디오 조각입니다."""

    def __init__(self, mime_type: str | None, data: bytes | None) -> None:
        self.mime_type = mime_type
        self.data = data


class FakeFunctionCall:
    """content.parts[].function_call과 같은 속성 모양입니다."""

    def __init__(self, call_id: str | None, name: str = "player.play") -> None:
        self.id = call_id
        self.name = name


class FakePart:
    """content.parts 항목과 같은 속성 모양입니다."""

    def __init__(
        self,
        inline_data: FakeInlineData | None = None,
        function_call: FakeFunctionCall | None = None,
    ) -> None:
        self.inline_data = inline_data
        self.function_call = function_call


class FakeContent:
    """event.content와 같은 속성 모양입니다."""

    def __init__(self, role: str | None, parts: list[FakePart] | None) -> None:
        self.role = role
        self.parts = parts


class FakeAdkEvent:
    """전사·오디오·턴 속성만 있는 최소 run_live 이벤트 모양입니다."""

    def __init__(
        self,
        *,
        input_transcription: FakeTranscription | None = None,
        output_transcription: FakeTranscription | None = None,
        content: FakeContent | None = None,
        turn_complete: bool | None = None,
        interrupted: bool | None = None,
        usage_metadata: object | None = None,
    ) -> None:
        self.input_transcription = input_transcription
        self.output_transcription = output_transcription
        self.content = content
        self.turn_complete = turn_complete
        self.interrupted = interrupted
        self.usage_metadata = usage_metadata


class FakeModalityTokenCount:
    """usage_metadata의 모달리티별 분해 항목과 같은 속성 모양입니다."""

    def __init__(self, modality: str, token_count: int) -> None:
        self.modality = modality
        self.token_count = token_count


class FakeUsageMetadata:
    """Provider가 보고하는 사용량과 같은 속성 모양입니다."""

    def __init__(
        self,
        *,
        prompt_token_count: int | None = None,
        candidates_token_count: int | None = None,
        total_token_count: int | None = None,
        prompt_tokens_details: list[FakeModalityTokenCount] | None = None,
        candidates_tokens_details: list[FakeModalityTokenCount] | None = None,
    ) -> None:
        self.prompt_token_count = prompt_token_count
        self.candidates_token_count = candidates_token_count
        self.total_token_count = total_token_count
        self.prompt_tokens_details = prompt_tokens_details
        self.candidates_tokens_details = candidates_tokens_details


def usage_event(**kwargs: object) -> FakeAdkEvent:
    """사용량만 담긴 이벤트를 만듭니다(내용도 턴 경계도 없습니다)."""
    return FakeAdkEvent(usage_metadata=FakeUsageMetadata(**kwargs))  # type: ignore[arg-type]


def audio_event(
    data: bytes = b"\x01\x02",
    mime_type: str | None = "audio/pcm;rate=24000",
) -> FakeAdkEvent:
    """계약 형식(24kHz PCM)의 모델 오디오 이벤트를 만듭니다."""
    return FakeAdkEvent(
        content=FakeContent(role="model", parts=[FakePart(FakeInlineData(mime_type, data))])
    )


def function_call_event(*call_ids: str | None) -> FakeAdkEvent:
    """모델이 UI 명령을 고른 함수 호출 이벤트를 만듭니다."""
    return FakeAdkEvent(
        content=FakeContent(
            role="model",
            parts=[FakePart(function_call=FakeFunctionCall(call_id)) for call_id in call_ids],
        )
    )


def function_response_event(call_id: str) -> FakeAdkEvent:
    """서버가 되돌려 보낸 함수 응답 이벤트(role=user)를 만듭니다."""
    return FakeAdkEvent(
        content=FakeContent(
            role="user",
            parts=[FakePart(function_call=FakeFunctionCall(call_id))],
        )
    )


class FakeLiveRunner:
    """live 큐 close 신호에 반응하는 최소 run_live 동작을 재현합니다.

    실제 ADK는 Provider live 연결이 열린 뒤에 입력 큐를 읽는 송신 루프를
    시작하므로, 이 fake도 이벤트를 내보내기 전에 입력 소비를 시작합니다.
    """

    def __init__(
        self,
        *,
        behavior: _RunnerBehavior = "normal",
        close_failure: Exception | None = None,
        close_hangs: bool = False,
        events_to_emit: list[object] | None = None,
        emit_on_trigger: bool = False,
        stream_failure: Exception | None = None,
    ) -> None:
        self.behavior = behavior
        self.close_failure = close_failure
        self.close_hangs = close_hangs
        self.events_to_emit = events_to_emit or []
        self.emit_on_trigger = emit_on_trigger
        self.stream_failure = stream_failure
        self.emit_trigger = asyncio.Event()
        self.fail_trigger = asyncio.Event()
        self.read_trigger = asyncio.Event()
        # run_live 스트림 소비가 시작됐다는 신호입니다(테스트 동기화용).
        self.stream_entered = asyncio.Event()
        self.received_requests: list[object] = []
        self.run_live_calls: list[dict[str, object]] = []
        self.close_calls = 0

    def run_live(
        self,
        *,
        user_id: str,
        session_id: str,
        live_request_queue: LiveRequestQueue,
        run_config: RunConfig,
    ):
        self.run_live_calls.append(
            {
                "user_id": user_id,
                "session_id": session_id,
                "run_config": run_config,
            }
        )
        return self._stream(live_request_queue)

    async def _stream(self, live_request_queue: LiveRequestQueue):
        self.stream_entered.set()
        # 연결 성립 전에 끝나는 실패들은 입력 큐를 아예 읽지 않습니다.
        if self.behavior == "fail_on_first_event":
            raise self.stream_failure or RuntimeError("provider connection failed")
        if self.behavior == "end_without_close":
            return
        if self.behavior == "fail_before_reading_input":
            await self.fail_trigger.wait()
            raise self.stream_failure or RuntimeError("provider connection failed")
        if self.behavior == "never_read_input":
            await asyncio.Event().wait()
        if self.behavior == "read_input_on_trigger":
            await self.read_trigger.wait()

        if self.behavior == "fail_on_trigger":
            # 연결 직후 입력을 읽기 시작했다가 그대로 멈춘 런타임을 재현합니다.
            await self._begin_reading_then_stall(live_request_queue)
            await self.fail_trigger.wait()
            raise self.stream_failure or RuntimeError("provider stream dropped")

        close_requested = asyncio.Event()
        input_task = asyncio.create_task(
            self._consume_input(live_request_queue, close_requested),
            name="fake-runner-input",
        )
        try:
            if self.events_to_emit:
                # 시작 확인 이후의 전사 도착을 재현할 때는 트리거를 기다립니다.
                if self.emit_on_trigger:
                    await self.emit_trigger.wait()
                for prepared_event in self.events_to_emit:
                    if prepared_event is WAIT_FOR_EMIT_TRIGGER:
                        await self.emit_trigger.wait()
                        continue
                    yield prepared_event
            if self.behavior == "end_after_events":
                return
            await close_requested.wait()
            if self.behavior == "ignore_close":
                await asyncio.Event().wait()
        finally:
            input_task.cancel()
            await asyncio.gather(input_task, return_exceptions=True)

    async def _consume_input(
        self,
        live_request_queue: LiveRequestQueue,
        close_requested: asyncio.Event,
    ) -> None:
        """ADK 송신 루프처럼 입력을 읽고 close 신호를 표시합니다."""
        while True:
            request = await live_request_queue.get()
            self.received_requests.append(request)
            if request.close:
                close_requested.set()
                return

    async def _begin_reading_then_stall(self, live_request_queue: LiveRequestQueue) -> None:
        """읽기를 시작해 준비 신호만 남기고, 이후 입력은 소비하지 않습니다."""
        reader = asyncio.create_task(live_request_queue.get(), name="fake-runner-stalled-read")
        ready: asyncio.Event = live_request_queue.consumer_started  # type: ignore[attr-defined]
        await asyncio.wait_for(ready.wait(), timeout=1.0)
        # 빈 큐에서 대기 중인 읽기를 취소해도 항목은 소비되지 않습니다.
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)

    async def close(self) -> None:
        self.close_calls += 1
        if self.close_hangs:
            await asyncio.Event().wait()
        if self.close_failure is not None:
            raise self.close_failure


class FakeToolContext:
    """도구 실행에 필요한 function_call_id만 노출하는 최소 문맥입니다."""

    def __init__(self, function_call_id: str | None) -> None:
        self.function_call_id = function_call_id


class RecordingClientCommands:
    """도구 호출 관측과 실행 요청을 기록하는 연결별 브리지 스텁입니다."""

    def __init__(self, *, outcome: Mapping[str, Any] | None = None) -> None:
        self.observed: list[list[str]] = []
        self.executed: list[tuple[str | None, str, Mapping[str, Any]]] = []
        self._outcome = outcome or {"status": "SUCCEEDED", "error_code": None}

    def observe_pending_calls(self, call_ids: Sequence[str]) -> None:
        self.observed.append(list(call_ids))

    async def execute(
        self,
        *,
        call_id: str | None,
        name: str,
        arguments: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        self.executed.append((call_id, name, arguments))
        return self._outcome


class FakeRuntimeBuilder:
    """조립 인자를 기록하고 고정된 fake 런타임 묶음을 반환합니다."""

    def __init__(
        self,
        *,
        runner: FakeLiveRunner | None = None,
        session_service: FakeSessionService | None = None,
        fail: bool = False,
    ) -> None:
        self.fail = fail
        self.runner = runner or FakeLiveRunner()
        self.session_service = session_service or FakeSessionService()
        self.instructions: list[str] = []
        self.settings: list[AgentSettings] = []
        self.tools: list[list[BaseTool]] = []

    def __call__(
        self,
        *,
        instruction: str,
        settings: AgentSettings,
        tools: Sequence[BaseTool],
    ) -> AdkRuntimeBundle:
        self.instructions.append(instruction)
        self.settings.append(settings)
        self.tools.append(list(tools))
        if self.fail:
            raise RuntimeError("agent construction failed")
        return AdkRuntimeBundle(
            runner=self.runner,
            session_service=self.session_service,
        )


def create_agent_settings(
    *,
    model: str = "gemini-3.1-flash-live-test",
    voice_name: str | None = "Aoede",
    session_resumption_enabled: bool = True,
    context_window_compression_enabled: bool = True,
    close_timeout_seconds: float = 1.0,
    live_output_queue_capacity: int = 8,
    live_input_queue_capacity: int = 8,
    upstream_ready_timeout_seconds: float = 1.0,
    transcript_guard_enabled: bool = True,
) -> AgentSettings:
    return AgentSettings(
        model=model,
        voice_name=voice_name,
        session_resumption_enabled=session_resumption_enabled,
        context_window_compression_enabled=context_window_compression_enabled,
        close_timeout_seconds=close_timeout_seconds,
        live_output_queue_capacity=live_output_queue_capacity,
        live_input_queue_capacity=live_input_queue_capacity,
        upstream_ready_timeout_seconds=upstream_ready_timeout_seconds,
        transcript_guard_enabled=transcript_guard_enabled,
    )


def create_factory(
    settings: AgentSettings | None = None,
    *,
    runtime_builder: FakeRuntimeBuilder,
    identity_pseudonymizer: Callable[[str], str] | None = None,
) -> AdkAgentSessionFactory:
    """공개 오디오 계약 값이 주입된 팩토리를 만듭니다."""
    return AdkAgentSessionFactory(
        settings or create_agent_settings(),
        input_audio_mime_type="audio/pcm;rate=16000",
        output_audio_sample_rate_hz=24_000,
        runtime_builder=runtime_builder,
        identity_pseudonymizer=identity_pseudonymizer,
    )


async def collect_outputs(session: object, count: int) -> list[AgentOutput]:
    """세션 출력 스트림에서 정해진 개수만큼 순서대로 수집합니다."""
    collected: list[AgentOutput] = []
    async for output in session.outputs():  # type: ignore[attr-defined]
        collected.append(output)
        if len(collected) == count:
            break
    return collected


def create_prompt_context() -> PromptContext:
    return PromptContext(
        bootstrap_context=BootstrapContext(
            session=BootstrapSession(
                cooking_session_id=COOKING_SESSION_ID,
                recipe_id="recipe-a",
                status="ACTIVE",
                started_at=datetime(2026, 7, 24, tzinfo=UTC),
            ),
            recipe=RecipeContext(recipe_id="recipe-a", name="김치찌개", summary=None),
            steps=(
                RecipeStepContext(step_index=0, instruction="김치를 썹니다.", video_end_ms=90_000),
            ),
            ingredients=(IngredientContext(name="김치"),),
        ),
        initial_client_context=ClientCookingContext(
            current_step_index=0,
            video_position_ms=0,
            playback_state="PLAYING",
            timer=None,
        ),
    )


def create_client_context(*, current_step_index: int = 0) -> ClientCookingContext:
    return ClientCookingContext(
        current_step_index=current_step_index,
        video_position_ms=0,
        playback_state="PLAYING",
        timer=None,
    )


def create_principal() -> VerifiedPrincipal:
    return VerifiedPrincipal(user_id="verified-user")


async def test_start_creates_isolated_session_with_trusted_identity() -> None:
    builder = FakeRuntimeBuilder()
    factory = create_factory(runtime_builder=builder)

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    await session.close()

    assert builder.session_service.calls == [
        {
            "app_name": "cooking_assistant",
            "user_id": "verified-user",
            "session_id": COOKING_SESSION_ID,
        }
    ]
    run_live_call = builder.runner.run_live_calls[0]
    assert run_live_call["user_id"] == "verified-user"
    assert run_live_call["session_id"] == COOKING_SESSION_ID


async def test_start_assembles_instruction_from_prompt_context() -> None:
    builder = FakeRuntimeBuilder()
    factory = create_factory(runtime_builder=builder)

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    await session.close()

    assert "김치찌개" in builder.instructions[0]
    assert "1단계: 김치를 썹니다." in builder.instructions[0]


async def test_run_config_enforces_contracted_realtime_behavior() -> None:
    builder = FakeRuntimeBuilder()
    factory = create_factory(runtime_builder=builder)

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    await session.close()

    run_config = builder.runner.run_live_calls[0]["run_config"]
    assert isinstance(run_config, RunConfig)
    assert run_config.response_modalities == [types.Modality.AUDIO]
    assert run_config.speech_config is not None
    assert run_config.speech_config.language_code == "ko-KR"
    voice_config = run_config.speech_config.voice_config
    assert voice_config is not None
    assert voice_config.prebuilt_voice_config is not None
    assert voice_config.prebuilt_voice_config.voice_name == "Aoede"
    # 계약상 클라이언트 VAD를 사용하므로 Provider 자동 감지는 꺼져야 합니다.
    assert run_config.realtime_input_config is not None
    detection = run_config.realtime_input_config.automatic_activity_detection
    assert detection is not None
    assert detection.disabled is True
    assert run_config.session_resumption is not None
    assert run_config.context_window_compression is not None


async def test_run_config_honors_disabled_optional_features() -> None:
    builder = FakeRuntimeBuilder()
    factory = create_factory(
        create_agent_settings(
            voice_name=None,
            session_resumption_enabled=False,
            context_window_compression_enabled=False,
        ),
        runtime_builder=builder,
    )

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    await session.close()

    run_config = builder.runner.run_live_calls[0]["run_config"]
    assert isinstance(run_config, RunConfig)
    assert run_config.speech_config is not None
    assert run_config.speech_config.voice_config is None
    assert run_config.session_resumption is None
    assert run_config.context_window_compression is None


async def test_builder_failure_raises_typed_start_error() -> None:
    builder = FakeRuntimeBuilder(fail=True)
    factory = create_factory(runtime_builder=builder)

    with pytest.raises(AgentSessionStartError):
        await factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
            client_commands=RecordingClientCommands(),
        )


async def test_session_creation_failure_raises_typed_start_error() -> None:
    builder = FakeRuntimeBuilder(session_service=FakeSessionService(fail=True))
    factory = create_factory(runtime_builder=builder)

    with pytest.raises(AgentSessionStartError):
        await factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
            client_commands=RecordingClientCommands(),
        )

    assert builder.runner.run_live_calls == []
    # 시작에 실패한 연결의 Runner 자원은 즉시 정리되어야 합니다.
    assert builder.runner.close_calls == 1


async def test_cancelled_start_during_session_creation_cleans_runner() -> None:
    service = FakeSessionService(hang=True)
    builder = FakeRuntimeBuilder(session_service=service)
    factory = create_factory(runtime_builder=builder)

    start_task = asyncio.create_task(
        factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
            client_commands=RecordingClientCommands(),
        )
    )
    await asyncio.wait_for(service.entered.wait(), timeout=1.0)
    start_task.cancel()
    await asyncio.gather(start_task, return_exceptions=True)

    # 취소로 중단된 시작 경로도 이미 만든 Runner를 정리해야 합니다.
    assert builder.runner.close_calls == 1


async def test_immediate_stream_failure_is_promoted_to_start_error() -> None:
    builder = FakeRuntimeBuilder(runner=FakeLiveRunner(behavior="fail_on_first_event"))
    factory = create_factory(runtime_builder=builder)

    with pytest.raises(AgentSessionStartError):
        await factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
            client_commands=RecordingClientCommands(),
        )

    assert builder.runner.close_calls == 1


async def test_start_waits_until_runtime_begins_reading_input() -> None:
    # assistant.ready는 업스트림이 사용자 오디오를 받을 수 있게 된 뒤에 나가야
    # 하므로, 런타임이 입력 큐를 읽기 시작할 때까지 start가 끝나지 않습니다.
    runner = FakeLiveRunner(behavior="read_input_on_trigger")
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)

    start_task = asyncio.create_task(
        factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
            client_commands=RecordingClientCommands(),
        )
    )
    # 스트림 소비까지 진행됐지만 아직 입력을 읽지 않은 지점에서 확인합니다.
    await asyncio.wait_for(runner.stream_entered.wait(), timeout=1.0)
    assert start_task.done() is False

    runner.read_trigger.set()
    session = await asyncio.wait_for(start_task, timeout=1.0)

    await session.close()


async def test_start_times_out_when_runtime_never_reads_input() -> None:
    runner = FakeLiveRunner(behavior="never_read_input")
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(
        # 멈춘 스트림은 취소로 회수되므로 정리 제한도 함께 짧게 둡니다.
        create_agent_settings(close_timeout_seconds=0.05, upstream_ready_timeout_seconds=0.05),
        runtime_builder=builder,
    )

    with pytest.raises(AgentSessionStartError):
        await asyncio.wait_for(
            factory.start(
                principal=create_principal(),
                prompt_context=create_prompt_context(),
                client_commands=RecordingClientCommands(),
            ),
            timeout=1.0,
        )

    # 준비되지 않은 업스트림의 자원도 시작 실패 경로에서 정리되어야 합니다.
    assert runner.close_calls == 1


async def test_failure_while_waiting_for_readiness_is_promoted_to_start_error() -> None:
    runner = FakeLiveRunner(behavior="fail_before_reading_input")
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)

    start_task = asyncio.create_task(
        factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
            client_commands=RecordingClientCommands(),
        )
    )
    # 준비 대기에 들어간 뒤에 실패가 도착하는 순서를 명시적으로 만듭니다.
    await asyncio.wait_for(runner.stream_entered.wait(), timeout=1.0)
    runner.fail_trigger.set()

    with pytest.raises(AgentSessionStartError):
        await asyncio.wait_for(start_task, timeout=1.0)

    assert runner.close_calls == 1


async def test_close_finishes_stream_and_closes_runner_once() -> None:
    builder = FakeRuntimeBuilder()
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    await session.close()
    await session.close()

    assert builder.runner.close_calls == 1


async def test_close_cancels_stream_that_ignores_close_signal() -> None:
    builder = FakeRuntimeBuilder(runner=FakeLiveRunner(behavior="ignore_close"))
    factory = create_factory(
        create_agent_settings(close_timeout_seconds=0.05),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    await session.close()

    assert builder.runner.close_calls == 1


async def test_stream_failure_after_start_raises_from_wait_for_failure() -> None:
    runner = FakeLiveRunner(behavior="fail_on_trigger")
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    runner.fail_trigger.set()
    with pytest.raises(AgentSessionStreamError):
        await asyncio.wait_for(session.wait_for_failure(), timeout=1.0)

    await session.close()
    assert runner.close_calls == 1


async def test_provider_api_error_logs_only_numeric_code(
    capsys: pytest.CaptureFixture[str],
    isolated_logging: None,
) -> None:
    configure_logging(ObservabilitySettings(), environment=AppEnvironment.PRODUCTION)
    runner = FakeLiveRunner(
        behavior="fail_on_trigger",
        stream_failure=genai_errors.APIError(
            409,
            {"message": "sensitive provider response", "request": "private input"},
        ),
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    runner.fail_trigger.set()
    with pytest.raises(AgentSessionStreamError):
        await asyncio.wait_for(session.wait_for_failure(), timeout=1.0)
    await session.close()

    records = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    (failure_record,) = [
        record for record in records if record.get("event") == "cooking_assistant_agent_stream"
    ]
    assert failure_record["provider_error_code"] == 409
    rendered = json.dumps(failure_record)
    assert "sensitive provider response" not in rendered
    assert "private input" not in rendered


async def test_unexpected_stream_end_is_reported_as_failure() -> None:
    runner = FakeLiveRunner(behavior="end_without_close")
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(
        # 시작 승격 확인 구간을 지나 정상 시작된 뒤 끝나는 경우를 재현하기 어렵기
        # 때문에, 즉시 끝나는 스트림은 시작 실패로 승격되는 것을 확인합니다.
        create_agent_settings(),
        runtime_builder=builder,
    )

    with pytest.raises(AgentSessionStartError):
        await factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
            client_commands=RecordingClientCommands(),
        )

    assert runner.close_calls == 1


async def test_cancelled_close_caller_still_completes_cleanup() -> None:
    runner = FakeLiveRunner(behavior="ignore_close")
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(
        create_agent_settings(close_timeout_seconds=0.05),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    close_caller = asyncio.create_task(session.close())
    await asyncio.sleep(0)
    close_caller.cancel()
    await asyncio.gather(close_caller, return_exceptions=True)

    # 호출자가 취소돼도 독립 정리 작업은 끝까지 진행되어야 합니다.
    await asyncio.wait_for(session.close(), timeout=1.0)
    assert runner.close_calls == 1


async def test_input_and_output_transcriptions_stream_in_arrival_order() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            FakeAdkEvent(input_transcription=FakeTranscription("다음 단계", False)),
            FakeAdkEvent(),  # 전사 없는 이벤트는 무시됩니다.
            FakeAdkEvent(output_transcription=FakeTranscription("다음은 두부입니다.", True)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    collected = await collect_outputs(session, 2)

    assert collected[0] == AgentTranscript(source="user", text="다음 단계", finished=False)
    assert collected[1] == AgentTranscript(
        source="assistant", text="다음은 두부입니다.", finished=True
    )
    await session.close()


async def test_finished_only_transcription_is_forwarded_with_empty_text() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            FakeAdkEvent(output_transcription=FakeTranscription(None, True)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    collected = await collect_outputs(session, 1)

    assert collected == [AgentTranscript(source="assistant", text="", finished=True)]
    await session.close()


async def test_transcript_overflow_without_consumer_fails_session() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            FakeAdkEvent(input_transcription=FakeTranscription(f"조각 {index}", False))
            for index in range(3)
        ],
        emit_on_trigger=True,
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(
        create_agent_settings(live_output_queue_capacity=1),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    # 시작이 끝난 뒤 전사가 몰려오는데 소비자가 없으면
    # 무한 버퍼링 대신 실패로 종료해야 합니다.
    runner.emit_trigger.set()
    with pytest.raises(AgentSessionStreamError):
        await asyncio.wait_for(session.wait_for_failure(), timeout=1.0)

    await session.close()


async def test_hanging_runner_close_raises_typed_close_error() -> None:
    runner = FakeLiveRunner(close_hangs=True)
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(
        create_agent_settings(close_timeout_seconds=0.05),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    # 멈춘 Runner 정리가 연결 정리 경로를 무한정 붙잡으면 안 됩니다.
    with pytest.raises(AgentSessionCloseError):
        await asyncio.wait_for(session.close(), timeout=1.0)


class _CancelDuringProbeFactory(AdkAgentSessionFactory):
    """소유권 이전 직전(업스트림 준비 확인 중)의 취소를 결정적으로 재현합니다."""

    async def _await_upstream_ready(self, session: object) -> None:
        del session
        raise asyncio.CancelledError


async def test_cancelled_probe_before_ownership_transfer_cleans_up() -> None:
    runner = FakeLiveRunner()
    builder = FakeRuntimeBuilder(runner=runner)
    factory = _CancelDuringProbeFactory(
        create_agent_settings(),
        input_audio_mime_type="audio/pcm;rate=16000",
        output_audio_sample_rate_hz=24_000,
        runtime_builder=builder,
    )

    with pytest.raises(asyncio.CancelledError):
        await factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
            client_commands=RecordingClientCommands(),
        )

    # 수명주기에 세션이 넘어가기 전의 취소는 팩토리가 자원을 회수해야 합니다.
    assert runner.close_calls == 1


async def test_runner_close_failure_raises_typed_close_error() -> None:
    builder = FakeRuntimeBuilder(
        runner=FakeLiveRunner(close_failure=RuntimeError("runner cleanup failed"))
    )
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    with pytest.raises(AgentSessionCloseError):
        await session.close()


async def test_audio_turn_emits_started_chunks_and_completed_in_order() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            audio_event(data=b"\x01\x01"),
            FakeAdkEvent(output_transcription=FakeTranscription("네,", False)),
            audio_event(data=b"\x02\x02"),
            FakeAdkEvent(turn_complete=True),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    collected = await collect_outputs(session, 5)

    assert collected == [
        AgentTurnStarted(),
        AgentAudioChunk(data=b"\x01\x01"),
        AgentTranscript(source="assistant", text="네,", finished=False),
        AgentAudioChunk(data=b"\x02\x02"),
        AgentTurnCompleted(),
    ]
    await session.close()


async def test_turn_complete_without_any_output_is_ignored() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            FakeAdkEvent(turn_complete=True),  # 출력 없는 빈 턴
            FakeAdkEvent(input_transcription=FakeTranscription("안녕", False)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    collected = await collect_outputs(session, 1)

    # 빈 턴 완료는 공개 신호를 만들지 않고 다음 출력만 전달됩니다.
    assert collected == [AgentTranscript(source="user", text="안녕", finished=False)]
    await session.close()


async def test_interrupted_turn_suppresses_stale_flush_until_new_audio() -> None:
    # ADK 2.5.0 실제 순서: 중단 이벤트 → 취소된 턴의 전사 flush → 반복 중단
    # 신호 → 잔여 완료 신호. 클라이언트 발화 신호 타이밍과 무관하게 스트림
    # 순서만으로 새 턴의 첫 오디오가 억제를 풀어야 합니다.
    runner = FakeLiveRunner(
        events_to_emit=[
            audio_event(data=b"\x01\x01"),
            FakeAdkEvent(interrupted=True),
            FakeAdkEvent(output_transcription=FakeTranscription("취소된 응답", True)),
            FakeAdkEvent(interrupted=True),  # flush 뒤 반복 중단 신호
            FakeAdkEvent(turn_complete=True),
            FakeAdkEvent(input_transcription=FakeTranscription("새 질문", False)),
            audio_event(data=b"\x03\x03"),
            FakeAdkEvent(output_transcription=FakeTranscription("새 응답", False)),
            FakeAdkEvent(turn_complete=True),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    # end_user_activity 호출 없이도(늦게 도착한 중단 레이스 재현) 새 턴이 열립니다.
    collected = await collect_outputs(session, 8)
    assert collected == [
        AgentTurnStarted(),
        AgentAudioChunk(data=b"\x01\x01"),
        AgentTurnInterrupted(),
        AgentTranscript(source="user", text="새 질문", finished=False),
        AgentTurnStarted(),
        AgentAudioChunk(data=b"\x03\x03"),
        AgentTranscript(source="assistant", text="새 응답", finished=False),
        AgentTurnCompleted(),
    ]
    await session.close()


async def test_interrupted_event_discards_audio_carried_with_it() -> None:
    interrupted_with_audio = audio_event(data=b"\x09\x09")
    interrupted_with_audio.interrupted = True
    runner = FakeLiveRunner(
        events_to_emit=[
            audio_event(data=b"\x01\x01"),
            interrupted_with_audio,
            audio_event(data=b"\x02\x02"),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    # 중단 이벤트에 실려 온 취소된 오디오(\x09)는 전달되지 않고,
    # 다음 이벤트의 새 오디오는 새 턴으로 즉시 전달됩니다.
    collected = await collect_outputs(session, 5)
    assert collected == [
        AgentTurnStarted(),
        AgentAudioChunk(data=b"\x01\x01"),
        AgentTurnInterrupted(),
        AgentTurnStarted(),
        AgentAudioChunk(data=b"\x02\x02"),
    ]
    await session.close()


async def test_close_stays_bounded_with_full_queue_and_dead_consumer() -> None:
    # 큐가 가득 찬 채 소비자가 없고 스트림이 close 신호까지 무시하는 최악
    # 경로에서도, close()는 시간제한 안에 끝나야 합니다.
    runner = FakeLiveRunner(
        behavior="ignore_close",
        events_to_emit=[
            FakeAdkEvent(input_transcription=FakeTranscription("가", False)),
        ],
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(
        create_agent_settings(close_timeout_seconds=0.05, live_output_queue_capacity=1),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    await asyncio.wait_for(session.close(), timeout=1.0)
    assert builder.runner.close_calls == 1


async def test_stream_end_signal_survives_exactly_full_output_queue() -> None:
    runner = FakeLiveRunner(
        behavior="end_after_events",
        events_to_emit=[
            FakeAdkEvent(input_transcription=FakeTranscription("마지막 조각", False)),
        ],
        emit_on_trigger=True,
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(
        create_agent_settings(live_output_queue_capacity=1),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    # 출력 1개가 용량 1짜리 큐를 가득 채운 채 스트림이 끝나도,
    # 종료 신호가 유실되지 않고 outputs()가 정상 종료되어야 합니다.
    runner.emit_trigger.set()
    collected: list[AgentOutput] = []

    async def consume_until_end() -> None:
        async for output in session.outputs():
            collected.append(output)

    await asyncio.wait_for(consume_until_end(), timeout=1.0)

    assert collected == [AgentTranscript(source="user", text="마지막 조각", finished=False)]
    await session.close()


async def test_incompatible_provider_audio_format_fails_session() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[audio_event(mime_type="audio/pcm;rate=16000")],
        emit_on_trigger=True,
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    # 계약(24kHz PCM) 밖 형식은 그대로 전달하지 않고 세션 실패로 끝냅니다.
    runner.emit_trigger.set()
    with pytest.raises(AgentSessionStreamError):
        await asyncio.wait_for(session.wait_for_failure(), timeout=1.0)

    await session.close()


async def test_accumulated_final_transcript_after_deltas_is_emptied() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            FakeAdkEvent(output_transcription=FakeTranscription("다음은", False)),
            FakeAdkEvent(output_transcription=FakeTranscription(" 두부입니다.", False)),
            # ADK가 finished에 누적 전문을 다시 실어 보내는 패턴
            FakeAdkEvent(output_transcription=FakeTranscription("다음은 두부입니다.", True)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    collected = await collect_outputs(session, 3)

    # 델타를 이미 보낸 뒤의 최종 전문은 빈 완료 신호로 바뀌어 중복을 막습니다.
    assert collected == [
        AgentTranscript(source="assistant", text="다음은", finished=False),
        AgentTranscript(source="assistant", text=" 두부입니다.", finished=False),
        AgentTranscript(source="assistant", text="", finished=True),
    ]
    await session.close()


async def test_single_shot_final_transcript_keeps_its_text() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            # Gemini 3.x live처럼 델타 없이 최종본 한 번만 오는 패턴
            FakeAdkEvent(input_transcription=FakeTranscription("다음 단계 알려줘", True)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    collected = await collect_outputs(session, 1)

    assert collected == [AgentTranscript(source="user", text="다음 단계 알려줘", finished=True)]
    await session.close()


# 내부 도구 응답이 전사로 흘러나온 형태의 합성 예시입니다. 실제 사고의
# 원문은 의도적으로 어디에도 저장하지 않습니다.
_LEAKY_TRANSCRIPT_TEXT = "response:player.pause{video position ms 12345"

# 가드가 차단 전환 시점에 내보내는 빈 완료 신호입니다.
_SANITIZED_FINISHED = AgentTranscript(source="assistant", text="", finished=True, sanitized=True)


async def test_leaky_assistant_transcript_is_replaced_by_empty_sanitized_finished() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            FakeAdkEvent(output_transcription=FakeTranscription("다음은", False)),
            FakeAdkEvent(output_transcription=FakeTranscription(_LEAKY_TRANSCRIPT_TEXT, False)),
            # 차단 이후의 정상 델타도 같은 턴이므로 함께 버려져야 합니다.
            FakeAdkEvent(output_transcription=FakeTranscription(" 두부입니다.", False)),
            # 사용자 전사는 가드와 무관하게 계속 흘러야 합니다.
            FakeAdkEvent(input_transcription=FakeTranscription("잠깐만", False)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    collected = await collect_outputs(session, 3)

    assert collected == [
        AgentTranscript(source="assistant", text="다음은", finished=False),
        _SANITIZED_FINISHED,
        AgentTranscript(source="user", text="잠깐만", finished=False),
    ]
    await session.close()


async def test_provider_finished_after_a_blocked_turn_never_emits_the_raw_text() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            FakeAdkEvent(output_transcription=FakeTranscription(_LEAKY_TRANSCRIPT_TEXT, False)),
            # 차단된 델타는 전달되지 않았으므로, 이 finished를 기존 공식대로
            # 처리하면 누적 원문이 그대로 나갑니다. 가드는 이를 통째로 버려야
            # 합니다.
            FakeAdkEvent(output_transcription=FakeTranscription(_LEAKY_TRANSCRIPT_TEXT, True)),
            FakeAdkEvent(input_transcription=FakeTranscription("다음 단계", False)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    collected = await collect_outputs(session, 2)

    assert collected == [
        _SANITIZED_FINISHED,
        AgentTranscript(source="user", text="다음 단계", finished=False),
    ]
    await session.close()


async def test_leak_in_single_shot_final_transcript_is_blocked() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            # 델타 없이 최종본 한 번만 오는 패턴에서도 원문이 나가면 안 됩니다.
            FakeAdkEvent(output_transcription=FakeTranscription(_LEAKY_TRANSCRIPT_TEXT, True)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    collected = await collect_outputs(session, 1)

    assert collected == [_SANITIZED_FINISHED]
    await session.close()


async def test_transcript_guard_resets_at_turn_complete() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            audio_event(),
            FakeAdkEvent(output_transcription=FakeTranscription(_LEAKY_TRANSCRIPT_TEXT, False)),
            FakeAdkEvent(turn_complete=True),
            audio_event(),
            FakeAdkEvent(output_transcription=FakeTranscription("이제 두부를 넣으세요.", False)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    # 리셋 회귀가 생기면 마지막 전사가 영영 오지 않으므로 대기에 상한을 둡니다.
    collected = await asyncio.wait_for(collect_outputs(session, 7), timeout=1.0)

    assert collected == [
        AgentTurnStarted(),
        AgentAudioChunk(data=b"\x01\x02"),
        _SANITIZED_FINISHED,
        AgentTurnCompleted(),
        AgentTurnStarted(),
        AgentAudioChunk(data=b"\x01\x02"),
        # 턴 경계에서 가드가 초기화돼 다음 턴의 정상 전사는 그대로 흐릅니다.
        AgentTranscript(source="assistant", text="이제 두부를 넣으세요.", finished=False),
    ]
    await session.close()


async def test_guard_resets_at_turn_complete_even_when_no_turn_was_open() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            # 오디오 없이 전사만 새면 공개 턴은 열리지 않은 상태입니다.
            FakeAdkEvent(output_transcription=FakeTranscription(_LEAKY_TRANSCRIPT_TEXT, False)),
            FakeAdkEvent(turn_complete=True),
            FakeAdkEvent(output_transcription=FakeTranscription("정상 안내입니다.", False)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    # 리셋 회귀가 생기면 두 번째 출력이 영영 오지 않으므로 대기에 상한을 둡니다.
    collected = await asyncio.wait_for(collect_outputs(session, 2), timeout=1.0)

    # 열린 턴이 없어 AgentTurnCompleted는 나가지 않지만, 가드는 턴 경계에서
    # 무조건 초기화돼 다음 턴의 정상 전사가 흐릅니다.
    assert collected == [
        _SANITIZED_FINISHED,
        AgentTranscript(source="assistant", text="정상 안내입니다.", finished=False),
    ]
    await session.close()


async def test_transcript_guard_resets_when_the_turn_is_interrupted() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            audio_event(),
            FakeAdkEvent(output_transcription=FakeTranscription(_LEAKY_TRANSCRIPT_TEXT, False)),
            FakeAdkEvent(interrupted=True),
            audio_event(),
            FakeAdkEvent(output_transcription=FakeTranscription("새 응답입니다.", False)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    # 리셋 회귀가 생기면 마지막 전사가 영영 오지 않으므로 대기에 상한을 둡니다.
    collected = await asyncio.wait_for(collect_outputs(session, 7), timeout=1.0)

    assert collected == [
        AgentTurnStarted(),
        AgentAudioChunk(data=b"\x01\x02"),
        _SANITIZED_FINISHED,
        AgentTurnInterrupted(),
        AgentTurnStarted(),
        AgentAudioChunk(data=b"\x01\x02"),
        # 끼어들기로 턴이 닫혀도 가드는 초기화돼 새 턴의 전사가 흐릅니다.
        AgentTranscript(source="assistant", text="새 응답입니다.", finished=False),
    ]
    await session.close()


async def test_disabled_transcript_guard_passes_special_characters_through() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            FakeAdkEvent(output_transcription=FakeTranscription(_LEAKY_TRANSCRIPT_TEXT, True)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(
        create_agent_settings(transcript_guard_enabled=False),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    collected = await collect_outputs(session, 1)

    # 오탐 대응용 운영 탈출구: 가드를 끄면 기존 동작 그대로입니다.
    assert collected == [
        AgentTranscript(source="assistant", text=_LEAKY_TRANSCRIPT_TEXT, finished=True)
    ]
    await session.close()


async def test_user_transcripts_are_not_guarded() -> None:
    runner = FakeLiveRunner(
        events_to_emit=[
            # 사용자 전사는 사용자 소유의 말이라 기호가 있어도 그대로 남깁니다.
            FakeAdkEvent(input_transcription=FakeTranscription("타이머 3:30으로 해줘", True)),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    collected = await collect_outputs(session, 1)

    assert collected == [AgentTranscript(source="user", text="타이머 3:30으로 해줘", finished=True)]
    await session.close()


async def test_send_audio_chunk_forwards_contracted_blob_to_live_queue() -> None:
    runner = FakeLiveRunner(behavior="fail_on_trigger")  # 입력을 소비하지 않고 대기
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    session.start_user_activity()
    session.send_audio_chunk(b"\x0a\x0b")
    session.end_user_activity()

    queue = session._live_request_queue
    start_request = queue._queue.get_nowait()
    audio_request = queue._queue.get_nowait()
    end_request = queue._queue.get_nowait()
    assert start_request.activity_start is not None
    assert audio_request.blob is not None
    assert audio_request.blob.data == b"\x0a\x0b"
    assert audio_request.blob.mime_type == "audio/pcm;rate=16000"
    assert end_request.activity_end is not None

    await session.close()


async def test_input_queue_overflow_fails_session_instead_of_growing() -> None:
    runner = FakeLiveRunner(behavior="fail_on_trigger")  # 입력을 소비하지 않고 대기
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(
        create_agent_settings(live_input_queue_capacity=4),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    for _ in range(5):
        session.send_audio_chunk(b"\x00\x01")

    # Provider가 입력을 소비하지 못하면 무한 버퍼링 대신 실패로 끝나야 합니다.
    with pytest.raises(AgentSessionStreamError):
        await asyncio.wait_for(session.wait_for_failure(), timeout=1.0)

    await session.close()


async def test_input_sends_after_close_are_ignored() -> None:
    builder = FakeRuntimeBuilder()
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    await session.close()

    # 종료 후 도착한 입력은 조용히 무시되고 실패로 기록되지 않습니다.
    session.send_audio_chunk(b"\x00\x01")
    session.start_user_activity()
    session.end_user_activity()
    session.update_client_context(create_client_context())

    assert session.startup_failure() is None


async def test_client_context_update_is_sent_as_a_single_text_content() -> None:
    # ADK는 단일 텍스트 파트 Content일 때만 이 입력을 realtime 텍스트로 보냅니다.
    # 파트가 여러 개이거나 비어 있으면 조용히 다른 전송 경로로 빠지므로,
    # 어댑터가 만드는 Content의 형태 자체를 고정합니다.
    runner = FakeLiveRunner(behavior="fail_on_trigger")  # 입력을 소비하지 않고 대기
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    session.start_user_activity()
    session.update_client_context(create_client_context(current_step_index=2))

    queue = session._live_request_queue
    queue._queue.get_nowait()  # activity_start
    request = queue._queue.get_nowait()
    assert request.partial is False
    assert request.content is not None
    assert request.content.role == "user"
    assert request.content.parts is not None
    assert len(request.content.parts) == 1
    text = request.content.parts[0].text
    assert text
    # 말하기용 번호(0-based + 1)로 시스템 프롬프트의 단계 목록과 기준을 맞춥니다.
    assert "3단계" in text

    await session.close()


async def test_context_update_overflow_fails_session_instead_of_growing() -> None:
    runner = FakeLiveRunner(behavior="fail_on_trigger")  # 입력을 소비하지 않고 대기
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(
        create_agent_settings(live_input_queue_capacity=4),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )

    for _ in range(5):
        session.update_client_context(create_client_context())

    # 오디오와 같은 경로로 상한을 지켜야 문맥 갱신이 메모리 우회로가 되지 않습니다.
    with pytest.raises(AgentSessionStreamError):
        await asyncio.wait_for(session.wait_for_failure(), timeout=1.0)

    await session.close()


class FakeGeminiSession:
    """ADK가 Provider 세션에 무엇을 보내는지만 기록합니다(네트워크 없음)."""

    def __init__(self) -> None:
        self.realtime_texts: list[str] = []
        self.client_contents: list[object] = []

    async def send_realtime_input(self, **kwargs: Any) -> None:
        text = kwargs.get("text")
        if text is not None:
            self.realtime_texts.append(text)

    # 인자 이름은 SDK 시그니처를 그대로 따릅니다(ADK가 키워드로 호출합니다).
    async def send(self, *, input: object) -> None:
        self.client_contents.append(input)


async def test_installed_adk_sends_context_update_as_realtime_text() -> None:
    # 문맥 주입의 안전성은 우리 코드가 아니라 ADK 안의 분기에 달려 있습니다.
    # 이 분기가 사라지면 같은 호출이 `LiveClientContent(turn_complete=True)`가 되어
    # 모델이 진행 상태 자체에 즉시 답합니다. 지원 모델을 거르는 것만으로는 SDK
    # 업그레이드를 잡을 수 없으므로, 실제 전송 경로를 네트워크 없이 고정합니다.
    # `_send_content`는 base_llm_flow가 부르는 바로 그 호출이며, 이름이 바뀌면
    # 업그레이드 시 여기서 먼저 드러납니다.
    session = FakeGeminiSession()
    connection = GeminiLlmConnection(
        session,  # type: ignore[arg-type]
        model_version="gemini-3.1-flash-live-preview",
    )
    text = render_client_context_update(create_client_context())

    await connection._send_content(
        types.Content(role="user", parts=[types.Part(text=text)]),
        partial=False,
    )

    assert session.realtime_texts == [text]
    assert session.client_contents == []


def test_unsupported_model_is_rejected_before_serving_traffic() -> None:
    # 모델 설정 한 줄로 문맥 갱신 전송 방식이 조용히 바뀌지 않도록, 확실히 아는
    # 형태가 아니면 첫 사용자 연결이 아니라 조립 시점에 막습니다.
    assert supports_realtime_text_context("gemini-3.1-flash-live-preview") is True
    assert supports_realtime_text_context("gemini-2.5-flash-live-preview") is False
    assert supports_realtime_text_context("gemini-3.5-live-translate-preview") is False
    assert (
        supports_realtime_text_context(
            "projects/p/locations/l/publishers/google/models/gemini-3.1-flash-live-preview"
        )
        is False
    )

    with pytest.raises(ValueError):
        create_factory(
            create_agent_settings(model="gemini-2.5-flash-live-preview"),
            runtime_builder=FakeRuntimeBuilder(),
        )


async def test_registered_tools_declare_the_injected_command_catalog() -> None:
    builder = FakeRuntimeBuilder()
    factory = AdkAgentSessionFactory(
        create_agent_settings(),
        input_audio_mime_type="audio/pcm;rate=16000",
        output_audio_sample_rate_hz=24_000,
        client_command_specs=build_client_command_specs(CLIENT_COMMAND_DESCRIPTIONS),
        runtime_builder=builder,
    )

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    await session.close()

    tools = builder.tools[0]
    declarations = {}
    for tool in tools:
        declaration = tool._get_declaration()
        assert declaration is not None
        declarations[declaration.name] = declaration
    assert set(declarations) == client_command_names()
    # 미설정으로 두면 Provider 기본값에 의존하므로 동기 실행을 명시해야 합니다.
    assert declarations["player.seek"].behavior == types.Behavior.BLOCKING
    assert all(tool.response_scheduling is None for tool in tools)
    seek_parameters = declarations["player.seek"].parameters
    assert seek_parameters is not None
    assert seek_parameters.properties is not None
    assert "position_ms" in seek_parameters.properties
    # 인자 없는 명령은 파라미터 스키마를 만들지 않습니다.
    assert declarations["timer.pause"].parameters is None


async def test_tool_execution_delegates_to_the_connection_bridge() -> None:
    builder = FakeRuntimeBuilder()
    commands = RecordingClientCommands(outcome={"status": "SUCCEEDED", "error_code": None})
    factory = AdkAgentSessionFactory(
        create_agent_settings(),
        input_audio_mime_type="audio/pcm;rate=16000",
        output_audio_sample_rate_hz=24_000,
        client_command_specs=build_client_command_specs(CLIENT_COMMAND_DESCRIPTIONS),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=commands,
    )

    seek_tool = next(tool for tool in builder.tools[0] if tool.name == "player.seek")
    outcome = await seek_tool.run_async(
        args={"position_ms": 4200},
        tool_context=FakeToolContext("call-77"),
    )
    await session.close()

    assert commands.executed == [("call-77", "player.seek", {"position_ms": 4200})]
    assert outcome == {"status": "SUCCEEDED", "error_code": None}


async def test_function_call_opens_a_turn_and_is_observed_before_execution() -> None:
    commands = RecordingClientCommands()
    runner = FakeLiveRunner(
        events_to_emit=[
            function_call_event("call-1"),
            FakeAdkEvent(turn_complete=True),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=commands,
    )

    outputs = await collect_outputs(session, 2)
    await session.close()

    # 계약상 tool.call보다 response.started가 먼저 나가야 하므로, 오디오가 없는
    # 도구 전용 턴도 시작 신호를 만들어야 합니다.
    assert [type(output) for output in outputs] == [AgentTurnStarted, AgentTurnCompleted]
    assert commands.observed == [["call-1"]]


async def test_duplicate_function_call_id_opens_only_one_turn() -> None:
    commands = RecordingClientCommands()
    runner = FakeLiveRunner(
        events_to_emit=[
            function_call_event("call-1"),
            # 부분·최종 이벤트로 같은 호출이 두 번 와도 턴은 하나여야 합니다.
            function_call_event("call-1"),
            FakeAdkEvent(turn_complete=True),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=commands,
    )

    outputs = await collect_outputs(session, 2)
    await session.close()

    assert [type(output) for output in outputs] == [AgentTurnStarted, AgentTurnCompleted]
    assert commands.observed == [["call-1"]]


async def test_returned_function_response_is_not_observed_as_a_new_call() -> None:
    commands = RecordingClientCommands()
    runner = FakeLiveRunner(
        events_to_emit=[
            # role=user는 우리가 되돌려 보낸 입력이므로 새 호출이 아닙니다.
            function_response_event("call-1"),
            FakeAdkEvent(turn_complete=True),
        ]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=commands,
    )

    await session.close()

    assert commands.observed == []


async def test_function_call_ids_are_released_at_turn_boundaries() -> None:
    """턴이 닫히면 그 턴의 중복 판별 근거도 함께 비워져야 합니다."""
    commands = RecordingClientCommands()
    turns = 20
    events: list[FakeAdkEvent] = []
    for index in range(turns):
        events.append(function_call_event(f"call-{index}"))
        events.append(FakeAdkEvent(turn_complete=True))
    runner = FakeLiveRunner(events_to_emit=events)
    builder = FakeRuntimeBuilder(runner=runner)
    # fake는 소비 전에 전부 내보내므로 출력 큐를 여러 턴 분량으로 넓힙니다.
    factory = create_factory(
        settings=create_agent_settings(live_output_queue_capacity=turns * 2 + 2),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=commands,
    )

    outputs = await collect_outputs(session, turns * 2)
    await session.close()

    assert len(commands.observed) == turns
    assert [type(output) for output in outputs[:2]] == [AgentTurnStarted, AgentTurnCompleted]
    # 연결이 길어져도 상태가 쌓이지 않습니다.
    assert session._seen_function_call_ids == {}


async def test_too_many_function_calls_in_one_turn_fails_the_session() -> None:
    """자격을 되살리는 축출 대신 세션을 끝내야 합니다."""
    commands = RecordingClientCommands()
    runner = FakeLiveRunner(
        events_to_emit=[function_call_event(f"call-{index}") for index in range(200)]
    )
    builder = FakeRuntimeBuilder(runner=runner)
    factory = create_factory(runtime_builder=builder)

    with pytest.raises(AgentSessionStartError):
        await factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
            client_commands=commands,
        )

    # 상한을 넘긴 뒤로는 더 관측하지 않습니다.
    assert sum(len(observed) for observed in commands.observed) <= 128


async def test_run_config_never_captures_message_content() -> None:
    """추적에 프롬프트·응답 본문이 실리지 않아야 합니다.

    ADK는 이 값을 주지 않으면 본문을 span에 담는 것이 기본값이라, 추적을
    내보내는 순간 전사와 프롬프트가 그대로 외부로 나갑니다.
    """
    builder = FakeRuntimeBuilder()
    factory = create_factory(runtime_builder=builder)

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    await session.close()

    run_config = builder.runner.run_live_calls[0]["run_config"]
    assert run_config.telemetry is not None
    assert run_config.telemetry.capture_message_content is ContentCapturingMode.NO_CONTENT


async def test_identity_pseudonymizer_replaces_product_identifiers() -> None:
    """ADK가 span에 싣는 식별자는 원본이 아니라 가명이어야 합니다."""
    builder = FakeRuntimeBuilder()
    factory = create_factory(
        runtime_builder=builder,
        identity_pseudonymizer=lambda value: f"pseudo-{len(value)}",
    )

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    await session.close()

    (session_call,) = builder.session_service.calls
    run_call = builder.runner.run_live_calls[0]
    principal = create_principal()
    assert session_call["user_id"] == f"pseudo-{len(principal.user_id)}"
    assert session_call["session_id"] == f"pseudo-{len(COOKING_SESSION_ID)}"
    # live 실행도 같은 가명을 써야 두 경로의 span이 한 세션으로 묶입니다.
    assert run_call["user_id"] == session_call["user_id"]
    assert run_call["session_id"] == session_call["session_id"]
    assert "verified-user" not in {session_call["user_id"], run_call["user_id"]}
    assert COOKING_SESSION_ID not in {session_call["session_id"], run_call["session_id"]}


async def test_usage_only_event_becomes_a_typed_token_usage_output() -> None:
    """사용량만 담긴 이벤트가 조용히 버려지지 않아야 합니다.

    ADK는 live 경로에서 사용량을 span에 남기지 않으므로, 이 이벤트를 흘려
    보내면 세션별 토큰 집계 근거가 아예 사라집니다.
    """
    builder = FakeRuntimeBuilder(
        runner=FakeLiveRunner(
            events_to_emit=[
                usage_event(
                    prompt_token_count=1240,
                    candidates_token_count=320,
                    total_token_count=1560,
                    prompt_tokens_details=[
                        FakeModalityTokenCount("AUDIO", 1100),
                        FakeModalityTokenCount("TEXT", 140),
                    ],
                    candidates_tokens_details=[FakeModalityTokenCount("AUDIO", 320)],
                )
            ]
        )
    )
    factory = create_factory(runtime_builder=builder)

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    outputs = await collect_outputs(session, 1)
    await session.close()

    (usage,) = outputs
    assert isinstance(usage, AgentTokenUsage)
    assert usage.prompt_tokens == 1240
    assert usage.response_tokens == 320
    assert usage.total_tokens == 1560
    # 음성은 단가가 달라 모달리티 분해를 잃으면 비용을 나눌 수 없습니다.
    assert usage.prompt_tokens_by_modality == {"AUDIO": 1100, "TEXT": 140}
    assert usage.response_tokens_by_modality == {"AUDIO": 320}


async def test_missing_usage_fields_stay_absent_instead_of_becoming_zero() -> None:
    """보고되지 않은 항목과 0은 구분되어야 합니다."""
    builder = FakeRuntimeBuilder(
        runner=FakeLiveRunner(events_to_emit=[usage_event(prompt_token_count=10)])
    )
    factory = create_factory(runtime_builder=builder)

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    outputs = await collect_outputs(session, 1)
    await session.close()

    (usage,) = outputs
    assert isinstance(usage, AgentTokenUsage)
    assert usage.prompt_tokens == 10
    assert usage.response_tokens is None
    assert usage.prompt_tokens_by_modality == {}


async def test_usage_carried_with_the_first_audio_lands_after_the_turn_opens() -> None:
    """한 이벤트가 첫 오디오와 사용량을 함께 실어 오는 경우입니다.

    사용량을 턴 시작보다 먼저 내보내면 소비자에게는 아직 열리지 않은 턴의
    사용량이 되어, 어느 응답이 쓴 것인지 알 수 없게 됩니다.
    """
    event = audio_event()
    event.usage_metadata = FakeUsageMetadata(prompt_token_count=12, candidates_token_count=4)
    builder = FakeRuntimeBuilder(runner=FakeLiveRunner(events_to_emit=[event]))
    factory = create_factory(runtime_builder=builder)

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    outputs = await collect_outputs(session, 3)
    await session.close()

    assert [type(output) for output in outputs] == [
        AgentTurnStarted,
        AgentAudioChunk,
        AgentTokenUsage,
    ]


async def test_usage_carried_with_turn_completion_lands_before_the_turn_closes() -> None:
    """완료와 같은 이벤트에 실린 사용량은 턴이 닫히기 전에 도착해야 합니다."""
    opening = audio_event()
    closing = FakeAdkEvent(
        turn_complete=True,
        usage_metadata=FakeUsageMetadata(prompt_token_count=3, candidates_token_count=9),
    )
    builder = FakeRuntimeBuilder(runner=FakeLiveRunner(events_to_emit=[opening, closing]))
    factory = create_factory(runtime_builder=builder)

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    outputs = await collect_outputs(session, 4)
    await session.close()

    assert [type(output) for output in outputs] == [
        AgentTurnStarted,
        AgentAudioChunk,
        AgentTokenUsage,
        AgentTurnCompleted,
    ]


async def test_usage_carried_with_an_interrupt_lands_before_the_turn_is_cut() -> None:
    """중단된 턴도 토큰은 이미 썼으므로 그 턴의 몫으로 남아야 합니다.

    전사를 버리는 결정과 사용량 회계는 별개입니다. 중단 신호 뒤에 내보내면
    닫힌 턴 뒤에 도착해 어느 응답의 것인지 알 수 없게 됩니다.
    """
    opening = audio_event()
    cutting = FakeAdkEvent(
        interrupted=True,
        usage_metadata=FakeUsageMetadata(prompt_token_count=7, candidates_token_count=2),
    )
    builder = FakeRuntimeBuilder(runner=FakeLiveRunner(events_to_emit=[opening, cutting]))
    factory = create_factory(runtime_builder=builder)

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
        client_commands=RecordingClientCommands(),
    )
    outputs = await collect_outputs(session, 4)
    await session.close()

    assert [type(output) for output in outputs] == [
        AgentTurnStarted,
        AgentAudioChunk,
        AgentTokenUsage,
        AgentTurnInterrupted,
    ]
