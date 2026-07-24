"""ADK 에이전트 세션 어댑터의 시작·정리·오류 변환을 확인합니다."""

import asyncio
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

import pytest
from google.adk.agents import LiveRequestQueue
from google.adk.agents.run_config import RunConfig
from google.genai import types

from naembii_ai.config import AgentSettings
from naembii_ai.modules.cooking_assistant.adapters.adk_agent_session import (
    AdkAgentSessionFactory,
    AdkRuntimeBundle,
)
from naembii_ai.modules.cooking_assistant.application.ports import (
    AgentSessionCloseError,
    AgentSessionStartError,
    AgentSessionStreamError,
    AgentTranscript,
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
    "end_without_close",
]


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


class FakeAdkEvent:
    """전사 속성만 있는 최소 run_live 이벤트 모양입니다."""

    def __init__(
        self,
        *,
        input_transcription: FakeTranscription | None = None,
        output_transcription: FakeTranscription | None = None,
    ) -> None:
        self.input_transcription = input_transcription
        self.output_transcription = output_transcription


class FakeLiveRunner:
    """live 큐 close 신호에 반응하는 최소 run_live 동작을 재현합니다."""

    def __init__(
        self,
        *,
        behavior: _RunnerBehavior = "normal",
        close_failure: Exception | None = None,
        close_hangs: bool = False,
        events_to_emit: list[object] | None = None,
        emit_on_trigger: bool = False,
    ) -> None:
        self.behavior = behavior
        self.close_failure = close_failure
        self.close_hangs = close_hangs
        self.events_to_emit = events_to_emit or []
        self.emit_on_trigger = emit_on_trigger
        self.emit_trigger = asyncio.Event()
        self.fail_trigger = asyncio.Event()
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
        if self.behavior == "fail_on_first_event":
            raise RuntimeError("provider connection failed")
        if self.behavior == "fail_on_trigger":
            await self.fail_trigger.wait()
            raise RuntimeError("provider stream dropped")
        if self.behavior == "end_without_close":
            return
        if self.events_to_emit:
            # 시작 확인(probe) 이후의 전사 도착을 재현할 때는 트리거를 기다립니다.
            if self.emit_on_trigger:
                await self.emit_trigger.wait()
            for prepared_event in self.events_to_emit:
                yield prepared_event
        while True:
            request = await live_request_queue.get()
            if request.close:
                if self.behavior == "ignore_close":
                    await asyncio.Event().wait()
                return
            yield object()

    async def close(self) -> None:
        self.close_calls += 1
        if self.close_hangs:
            await asyncio.Event().wait()
        if self.close_failure is not None:
            raise self.close_failure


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

    def __call__(self, *, instruction: str, settings: AgentSettings) -> AdkRuntimeBundle:
        self.instructions.append(instruction)
        self.settings.append(settings)
        if self.fail:
            raise RuntimeError("agent construction failed")
        return AdkRuntimeBundle(
            runner=self.runner,
            session_service=self.session_service,
        )


def create_agent_settings(
    *,
    voice_name: str | None = "Aoede",
    session_resumption_enabled: bool = True,
    context_window_compression_enabled: bool = True,
    close_timeout_seconds: float = 1.0,
    live_output_queue_capacity: int = 8,
) -> AgentSettings:
    return AgentSettings(
        model="gemini-live-test-model",
        voice_name=voice_name,
        session_resumption_enabled=session_resumption_enabled,
        context_window_compression_enabled=context_window_compression_enabled,
        close_timeout_seconds=close_timeout_seconds,
        live_output_queue_capacity=live_output_queue_capacity,
    )


def create_prompt_context() -> PromptContext:
    return PromptContext(
        bootstrap_context=BootstrapContext(
            session=BootstrapSession(
                cooking_session_id=UUID(COOKING_SESSION_ID),
                recipe_id="recipe-a",
                status="ACTIVE",
                started_at=datetime(2026, 7, 24, tzinfo=UTC),
            ),
            recipe=RecipeContext(recipe_id="recipe-a", name="김치찌개", summary=None),
            steps=(RecipeStepContext(step_index=0, instruction="김치를 썹니다."),),
            ingredients=(IngredientContext(name="김치"),),
        ),
        initial_client_context=ClientCookingContext(
            current_step_index=0,
            video_position_ms=0,
            playback_state="PLAYING",
            timer=None,
        ),
    )


def create_principal() -> VerifiedPrincipal:
    return VerifiedPrincipal(user_id="verified-user")


async def test_start_creates_isolated_session_with_trusted_identity() -> None:
    builder = FakeRuntimeBuilder()
    factory = AdkAgentSessionFactory(create_agent_settings(), runtime_builder=builder)

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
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
    factory = AdkAgentSessionFactory(create_agent_settings(), runtime_builder=builder)

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
    )
    await session.close()

    assert "김치찌개" in builder.instructions[0]
    assert "1단계: 김치를 썹니다." in builder.instructions[0]


async def test_run_config_enforces_contracted_realtime_behavior() -> None:
    builder = FakeRuntimeBuilder()
    factory = AdkAgentSessionFactory(create_agent_settings(), runtime_builder=builder)

    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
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
    factory = AdkAgentSessionFactory(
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
    factory = AdkAgentSessionFactory(create_agent_settings(), runtime_builder=builder)

    with pytest.raises(AgentSessionStartError):
        await factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
        )


async def test_session_creation_failure_raises_typed_start_error() -> None:
    builder = FakeRuntimeBuilder(session_service=FakeSessionService(fail=True))
    factory = AdkAgentSessionFactory(create_agent_settings(), runtime_builder=builder)

    with pytest.raises(AgentSessionStartError):
        await factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
        )

    assert builder.runner.run_live_calls == []
    # 시작에 실패한 연결의 Runner 자원은 즉시 정리되어야 합니다.
    assert builder.runner.close_calls == 1


async def test_cancelled_start_during_session_creation_cleans_runner() -> None:
    service = FakeSessionService(hang=True)
    builder = FakeRuntimeBuilder(session_service=service)
    factory = AdkAgentSessionFactory(create_agent_settings(), runtime_builder=builder)

    start_task = asyncio.create_task(
        factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
        )
    )
    await asyncio.wait_for(service.entered.wait(), timeout=1.0)
    start_task.cancel()
    await asyncio.gather(start_task, return_exceptions=True)

    # 취소로 중단된 시작 경로도 이미 만든 Runner를 정리해야 합니다.
    assert builder.runner.close_calls == 1


async def test_immediate_stream_failure_is_promoted_to_start_error() -> None:
    builder = FakeRuntimeBuilder(runner=FakeLiveRunner(behavior="fail_on_first_event"))
    factory = AdkAgentSessionFactory(create_agent_settings(), runtime_builder=builder)

    with pytest.raises(AgentSessionStartError):
        await factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
        )

    assert builder.runner.close_calls == 1


async def test_close_finishes_stream_and_closes_runner_once() -> None:
    builder = FakeRuntimeBuilder()
    factory = AdkAgentSessionFactory(create_agent_settings(), runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
    )

    await session.close()
    await session.close()

    assert builder.runner.close_calls == 1


async def test_close_cancels_stream_that_ignores_close_signal() -> None:
    builder = FakeRuntimeBuilder(runner=FakeLiveRunner(behavior="ignore_close"))
    factory = AdkAgentSessionFactory(
        create_agent_settings(close_timeout_seconds=0.05),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
    )

    await session.close()

    assert builder.runner.close_calls == 1


async def test_stream_failure_after_start_raises_from_wait_for_failure() -> None:
    runner = FakeLiveRunner(behavior="fail_on_trigger")
    builder = FakeRuntimeBuilder(runner=runner)
    factory = AdkAgentSessionFactory(create_agent_settings(), runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
    )

    runner.fail_trigger.set()
    with pytest.raises(AgentSessionStreamError):
        await asyncio.wait_for(session.wait_for_failure(), timeout=1.0)

    await session.close()
    assert runner.close_calls == 1


async def test_unexpected_stream_end_is_reported_as_failure() -> None:
    runner = FakeLiveRunner(behavior="end_without_close")
    builder = FakeRuntimeBuilder(runner=runner)
    factory = AdkAgentSessionFactory(
        # 시작 승격 확인 구간을 지나 정상 시작된 뒤 끝나는 경우를 재현하기 어렵기
        # 때문에, 즉시 끝나는 스트림은 시작 실패로 승격되는 것을 확인합니다.
        create_agent_settings(),
        runtime_builder=builder,
    )

    with pytest.raises(AgentSessionStartError):
        await factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
        )

    assert runner.close_calls == 1


async def test_cancelled_close_caller_still_completes_cleanup() -> None:
    runner = FakeLiveRunner(behavior="ignore_close")
    builder = FakeRuntimeBuilder(runner=runner)
    factory = AdkAgentSessionFactory(
        create_agent_settings(close_timeout_seconds=0.05),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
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
    factory = AdkAgentSessionFactory(create_agent_settings(), runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
    )

    collected: list[AgentTranscript] = []
    async for transcript in session.transcripts():
        collected.append(transcript)
        if len(collected) == 2:
            break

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
    factory = AdkAgentSessionFactory(create_agent_settings(), runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
    )

    collected: list[AgentTranscript] = []
    async for transcript in session.transcripts():
        collected.append(transcript)
        break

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
    factory = AdkAgentSessionFactory(
        create_agent_settings(live_output_queue_capacity=1),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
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
    factory = AdkAgentSessionFactory(
        create_agent_settings(close_timeout_seconds=0.05),
        runtime_builder=builder,
    )
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
    )

    # 멈춘 Runner 정리가 연결 정리 경로를 무한정 붙잡으면 안 됩니다.
    with pytest.raises(AgentSessionCloseError):
        await asyncio.wait_for(session.close(), timeout=1.0)


class _CancelDuringProbeFactory(AdkAgentSessionFactory):
    """소유권 이전 직전(시작 승격 확인 중)의 취소를 결정적으로 재현합니다."""

    async def _probe_startup_failure(self, session: object) -> None:
        del session
        raise asyncio.CancelledError


async def test_cancelled_probe_before_ownership_transfer_cleans_up() -> None:
    runner = FakeLiveRunner()
    builder = FakeRuntimeBuilder(runner=runner)
    factory = _CancelDuringProbeFactory(create_agent_settings(), runtime_builder=builder)

    with pytest.raises(asyncio.CancelledError):
        await factory.start(
            principal=create_principal(),
            prompt_context=create_prompt_context(),
        )

    # 수명주기에 세션이 넘어가기 전의 취소는 팩토리가 자원을 회수해야 합니다.
    assert runner.close_calls == 1


async def test_runner_close_failure_raises_typed_close_error() -> None:
    builder = FakeRuntimeBuilder(
        runner=FakeLiveRunner(close_failure=RuntimeError("runner cleanup failed"))
    )
    factory = AdkAgentSessionFactory(create_agent_settings(), runtime_builder=builder)
    session = await factory.start(
        principal=create_principal(),
        prompt_context=create_prompt_context(),
    )

    with pytest.raises(AgentSessionCloseError):
        await session.close()
