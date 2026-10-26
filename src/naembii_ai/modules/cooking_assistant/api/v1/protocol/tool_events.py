"""요리비서 WebSocket v1의 허용된 Tool Call 계약입니다."""

# FastMCP 기반 MCP 서버 적용 여부를 검토합니다.
from typing import Annotated, Literal, TypeAlias
from uuid import UUID

from pydantic import Field

from .shared import EmptyPayload, NonEmptyString, NonNegativeInt, PositiveInt, ProtocolModel


## 공통
class _ToolCallPayload(ProtocolModel):
    """AI 서비스가 생성하는 Tool Call의 공통 식별자입니다."""

    command_id: UUID


## 영상 조작
class PlayerPlayToolCall(_ToolCallPayload):
    """현재 위치에서 영상을 재생합니다."""

    name: Literal["player.play"]
    arguments: EmptyPayload


class PlayerPauseToolCall(_ToolCallPayload):
    """현재 위치에서 영상을 일시 정지합니다."""

    name: Literal["player.pause"]
    arguments: EmptyPayload


class PlayerSeekArguments(ProtocolModel):
    """영상의 절대 이동 위치를 밀리초로 전달합니다."""

    position_ms: NonNegativeInt


class PlayerSeekToolCall(_ToolCallPayload):
    """영상을 지정한 절대 위치로 이동합니다."""

    name: Literal["player.seek"]
    arguments: PlayerSeekArguments


## 타이머 조작
class TimerStartArguments(ProtocolModel):
    """클라이언트 타이머의 전체 시간을 밀리초로 전달합니다."""

    duration_ms: PositiveInt


class TimerStartToolCall(_ToolCallPayload):
    """클라이언트가 소유하는 단일 타이머를 시작합니다."""

    name: Literal["timer.start"]
    arguments: TimerStartArguments


class TimerPauseToolCall(_ToolCallPayload):
    """실행 중인 타이머를 일시 정지합니다."""

    name: Literal["timer.pause"]
    arguments: EmptyPayload


class TimerResumeToolCall(_ToolCallPayload):
    """일시 정지된 타이머를 다시 시작합니다."""

    name: Literal["timer.resume"]
    arguments: EmptyPayload


class TimerCancelToolCall(_ToolCallPayload):
    """현재 타이머를 제거합니다."""

    name: Literal["timer.cancel"]
    arguments: EmptyPayload


## 요리 단계 이동
class CookingStepGoToArguments(ProtocolModel):
    """클라이언트가 이동할 0부터 시작하는 요리 단계를 전달합니다."""

    step_index: NonNegativeInt


class CookingStepGoToToolCall(_ToolCallPayload):
    """클라이언트 화면을 지정한 요리 단계로 이동합니다."""

    name: Literal["cooking.step.go_to"]
    arguments: CookingStepGoToArguments


## 대화 상태 전환
class AssistantStandbyToolCall(_ToolCallPayload):
    """요리비서를 호출어 대기 상태로 돌려보냅니다.

    연결과 요리 세션은 그대로 둡니다. 클라이언트는 듣기를 멈추고 호출어로
    다시 불릴 때까지 기다립니다.
    """

    name: Literal["assistant.standby"]
    arguments: EmptyPayload


## 허용된 전체 Tool Call
ToolCallPayload: TypeAlias = Annotated[
    PlayerPlayToolCall
    | PlayerPauseToolCall
    | PlayerSeekToolCall
    | TimerStartToolCall
    | TimerPauseToolCall
    | TimerResumeToolCall
    | TimerCancelToolCall
    | CookingStepGoToToolCall
    | AssistantStandbyToolCall,
    Field(discriminator="name"),
]


## 실행 결과
class ToolExecutionSucceeded(ProtocolModel):
    """클라이언트가 Tool Call을 정상적으로 실행한 결과입니다."""

    status: Literal["SUCCEEDED"]
    error_code: None


class ToolExecutionFailed(ProtocolModel):
    """클라이언트가 Tool Call을 실행하지 못한 결과입니다."""

    status: Literal["FAILED"]
    error_code: NonEmptyString = Field(pattern=r"^[A-Z][A-Z0-9_]*$")


ToolExecutionResult: TypeAlias = Annotated[
    ToolExecutionSucceeded | ToolExecutionFailed,
    Field(discriminator="status"),
]


__all__ = [
    "AssistantStandbyToolCall",
    "CookingStepGoToArguments",
    "CookingStepGoToToolCall",
    "PlayerPauseToolCall",
    "PlayerPlayToolCall",
    "PlayerSeekArguments",
    "PlayerSeekToolCall",
    "TimerCancelToolCall",
    "TimerPauseToolCall",
    "TimerResumeToolCall",
    "TimerStartArguments",
    "TimerStartToolCall",
    "ToolCallPayload",
    "ToolExecutionFailed",
    "ToolExecutionResult",
    "ToolExecutionSucceeded",
]
