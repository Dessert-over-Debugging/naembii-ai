"""요리비서 WebSocket v1 이벤트가 공유하는 계약 모델입니다."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

# 검증 규칙
NonEmptyString = Annotated[str, Field(min_length=1)]  # 최소 하나
NonNegativeInt = Annotated[int, Field(ge=0)]  # 음수가 아닌 정수
PositiveInt = Annotated[int, Field(ge=1)]  # 양의 정수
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
    "EmptyPayload",
    "InteractionPayload",
    "NonEmptyString",
    "NonNegativeInt",
    "PositiveInt",
    "ProtocolModel",
    "TimerSnapshot",
]
