"""ADK run_live로 요리비서 에이전트 세션을 시작하고 정리합니다.

ADK·Gemini 타입은 이 어댑터 안에만 두고, application 경계로는
ports의 Protocol과 AgentSessionError 계층만 노출합니다.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Literal, NoReturn, Protocol, TypeAlias

from google.adk.agents import Agent, LiveRequestQueue
from google.adk.agents.live_request_queue import LiveRequest
from google.adk.agents.run_config import RunConfig, StreamingMode
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.telemetry import ContentCapturingMode, TelemetryConfig
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import errors as genai_errors
from google.genai import types

from naembii_ai.config import AgentSettings
from naembii_ai.core.logging import get_logger, log_event
from naembii_ai.modules.cooking_assistant.agent import (
    build_system_instruction,
    render_client_context_update,
)
from naembii_ai.modules.cooking_assistant.application.ports import (
    AgentAudioChunk,
    AgentOutput,
    AgentSessionCloseError,
    AgentSessionError,
    AgentSessionStartError,
    AgentSessionStreamError,
    AgentTokenUsage,
    AgentTranscript,
    AgentTurnCompleted,
    AgentTurnInterrupted,
    AgentTurnStarted,
    ClientCommandExecutor,
    ClientCommandSpec,
)
from naembii_ai.modules.cooking_assistant.domain import (
    ClientCookingContext,
    PromptContext,
    VerifiedPrincipal,
    contains_disallowed_characters,
)

logger = get_logger(__name__)

# 제품 식별자를 외부 추적에 실어도 되는 가명으로 바꾸는 함수입니다.
# 구현(HMAC 키·환경)은 조립 시점이 소유하고 어댑터는 호출만 합니다.
IdentityPseudonymizer: TypeAlias = Callable[[str], str]

# ADK 세션 저장소와 Runner에서 이 capability를 구분하는 내부 이름입니다.
_ADK_APP_NAME = "cooking_assistant"
_AGENT_NAME = "cooking_assistant"

# 이벤트 스트림 소비 중 Provider 실패
_AGENT_STREAM_FAILED = "AGENT_STREAM_FAILED"
# 시작 실패 후 Runner 자원 정리 실패
_AGENT_START_CLEANUP_FAILED = "AGENT_START_CLEANUP_FAILED"

# 한 턴 안에서 중복 함수 호출을 걸러내려고 기억하는 식별자 수의 상한입니다.
# 턴이 닫힐 때 비우므로 정상 세션에서는 몇 개를 넘지 않으며, 이 값을 넘는
# 스트림은 비정상으로 보고 세션을 끝냅니다(오래된 것을 버리면 그 호출이 다시
# 새 호출로 통과해 정지된 명령이 되살아납니다).
_MAX_SEEN_FUNCTION_CALL_IDS = 128


@dataclass(frozen=True, slots=True)
class _OutputStreamEnd:
    """출력 소비자에게 스트림 종료를 알리는 내부 신호입니다."""

    # 이 신호가 온다 -> 더 이상의 에이전트 출력은 없다.


_OUTPUT_STREAM_END = _OutputStreamEnd()


def supports_realtime_text_context(model: str) -> bool:
    """클라이언트 상태를 새 사용자 턴 없이 전달할 수 있는 모델인지 확인합니다.

    현재 단계·영상 위치·타이머 같은 상태는 모델이 참고만 해야 하며, 이 정보만
    보고 새 답변을 시작하면 안 됩니다. 하지만 ADK는 Gemini 3.x Live가 아닌
    모델에서 상태 정보를 "완료된 사용자 메시지"로 전달하므로, 사용자가 말하지
    않아도 모델이 답할 수 있습니다.

    이를 막기 위해 동작을 확인한 Gemini 3.x Live 모델만 허용합니다. 번역 전용
    모델과 경로 형태의 모델 이름은 지원 여부가 확실하지 않아 거부합니다.
    """
    return (
        model.startswith("gemini-3.")
        and "-live" in model
        and not model.startswith("gemini-3.5-live-translate")
    )


def _parse_pcm_sample_rate(mime_type: str) -> int | None:
    """`audio/pcm;rate=24000` 형태에서 샘플레이트를 읽고, PCM이 아니면 None입니다."""
    media_type, _, parameters = mime_type.partition(";")
    if media_type.strip().lower() != "audio/pcm":
        return None
    for parameter in parameters.split(";"):
        key, _, value = parameter.partition("=")
        if key.strip().lower() == "rate" and value.strip().isdigit():
            return int(value.strip())
    return None


class _BoundedLiveRequestQueue(LiveRequestQueue):
    """연결별 bounded 큐 규칙을 ADK 입력 큐에도 적용합니다.

    기본 구현은 무제한 큐라 Provider 전송이 멈춘 연결이 프로세스 메모리를
    계속 키울 수 있습니다. 가득 찬 큐에 대한 send는 QueueFull을 던지며,
    호출부(세션)가 이를 세션 실패로 변환합니다.

    입력 큐가 가득 찬 상태에도 종료 신호를 넣을 수 있도록 처리

    첫 읽기 시점도 함께 알립니다. ADK는 live 연결이 열린 뒤에야 이 큐를
    읽는 송신 루프를 시작하므로, 첫 `get()`은 업스트림이 입력을 받을 준비가
    되었다는 어댑터 안에서 관측 가능한 유일한 신호입니다.
    """

    def __init__(self, *, maxsize: int) -> None:
        super().__init__()
        self._queue: asyncio.Queue[LiveRequest] = asyncio.Queue(maxsize=maxsize)
        self.consumer_started = asyncio.Event()

    async def get(self) -> LiveRequest:
        # 값을 기다리기 전에 신호를 세워, 입력이 아직 없어도 준비를 알립니다.
        self.consumer_started.set()
        # ADK는 gemini 연결 성공을 반환하지 않음
        # -> 따라서 get이 성공한 경우 : 받을 준비가 되었다 -> Ready 이벤트 반환
        return await super().get()

    def close(self) -> None:
        # 종료 신호가 가득 찬 큐에 막히지 않도록 남은 입력을 버리고 닫습니다.
        while True:
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        super().close()


class ClientCommandTool(BaseTool):
    """클라이언트가 실행하는 UI 명령 하나를 모델 도구로 노출합니다.

    도구 본문은 계산하지 않고 application의 브리지에 위임합니다. 인자 검증과
    식별자 발급도 브리지가 담당하므로, 이 어댑터는 SDK 경계 변환만 합니다.
    """

    def __init__(self, *, spec: ClientCommandSpec, executor: ClientCommandExecutor) -> None:
        # response_scheduling을 주지 않아 ADK의 동기 실행 경로를 씁니다. 모델이
        # 결과를 받은 뒤에 말하게 해서, 실행 전 단정과 중복 안내를 막습니다.
        super().__init__(name=spec.name, description=spec.description)
        self._executor = executor
        self._parameters = _build_parameters_schema(spec)

    def _get_declaration(self) -> types.FunctionDeclaration | None:
        return types.FunctionDeclaration(
            name=self.name,
            description=self.description,
            parameters=self._parameters,
            # 미설정으로 두면 Provider 기본값에 의존하게 되므로 명시합니다.
            behavior=types.Behavior.BLOCKING,
        )

    async def run_async(self, *, args: dict[str, Any], tool_context: ToolContext) -> Any:
        return await self._executor.execute(
            call_id=tool_context.function_call_id,
            name=self.name,
            arguments=args or {},
        )


def _build_parameters_schema(spec: ClientCommandSpec) -> types.Schema | None:
    """계약 JSON Schema를 Provider 선언 스키마로 변환합니다.

    변환 과정에서 `additionalProperties: false` 같은 제약은 사라지므로, 모델
    인자의 최종 검증은 계약 모델을 쓰는 application이 계속 담당합니다.
    """
    if spec.parameters_json_schema is None:
        return None
    return types.Schema.from_json_schema(
        json_schema=types.JSONSchema(**dict(spec.parameters_json_schema))
    )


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

    # config.py에 있는 AgentSetings를 사용
    def __call__(
        self,
        *,
        instruction: str,
        settings: AgentSettings,
        tools: Sequence[BaseTool],
    ) -> AdkRuntimeBundle:
        """격리된 Runner 묶음을 반환합니다."""
        ...


def _build_adk_runtime(
    *,
    instruction: str,
    settings: AgentSettings,
    tools: Sequence[BaseTool],
) -> AdkRuntimeBundle:
    """실제 ADK Agent·Runner를 연결마다 새로 만들어 상태 공유를 차단합니다."""
    agent = Agent(
        name=_AGENT_NAME,
        model=settings.model,
        instruction=instruction,
        # 도구는 연결별 브리지에 묶여 있어 Agent도 연결마다 새로 만듭니다.
        tools=list(tools),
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
            # 특정 음성(여성,남성..) 으로 하고 싶으면 config에서 지정 필요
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
        # Gemini Live는 전적으로 Client VAD에 의존 (이중 VAD 방지)
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)
        ),
        session_resumption=(
            types.SessionResumptionConfig() if settings.session_resumption_enabled else None
        ),
        context_window_compression=(
            # 공식문서 : 세션이 길어질 경우, 이 옵션이 켜져 있으면 모델이 멍청해질 수 있음
            types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow())
            if settings.context_window_compression_enabled
            else None
        ),
        # ADK는 프롬프트·응답 본문을 span에 담는 것이 기본값(ON)입니다. 추적을
        # 내보내는 순간 전사와 프롬프트가 그대로 외부로 나가므로 항상 끕니다.
        # 설정으로 열지 않는 이유는, 켤 수 있는 스위치는 언젠가 켜지기
        # 때문입니다. 우리가 고른 내용만 명시적으로 기록합니다.
        telemetry=TelemetryConfig(capture_message_content=ContentCapturingMode.NO_CONTENT),
    )


class AdkAgentSession:
    """연결 하나가 소유하는 live 입력 큐·이벤트 스트림과 정리 경로입니다."""

    def __init__(
        self,
        *,
        runner: AdkLiveRunner,
        live_request_queue: LiveRequestQueue,
        event_stream: AsyncIterator[object],
        upstream_ready: asyncio.Event,
        close_timeout_seconds: float,
        live_output_queue_capacity: int,
        input_audio_mime_type: str,
        output_audio_sample_rate_hz: int,
        client_commands: ClientCommandExecutor,
        transcript_guard_enabled: bool,
    ) -> None:
        self._runner = runner
        self._client_commands = client_commands
        self._live_request_queue = live_request_queue
        # 런타임이 입력 큐를 읽기 시작했음을 알리는 신호입니다(업스트림 준비).
        self._upstream_ready = upstream_ready
        self._close_timeout_seconds = close_timeout_seconds
        self._input_audio_mime_type = input_audio_mime_type
        self._output_audio_sample_rate_hz = output_audio_sample_rate_hz
        self._close_requested = False
        self._close_task: asyncio.Task[None] | None = None
        self._failure: asyncio.Future[AgentSessionError] = (
            asyncio.get_running_loop().create_future()
        )
        # 공개 이벤트 순서의 근거가 되는 단일 출력 큐입니다. 오디오·전사·턴
        # 경계가 도착 순서 그대로 담기며, 실사용량을 넘으면 세션 실패로
        # 처리합니다. +1은 종료 신호 전용 예약석이라 어떤 상태에서도 종료
        # 신호 삽입이 막히지 않습니다.
        self._output_capacity = live_output_queue_capacity
        self._outputs: asyncio.Queue[AgentOutput | _OutputStreamEnd] = asyncio.Queue(
            maxsize=live_output_queue_capacity + 1
        )
        # 응답 턴이 열려 있는지 추적해 시작·완료 신호를 한 번씩만 내보냅니다.
        self._turn_open = False
        # 중단 뒤 Provider가 흘려보내는 취소된 턴의 전사 flush를 폐기하기 위한
        # 상태입니다(계약 Barge-in 규칙). 클라이언트 신호 타이밍에 의존하지
        # 않도록, 새 생성이 시작됐다는 증거인 다음 오디오 도착에서 해제합니다.
        self._suppress_assistant_transcripts = False
        # ADK가 finished 전사에 누적 전문을 다시 실어 보내는 경우를 구분하려고
        # 방향별로 델타 전달 여부를 기억합니다.
        self._transcript_delta_seen: dict[str, bool] = {"user": False, "assistant": False}
        # 어시스턴트 전사에서 내부 도구 응답 유출을 걸러내는 가드의 상태입니다.
        # 켜져 있을 때 허용 문자셋 밖 기호가 보이면 그 조각부터 턴 끝까지의
        # 전사를 모두 버리고, 차단 전환 시점에 빈 완료 신호를 한 번 내보냅니다.
        self._transcript_guard_enabled = transcript_guard_enabled
        # NOTE: 이번 턴이 차단됐는지 판단 여부, 만약 차단이다 -> 이번 턴은 모두
        # 폐기 , 이렇게 하는 이유는 응답이 스트리밍 단위로 오기 때문에 유출
        # 부분을 걸러낼 수 없음
        self._assistant_transcript_blocked = False
        # 진행 중인 턴에서 이미 관측한 함수 호출 식별자입니다. 같은 호출이
        # 부분·최종 이벤트로 두 번 오더라도 턴을 두 번 열거나 관측을 두 번
        # 기록하지 않게 막습니다. 턴이 닫히면 비웁니다.
        self._seen_function_call_ids: dict[str, None] = {}
        # run_live 제너레이터는 첫 소비 시점에 Provider 연결을 열기 때문에
        # 세션 시작과 동시에 소비 작업을 시작합니다.
        # 백그라운드에서 돌면서 이벤트 있으면 바로바로 처리
        self._event_task = asyncio.create_task(
            self._consume_events(event_stream),
            name="cooking-assistant-agent-events",
        )

    def startup_failure(self) -> AgentSessionError | None:
        """시작 직후 이미 기록된 실패가 있으면 반환합니다."""
        if self._failure.done():
            return self._failure.result()
        return None

    async def wait_until_upstream_ready(self, timeout_seconds: float) -> None:
        """런타임이 입력을 읽기 시작할 때까지 기다리고 실패는 시작 실패로 올립니다.

        ADK는 live 연결을 연 뒤에야 입력 큐를 읽는 송신 루프에 들어가므로,
        이 대기는 "업스트림이 입력을 받을 준비가 됐다"는 뜻입니다. Provider의
        setupComplete 수신 자체는 ADK가 노출하지 않아 관측할 수 없습니다.
        시간제한을 두어, 응답 없는 업스트림이 연결을 매달아두지 못하게 합니다.
        """
        ready_task = asyncio.create_task(
            self._upstream_ready.wait(),
            # 오디오를 큐에 넣어도 ADK가 읽을 수 있다 !
            name="cooking-assistant-agent-upstream-ready",
        )
        # 대기 중 기록된 스트림 실패도 함께 관측합니다(shield는 wait_for_failure가 담당).
        failure_task = asyncio.create_task(
            self.wait_for_failure(),
            name="cooking-assistant-agent-start-failure",
        )

        # 둘 중에 먼저 성공하는 조건, 그게 아니라면 10초 이후 세션 실패로 반환
        try:
            async with asyncio.timeout(timeout_seconds):
                done, _ = await asyncio.wait(
                    {ready_task, failure_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
        except TimeoutError:
            raise AgentSessionStartError("agent session upstream did not become ready") from None
        finally:
            for task in (ready_task, failure_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(ready_task, failure_task, return_exceptions=True)

        if failure_task in done:
            raise AgentSessionStartError("agent session start failed") from failure_task.exception()

    async def outputs(self) -> AsyncIterator[AgentOutput]:
        """스트림이 끝날 때까지 출력 조각을 도착 순서대로 내보냅니다."""
        while True:
            item = await self._outputs.get()
            if isinstance(item, _OutputStreamEnd):
                return
            yield item

    def send_audio_chunk(self, data: bytes) -> None:
        """사용자 오디오 한 조각을 Provider 입력 큐로 전달합니다."""
        if self._close_requested:
            return
        try:
            self._live_request_queue.send_realtime(
                types.Blob(data=data, mime_type=self._input_audio_mime_type)
            )
        except asyncio.QueueFull:
            self._record_input_overflow()

    def update_client_context(self, context: ClientCookingContext) -> None:
        """발화 시점 진행 상태를 realtime 텍스트로 Provider 대화에 넣습니다.

        오디오와 같은 realtime 채널로 보내야 발화 경계(activity) 안에 들어가고,
        모델이 이 텍스트 자체에 답해 버리지 않습니다. ADK는 단일 텍스트 파트
        Content를 그 채널로 보내며, 그 조건은 팩토리가 시작 단계에서 확인합니다.
        """
        if self._close_requested:
            return
        try:
            self._live_request_queue.send_content(
                types.Content(
                    role="user",
                    parts=[types.Part(text=render_client_context_update(context))],
                )
            )
        except asyncio.QueueFull:
            self._record_input_overflow()

    def start_user_activity(self) -> None:
        """클라이언트 VAD의 발화 시작 신호를 Provider에 전달합니다."""
        if self._close_requested:
            return
        try:
            self._live_request_queue.send_activity_start()
        except asyncio.QueueFull:
            self._record_input_overflow()

    def end_user_activity(self) -> None:
        """클라이언트 VAD의 발화 종료 신호를 Provider에 전달합니다."""
        if self._close_requested:
            return
        try:
            self._live_request_queue.send_activity_end()
        except asyncio.QueueFull:
            self._record_input_overflow()

    def _record_input_overflow(self) -> None:
        # Provider 전송이 밀린 연결은 무한 버퍼링 대신 세션 실패로 끝냅니다.
        self._record_failure(
            AgentSessionStreamError("live input queue overflow"),
            error_type="LiveInputQueueOverflow",
            diagnostic_message="Provider input queue was full; the session cannot keep up.",
        )

    async def wait_for_failure(self) -> NoReturn:
        """Provider 스트림이 중단될 때까지 기다린 뒤 typed 오류를 냅니다."""
        # 제미나이 측에서 끊긴 경우 이벤트 기록이 필요하다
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
            """
            정상 종료 신호
            → 일정 시간 대기
            → 안 끝나면 강제 취소
            → 취소된 Task 회수
            → Runner 명시적 종료
            """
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
                    if not self._forward_outputs(event):
                        return
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._record_failure(
                    AgentSessionStreamError("agent event stream failed"),
                    error_type=type(error).__name__,
                    diagnostic_message="Provider event stream raised an unexpected exception.",
                    provider_error_code=_safe_provider_error_code(error),
                    exc_info=True,
                )
                return
            # 종료 요청 없이 스트림이 끝나면 Provider가 먼저 연결을 닫은 것입니다.
            if not self._close_requested:
                self._record_failure(
                    AgentSessionStreamError("agent event stream ended unexpectedly"),
                    error_type="StreamEndedUnexpectedly",
                    diagnostic_message="Provider closed the event stream before a close request.",
                )
        finally:
            self._end_output_stream()  # 이벤트 소비하고 나서, 클라이언트로 전송

    def _forward_outputs(self, event: object) -> bool:
        """이벤트의 오디오·전사·턴 경계를 큐로 옮기고 계속 소비할지 반환합니다."""
        # 사용량만 담긴 이벤트가 따로 옵니다. 내용도 턴 경계도 없어서 아래
        # 처리를 그대로 통과하지만, 그러면 조용히 버려집니다. ADK는 live
        # 경로에서 사용량을 span에 남기지 않으므로 여기서 꺼내야 합니다.
        # 꺼내기만 하고 큐에는 턴 경계를 정한 뒤에 넣습니다(아래 참고).
        usage = self._extract_token_usage(event)
        interrupted = bool(getattr(event, "interrupted", None))
        if interrupted:
            # 계약상 중단된 턴은 종단 이벤트 없이 폐기합니다. 같은 이벤트에
            # 실려 온 오디오와 뒤따르는 취소된 턴의 전사 flush도 전달하지
            # 않습니다. Provider는 중단 이후 옛 턴의 오디오를 더 보내지
            # 않으므로, 스트림에서 다음 오디오가 곧 새 턴의 시작입니다.
            self._suppress_assistant_transcripts = True
            # 턴이 닫히므로 전사 가드도 무조건 초기화합니다. _turn_open 게이트
            # 안에 두면 열리지 않은 턴에서 걸린 차단이 다음 턴까지 이어집니다.
            self._assistant_transcript_blocked = False
            # 턴이 닫히면 그 턴의 중복 판별 근거도 함께 버립니다.
            self._seen_function_call_ids.clear()
            if self._turn_open:
                # 중단된 턴도 토큰은 이미 썼습니다. 이 턴이 닫히기 전에 넣어야
                # 그 몫으로 남습니다(전사를 버리는 것과 사용량 회계는 별개입니다).
                if usage is not None and not self._enqueue_output(usage):
                    return False
                usage = None
                self._turn_open = False
                if not self._enqueue_output(AgentTurnInterrupted()):
                    return False
        else:
            # 만약 interruption이 아니라면, 새로운 대화 turn
            audio_chunks = self._extract_audio_chunks(event)
            if audio_chunks is None:
                # 계약(24kHz PCM) 밖 형식은 그대로 내보내지 않고 세션을 끝냅니다.
                self._record_failure(
                    AgentSessionStreamError("unexpected provider audio format"),
                    error_type="ProviderAudioFormatMismatch",
                    diagnostic_message="Provider audio did not match the contracted PCM format.",
                )
                return False
            call_ids = self._new_function_call_ids(event)
            if call_ids is None:
                # 한 턴에서 중복 판별 한도를 넘겼습니다. 오래된 식별자를 버리면
                # 그 호출이 다시 "새 호출"로 통과할 수 있으므로(정지된 옛 턴의
                # 명령이 되살아남), 자격을 되살리는 대신 세션을 끝냅니다.
                #
                # TODO: 논의 필요, 어떤 에이전트가 함수를 여러 번 호출시켰다고 해서
                # 세션을 종료시키는게 맞을지?
                self._record_failure(
                    AgentSessionStreamError("too many function calls in one turn"),
                    error_type="FunctionCallDeduplicationOverflow",
                    diagnostic_message="One turn exceeded the function-call deduplication limit.",
                )
                return False
            if call_ids:
                # 관측 순서가 그대로 인과 순서가 되도록 await 없이 즉시 등록합니다.
                # 런타임은 이 이벤트를 내보낸 뒤에야 도구 태스크를 만들기 때문에,
                # 도구 안에서 세대를 읽으면 그사이 시작된 발화를 지나칩니다.
                self._client_commands.observe_pending_calls(call_ids)
                # 함수 호출도 새 생성이 시작됐다는 증거입니다.
                self._suppress_assistant_transcripts = False
                # 계약상 tool.call보다 response.started가 먼저 나가야 하므로,
                # 오디오가 없는 도구 전용 턴도 여기서 엽니다.
                if not self._turn_open:
                    self._turn_open = True
                    if not self._enqueue_output(AgentTurnStarted()):
                        return False

            # 함수 호출이 없는 부분(바로 오디오로 넘어감)
            for data in audio_chunks:
                # 새 오디오는 새 생성이 시작됐다는 증거이므로 전사 억제를 풉니다.
                self._suppress_assistant_transcripts = False
                # 첫 오디오가 턴을 열어 response.started가 항상 선행하게 합니다.
                if not self._turn_open:
                    self._turn_open = True
                    if not self._enqueue_output(AgentTurnStarted()):
                        return False
                if not self._enqueue_output(AgentAudioChunk(data=data)):
                    return False
        # 사용량은 턴 시작 뒤, 턴 완료 앞에 넣습니다. 한 이벤트가 첫 오디오와
        # 사용량을 함께 실어 오는 경우가 있어, 앞에 넣으면 아직 열리지 않은
        # 턴의 사용량이 되어 어느 응답의 것인지 알 수 없게 됩니다.
        # (중단 경로는 위에서 이미 넣고 usage를 비웠습니다.)
        if usage is not None and not self._enqueue_output(usage):
            return False
        if not self._forward_transcripts(event):
            return False
        if bool(getattr(event, "turn_complete", None)) and not interrupted:
            # 턴 경계에서 전사 가드를 무조건 초기화합니다. 공개 이벤트 생성은
            # 아래에서 _turn_open으로 거르지만, 가드는 턴이 열렸는지와 무관하게
            # 다음 턴을 깨끗한 상태로 시작해야 합니다.
            self._assistant_transcript_blocked = False
            if self._turn_open:
                # 출력 없는 턴 완료(빈 턴·중복 신호)는 공개 이벤트를 만들지 않습니다.
                # 턴이 닫히면 그 턴의 중복 판별 근거도 함께 버립니다.
                self._seen_function_call_ids.clear()
                self._turn_open = False
                if not self._enqueue_output(AgentTurnCompleted()):
                    return False
        return True

    @staticmethod
    def _extract_token_usage(event: object) -> AgentTokenUsage | None:
        """이벤트에 실린 Provider 사용량을 SDK 무관 형태로 옮깁니다.

        값의 의미(누적인지 증분인지)는 해석하지 않고 관측한 그대로 넘깁니다.
        모델 출력은 신뢰하지 않으므로 형태를 방어적으로 읽습니다.
        """
        usage = getattr(event, "usage_metadata", None)
        if usage is None:
            return None

        def count(name: str) -> int | None:
            value = getattr(usage, name, None)
            return value if isinstance(value, int) else None

        def by_modality(name: str) -> dict[str, int]:
            details = getattr(usage, name, None)
            if not isinstance(details, list):
                return {}
            counts: dict[str, int] = {}
            for detail in details:
                modality = getattr(detail, "modality", None)
                token_count = getattr(detail, "token_count", None)
                if modality is None or not isinstance(token_count, int):
                    continue
                key = getattr(modality, "value", None) or str(modality)
                counts[str(key)] = token_count
            return counts

        return AgentTokenUsage(
            prompt_tokens=count("prompt_token_count"),
            response_tokens=count("candidates_token_count"),
            total_tokens=count("total_token_count"),
            cached_tokens=count("cached_content_token_count"),
            thoughts_tokens=count("thoughts_token_count"),
            tool_use_prompt_tokens=count("tool_use_prompt_token_count"),
            prompt_tokens_by_modality=by_modality("prompt_tokens_details"),
            response_tokens_by_modality=by_modality("candidates_tokens_details"),
        )

    def _extract_audio_chunks(self, event: object) -> list[bytes] | None:
        """이벤트에서 계약 형식의 오디오 조각을 꺼내고, 형식 위반이면 None입니다."""
        content = getattr(event, "content", None)
        if content is None or getattr(content, "role", None) == "user":
            return []
        parts = getattr(content, "parts", None)
        if not parts:
            return []
        chunks: list[bytes] = []
        for part in parts:
            inline_data = getattr(part, "inline_data", None)
            if inline_data is None:
                continue
            mime_type = getattr(inline_data, "mime_type", None)
            data = getattr(inline_data, "data", None)
            if (
                not isinstance(mime_type, str)
                or _parse_pcm_sample_rate(mime_type) != self._output_audio_sample_rate_hz
            ):
                return None
            if isinstance(data, bytes | bytearray) and data:
                chunks.append(bytes(data))
        return chunks

    def _new_function_call_ids(self, event: object) -> list[str] | None:
        """이벤트에서 아직 보지 못한 함수 호출 식별자만 꺼냅니다.

        모델 출력은 신뢰하지 않으므로 형태를 방어적으로 읽고, 식별자가 없는
        호출은 상관할 방법이 없어 건너뜁니다. 한 턴의 중복 판별 한도를 넘으면
        None을 돌려주어 호출부가 세션을 끝내게 합니다.
        """
        content = getattr(event, "content", None)
        if content is None or getattr(content, "role", None) == "user":
            # role=user인 이벤트는 함수 응답 등 우리가 되돌려 보낸 입력입니다.
            return []
        parts = getattr(content, "parts", None)
        if not parts:
            return []
        call_ids: list[str] = []
        for part in parts:
            function_call = getattr(part, "function_call", None)
            if function_call is None:
                continue
            call_id = getattr(function_call, "id", None)
            if not isinstance(call_id, str) or not call_id:
                continue
            if call_id in self._seen_function_call_ids:
                continue
            if len(self._seen_function_call_ids) >= _MAX_SEEN_FUNCTION_CALL_IDS:
                return None
            self._seen_function_call_ids[call_id] = None
            call_ids.append(call_id)
        return call_ids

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
            raw_text = getattr(transcription, "text", None)
            text = raw_text if isinstance(raw_text, str) else ""
            finished = bool(getattr(transcription, "finished", None))
            if not text and not finished:
                # 끝나지 않았으면 다시 추출
                continue
            if source == "assistant" and self._suppress_assistant_transcripts:
                # 취소된 턴의 잔여 전사는 폐기합니다. 다음 턴의 finished가
                # 잘못 비워지지 않도록 델타 추적도 함께 초기화합니다.
                self._transcript_delta_seen[source] = False
                """
                중간 전사: "안녕"
                중간 전사: "하세요" <- Delta로 기억하기
                최종 전사: "안녕하세요"
                """
                continue
            if source == "assistant" and self._transcript_guard_enabled:
                if self._assistant_transcript_blocked:
                    # 차단된 턴의 후속 조각은 델타든 최종이든 모두 버립니다.
                    # 특히 ADK가 finished에 다시 싣는 누적 전문이 이 경로로
                    # 오므로, 아래 finished 처리로 흘려보내면 차단이 무의미해집니다.
                    self._transcript_delta_seen[source] = False
                    continue
                if contains_disallowed_characters(text):
                    # 허용 문자셋 밖 기호는 내부 도구 응답 유출의 구조적
                    # 신호입니다(도메인 정책 transcript_guard). 조각 전체를
                    # 버리고, 클라이언트 캡션은 빈 완료 신호로 닫습니다.
                    # sanitized 표식은 관측 어댑터가 가드 발동 기록에 씁니다.
                    self._assistant_transcript_blocked = True
                    self._transcript_delta_seen[source] = False
                    if not self._enqueue_output(
                        AgentTranscript(source=source, text="", finished=True, sanitized=True)
                    ):
                        return False
                    continue
            if finished:
                # ADK는 델타를 보낸 뒤 finished에 누적 전문을 다시 실을 수 있어,
                # 델타를 이미 전달했다면 빈 완료 신호로 바꿔 중복을 막습니다.
                emitted_text = "" if self._transcript_delta_seen[source] else text
                self._transcript_delta_seen[source] = False
                transcript = AgentTranscript(source=source, text=emitted_text, finished=True)
            else:
                if text:
                    self._transcript_delta_seen[source] = True
                transcript = AgentTranscript(source=source, text=text, finished=False)
            if not self._enqueue_output(transcript):
                return False
        return True

    def _enqueue_output(self, output: AgentOutput) -> bool:
        # 실사용량 검사로 예약석(+1)을 데이터가 차지하지 못하게 지킵니다.
        if self._outputs.qsize() >= self._output_capacity:
            # 소비자가 멈춘 연결은 무한 버퍼링 대신 실패로 종료합니다.
            self._record_failure(
                AgentSessionStreamError("agent output queue overflow"),
                error_type="AgentOutputQueueOverflow",
                diagnostic_message="Output queue was full; the client consumer stalled.",
            )
            return False
        self._outputs.put_nowait(output)
        return True

    def _end_output_stream(self) -> None:
        # 데이터는 실사용량까지만 들어오므로 항상 성공합니다.
        # (대기 없는 삽입이라 취소된 정리 경로에서도 멈추지 않습니다.)
        with suppress(asyncio.QueueFull):
            self._outputs.put_nowait(_OUTPUT_STREAM_END)

    def _record_failure(
        self,
        failure: AgentSessionError,
        *,
        error_type: str,
        diagnostic_message: str,
        provider_error_code: int | None = None,
        # 예상하지 못한 예외를 잡은 자리에서만 켭니다. 큐 초과나 형식 위반처럼
        # 이미 알고 있는 조건에는 요약을 남기지 않습니다.
        exc_info: bool = False,
    ) -> None:
        # 원문 메시지는 남기지 않고 실패 유형과 발생 위치만 관측합니다.
        log_event(
            logger,
            logging.ERROR,
            "cooking_assistant_agent_stream",
            error_code=_AGENT_STREAM_FAILED,
            diagnostic_message=diagnostic_message,
            error_type=error_type,
            provider_error_code=provider_error_code,
            exc_info=exc_info,
        )
        if not self._failure.done():
            self._failure.set_result(failure)

    @staticmethod
    def _consume_close_exception(task: asyncio.Task[None]) -> None:
        if not task.cancelled():
            task.exception()


def _safe_provider_error_code(error: Exception) -> int | None:
    """Provider 응답 본문 없이 GenAI 숫자 오류 코드만 반환합니다."""
    if not isinstance(error, genai_errors.APIError):
        return None
    code = error.code
    if isinstance(code, bool) or not isinstance(code, int):
        return None
    return code


class AdkAgentSessionFactory:
    """검증된 주체와 문맥으로 연결마다 격리된 ADK 세션을 시작합니다."""

    def __init__(
        self,
        agent_settings: AgentSettings,
        *,
        input_audio_mime_type: str,
        output_audio_sample_rate_hz: int,
        client_command_specs: Sequence[ClientCommandSpec] = (),
        runtime_builder: AdkRuntimeBuilder | None = None,
        # ADK가 span에 싣는 식별자를 가명으로 바꾸기 위한 재료입니다. 없으면
        # 원본을 그대로 쓰던 기존 동작을 유지합니다(추적 미사용 배포).
        identity_pseudonymizer: IdentityPseudonymizer | None = None,
    ) -> None:
        if not supports_realtime_text_context(agent_settings.model):
            # 발화마다 진행 상태를 넣는 경로가 이 모델에서 어떻게 전송될지
            # 확실하지 않으면, 첫 사용자 연결이 아니라 프로세스 시작에서 막습니다.
            raise ValueError("configured model does not support realtime text context updates")
        self._settings = agent_settings
        # 공개 오디오 계약(전송 계층 소유)은 조립 시점에 값으로 주입받아,
        # 어댑터가 특정 전송 버전에 직접 의존하지 않게 합니다.
        self._input_audio_mime_type = input_audio_mime_type
        self._output_audio_sample_rate_hz = output_audio_sample_rate_hz
        # 도구 카탈로그도 같은 이유로 주입받습니다(이름·인자 스키마는 공개 계약 소유).
        self._client_command_specs = tuple(client_command_specs)
        self._identity_pseudonymizer = identity_pseudonymizer
        self._runtime_builder = runtime_builder or _build_adk_runtime

    async def start(
        self,
        *,
        principal: VerifiedPrincipal,
        prompt_context: PromptContext,
        client_commands: ClientCommandExecutor,
    ) -> AdkAgentSession:
        """프롬프트를 조립하고 ADK 세션·live 스트림을 시작합니다."""
        instruction = build_system_instruction(prompt_context)
        tools = [
            ClientCommandTool(spec=spec, executor=client_commands)
            for spec in self._client_command_specs
        ]
        # 연결별 세션 저장소라 충돌은 없지만, 검증된 제품 세션과의 추적 일관성을
        # 위해 cooking_session_id에서 파생한 값을 ADK 세션 ID로 사용합니다.
        #
        # ADK는 이 두 식별자를 자동 span 속성에 그대로 싣습니다. 추적을 외부로
        # 내보내는 배포에서는 원본 제품 식별자가 함께 나가므로, 같은 세션을
        # 하나로 묶는 성질은 유지하면서 되돌리기 어려운 가명으로 바꿉니다.
        # (`NO_CONTENT`는 본문만 막고 식별자 속성은 막지 않습니다.)
        pseudonymizer = self._identity_pseudonymizer
        raw_session_id = str(prompt_context.bootstrap_context.session.cooking_session_id)
        adk_session_id = pseudonymizer(raw_session_id) if pseudonymizer else raw_session_id
        adk_user_id = pseudonymizer(principal.user_id) if pseudonymizer else principal.user_id
        bundle: AdkRuntimeBundle | None = None
        try:
            bundle = self._runtime_builder(
                instruction=instruction,
                settings=self._settings,
                tools=tools,
            )
            await bundle.session_service.create_session(
                app_name=_ADK_APP_NAME,
                user_id=adk_user_id,
                session_id=adk_session_id,
            )
            live_request_queue = _BoundedLiveRequestQueue(
                maxsize=self._settings.live_input_queue_capacity
            )
            event_stream = bundle.runner.run_live(
                # 최종적으로 각 요리마다 Gemini 실행
                user_id=adk_user_id,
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
            # 생성한 Runner 를 보관
            runner=bundle.runner,
            live_request_queue=live_request_queue,
            event_stream=event_stream,
            upstream_ready=live_request_queue.consumer_started,
            close_timeout_seconds=self._settings.close_timeout_seconds,
            live_output_queue_capacity=self._settings.live_output_queue_capacity,
            input_audio_mime_type=self._input_audio_mime_type,
            output_audio_sample_rate_hz=self._output_audio_sample_rate_hz,
            client_commands=client_commands,
            transcript_guard_enabled=self._settings.transcript_guard_enabled,
        )
        try:
            # 업스트림이 입력을 받을 준비를 마칠 때까지 기다립니다. 잘못된 모델명이나
            # 설정 오류처럼 연결 단계에서 드러나는 실패도 여기서 시작 실패가 됩니다.
            await self._await_upstream_ready(session)
        except (asyncio.CancelledError, AgentSessionStartError):
            # start가 반환되기 전에는 수명주기가 세션을 모르는 상태이므로,
            # 소유권 이전 전의 취소·승격 실패 정리는 팩토리가 책임집니다.
            with suppress(AgentSessionError, asyncio.CancelledError):
                await session.close()
            raise
        return session

    async def _await_upstream_ready(self, session: AdkAgentSession) -> None:
        """assistant.ready를 보내기 전에 업스트림 준비와 초기 실패를 확인합니다.

        ADK는 live 연결이 열린 뒤에 입력 큐를 읽기 시작하므로, 첫 읽기 신호가
        오면 업스트림이 사용자 오디오를 받을 수 있는 상태입니다. 이후의 실패는
        wait_for_failure가 수명주기에 전달합니다.
        """
        await session.wait_until_upstream_ready(self._settings.upstream_ready_timeout_seconds)

    async def _close_runner_after_start_failure(self, runner: AdkLiveRunner) -> None:
        try:
            async with asyncio.timeout(self._settings.close_timeout_seconds):
                await runner.close()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # 시작 실패가 원래 오류로 보고되도록 정리 실패는 관측만 합니다.
            log_event(
                logger,
                logging.ERROR,
                "cooking_assistant_agent_start_cleanup",
                error_code=_AGENT_START_CLEANUP_FAILED,
                diagnostic_message="Runner cleanup failed after the session start failure.",
                error_type=type(error).__name__,
                exc_info=True,
            )


__all__ = [
    "AdkAgentSession",
    "AdkAgentSessionFactory",
    "AdkLiveRunner",
    "AdkRuntimeBuilder",
    "AdkRuntimeBundle",
    "AdkSessionService",
    "ClientCommandTool",
    "supports_realtime_text_context",
]
