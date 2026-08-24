"""요리비서 WebSocket v1 이벤트가 공유하는 계약 모델입니다."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

# 검증 규칙
NonEmptyString = Annotated[str, Field(min_length=1)]  # 최소 하나
NonNegativeInt = Annotated[int, Field(ge=0)]  # 음수가 아닌 정수
PositiveInt = Annotated[int, Field(ge=1)]  # 양의 정수
# 요리 세션 ID: Backend PK가 UUID에서 Long으로 바뀌어 "606" 같은 숫자 문자열이
# 됐습니다.(8.24 변경 내용) 형식은 Backend 소유라 서버는 형식을 해석하지 않고, 신뢰하지 않는
# 클라이언트 입력이므로 길이 상한만 강제합니다(레거시 UUID 36자도 통과).
CookingSessionId = Annotated[str, Field(min_length=1, max_length=64)]
# NOTE: 따로 지정하지 않고 str로 한 이유는 공격 값이 들어올 수도 있어서 검증 느낌으로 해놓음 (8.24)
AssistantCloseReason = Literal["user_closed", "cooking_completed"]
# 사용자가 닫은거, 아니면 요리가 완료된거 (예외 처리 옵션 아직 안함)


class ProtocolModel(BaseModel):
    """계약에 없는 필드를 거부하고 메시지를 변경 불가능하게 유지합니다."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    # 모델에 정의되지 않은 필드 거부, 모델 생성한 다음 코드에서 필드값 변경 불가


class EmptyPayload(ProtocolModel):
    """추가 데이터가 없는 이벤트의 빈 payload입니다."""


class TimerSnapshot(ProtocolModel):
    """클라이언트가 전달한 단일 요리 타이머 상태입니다."""

    state: NonEmptyString
    remaining_ms: NonNegativeInt


class ClientContext(ProtocolModel):
    """클라이언트가 소유하는 플레이어와 요리 진행 상태입니다."""

    current_step_index: NonNegativeInt  # Realtime 계약과 같이 0부터 시작합니다.
    video_position_ms: NonNegativeInt
    playback_state: NonEmptyString
    timer: TimerSnapshot | None


class InteractionPayload(ProtocolModel):
    """한 번의 사용자 음성과 AI 응답을 식별합니다."""

    # 웹소켓 연결 중 이걸로 계속 상호작용 식별
    interaction_id: UUID


class AssistantClosePayload(ProtocolModel):
    """정상 종료 요청과 완료 응답이 공유하는 종료 사유입니다."""

    reason: AssistantCloseReason


__all__ = [
    "AssistantClosePayload",
    "AssistantCloseReason",
    "ClientContext",
    "CookingSessionId",
    "EmptyPayload",
    "InteractionPayload",
    "NonEmptyString",
    "NonNegativeInt",
    "PositiveInt",
    "ProtocolModel",
    "TimerSnapshot",
]
