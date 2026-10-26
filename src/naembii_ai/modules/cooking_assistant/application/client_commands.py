"""모델의 UI 명령을 클라이언트 실행으로 위임하는 연결별 브리지입니다.

도구를 실행하는 주체는 서버가 아니라 클라이언트이므로, 등록된 도구는 계산하고
값을 돌려주는 함수가 아니라 `tool.call` 발행 → 클라이언트 왕복 대기 →
`tool.result` 상관으로 이어지는 비동기 브리지입니다. 이 객체는 연결 하나에만
속하며 다른 연결과 공유하지 않습니다.
"""

import asyncio
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID, uuid4

from pydantic import TypeAdapter, ValidationError

from naembii_ai.core.logging import get_logger, log_event
from naembii_ai.modules.cooking_assistant.api.v1.protocol.client_events import ToolResultPayload
from naembii_ai.modules.cooking_assistant.api.v1.protocol.server_events import ToolCallEvent
from naembii_ai.modules.cooking_assistant.api.v1.protocol.tool_events import ToolCallPayload

from .ports import CookingAssistantTelemetry, NullCookingAssistantTelemetry
from .session_runtime import SessionRuntime, SessionRuntimeError

logger = get_logger(__name__)

# 모델이 읽는 실패 사유입니다. 공개 명세서의 error_code와 달리 클라이언트로 나가지
# 않고 FunctionResponse로만 전달됩니다.
# 모델이 만든 이름·인자가 계약을 벗어남
_INVALID_ARGUMENTS: Final = "INVALID_ARGUMENTS"
# 레시피에 없는 단계로 이동 요청
_STEP_NOT_IN_RECIPE: Final = "STEP_NOT_IN_RECIPE"
# 타이머 요청이 제품 상한(99분 59초)을 넘음
_TIMER_DURATION_EXCEEDED: Final = "TIMER_DURATION_EXCEEDED"
# seek 위치가 레시피 영상 구간의 끝을 넘음
_SEEK_POSITION_OUT_OF_RANGE: Final = "SEEK_POSITION_OUT_OF_RANGE"
# 동시에 대기할 수 있는 명령 수 초과
_TOO_MANY_PENDING_COMMANDS: Final = "TOO_MANY_PENDING_COMMANDS"
# 사용자가 말을 시작해 이 명령이 무효가 됨
_INTERRUPTED_BY_USER: Final = "INTERRUPTED_BY_USER"
# 제한 시간 안에 클라이언트 결과가 오지 않음
_CLIENT_TIMEOUT: Final = "CLIENT_TIMEOUT"
# 종료가 시작되어 새 명령을 보낼 수 없음
_ASSISTANT_CLOSING: Final = "ASSISTANT_CLOSING"
# 연결별 런타임이 명령을 전송하지 못함
_COMMAND_TRANSPORT_FAILED: Final = "COMMAND_TRANSPORT_FAILED"
# 발행 전에 그 응답이 이미 끝나 계약 순서를 지킬 수 없음
_RESPONSE_CLOSED: Final = "RESPONSE_CLOSED"
# 어느 발화에 속한 호출인지 확정할 관측 근거가 없음
_UNVERIFIED_CALL_ORIGIN: Final = "UNVERIFIED_CALL_ORIGIN"

# 응답이 열리기를 기다리다 중단된 명령을 관측 로그에서 구분하는 코드입니다.
_CLIENT_COMMAND_REJECTED: Final = "CLIENT_COMMAND_REJECTED"
# 상관되지 않는 tool.result 수신
_CLIENT_COMMAND_RESULT_UNMATCHED: Final = "CLIENT_COMMAND_RESULT_UNMATCHED"

_TOOL_CALL_ADAPTER: TypeAdapter[ToolCallPayload] = TypeAdapter(ToolCallPayload)

# 요리비서를 호출어 대기로 돌려보내는 명령입니다. 이 명령이 나간 뒤의 응답
# 음성과 자막은 클라이언트로 보내지 않습니다.
_STANDBY_COMMAND: Final = "assistant.standby"

# 실행되지 않은 함수 호출 관측 기록의 연결별 상한입니다. 대기 명령 수 상한과
# 달리 이쪽은 순수 메모리 방어이므로 넉넉하게 둡니다.
_MAX_OBSERVED_CALLS: Final = 64

# 클라이언트 타이머의 최대 시간입니다. 99분 59초는 환경마다 달라지는 값이 아닌
# 제품 불변식이므로 설정이 아니라 여기에 둡니다.
# ms 단위로 변환
# 코드 직관적으로 볼 수 있도록 곱하기로 표시
_MAX_TIMER_DURATION_MS: Final = (99 * 60 + 59) * 1000


@dataclass(frozen=True, slots=True)
class _Cancelled:
    """대기가 결과 없이 끝났음을 값으로 알립니다.

    Future에 예외를 심으면 회수되지 않은 예외 경고가 생길 수 있어, 취소도
    정상 결과값으로 표현합니다.
    """

    error_code: str


@dataclass(frozen=True, slots=True)
class _Observation:
    """어댑터가 함수 호출을 관측한 순간의 입력 상태입니다."""

    utterance_generation: int
    # 사용자가 말하는 중이었는지입니다. 클라이언트가 발화 경계를 정하는 동안에는
    # Provider가 새 응답을 만들지 않으므로, 이때 관측된 호출은 발화 전 턴의 것입니다.
    during_utterance: bool


@dataclass(frozen=True, slots=True)
class _CommandOutcome:
    """모델에 돌려줄 결과와, 그 명령이 어느 응답에서 나갔는지입니다.

    발행 전에 거절된 호출에는 응답이 없습니다. 발행된 뒤 늦게 끝난 호출은
    그사이 응답이 바뀌었을 수 있어, 지금 열린 응답이 아니라 이 값으로
    귀속시켜야 남의 응답에 붙지 않습니다.
    """

    result: Mapping[str, Any]
    interaction_id: UUID | None = None


@dataclass(slots=True)
class _PendingCommand:
    """발행된 명령 하나의 대기 상태입니다."""

    command_id: UUID
    result: "asyncio.Future[ToolResultPayload | _Cancelled]"


class ClientCommandBridge:
    """연결 하나의 UI 명령 발행·상관·취소를 소유합니다."""

    def __init__(
        self,
        *,
        runtime: SessionRuntime,
        allowed_step_indexes: frozenset[int],
        # seek 상한입니다. Backend 계약상 모든 단계에 영상 끝 시각이 있어,
        # bootstrap이 준 단계들의 video_end_ms 최댓값이 들어옵니다.
        max_seek_position_ms: int,
        timeout_seconds: float,
        max_pending_commands: int,
        # 이 브리지와 같은 연결에 속한 관측입니다. 추적을 끈 배포는 아무 일도
        # 하지 않는 구현이 들어옵니다.
        telemetry: CookingAssistantTelemetry | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_pending_commands <= 0:
            raise ValueError("max_pending_commands must be positive")
        if max_seek_position_ms < 0:
            raise ValueError("max_seek_position_ms must be non-negative")

        self._telemetry = telemetry or NullCookingAssistantTelemetry()
        self._runtime = runtime
        self._allowed_step_indexes = allowed_step_indexes
        self._max_seek_position_ms = max_seek_position_ms
        self._timeout_seconds = timeout_seconds
        self._max_pending_commands = max_pending_commands  # 최대 동시 실행 가능한 명령 개수

        # 발화 세대입니다. 사용자가 말을 시작할 때마다 올라가며, 명령이 어느
        # 발화에 속하는지 판단하는 서버측 기준이 됩니다.

        # interaction_id와 역할이 겹쳐 보이지만 다릅니다. interaction_id는 모델이
        # 출력을 시작해야 생기는 "응답"의 식별자이고, 이 값은 사용자가 말을 시작한
        # 순간 올라가는 "입력"의 경계입니다. 둘 사이(발화 시작 ~ Provider의 새 출력)
        # 구간에는 열린 interaction이 없어서, 끼어들기를 지나친 옛 호출인지를
        # interaction_id로는 판별할 수 없습니다.
        self._utterance_generation = 0

        # 사용자가 진행 중인 응답을 끊었지만 Provider가 아직 중단을 확인해 주지
        # 않은 구간입니다. 이 구간의 명령은 옛 턴의 것일 수 있어 발행하지 않습니다.
        self._barge_in_pending = False
        self._closing = False
        # 사용자 발화가 열려 있는지입니다(input_audio.started부터 ended까지).
        self._utterance_open = False

        # 대기 전환이 나간 뒤 다음 사용자 발화 전까지의 응답 출력은 보내지 않습니다.
        # Provider가 도구 턴과 말 턴을 나눠 보내도 뒤 턴까지 조용하게 합니다.
        self._silenced_until_utterance = False
        # 대기 전환이 나간 응답입니다. 다음 발화가 시작돼도 이 응답이 끝날 때까지는
        # 그 남은 출력을 보내지 않습니다.
        self._silenced_interaction_id: UUID | None = None

        # 어댑터가 함수 호출을 관측한 시점의 입력 상태입니다(도구 실행보다 먼저).
        self._observations: dict[str, _Observation] = {}
        # 지금 열려 있는 응답 interaction입니다. tool.call보다 response.started가
        # 먼저 나가야 한다는 계약을 지키는 근거입니다.
        self._open_interaction_id: UUID | None = None
        self._gate_waiters: list[asyncio.Future[UUID | _Cancelled]] = []
        self._pending: dict[UUID, _PendingCommand] = {}
        # 게이트를 기다리느라 아직 _pending에 들어가지 않은 명령 수입니다.
        # 한도 검사와 자리 선점 사이에 await가 없어야 유효합니다.
        self._reserved = 0

    ## 어댑터가 호출하는 경로

    def observe_pending_calls(self, call_ids: Sequence[str]) -> None:
        """함수 호출 관측 시점의 세대를 기록합니다(await 없이 즉시)."""
        for call_id in call_ids:
            if call_id and call_id not in self._observations:
                # 이 호출이 어느 발화에 속한 것인지 기록합니다.
                self._observations[call_id] = _Observation(
                    utterance_generation=self._utterance_generation,
                    during_utterance=self._utterance_open,
                )
        # 실행되지 않은 호출이 쌓여도 연결별 메모리가 늘지 않게 오래된 것부터 버립니다.
        observed = self._observations
        while len(observed) > _MAX_OBSERVED_CALLS:
            observed.pop(next(iter(observed)))

    async def execute(
        self,
        *,
        call_id: str | None,
        name: str,
        arguments: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """명령을 실행하고 그 결과를 관측에 남긴 뒤 모델에 돌려줍니다.

        거절·시간 초과·끼어들기 취소까지 모든 결말이 아래 한 메서드의 반환으로
        모이므로, 관측도 여기 한 곳에서 남깁니다.
        """
        started_at = time.monotonic()
        # 계약상 이 호출은 예외를 던지지 않고 실패도 값으로 표현합니다. 결말이
        # 값으로 나온 경우에만 기록하며, 종료 중 취소는 연결 결말이 설명합니다.
        outcome = await self._execute(call_id=call_id, name=name, arguments=arguments)
        self._telemetry.record_tool_call(
            name=name,
            arguments=arguments,
            result=outcome.result,
            # 어느 응답에서 나간 명령인지입니다. 왕복 중에 끼어들기가 나면 지금
            # 열린 응답은 이미 다음 턴이라, 이 값 없이 기록하면 남의 응답에
            # 붙습니다.
            interaction_id=outcome.interaction_id,
            duration_seconds=time.monotonic() - started_at,
        )
        return outcome.result

    async def _execute(
        self,
        *,
        call_id: str | None,
        name: str,
        arguments: Mapping[str, Any],
    ) -> "_CommandOutcome":
        """명령을 클라이언트에 위임하고 모델이 읽을 결과를 반환합니다."""
        if self._closing:
            # 종료가 시작되면 관측 기록을 비우므로, 그 뒤의 호출이 근거 부족으로
            # 오인되지 않도록 종료 사유를 먼저 돌려줍니다.
            return _CommandOutcome(self._failure(_ASSISTANT_CLOSING, command_name=name))
        observation = self._observations.pop(call_id, None) if call_id else None
        if observation is None:
            # 관측 기록이 없으면 이 호출이 어느 발화에 속하는지 확정할 수 없습니다.
            # 설계가 스트림 관측 순서를 유일한 인과 근거로 삼으므로, 근거 없는
            # 호출은 현재 세대로 가정하지 않고 발행 자체를 막습니다.
            return _CommandOutcome(self._failure(_UNVERIFIED_CALL_ORIGIN, command_name=name))
        observed_utterance_generation = observation.utterance_generation

        rejection = self._rejection_reason(observed_utterance_generation)
        if rejection is not None:
            return _CommandOutcome(self._failure(rejection, command_name=name))

        try:
            payload = self._build_call_payload(name=name, arguments=arguments)
        except ValidationError:
            # 모델 출력은 신뢰하지 않습니다. 계약을 벗어난 호출은 발행하지 않고
            # 실패만 돌려주어 모델이 스스로 정정하게 합니다.
            return _CommandOutcome(self._failure(_INVALID_ARGUMENTS, command_name=name))

        standby_rejection = self._reject_standby_during_utterance(payload, observation)
        if standby_rejection is not None:
            return _CommandOutcome(self._failure(standby_rejection, command_name=name))

        step_rejection = self._reject_unknown_step(payload)
        if step_rejection is not None:
            return _CommandOutcome(self._failure(step_rejection, command_name=name))

        timer_rejection = self._reject_excessive_timer(payload)
        if timer_rejection is not None:
            return _CommandOutcome(self._failure(timer_rejection, command_name=name))

        seek_rejection = self._reject_out_of_range_seek(payload)
        if seek_rejection is not None:
            return _CommandOutcome(self._failure(seek_rejection, command_name=name))

        # 게이트를 기다리는 명령까지 세어야 여러 도구가 동시에 한도를 넘지 않습니다.
        if len(self._pending) + self._reserved >= self._max_pending_commands:
            return _CommandOutcome(self._failure(_TOO_MANY_PENDING_COMMANDS, command_name=name))

        return await self._publish_and_wait(payload, observed_utterance_generation)

    ## 수명주기가 호출하는 경로

    def begin_utterance(self, *, open_interaction_id: UUID | None) -> frozenset[UUID]:
        """사용자 발화 시작을 반영하고 무효가 된 명령의 태그를 반환합니다.

        계약상 발화 시작은 기존 응답의 중단을 함께 뜻하므로, 대기 중인 명령을
        취소하고 아직 나가지 않은 `tool.call`을 회수할 근거를 돌려줍니다.
        open_interaction_id는 수명주기가 아는 진행 중 응답이며, 없으면 None입니다.
        """
        # 새 "발화"가 시작됐으므로 세대를 올립니다(응답이 아니라 입력 기준).
        self._utterance_generation += 1
        self._utterance_open = True
        if self._silenced_until_utterance and open_interaction_id is not None:
            # 대기 전환 뒤 이어진 응답(도구 턴과 나뉜 말 턴 포함)이 아직 열려 있으면,
            # 그 응답이 끝날 때까지 남은 출력도 계속 막습니다.
            self._silenced_interaction_id = open_interaction_id
        # 사용자가 다시 말하면 그 뒤의 새 응답은 들려야 합니다.
        self._silenced_until_utterance = False
        if open_interaction_id is not None:
            # Provider가 중단을 확인해 줄 때까지는 옛 턴의 호출이 도착할 수 있습니다.
            self._barge_in_pending = True
        self._close_gates(_INTERRUPTED_BY_USER)
        self._open_interaction_id = None
        # 관측 기록은 지우지 않습니다. 발화 전에 관측된 호출을 나중에 알아보는
        # 유일한 근거라, 여기서 비우면 옛 턴의 호출이 새 호출처럼 통과합니다.
        return self._cancel_pending(_INTERRUPTED_BY_USER)

    def end_utterance(self) -> None:
        """사용자 발화가 끝났음을 반영합니다.

        이 뒤에야 Provider가 이 발화에 답하는 새 응답을 만들 수 있습니다.
        """
        self._utterance_open = False

    def notify_interaction_open(self, interaction_id: UUID) -> None:
        """`response.started`가 큐에 들어갔고 아직 유효함을 알립니다."""
        self._open_interaction_id = interaction_id
        waiters = self._gate_waiters
        self._gate_waiters = []
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(interaction_id)

    def notify_response_interrupted(self) -> frozenset[UUID]:
        """Provider가 확인한 중단을 반영하고 무효가 된 명령 태그를 반환합니다."""
        self._barge_in_pending = False
        self._open_interaction_id = None
        # 대기 전환이 나간 응답도 이걸로 끝났으므로 interaction 기준 무음을 풉니다.
        self._silenced_interaction_id = None
        self._close_gates(_INTERRUPTED_BY_USER)
        return self._cancel_pending(_INTERRUPTED_BY_USER)

    def notify_response_completed(self) -> None:
        """Provider가 턴을 정상 종료했음을 반영합니다."""
        # 완료도 "옛 턴이 해소됐다"는 증거이므로 끼어들기 구간을 닫습니다.
        self._barge_in_pending = False
        self._open_interaction_id = None
        self._silenced_interaction_id = None
        # 끝난 응답 뒤에 tool.call을 보내면 계약 순서가 깨지므로 발행을 막습니다.
        self._close_gates(_RESPONSE_CLOSED)

    def resolve(self, payload: ToolResultPayload) -> bool:
        """상관되는 대기 명령이 있을 때만 결과를 전달하고 성사 여부를 반환합니다."""
        pending = self._pending.pop(payload.command_id, None)
        if pending is None or pending.result.done():
            # 시간 초과·취소 뒤 도착한 결과이거나 알 수 없는 식별자입니다.
            # 신뢰 상태를 바꾸지 않고 버립니다.
            log_event(
                logger,
                logging.DEBUG,
                "cooking_assistant_client_command",
                error_code=_CLIENT_COMMAND_RESULT_UNMATCHED,
                diagnostic_message="tool.result did not match a pending command.",
            )
            return False
        pending.result.set_result(payload)  # <- UI 함수의 실행 결과를 받아야함
        return True

    def is_output_silenced(self, interaction_id: UUID | None) -> bool:
        """대기 전환 뒤라서 클라이언트로 보내지 않을 응답 출력인지 판단합니다.

        출력 펌프가 음성 프레임과 어시스턴트 자막을 큐에 넣기 직전마다 묻습니다.
        열린 응답이 없는 자막(interaction_id None)은 발화 기준 무음만 봅니다.
        """
        if self._silenced_until_utterance:
            return True
        return interaction_id is not None and interaction_id == self._silenced_interaction_id

    def close(self) -> frozenset[UUID]:
        """새 명령을 막고 대기 중인 명령을 모두 해제합니다."""
        self._closing = True
        self._close_gates(_ASSISTANT_CLOSING)
        self._observations.clear()
        return self._cancel_pending(_ASSISTANT_CLOSING)

    ## 내부 구현

    async def _publish_and_wait(
        self,
        payload: ToolCallPayload,
        observed_utterance_generation: int,
    ) -> "_CommandOutcome":
        """게이트 통과(response.started 전송) 후 명령을 발행하고
        하나의 마감 안에서 결과를 기다립니다.
        """
        command_id = payload.command_id
        # 이 명령이 실제로 나간 응답입니다. 게이트를 통과한 뒤에만 정해지며,
        # 결과가 늦게 와도 이 값으로 원래 응답에 귀속시킵니다.
        issued_under: UUID | None = None
        pending = _PendingCommand(
            command_id=command_id,
            result=asyncio.get_running_loop().create_future(),
        )
        # 게이트 대기 중인 명령도 한도에 포함되도록 자리를 먼저 잡습니다.
        # response.started 이벤트가 먼저 나가는 것을 기다리기
        self._reserved += 1
        enqueued = False
        # 결과나 취소 통지를 실제로 받아냈는지입니다. future의 done()은 마감으로
        # 취소된 경우에도 참이라 회수 판단의 근거가 될 수 없습니다.
        delivered = False
        try:
            try:
                async with asyncio.timeout(self._timeout_seconds):
                    gate = await self._await_interaction_open()
                    if isinstance(gate, _Cancelled):
                        return _CommandOutcome(
                            self._failure(gate.error_code, command_name=payload.name)
                        )
                    # 게이트를 기다리는 사이에 상태가 바뀌었을 수 있어 다시 확인합니다.
                    rejection = self._rejection_reason(observed_utterance_generation)
                    if rejection is not None:
                        return _CommandOutcome(self._failure(rejection, command_name=payload.name))
                    if gate != self._open_interaction_id:
                        # started 전송한 후, 그 응답이 끝났거나 다른 응답으로 바뀐
                        # 경우입니다(gate != interaction_id). 계약 순서를 지킬 수
                        # 없으므로 발행하지 않습니다.
                        return _CommandOutcome(
                            self._failure(_RESPONSE_CLOSED, command_name=payload.name)
                        )

                    issued_under = gate  # 실제로 나간 응답을 기록 !
                    self._pending[command_id] = pending
                    # 큐 삽입을 "시도한" 시점부터 회수 대상입니다.
                    enqueued = True
                    if payload.name == _STANDBY_COMMAND:
                        # 결과를 기다리지 않고 지금 무음을 겁니다. 여기서 큐 삽입까지
                        # await가 없어 펌프가 그 사이에 음성을 더 넣지 못합니다.
                        # 구버전 앱의 실패 회신이나 시간 초과로 끝나도 풀지 않아
                        # 실패 안내 음성도 나가지 않습니다.
                        self._silence_output(issued_under)
                    try:
                        await self._runtime.send_event(
                            ToolCallEvent(type="tool.call", payload=payload),
                            tag=command_id,
                        )
                    except SessionRuntimeError:
                        return _CommandOutcome(
                            self._failure(_COMMAND_TRANSPORT_FAILED, command_name=payload.name),
                            issued_under,
                        )

                    outcome = await pending.result
                    delivered = True
            except TimeoutError:
                # 대기 목록에서 실제로 빼낸 쪽이 승자입니다. 결과가 한 발 먼저
                # 도착했다면 마감으로 덮어쓰지 않고 그 결과를 씁니다.
                won_by_result = (
                    self._pending.pop(command_id, None)
                    is None  # 명령이 대기 목록에서 빠짐 -> 실행함
                    and pending.result.done()  # 결과가 들어옴
                    and not pending.result.cancelled()  # 결과가 취소되지 않음
                )
                if not won_by_result:
                    return _CommandOutcome(
                        self._failure(_CLIENT_TIMEOUT, command_name=payload.name), issued_under
                    )
                outcome = pending.result.result()
                delivered = True
        finally:
            self._reserved -= 1
            # 취소를 포함한 어떤 경로로 빠져나가도 연결별 상태를 남기지 않습니다.
            if self._pending.get(command_id) is pending:
                del self._pending[command_id]  # <- pending 명령을 제거
            if enqueued and not delivered:
                # 아직 나가지 않은 명령은 회수해, 사용자가 뒤늦게 실행당하지 않게 합니다.
                self._runtime.recall_queued_events(tags=frozenset({command_id}))

        if isinstance(outcome, _Cancelled):
            return _CommandOutcome(
                self._failure(outcome.error_code, command_name=payload.name), issued_under
            )
        return _CommandOutcome(self._success(outcome), issued_under)

    async def _await_interaction_open(self) -> UUID | _Cancelled:
        """`response.started`가 앞서 나갔음이 확인될 때까지 기다립니다."""
        if self._open_interaction_id is not None:
            return self._open_interaction_id
        waiter: asyncio.Future[UUID | _Cancelled] = asyncio.get_running_loop().create_future()
        # 취소가 깨울 수 있도록 대기 전에 등록합니다.
        self._gate_waiters.append(waiter)
        try:
            return await waiter
        finally:
            if waiter in self._gate_waiters:
                self._gate_waiters.remove(waiter)

    def _rejection_reason(self, observed_utterance_generation: int) -> str | None:
        """지금 이 명령을 발행하면 안 되는 이유가 있으면 반환합니다."""
        if self._closing:
            return _ASSISTANT_CLOSING
        if observed_utterance_generation != self._utterance_generation:
            # 사용자가 말을 시작한 뒤에 관측된 호출이 아닙니다. 즉, 이전 user의 함수호출
            return _INTERRUPTED_BY_USER
        if self._barge_in_pending:
            # 끊은 응답의 호출이 늦게 도착한 것일 수 있어 발행하지 않습니다.
            return _INTERRUPTED_BY_USER
        return None

    def _build_call_payload(self, *, name: str, arguments: Mapping[str, Any]) -> ToolCallPayload:
        """모델 입력을 공개 계약 모델로 검증하고 서버가 식별자를 발급합니다."""
        return _TOOL_CALL_ADAPTER.validate_python(
            {
                # 모델이 준 식별자는 권한 근거로 쓰지 않고 서버가 새로 만듭니다.
                "command_id": uuid4(),
                "name": name,
                "arguments": dict(arguments),
            }
        )

    def _reject_unknown_step(self, payload: ToolCallPayload) -> str | None:
        """레시피에 실제로 있는 단계로만 이동하도록 막습니다."""
        if payload.name != "cooking.step.go_to":
            return None
        # 단계 번호는 연속이라는 보장이 없어 개수가 아니라 실제 집합으로 검사합니다.
        if payload.arguments.step_index not in self._allowed_step_indexes:
            return _STEP_NOT_IN_RECIPE
        return None

    def _reject_excessive_timer(self, payload: ToolCallPayload) -> str | None:
        """제품 상한(99분 59초)을 넘는 타이머를 시작하지 않도록 막습니다."""
        if payload.name != "timer.start":
            return None
        if payload.arguments.duration_ms > _MAX_TIMER_DURATION_MS:
            return _TIMER_DURATION_EXCEEDED
        return None

    def _reject_standby_during_utterance(
        self,
        payload: ToolCallPayload,
        observation: _Observation,
    ) -> str | None:
        """사용자가 말하는 중에 관측된 대기 전환은 발행하지 않습니다.

        Provider는 사용자 발화가 열려 있는 동안 새 응답을 만들지 않으므로, 이때
        관측된 호출은 사용자가 말을 시작하기 전 턴의 것입니다. 그대로 내보내면
        방금 시작한 질문의 답까지 무음이 되고 화면이 대기로 돌아갑니다.
        """
        if payload.name != _STANDBY_COMMAND:
            return None
        if observation.during_utterance:
            return _INTERRUPTED_BY_USER
        return None

    def _silence_output(self, interaction_id: UUID) -> None:
        """대기 전환이 나간 응답과 다음 발화 전까지의 출력을 막습니다."""
        self._silenced_until_utterance = True
        self._silenced_interaction_id = interaction_id
        # 아직 나가지 않은 음성만 버립니다. 응답 이벤트는 계약 순서를 지키도록
        # 그대로 남깁니다(태그로 지우면 response.started까지 사라집니다).
        self._runtime.discard_interrupted_output(invalidated_tags=frozenset())

    def _reject_out_of_range_seek(self, payload: ToolCallPayload) -> str | None:
        """레시피 영상 구간의 끝을 넘는 위치로 이동하지 않도록 막습니다."""
        if payload.name != "player.seek":
            return None
        if payload.arguments.position_ms > self._max_seek_position_ms:
            return _SEEK_POSITION_OUT_OF_RANGE
        return None

    def _close_gates(self, error_code: str) -> None:
        waiters = self._gate_waiters
        self._gate_waiters = []
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(_Cancelled(error_code))

    def _cancel_pending(self, error_code: str) -> frozenset[UUID]:
        cancelled = self._pending
        self._pending = {}
        for command in cancelled.values():
            if not command.result.done():
                command.result.set_result(_Cancelled(error_code))
        return frozenset(cancelled)

    @staticmethod
    def _success(payload: ToolResultPayload) -> Mapping[str, Any]:
        """클라이언트가 회신한 결과와 실행 후 상태를 모델 입력으로 만듭니다."""
        result = payload.result
        return {
            "status": result.status,
            "error_code": result.error_code,
            # 상태의 주인은 클라이언트이므로 실행 후 스냅샷을 그대로 돌려줍니다.
            "client_state": payload.client_context.model_dump(mode="json"),
        }

    @staticmethod
    def _failure(error_code: str, *, command_name: str) -> Mapping[str, Any]:
        log_event(
            logger,
            logging.INFO,
            "cooking_assistant_client_command",
            error_code=_CLIENT_COMMAND_REJECTED,
            # 발행 전 거절뿐 아니라 시간 초과·끼어들기 취소도 이 경로를 지나므로
            # 어느 단계였는지는 command_error_code로 구분합니다.
            diagnostic_message="Client command returned a failure to the model.",
            command_error_code=error_code,
            command_name=command_name,
        )
        return {"status": "FAILED", "error_code": error_code, "client_state": None}


__all__ = ["ClientCommandBridge"]
