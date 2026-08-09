"""요리 세션의 발화 단위 관측을 Langfuse 추적으로 옮깁니다.

계층은 세 겹입니다. Langfuse **session**이 가명 요리 세션이고, **trace**가
WebSocket 연결 하나이며, **generation**이 응답 턴 하나입니다. 재접속하면
같은 session 아래에 trace가 하나 더 생깁니다.

여기서만 SDK 타입을 다루고, 수명주기는 `CookingAssistantTelemetry` 포트만
봅니다. 이 파일의 모든 공개 메서드는 실패하지 않습니다. 관측이 요리를 막는
일은 없어야 하므로, 한 번 깨지면 조용히 손을 떼고 음성 루프는 그대로 돕니다.
"""

import logging
import reprlib
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from functools import wraps
from typing import Any, Concatenate, ParamSpec
from uuid import UUID

from langfuse import Langfuse, LangfuseGeneration, LangfuseSpan, propagate_attributes

from naembii_ai.config import LangfuseSettings
from naembii_ai.core.logging import get_logger, log_event
from naembii_ai.modules.cooking_assistant.application.ports import (
    AgentTokenUsage,
    AgentTranscript,
    ConnectionOutcome,
    CookingAssistantTelemetry,
    InteractionOutcome,
)

from .adk_agent_session import IdentityPseudonymizer

logger = get_logger(__name__)

_TELEMETRY_EVENT = "cooking_assistant_telemetry"
# 관측 기록 중 예외가 나 이 연결의 추적을 포기함
_TELEMETRY_RECORD_FAILED = "TELEMETRY_RECORD_FAILED"

# 추적 화면에 나타나는 이름입니다. 연결·발화를 한눈에 구분하기 위한 값이라
# 설정으로 바꾸지 않습니다.
_TRACE_NAME = "cooking-assistant-connection"
_GENERATION_NAME = "assistant-response"
_ORPHAN_UTTERANCE_NAME = "user-utterance-without-response"
_TOOL_NAME_PREFIX = "tool:"

# 클라이언트가 성공을 회신했을 때의 계약 값입니다.
_TOOL_SUCCEEDED = "SUCCEEDED"

# 도구 인자에 거는 상한입니다. 모델이 만든 값이고 계약 검증을 통과하기 전일 수도
# 있어, 한 연결이 내보내는 양을 여기서 묶습니다. 환경마다 달라질 값이 아니라
# 이식 가능한 가드레일이므로 설정이 아니라 코드에 둡니다.
# NOTE: upper bound를 설정한 이유는 모델 출력으로 어떤 값이 들어올지 모르기 때문이다.
_MAX_TOOL_ARGUMENT_KEYS = 16
_MAX_TOOL_ARGUMENT_CHARS = 200
# 콘텐츠 스위치를 내려도 나가는 표식(status·error_code)의 상한입니다. 계약이
# 이 값들의 길이를 제한하지 않아, 항상 나가는 자리일수록 더 좁게 묶습니다.
_MAX_TOOL_LABEL_CHARS = 64
# 형태를 지키며 따라 들어가는 중첩 깊이입니다. 계약이 만드는 중첩은 실행 후
# 클라이언트 상태 한 겹뿐이라, 그 아래는 제한된 표현으로 바꿉니다.
# NOTE: 딕셔너리 구조에서 depth를 2까지만 가져감
_MAX_TOOL_DEPTH = 2
# 한 번의 기록이 옮기는 전체 항목 수입니다. 층별 상한만 두면 중첩마다 곱해져
# 전체 크기가 커지므로, 층을 가로지르는 예산을 따로 둡니다.
# NOTE: 딕셔너리 별로 state,context,a,b,.. 이런 값을 48까지만 기록함
_MAX_TOOL_TOTAL_ENTRIES = 48
# 숫자로 남길 정수의 크기 상한입니다. 파이썬은 아주 큰 정수를 문자열로 바꿀 때
# 기본 한도를 넘으면 예외를 내므로, 문자열로 만들기 전에 비트로 먼저 잽니다.
_MAX_TOOL_INT_BITS = 256
# 상한을 넘은 수를 대신할 표식입니다.
_OVERSIZED_NUMBER = "<oversized number>"

# 비용 항목 이름을 만들 때 인정하는 모달리티입니다. Provider가 주는 라벨을
# 그대로 이름에 쓰면 항목이 무한정 늘고 가격표와 맞출 수 없어, 아는 것만
# 고정 이름을 주고 나머지는 하나로 묶습니다.
_USAGE_MODALITY_BUCKETS = {
    "TEXT": "text",
    "AUDIO": "audio",
    "IMAGE": "image",
    "VIDEO": "video",
}
# 모달리티를 알 수 없는 토큰이 모이는 곳입니다. 버리면 총량이 어긋나므로
# 반드시 어딘가에는 남겨야 합니다.
# NOTE: 7.28 기준 Langfuse 비용 측정 0원 , 기록만 함
_USAGE_OTHER_BUCKET = "other"

# 사용량 항목 이름 규칙의 판입니다. 배포 전후로 이름이 달라지므로, 화면과
# 질의가 옛 기록과 새 기록을 구분할 수 있어야 합니다.
_USAGE_SCHEMA_VERSION = 2

# 계약을 벗어난 인자를 만들 때 쓰는 제한된 표현입니다. 깊이와 개수까지 두고
# 만들기 때문에, 모델이 크거나 깊은 구조를 보내도 그대로 문자열이 되지 않습니다.
_ARGUMENT_REPR = reprlib.Repr()
_ARGUMENT_REPR.maxstring = _MAX_TOOL_ARGUMENT_CHARS
_ARGUMENT_REPR.maxother = _MAX_TOOL_ARGUMENT_CHARS
_ARGUMENT_REPR.maxlevel = 2
_ARGUMENT_REPR.maxdict = 4
_ARGUMENT_REPR.maxlist = 4
_ARGUMENT_REPR.maxtuple = 4

# 운영자가 원인을 찾아볼 필요가 없는 정상 종료입니다.
_EXPECTED_OUTCOMES = frozenset({"completed", "client_disconnected"})

_P = ParamSpec("_P")


def _never_fails(
    method: Callable[Concatenate["LangfuseCookingAssistantTelemetry", _P], None],
) -> Callable[Concatenate["LangfuseCookingAssistantTelemetry", _P], None]:
    """포트의 "실패하지 않는다" 계약을 한 곳에서 강제합니다.

    NOTE: 실패한다고 끝내면, 요리 세션이 종료될 수 있기 때문에 요리 비서 기능이 중요하다
    한 번 깨진 뒤에는 다시 시도하지 않습니다. 같은 실패가 발화마다 반복되면
    로그만 채우고, 이미 어긋난 추적은 뒤늦게 고쳐지지 않기 때문입니다.
    """

    @wraps(method)
    def guarded(
        self: "LangfuseCookingAssistantTelemetry",
        *args: _P.args,
        **kwargs: _P.kwargs,
    ) -> None:
        if self._broken:
            return
        try:
            method(self, *args, **kwargs)
        except Exception:
            self._give_up()
            log_event(
                logger,
                logging.ERROR,
                _TELEMETRY_EVENT,
                error_code=_TELEMETRY_RECORD_FAILED,
                diagnostic_message="Telemetry recording failed; tracing stopped here.",
                exc_info=True,
            )

    return guarded


@dataclass(slots=True)
class _TranscriptBuffer:
    """전사 델타를 모으고 연결별 메모리 상한을 지킵니다.

    어댑터는 델타를 이미 보냈을 때만 최종 텍스트를 빈 문자열로 바꿉니다.
    그래서 최종 조각이 비어 있으면 모아 둔 델타가 그 발화의 전문이고,
    비어 있지 않으면 델타 없이 한 번에 온 전문입니다. 둘 중 하나만 처리하면
    그 발화를 통째로 잃습니다.
    """

    limit: int
    # 이미 `finished`로 마감된 조각들입니다. 한 발화 안에서도 문장 단위로
    # 여러 번 마감될 수 있어 덮어쓰지 않고 이어 붙입니다.
    committed: list[str] = field(default_factory=list)
    # 아직 마감 신호를 받지 못한 델타입니다.
    pending: list[str] = field(default_factory=list)
    length: int = 0
    truncated: bool = False

    def add_delta(self, text: str) -> None:
        """마감 전 조각을 이어 붙입니다."""
        self._append(self.pending, text)

    def commit(self, final_text: str) -> None:
        """마감 신호를 받은 조각을 확정합니다."""
        if final_text:
            # 델타가 없었던 경우입니다. 최종 텍스트가 곧 전문이므로 그대로 씁니다.
            self.pending.clear()
            self._append(self.committed, final_text)
            return
        # 델타로 이미 받아 둔 내용이 이 조각의 전문입니다.
        self.committed.extend(self.pending)
        self.pending.clear()

    def text(self) -> str:
        """마감되지 않은 꼬리까지 포함한 현재 전문을 반환합니다."""
        return "".join(self.committed) + "".join(self.pending)

    def _append(self, target: list[str], text: str) -> None:
        if not text:
            return
        remaining = self.limit - self.length
        if remaining <= 0:
            self.truncated = True
            return
        piece = text[:remaining]
        if len(piece) < len(text):
            self.truncated = True
        target.append(piece)
        self.length += len(piece)


@dataclass(slots=True)
class _Utterance:
    """사용자 발화 하나의 경계입니다.

    응답 turn이 아니라 발화에 묶는 이유는 두 가지입니다. 입력 전사는 응답
    없이도 오고, 끼어들기에서는 다음 발화가 이전 응답이 닫히기 전에 시작해서
    버퍼를 하나만 두면 새 질문이 옛 응답 안으로 들어갑니다.
    """

    step_index: int
    turn_number: int
    transcript: _TranscriptBuffer
    # 어떤 generation이 이 발화를 입력으로 가져갔는지입니다. 아무도 가져가지
    # 않은 발화는 연결이 끝날 때 따로 남깁니다.
    consumed: bool = False


@dataclass(slots=True)
class _Interaction:
    """응답 턴 하나에 대응하는 열린 generation입니다."""

    interaction_id: UUID
    generation: LangfuseGeneration
    # 이 응답이 답하고 있는 발화입니다. 참조를 붙잡아 두어야 그사이에 다음
    # 발화가 시작돼도 입력이 바뀌지 않습니다.
    utterance: _Utterance | None
    # NOTE: 참조로 안잡는 경우 : 끼어들기 하는 경우, 새 질문이 옛 답변 칸으로
    # 들어가기 때문에 참조로 엮어놔야함
    transcript: _TranscriptBuffer
    # 증분으로 간주해 더한 사용량입니다.
    usage: dict[str, int] = field(default_factory=dict)
    # 관측한 원본 스냅샷입니다. 값이 증분인지 누적인지 실제 청구와 대조할 때
    # 근거가 되며, 비용 계산에는 쓰이지 않도록 metadata로만 남깁니다.
    snapshots: list[Mapping[str, Any]] = field(default_factory=list)
    snapshots_truncated: bool = False
    # 모달리티 분해가 Provider가 보고한 총량을 넘긴 적이 있는지입니다.
    usage_discrepancy: bool = False
    # 어댑터의 전사 가드가 이 응답의 출력 전사를 차단했는지입니다. 참이면
    # 발동 사실을 metadata로 남깁니다. 기록된 output은 지우지 않습니다 —
    # 차단 직전까지 사용자에게 실제로 전달된 내용이라 오탐/유출 판별의
    # 진단 근거가 됩니다(사용자 결정, Langfuse는 개발자 전용 관측).
    transcript_sanitized: bool = False


class LangfuseCookingAssistantTelemetry:
    """연결 하나의 Langfuse 추적을 소유합니다.

    반드시 연결마다 새로 만듭니다. "지금 열려 있는 발화"를 인스턴스가
    기억하므로 공유하면 동시 접속자의 기록이 섞입니다.
    """

    def __init__(
        self,
        *,
        client: Langfuse,
        settings: LangfuseSettings,
        pseudonymize: IdentityPseudonymizer,
        # 관측 화면이 토큰을 비용으로 바꿀 때 쓰는 이름입니다. 이 값이 없으면
        # 사용량을 남겨도 어느 단가표에 맞출지 알 수 없어 비용이 계속 0입니다.
        model: str,
    ) -> None:
        self._client = client
        self._pseudonymize = pseudonymize
        self._model = model
        # 활성화 시 명시적 선택을 강제하므로 None이 남아 있을 수 없지만,
        # 값이 없으면 내보내지 않는 쪽으로 기웁니다.
        self._export_transcripts = bool(settings.transcript_export_enabled)
        self._max_transcript_chars = settings.max_transcript_chars_per_interaction
        self._max_usage_snapshots = settings.max_usage_snapshots_per_interaction
        self._broken = False
        # `propagate_attributes`는 contextvar 기반이라 진입한 태스크에서 나와야
        # 합니다. begin_connection과 end_connection이 같은 연결 태스크에서
        # 불리므로 성립하며, 그사이에 만들어지는 출력 펌프 태스크는 생성 시점의
        # 문맥을 복사해 같은 session/user 속성을 그대로 답니다.
        self._propagation: Any | None = None
        self._connection: LangfuseSpan | None = None
        self._interaction: _Interaction | None = None
        self._utterance: _Utterance | None = None
        # 열린 응답이 없을 때 도착한 사용량입니다. 턴 경계 없이 오는 이벤트가
        # 있어 버리지 않고 모아 두었다가 연결 추적에 답니다.
        self._connection_usage: dict[str, int] = {}
        self._connection_snapshots: list[Mapping[str, Any]] = []
        self._connection_snapshots_truncated = False
        self._connection_usage_discrepancy = False
        # 입력 쪽 직전 검침값입니다. Provider 값이 세션에 쌓인 문맥의 크기라서,
        # 이번 턴이 새로 쓴 양을 알려면 직전과 비교해야 합니다. 연결 하나가 곧
        # 하나의 세션 문맥이므로 발화가 아니라 여기에 둡니다.
        self._metered_input: dict[str, int] = {}
        self._interaction_count = 0
        self._interrupted_count = 0

    @_never_fails
    def begin_connection(
        self,
        *,
        cooking_session_id: str,
        user_id: str,
        recipe_title: str,
        total_steps: int,
    ) -> None:
        """가명 식별자로 연결 추적을 엽니다."""
        if self._connection is not None:
            return
        # 원본 제품 식별자는 여기서 끝입니다. 밖으로 나가는 것은 가명뿐입니다.
        propagation = propagate_attributes(
            session_id=self._pseudonymize(cooking_session_id),
            user_id=self._pseudonymize(user_id),
            trace_name=_TRACE_NAME,
        )
        propagation.__enter__()
        self._propagation = propagation
        # 레시피 제목과 단계 수는 제품이 공개하는 정보라 개인정보가 아니고,
        # 어느 요리의 몇 단계였는지 읽으려면 필요합니다(모듈 AGENTS.md).
        self._connection = self._client.start_observation(
            name=_TRACE_NAME,
            as_type="span",
            metadata={
                "recipe_title": recipe_title,
                "total_steps": total_steps,
                "usage_schema_version": _USAGE_SCHEMA_VERSION,
            },
        )

    @_never_fails
    def begin_utterance(self, *, step_index: int, turn_number: int) -> None:
        """새 사용자 발화의 전사 경계를 엽니다."""
        # 응답을 받지 못한 직전 발화는 여기서 따로 남깁니다. 새 버퍼로
        # 바꾸고 나면 되찾을 방법이 없습니다.
        self._flush_orphan_utterance()
        self._utterance = _Utterance(
            step_index=step_index,
            turn_number=turn_number,
            transcript=_TranscriptBuffer(limit=self._max_transcript_chars),
        )

    @_never_fails
    def begin_interaction(self, *, interaction_id: UUID) -> None:
        """응답 턴 하나의 generation을 엽니다."""
        connection = self._connection
        if connection is None:
            return
        if self._interaction is not None:
            # 앞 응답이 닫히지 않은 채 새 응답이 열리는 것은 예상 밖이지만,
            # 관측 때문에 흐름을 막을 수는 없으므로 중단으로 마감하고 넘어갑니다.
            self._close_interaction(outcome="interrupted")
        utterance = self._utterance
        if utterance is not None:
            utterance.consumed = True
        self._interaction_count += 1
        generation = connection.start_observation(
            name=_GENERATION_NAME,
            as_type="generation",
            # 사용량과 짝이 되어야 비용이 계산됩니다.
            model=self._model,
            metadata={
                **self._utterance_metadata(utterance),
                "usage_schema_version": _USAGE_SCHEMA_VERSION,
            },
        )
        self._interaction = _Interaction(
            interaction_id=interaction_id,
            generation=generation,
            utterance=utterance,
            transcript=_TranscriptBuffer(limit=self._max_transcript_chars),
        )

    @_never_fails
    def record_transcript(self, transcript: AgentTranscript) -> None:
        """전사 조각을 방향에 맞는 경계에 누적합니다."""
        if transcript.source == "assistant" and transcript.sanitized:
            # 가드레일에서 이 응답을 차단했음
            # 차단한 경우, 가드레일에서 이미 빈 문자열을 보내고 있기 때문에
            # 따로 처리는 안하고, 시그널만 남김
            # 먼저 발송된 delta(전사 조각)의 경우 이미 전송되었기 때문에, 기록을 남겨야함
            interaction = self._interaction
            if interaction is not None:
                interaction.transcript_sanitized = True
        if not self._export_transcripts:
            return
        if transcript.source == "user":
            utterance = self._utterance
            buffer = utterance.transcript if utterance is not None else None
        else:
            interaction = self._interaction
            buffer = interaction.transcript if interaction is not None else None
        if buffer is None:
            # 경계 밖에서 온 전사입니다(예: 모델이 먼저 말을 거는 경우).
            # 귀속시킬 곳이 없어 남기지 않습니다.
            return
        if transcript.finished:
            buffer.commit(transcript.text)
        else:
            buffer.add_delta(transcript.text)

    @_never_fails
    def record_token_usage(self, usage: AgentTokenUsage) -> None:
        """입력은 계량기로, 출력은 턴별 값으로 읽어 열려 있는 응답에 답니다.

        두 쪽의 성질이 다릅니다(실측). **입력**은 대화 이력이 세션에 쌓여 있는
        크기라 매 턴 다시 보고되므로, 그대로 더하면 같은 이력을 턴마다 다시
        세게 됩니다(2.76배). 수도 계량기처럼 직전 검침과의 차이만 씁니다.
        **출력**은 그 턴이 새로 만든 말이라 누적되지 않습니다 — 관측값이
        75 → 50으로 내려가는 것이 그 증거이고, 여기에 계량기를 대면
        376을 151로 깎습니다.

        계량은 항목별이 아니라 Provider가 준 원본 수치에 겁니다. 항목별로 재면
        분해가 있다 없다 하는 사이에 같은 토큰이 다른 항목에서 새로 오른 것처럼
        보여 이중으로 잡힙니다.
        """
        interaction = self._interaction
        target = interaction.usage if interaction is not None else self._connection_usage
        leaves, discrepancy = _usage_leaves(self._meter_input(usage))
        for key, value in leaves.items():
            target[key] = target.get(key, 0) + value
        # 분해가 총량을 넘긴 적이 있으면 그 사실을 붙잡아 둡니다. 원본
        # 스냅샷에서 나중에 되짚으려 하면, 상한에 걸려 잘린 스냅샷이었을 때
        # 표식까지 함께 사라집니다.
        if interaction is not None:
            interaction.usage_discrepancy = interaction.usage_discrepancy or discrepancy
        else:
            self._connection_usage_discrepancy = self._connection_usage_discrepancy or discrepancy
        # 원본 스냅샷은 귀속에 실패했을 때도 남깁니다. 증분이라는 가정을
        # 대조하는 근거라, 귀속되지 못한 값이 빠지면 총량이 맞지 않습니다.
        if interaction is not None:
            if len(interaction.snapshots) >= self._max_usage_snapshots:
                interaction.snapshots_truncated = True
                return
            interaction.snapshots.append(_snapshot_metadata(usage))
            return
        if len(self._connection_snapshots) >= self._max_usage_snapshots:
            self._connection_snapshots_truncated = True
            return
        self._connection_snapshots.append(_snapshot_metadata(usage))

    @_never_fails
    def record_tool_call(
        self,
        *,
        name: str,
        arguments: Mapping[str, Any],
        result: Mapping[str, Any],
        interaction_id: UUID | None,
        duration_seconds: float,
    ) -> None:
        """끝난 UI 명령을 그 명령을 낸 응답 아래에 남깁니다."""
        interaction = self._interaction
        # 지금 열린 응답이 아니라 명령을 낸 응답이어야 합니다. 왕복 중에
        # 끼어들기가 나면 그사이 다음 턴이 열려, 그대로 붙이면 남의 응답에
        # 들어갑니다. 원래 응답이 이미 닫혔으면 연결에 붙이고, 어느 응답이
        # 냈는지는 metadata로 남겨 되짚을 수 있게 합니다.
        parent: LangfuseSpan | LangfuseGeneration | None
        if (
            interaction_id is not None
            and interaction is not None
            and interaction.interaction_id == interaction_id
        ):
            parent = interaction.generation
        else:
            parent = self._connection
        if parent is None:
            return
        status = result.get("status")
        error_code = result.get("error_code")
        metadata: dict[str, Any] = {
            "command_name": name,
            "status": _bounded_label(status),
            "duration_seconds": round(duration_seconds, 3),
        }
        if interaction_id is not None:
            metadata["issued_by_interaction_id"] = str(interaction_id)
        if error_code is not None:
            # 계약이 길이를 제한하지 않는 클라이언트 값입니다. 콘텐츠 스위치와
            # 무관하게 나가는 자리라 여기서 크기를 묶습니다.
            metadata["error_code"] = _bounded_label(error_code)
        observation = parent.start_observation(
            name=f"{_TOOL_NAME_PREFIX}{name}",
            as_type="tool",
            # 콘텐츠 스위치를 내리면 이름·성공 여부·실패 코드만 남습니다.
            # 무엇이 잘못됐는지는 여전히 읽히고, 어떤 값이었는지만 빠집니다.
            input=_bounded_values(arguments) if self._export_transcripts else None,
            # 결과에도 계약이 길이를 제한하지 않는 값이 있습니다(재생 상태,
            # 타이머 상태). 인자와 같은 기준으로 묶습니다.
            output=_bounded_values(result) if self._export_transcripts else None,
            metadata=metadata,
            level="DEFAULT" if status == _TOOL_SUCCEEDED else "WARNING",
            status_message=_bounded_label(error_code if error_code is not None else status),
        )
        observation.end()

    @_never_fails
    def end_interaction(self, *, outcome: InteractionOutcome) -> None:
        """열려 있는 응답 턴을 결과와 함께 닫습니다."""
        self._close_interaction(outcome=outcome)

    def end_connection(self, *, outcome: ConnectionOutcome) -> None:
        """남은 발화까지 정리하고 연결 추적을 닫습니다.

        여기만 `_never_fails`를 쓰지 않습니다. 그 데코레이터는 이미 깨진
        인스턴스에서 곧바로 돌아가는데, 이 메서드는 마지막 정리 경로라
        깨졌더라도 반드시 실행되어야 합니다. 대신 같은 계약을 직접 지킵니다.
        """
        try:
            self._record_connection_end(outcome=outcome)
        except Exception:
            self._give_up()
            log_event(
                logger,
                logging.ERROR,
                _TELEMETRY_EVENT,
                error_code=_TELEMETRY_RECORD_FAILED,
                diagnostic_message="Telemetry teardown failed; tracing stopped here.",
                exc_info=True,
            )
        finally:
            # 전파 문맥은 이것을 연 태스크에서만 나옵니다. 이 메서드는 연결
            # 태스크에서 불리고, 실패 경로의 `_give_up`은 출력 펌프 태스크에서도
            # 불릴 수 있어 그쪽에서 나오면 detach가 엉뚱한 문맥에 걸립니다.
            self._exit_propagation()

    def _record_connection_end(self, *, outcome: ConnectionOutcome) -> None:
        """연결 추적에 결말을 적고 닫습니다."""
        if self._broken:
            # 이미 포기한 인스턴스입니다. span은 그때 닫혔습니다.
            return
        # 연결이 끊기며 남은 응답은 사용자에게 끝까지 닿지 않았습니다.
        self._close_interaction(outcome="interrupted")
        self._flush_orphan_utterance()
        connection = self._connection
        if connection is None:
            return
        self._connection = None
        try:
            connection.update(
                output={
                    "outcome": outcome,
                    "interactions": self._interaction_count,
                    "interrupted": self._interrupted_count,
                },
                metadata=self._unattributed_usage_metadata(),
                level="DEFAULT" if outcome in _EXPECTED_OUTCOMES else "ERROR",
                status_message=outcome,
            )
        finally:
            # generation과 같은 이유입니다. 결말을 적지 못했더라도 닫지 않으면
            # exporter가 이 연결의 추적을 통째로 내보내지 않습니다.
            with suppress(Exception):
                connection.end()

    def _unattributed_usage_metadata(self) -> dict[str, Any] | None:
        """어느 응답의 것인지 알 수 없는 사용량을 연결 단위로 남깁니다.

        비용 합산에 넣지 않는 대신 원본 스냅샷을 함께 남깁니다. 귀속에
        실패한 값도 총량 대조에서는 빠지면 안 됩니다.

        합계와 스냅샷은 따로 판정합니다. 비용 항목이 하나도 만들어지지 않는
        스냅샷(예: 캐시 토큰만 담긴 것)도 있어서, 합계만 보고 판단하면 그
        증거가 통째로 빠집니다.
        """
        metadata: dict[str, Any] = {}
        if self._connection_usage:
            metadata["unattributed_usage"] = dict(self._connection_usage)
        if self._connection_snapshots:
            metadata["unattributed_usage_snapshots"] = list(self._connection_snapshots)
        if self._connection_snapshots_truncated:
            metadata["unattributed_usage_snapshots_truncated"] = True
        if self._connection_usage_discrepancy:
            metadata["unattributed_usage_modality_discrepancy"] = True
        return metadata or None

    def _meter_input(self, usage: AgentTokenUsage) -> AgentTokenUsage:
        """입력 쪽 수치만 직전 검침과의 차이로 바꿔 돌려줍니다.

        컨텍스트 압축이 걸리면 계량기가 뒤로 갑니다. 음수를 기록하면 총량이
        어긋나므로 0으로 두되, 기준선은 새 값으로 낮춰 다음 차이가 그 지점부터
        계산되게 합니다.
        """

        def spent(key: str, value: int | None) -> int | None:
            if value is None or value < 0:
                return value
            previous = self._metered_input.get(key, 0)
            self._metered_input[key] = value
            return max(0, value - previous)

        return AgentTokenUsage(
            prompt_tokens=spent("prompt", usage.prompt_tokens),
            # 도구 스키마도 프롬프트에 실려 함께 누적됩니다.
            tool_use_prompt_tokens=spent("tool", usage.tool_use_prompt_tokens),
            prompt_tokens_by_modality={
                label: measured
                for label, count in usage.prompt_tokens_by_modality.items()
                if (measured := spent(f"prompt:{label}", count)) is not None
            },
            # 출력은 턴별 값이라 그대로 둡니다.
            response_tokens=usage.response_tokens,
            thoughts_tokens=usage.thoughts_tokens,
            response_tokens_by_modality=usage.response_tokens_by_modality,
            # 캐시는 비용 항목을 만들지 않지만 원본 스냅샷에는 그대로 남습니다.
            cached_tokens=usage.cached_tokens,
            total_tokens=usage.total_tokens,
        )

    def _close_interaction(self, *, outcome: InteractionOutcome) -> None:
        """열린 generation이 있으면 결과를 적고 닫습니다."""
        interaction = self._interaction
        if interaction is None:
            return
        self._interaction = None
        if outcome == "interrupted":
            self._interrupted_count += 1
        utterance = interaction.utterance
        metadata: dict[str, Any] = {
            **self._utterance_metadata(utterance),
            "interaction_id": str(interaction.interaction_id),
            "outcome": outcome,
        }
        if interaction.snapshots:
            metadata["usage_snapshots"] = interaction.snapshots
        if interaction.snapshots_truncated:
            metadata["usage_snapshots_truncated"] = True
        if interaction.usage_discrepancy:
            # 모달리티 분해가 총량을 넘겨 분해를 버린 적이 있습니다. 비용
            # 자체는 총량 기준이라 맞지만, 분해를 근거로 판단하면 안 됩니다.
            metadata["usage_modality_discrepancy"] = True
        if self._export_transcripts:
            if utterance is not None and utterance.transcript.truncated:
                metadata["input_truncated"] = True
            if interaction.transcript.truncated:
                metadata["output_truncated"] = True
        if interaction.transcript_sanitized:
            # 전사 가드가 발동한 응답임을 표시합니다. output은 차단 직전까지
            # 실제로 전달된 부분이며, 이 표식이 "여기서 잘렸다"를 알려
            # 오탐/유출 판별의 근거가 됩니다.
            metadata["output_transcript_sanitized"] = True
        try:
            interaction.generation.update(
                input=self._transcript_value(utterance.transcript if utterance else None),
                # 사용자 결정: 중단된 응답은 텍스트를 남기지 않고 중단 사실만
                # 남깁니다. 끝까지 재생되지 않은 말이라 응답으로 읽으면 오해를
                # 부릅니다.
                output=(
                    self._transcript_value(interaction.transcript)
                    if outcome == "completed"
                    else None
                ),
                usage_details=interaction.usage or None,
                metadata=metadata,
                status_message=outcome,
            )
        finally:
            # 값을 적지 못했더라도 span은 반드시 닫습니다. 끝내지 않은 span은
            # exporter가 내보내지 않아 그 발화가 화면에서 통째로 사라집니다.
            with suppress(Exception):
                interaction.generation.end()

    def _flush_orphan_utterance(self) -> None:
        """응답으로 이어지지 않은 발화를 별도 이벤트로 남깁니다."""
        utterance = self._utterance
        self._utterance = None
        connection = self._connection
        if utterance is None or utterance.consumed or connection is None:
            return
        if not utterance.transcript.text():
            # 오디오만 있고 전사가 없으면 남길 내용이 없습니다.
            return
        connection.create_event(
            name=_ORPHAN_UTTERANCE_NAME,
            input=self._transcript_value(utterance.transcript),
            metadata=self._utterance_metadata(utterance),
        )

    def _transcript_value(self, buffer: _TranscriptBuffer | None) -> str | None:
        """설정이 허용할 때만 전사 텍스트를 값으로 만듭니다."""
        if buffer is None or not self._export_transcripts:
            return None
        return buffer.text() or None

    def _utterance_metadata(self, utterance: _Utterance | None) -> dict[str, Any]:
        """어느 단계의 몇 번째 발화였는지를 남깁니다."""
        if utterance is None:
            return {}
        metadata: dict[str, Any] = {
            "step_index": utterance.step_index,
            "turn_number": utterance.turn_number,
        }
        if not self._export_transcripts:
            # 텍스트를 내보내지 않는 배포에서도 발화 길이는 운영 지표로 쓰입니다.
            metadata["input_chars"] = utterance.transcript.length
        return metadata

    def _give_up(self) -> None:
        """추적을 포기하고 열어 둔 SDK 자원만 조용히 정리합니다.

        전파 문맥은 여기서 나오지 않습니다. 이 정리는 출력 펌프 태스크에서도
        불릴 수 있는데, 문맥을 연 것은 연결 태스크라 다른 태스크에서 나오면
        detach가 엉뚱한 곳에 걸립니다. 정리는 `end_connection`이 맡습니다.
        """
        self._broken = True
        interaction = self._interaction
        self._interaction = None
        self._utterance = None
        connection = self._connection
        self._connection = None
        # 끝내지 않은 span은 exporter가 내보내지 않습니다. 값을 더 적지는
        # 못해도 여기까지의 기록은 살립니다.
        with suppress(Exception):
            if interaction is not None:
                interaction.generation.end()
        with suppress(Exception):
            if connection is not None:
                connection.end()

    def _exit_propagation(self) -> None:
        propagation = self._propagation
        self._propagation = None
        if propagation is None:
            return
        # SDK가 이미 안내하듯, 종료 시점의 실행 문맥이 진입 시점과 다르면
        # detach가 실패할 수 있습니다. 그때는 이미 기록이 끝난 뒤입니다.
        with suppress(Exception):
            propagation.__exit__(None, None, None)


def _bounded_label(value: Any) -> str:
    """콘텐츠 스위치와 무관하게 나가는 짧은 표식으로 만듭니다.

    계약이 `status`와 `error_code`의 길이를 제한하지 않아, 이 자리에 온 값도
    신뢰하지 않고 자릅니다.
    """
    return str(value)[:_MAX_TOOL_LABEL_CHARS]


def _bounded_values(values: Mapping[str, Any]) -> dict[str, Any]:
    """도구 인자·결과를 크기를 묶어 옮깁니다.

    여기 오는 값은 계약 검증을 통과하기 전일 수 있고(검증 실패 자체가 기록할
    가치가 있는 사건입니다), 통과했더라도 계약이 길이를 제한하지 않는 문자열이
    섞여 있습니다. 그래서 형태를 가정하지 않고 개수와 길이만 제한합니다.

    자른 개수는 만들어진 항목이 아니라 **읽은 항목**으로 셉니다. 키가 잘린 뒤
    서로 겹치면 결과 개수가 늘지 않아, 결과로 세면 상한이 걸리지 않습니다.
    """
    return _bounded_values_at(
        values,
        depth=_MAX_TOOL_DEPTH,
        # 층마다 상한을 두는 것만으로는 부족합니다. 층별 상한은 곱해지므로
        # 중첩이 깊어지면 전체 크기가 그만큼 커집니다. 전체 항목 수에도
        # 예산을 둬야 한 번의 기록이 커지는 것을 실제로 막습니다.
        budget=_Budget(remaining=_MAX_TOOL_TOTAL_ENTRIES),
    )


@dataclass(slots=True)
class _Budget:
    """한 번의 기록이 옮길 수 있는 전체 항목 수입니다."""

    remaining: int

    def take(self) -> bool:
        """한 자리를 쓰고, 남아 있었는지 알려줍니다."""
        if self.remaining <= 0:
            return False
        self.remaining -= 1
        return True


def _bounded_value(value: Any, *, depth: int, budget: _Budget) -> Any:
    """값 하나를 형태는 지키고 크기만 묶어 옮깁니다.

    형태를 지키는 것이 요점입니다. 전부 문자열 표현으로 바꾸면 실행 후
    클라이언트 상태 같은 구조가 통째로 읽을 수 없는 덩어리가 됩니다.
    """
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        # 자릿수 제한이 없어 아주 큰 수가 올 수 있습니다. 크기를 먼저 비트로
        # 재는 것이 요점입니다. `str()`을 먼저 부르면 그 자리에서 모든 자릿수를
        # 만들고, 파이썬 기본 변환 한도를 넘으면 예외까지 납니다.
        if value.bit_length() > _MAX_TOOL_INT_BITS:
            return _OVERSIZED_NUMBER
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, str):
        return value[:_MAX_TOOL_ARGUMENT_CHARS]
    if isinstance(value, Mapping) and depth > 0:
        # 실행 후 클라이언트 상태처럼 계약이 정한 중첩입니다.
        return _bounded_values_at(value, depth=depth - 1, budget=budget)
    # 그 밖은 계약을 벗어난 값입니다. `str()`로 만들고 자르면 전체를 먼저
    # 문자열로 만든 뒤에야 잘라내므로, 깊거나 큰 값이 오면 그 순간 메모리를
    # 그만큼 씁니다. reprlib는 깊이와 개수까지 두고 만듭니다.
    return _bounded_repr(value)


def _bounded_values_at(
    values: Mapping[str, Any],
    *,
    depth: int,
    budget: _Budget,
) -> dict[str, Any]:
    """한 층의 매핑에 개수·길이 제한과 전체 예산을 함께 적용합니다."""
    bounded: dict[str, Any] = {}
    for seen, (key, value) in enumerate(values.items()):
        # 층별 상한과 전체 예산 중 먼저 걸리는 쪽에서 멈춥니다.
        if seen >= _MAX_TOOL_ARGUMENT_KEYS or not budget.take():
            bounded["_truncated"] = True
            break
        bounded[_bounded_key(key)] = _bounded_value(value, depth=depth, budget=budget)
    return bounded


def _bounded_repr(value: Any) -> str:
    """어떤 값이 와도 제한된 길이의 표현을 돌려줍니다."""
    try:
        # reprlib의 상한은 각 조각에 걸리므로, 조각을 모아 놓은 전체 길이는
        # 그보다 길어질 수 있습니다. 마지막에 한 번 더 자릅니다.
        return _ARGUMENT_REPR.repr(value)[:_MAX_TOOL_ARGUMENT_CHARS]
    except Exception:
        # 표현을 만드는 것 자체가 실패하는 값(재귀 구조·깨진 __repr__·변환
        # 한도를 넘는 정수)입니다. 관측 때문에 음성 루프가 멈추면 안 되므로
        # 종류만 남깁니다.
        return f"<unrepresentable {type(value).__name__}>"


def _bounded_key(key: Any) -> str:
    """매핑 키도 신뢰하지 않고 제한된 문자열로 만듭니다.

    문자열이 아닌 키에 `str()`을 부르면 그 표현을 통째로 만든 뒤에야
    잘라내므로, 값과 같은 기준으로 처리합니다.
    """
    if isinstance(key, str):
        return key[:_MAX_TOOL_ARGUMENT_CHARS]
    return _bounded_repr(key)


def _usage_leaves(usage: AgentTokenUsage) -> tuple[dict[str, int], bool]:
    """사용량을 서로 겹치지 않는 비용 항목으로 나눕니다.

    **한 토큰은 한 항목에만 나타나야 합니다.** 관측 도구는 항목별로 단가를
    매기므로, 상위 항목(`input`)과 그 내역(`input_text`)을 함께 내보내면
    같은 토큰이 두 번 계산됩니다. 그래서 상위 항목은 아예 만들지 않고
    내역만 내보냅니다.

    총량은 내보내지 않습니다. 항목이 서로 겹치지 않으므로 관측 도구가 합을
    직접 구하고, 그러면 화면의 총량과 우리가 단가를 매긴 항목이 반드시
    일치합니다. Provider가 보고한 총량은 대조용으로 스냅샷에 남습니다.

    캐시 토큰은 넣지 않습니다. ADK가 확인해 주듯 이미 prompt 안에 포함된
    부분집합이라(`telemetry/_metrics.py`), 따로 넣으면 그만큼 이중 계산됩니다.

    두 번째 반환값은 분해가 총량을 넘겼는지입니다. 호출부가 그 사실을
    붙잡아 두었다가 관측 metadata로 남깁니다.
    """
    leaves: dict[str, int] = {}
    discrepancy = False
    for prefix, parent, by_modality, extra_key, extra_value in (
        (
            "input",
            usage.prompt_tokens,
            usage.prompt_tokens_by_modality,
            "input_tool",
            # ADK 기준 도구 프롬프트는 prompt와 별개로 더해집니다.
            usage.tool_use_prompt_tokens,
        ),
        (
            "output",
            usage.response_tokens,
            usage.response_tokens_by_modality,
            "output_thoughts",
            # 사고 토큰도 응답과 별개로 더해집니다. 사고를 쓰지 않는 모델에서는
            # 값이 없어 항목 자체가 생기지 않습니다.
            usage.thoughts_tokens,
        ),
    ):
        side, side_discrepancy = _side_usage_leaves(prefix, parent, by_modality)
        leaves.update(side)
        discrepancy = discrepancy or side_discrepancy
        if extra_value is not None and extra_value > 0:
            leaves[extra_key] = extra_value
    return leaves, discrepancy


def _side_usage_leaves(
    prefix: str,
    parent: int | None,
    by_modality: Mapping[str, int],
) -> tuple[dict[str, int], bool]:
    """입력 또는 출력 한쪽을 모달리티 항목으로 나눕니다.

    Provider가 보고한 총량을 기준으로 삼고, 분해는 그 안을 어떻게 나눌지에만
    씁니다. 분해가 총량과 어긋나면 총량 쪽을 믿습니다 — 우리가 임의로 배분을
    지어내면 그건 Provider가 말하지 않은 숫자입니다.
    """
    buckets: dict[str, int] = {}
    for label, count in by_modality.items():
        if not isinstance(count, int) or count <= 0:
            continue
        # 처음 보는 라벨로 항목 이름을 만들면 개수가 무한정 늘고, 가격표에
        # 영영 맞지 않는 항목이 생깁니다. 아는 것만 이름을 주고 나머지는 묶습니다.
        bucket = _USAGE_MODALITY_BUCKETS.get(str(label).upper(), _USAGE_OTHER_BUCKET)
        buckets[bucket] = buckets.get(bucket, 0) + count

    # 모델이 보고한 값은 신뢰하지 않으므로 음수는 없는 것으로 봅니다.
    total = parent if parent is not None and parent >= 0 else None
    discrepancy = False
    if total is not None:
        # 미분류까지 포함해 비교해야 합니다. 아는 모달리티만 더해 비교하면
        # 미분류가 총량 밖으로 삐져나가 합이 총량을 넘습니다.
        counted = sum(buckets.values())
        if counted > total:
            # 분해를 믿을 수 없습니다. 총량만 남기고 사실을 표시합니다.
            buckets = {_USAGE_OTHER_BUCKET: total}
            discrepancy = True
        elif counted < total:
            # 분해가 설명하지 못한 나머지입니다. 버리면 토큰이 사라집니다.
            buckets[_USAGE_OTHER_BUCKET] = buckets.get(_USAGE_OTHER_BUCKET, 0) + (total - counted)

    return {f"{prefix}_{name}": value for name, value in buckets.items() if value > 0}, discrepancy


def _snapshot_metadata(usage: AgentTokenUsage) -> dict[str, Any]:
    """관측한 사용량 원본을 그대로 옮깁니다.

    값의 의미를 여기서 해석하지 않는 것이 요점입니다. 증분이라는 가정이
    맞는지 실제 청구와 대조할 때, 해석되지 않은 이 값만이 근거가 됩니다.
    """
    snapshot: dict[str, Any] = {
        "prompt": usage.prompt_tokens,
        "response": usage.response_tokens,
        "total": usage.total_tokens,
        "cached": usage.cached_tokens,
        "thoughts": usage.thoughts_tokens,
        "tool_use_prompt": usage.tool_use_prompt_tokens,
    }
    if usage.prompt_tokens_by_modality:
        snapshot["prompt_by_modality"] = dict(usage.prompt_tokens_by_modality)
    if usage.response_tokens_by_modality:
        snapshot["response_by_modality"] = dict(usage.response_tokens_by_modality)
    return {key: value for key, value in snapshot.items() if value is not None}


class LangfuseTelemetryFactory:
    """연결마다 격리된 Langfuse 관측 인스턴스를 만듭니다.

    클라이언트와 설정은 프로세스가 하나만 가지고, 연결마다 새로 만드는 것은
    "지금 열려 있는 발화"를 기억하는 장부뿐입니다.
    """

    def __init__(
        self,
        *,
        client: Langfuse,
        settings: LangfuseSettings,
        pseudonymize: IdentityPseudonymizer,
        # 실행 중인 모델 이름입니다. 비용 계산의 기준이라 조립 시점에 받습니다.
        model: str,
    ) -> None:
        self._client = client
        self._settings = settings
        self._pseudonymize = pseudonymize
        self._model = model

    def __call__(self) -> CookingAssistantTelemetry:
        """이 연결만 사용할 새 관측 인스턴스를 반환합니다."""
        return LangfuseCookingAssistantTelemetry(
            client=self._client,
            settings=self._settings,
            pseudonymize=self._pseudonymize,
            model=self._model,
        )


__all__ = ["LangfuseCookingAssistantTelemetry", "LangfuseTelemetryFactory"]
