"""ADK run_live로 요리비서 에이전트 세션을 시작하고 정리합니다.

ADK·Gemini 타입은 이 어댑터 안에만 두고, application 경계로는
ports의 Protocol과 AgentSessionError 계층만 노출합니다.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass
from typing import Literal, NoReturn, Protocol

from google.adk.agents import Agent, LiveRequestQueue
from google.adk.agents.run_config import RunConfig, StreamingMode
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from naembii_ai.config import AgentSettings
from naembii_ai.modules.cooking_assistant.agent import build_system_instruction
from naembii_ai.modules.cooking_assistant.application.ports import (
    AgentSessionCloseError,
    AgentSessionError,
    AgentSessionStartError,
    AgentSessionStreamError,
    AgentTranscript,
)
from naembii_ai.modules.cooking_assistant.domain import PromptContext, VerifiedPrincipal

logger = logging.getLogger(__name__)

# ADK 세션 저장소와 Runner에서 이 capability를 구분하는 내부 이름입니다.
_ADK_APP_NAME = "cooking_assistant"
_AGENT_NAME = "cooking_assistant"

# 이벤트 스트림 소비 중 Provider 실패
_AGENT_STREAM_FAILED = "AGENT_STREAM_FAILED"
# 시작 실패 후 Runner 자원 정리 실패
_AGENT_START_CLEANUP_FAILED = "AGENT_START_CLEANUP_FAILED"


@dataclass(frozen=True, slots=True)
class _TranscriptStreamEnd:
    """전사 소비자에게 스트림 종료를 알리는 내부 신호입니다."""


_TRANSCRIPT_STREAM_END = _TranscriptStreamEnd()

# 시작 직후 설정 오류처럼 즉시 드러나는 스트림 실패를 승격하기 위한 양보 횟수입니다.
_STARTUP_FAILURE_PROBE_ITERATIONS = 3


class AdkSessionService(Protocol):
    """어댑터가 사용하는 ADK 세션 저장소 동작의 최소 표면입니다."""

    async def create_session(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> object:
        """에이전트 대화 상태를 담을 ADK 세션을 만듭니다."""
        ...


class AdkLiveRunner(Protocol):
    """어댑터가 사용하는 ADK Runner 동작의 최소 표면입니다."""

    def run_live(
        self,
        *,
        user_id: str,
        session_id: str,
        live_request_queue: LiveRequestQueue,
        run_config: RunConfig,
    ) -> AsyncIterator[object]:
        """양방향 live 실행을 시작하고 이벤트 스트림을 반환합니다."""
        ...

    async def close(self) -> None:
        """Runner가 소유한 자원을 정리합니다."""
        ...


@dataclass(frozen=True, slots=True)
class AdkRuntimeBundle:
    """연결 하나가 소유하는 Runner와 세션 저장소 묶음입니다."""

    runner: AdkLiveRunner
    session_service: AdkSessionService


class AdkRuntimeBuilder(Protocol):
    """조립된 프롬프트와 설정으로 연결별 ADK 런타임을 만듭니다."""

    def __call__(self, *, instruction: str, settings: AgentSettings) -> AdkRuntimeBundle:
        """격리된 Runner 묶음을 반환합니다."""
        ...


def _build_adk_runtime(*, instruction: str, settings: AgentSettings) -> AdkRuntimeBundle:
    """실제 ADK Agent·Runner를 연결마다 새로 만들어 상태 공유를 차단합니다."""
    agent = Agent(
        name=_AGENT_NAME,
        model=settings.model,
        instruction=instruction,
    )
    session_service = InMemorySessionService()
    runner = Runner(
        app_name=_ADK_APP_NAME,
        agent=agent,
        session_service=session_service,
    )
    return AdkRuntimeBundle(runner=runner, session_service=session_service)


def _build_run_config(settings: AgentSettings) -> RunConfig:
    """계약된 실시간 음성 동작을 ADK RunConfig로 변환합니다."""
    voice_config = (
        types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=settings.voice_name)
        )
        if settings.voice_name is not None
        else None
    )
    return RunConfig(
        streaming_mode=StreamingMode.BIDI,
        response_modalities=[types.Modality.AUDIO],
        speech_config=types.SpeechConfig(
            language_code=settings.language_code,
            voice_config=voice_config,
        ),
        # 계약상 클라이언트 VAD를 사용하므로 Provider 자동 발화 감지를 끕니다.
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)
        ),
        session_resumption=(
            types.SessionResumptionConfig() if settings.session_resumption_enabled else None
        ),
        context_window_compression=(
            types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow())
            if settings.context_window_compression_enabled
            else None
        ),
    )


class AdkAgentSession:
    """연결 하나가 소유하는 live 입력 큐·이벤트 스트림과 정리 경로입니다."""

    def __init__(
        self,
        *,
        runner: AdkLiveRunner,
        live_request_queue: LiveRequestQueue,
        event_stream: AsyncIterator[object],
        close_timeout_seconds: float,
        live_output_queue_capacity: int,
    ) -> None:
        self._runner = runner
        self._live_request_queue = live_request_queue
        self._close_timeout_seconds = close_timeout_seconds
        self._close_requested = False
        self._close_task: asyncio.Task[None] | None = None
        self._failure: asyncio.Future[AgentSessionError] = (
            asyncio.get_running_loop().create_future()
        )
        # 소비자(수명주기 전사 펌프)가 멈추면 실패로 전환해 메모리 상한을 지킵니다.
        self._transcripts: asyncio.Queue[AgentTranscript | _TranscriptStreamEnd] = asyncio.Queue(
            maxsize=live_output_queue_capacity
        )
        # run_live 제너레이터는 첫 소비 시점에 Provider 연결을 열기 때문에
        # 세션 시작과 동시에 소비 작업을 시작합니다.
        self._event_task = asyncio.create_task(
            self._consume_events(event_stream),
            name="cooking-assistant-agent-events",
        )

    def startup_failure(self) -> AgentSessionError | None:
        """시작 직후 이미 기록된 실패가 있으면 반환합니다."""
        if self._failure.done():
            return self._failure.result()
        return None

    async def transcripts(self) -> AsyncIterator[AgentTranscript]:
        """스트림이 끝날 때까지 전사 조각을 도착 순서대로 내보냅니다."""
        while True:
            item = await self._transcripts.get()
            if isinstance(item, _TranscriptStreamEnd):
                return
            yield item

    async def wait_for_failure(self) -> NoReturn:
        """Provider 스트림이 중단될 때까지 기다린 뒤 typed 오류를 냅니다."""
        failure = await asyncio.shield(self._failure)
        raise failure

    async def close(self) -> None:
        """live 큐를 닫아 Provider 연결을 정리하고 소비 작업을 회수합니다.

        정리 자체는 독립 작업으로 실행하므로, 호출자가 중간에 취소돼도
        스트림·Runner 자원 회수는 끝까지 진행됩니다.
        """
        self._close_requested = True
        if self._close_task is None:
            self._close_task = asyncio.create_task(
                self._finish_close(),
                name="cooking-assistant-agent-close",
            )
            # 호출자가 취소돼도 독립 정리 작업의 예외는 반드시 회수합니다.
            self._close_task.add_done_callback(self._consume_close_exception)
        await asyncio.shield(self._close_task)

    async def _finish_close(self) -> None:
        try:
            # close 요청이 큐에 들어가면 run_live가 Provider 연결을 닫고 끝납니다.
            self._live_request_queue.close()
            try:
                async with asyncio.timeout(self._close_timeout_seconds):
                    await asyncio.wait({self._event_task})
            except TimeoutError:
                # 정리 제한을 넘긴 스트림은 취소로 강제 회수합니다.
                self._event_task.cancel()
            await asyncio.gather(self._event_task, return_exceptions=True)
            # Runner 정리도 외부 호출이므로 같은 제한 안에서 끝나야 합니다.
            async with asyncio.timeout(self._close_timeout_seconds):
                await self._runner.close()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            raise AgentSessionCloseError("agent session cleanup failed") from error

    async def _consume_events(self, event_stream: AsyncIterator[object]) -> None:
        try:
            try:
                async for event in event_stream:
                    # TODO(T-008): 오디오·중단 이벤트도 이 지점에서 연결합니다.
                    if not self._forward_transcripts(event):
                        return
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._record_failure(
                    AgentSessionStreamError("agent event stream failed"),
                    error_type=type(error).__name__,
                )
                return
            # 종료 요청 없이 스트림이 끝나면 Provider가 먼저 연결을 닫은 것입니다.
            if not self._close_requested:
                self._record_failure(
                    AgentSessionStreamError("agent event stream ended unexpectedly"),
                    error_type="StreamEndedUnexpectedly",
                )
        finally:
            self._end_transcript_stream()

    def _forward_transcripts(self, event: object) -> bool:
        """이벤트의 입력·출력 전사를 큐로 옮기고 계속 소비할지 반환합니다."""
        sources: tuple[tuple[str, Literal["user", "assistant"]], ...] = (
            ("input_transcription", "user"),
            ("output_transcription", "assistant"),
        )
        for attribute, source in sources:
            # 모델 출력은 신뢰하지 않으므로 형태를 방어적으로 읽습니다.
            transcription = getattr(event, attribute, None)
            if transcription is None:
                continue
            text = getattr(transcription, "text", None)
            finished = getattr(transcription, "finished", None)
            if not text and not finished:
                continue
            transcript = AgentTranscript(
                source=source,
                text=text if isinstance(text, str) else "",
                finished=bool(finished),
            )
            try:
                self._transcripts.put_nowait(transcript)
            except asyncio.QueueFull:
                # 소비자가 멈춘 연결은 무한 버퍼링 대신 실패로 종료합니다.
                self._record_failure(
                    AgentSessionStreamError("transcript queue overflow"),
                    error_type="TranscriptQueueOverflow",
                )
                return False
        return True

    def _end_transcript_stream(self) -> None:
        # 큐가 가득 차 신호를 넣지 못해도 close가 펌프 작업을 함께 회수합니다.
        with suppress(asyncio.QueueFull):
            self._transcripts.put_nowait(_TRANSCRIPT_STREAM_END)

    def _record_failure(self, failure: AgentSessionError, *, error_type: str) -> None:
        # 원문 메시지는 남기지 않고 실패 유형만 관측합니다.
        logger.error(
            "cooking_assistant_agent_stream",
            extra={
                "error_code": _AGENT_STREAM_FAILED,
                "error_type": error_type,
            },
        )
        if not self._failure.done():
            self._failure.set_result(failure)

    @staticmethod
    def _consume_close_exception(task: asyncio.Task[None]) -> None:
        if not task.cancelled():
            task.exception()


class AdkAgentSessionFactory:
    """검증된 주체와 문맥으로 연결마다 격리된 ADK 세션을 시작합니다."""

    def __init__(
        self,
        agent_settings: AgentSettings,
        *,
        runtime_builder: AdkRuntimeBuilder | None = None,
    ) -> None:
        self._settings = agent_settings
        self._runtime_builder = runtime_builder or _build_adk_runtime

    async def start(
        self,
        *,
        principal: VerifiedPrincipal,
        prompt_context: PromptContext,
    ) -> AdkAgentSession:
        """프롬프트를 조립하고 ADK 세션·live 스트림을 시작합니다."""
        instruction = build_system_instruction(prompt_context)
        # 연결별 세션 저장소라 충돌은 없지만, 검증된 제품 세션과의 추적 일관성을
        # 위해 cooking_session_id를 ADK 세션 ID로 사용합니다.
        adk_session_id = str(prompt_context.bootstrap_context.session.cooking_session_id)
        bundle: AdkRuntimeBundle | None = None
        try:
            bundle = self._runtime_builder(
                instruction=instruction,
                settings=self._settings,
            )
            await bundle.session_service.create_session(
                app_name=_ADK_APP_NAME,
                user_id=principal.user_id,
                session_id=adk_session_id,
            )
            live_request_queue = LiveRequestQueue()
            event_stream = bundle.runner.run_live(
                user_id=principal.user_id,
                session_id=adk_session_id,
                live_request_queue=live_request_queue,
                run_config=_build_run_config(self._settings),
            )
        except asyncio.CancelledError:
            # 취소 중에도 이미 만들어진 Runner 정리는 독립 작업으로 끝까지 진행합니다.
            if bundle is not None:
                cleanup_task = asyncio.create_task(
                    self._close_runner_after_start_failure(bundle.runner),
                    name="cooking-assistant-agent-start-cleanup",
                )
                with suppress(asyncio.CancelledError):
                    await asyncio.shield(cleanup_task)
            raise
        except Exception as error:
            # 시작에 실패한 연결의 Runner 자원이 누적되지 않게 정리합니다.
            if bundle is not None:
                await self._close_runner_after_start_failure(bundle.runner)
            raise AgentSessionStartError("agent session start failed") from error

        session = AdkAgentSession(
            runner=bundle.runner,
            live_request_queue=live_request_queue,
            event_stream=event_stream,
            close_timeout_seconds=self._settings.close_timeout_seconds,
            live_output_queue_capacity=self._settings.live_output_queue_capacity,
        )
        try:
            await self._probe_startup_failure(session)
        except (asyncio.CancelledError, AgentSessionStartError):
            # start가 반환되기 전에는 수명주기가 세션을 모르는 상태이므로,
            # 소유권 이전 전의 취소·승격 실패 정리는 팩토리가 책임집니다.
            with suppress(AgentSessionError, asyncio.CancelledError):
                await session.close()
            raise
        return session

    async def _probe_startup_failure(self, session: AdkAgentSession) -> None:
        """잘못된 실행 설정처럼 즉시 드러나는 스트림 실패를 시작 실패로 승격합니다.

        이후의 실패는 wait_for_failure가 수명주기에 전달합니다.
        """
        for _ in range(_STARTUP_FAILURE_PROBE_ITERATIONS):
            await asyncio.sleep(0)
        startup_failure = session.startup_failure()
        if startup_failure is not None:
            raise AgentSessionStartError("agent session start failed") from startup_failure

    async def _close_runner_after_start_failure(self, runner: AdkLiveRunner) -> None:
        try:
            async with asyncio.timeout(self._settings.close_timeout_seconds):
                await runner.close()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # 시작 실패가 원래 오류로 보고되도록 정리 실패는 관측만 합니다.
            logger.error(
                "cooking_assistant_agent_start_cleanup",
                extra={
                    "error_code": _AGENT_START_CLEANUP_FAILED,
                    "error_type": type(error).__name__,
                },
            )


__all__ = [
    "AdkAgentSession",
    "AdkAgentSessionFactory",
    "AdkLiveRunner",
    "AdkRuntimeBuilder",
    "AdkRuntimeBundle",
    "AdkSessionService",
]
