"""클라이언트가 AI 서버로 보내는 WebSocket v1 이벤트입니다."""

from typing import Annotated, Literal, TypeAlias
from uuid import UUID

from pydantic import Field

from .shared import (
    AssistantClosePayload,
    ClientContext,
    CookingSessionId,
    EmptyPayload,
    ProtocolModel,
)
from .tool_events import ToolExecutionResult


## 세션 연결
class SessionAttachPayload(ProtocolModel):
    """기존 요리 세션과 최초 클라이언트 상태를 전달합니다."""

    cooking_session_id: CookingSessionId
    client_context: ClientContext


class SessionAttachEvent(ProtocolModel):
    """WebSocket 연결 후 가장 먼저 보내는 세션 연결 이벤트입니다."""

    type: Literal["session.attach"]
    payload: SessionAttachPayload


## 음성 입력
class InputAudioStartedPayload(ProtocolModel):
    """음성 입력 시작 시점의 최신 클라이언트 상태입니다."""

    client_context: ClientContext


class InputAudioStartedEvent(ProtocolModel):
    """하나의 client-VAD 음성 입력 시작을 알립니다."""

    type: Literal["input_audio.started"]
    payload: InputAudioStartedPayload


class InputAudioEndedEvent(ProtocolModel):
    """현재 client-VAD 음성 입력의 종료를 알립니다."""

    type: Literal["input_audio.ended"]
    payload: EmptyPayload


## Tool Call 결과
class ToolResultPayload(ProtocolModel):
    """Tool Call 결과와 실행 후 클라이언트 상태를 전달합니다."""

    command_id: UUID
    result: ToolExecutionResult
    client_context: ClientContext


class ToolResultEvent(ProtocolModel):
    """클라이언트가 실행한 Tool Call의 결과를 반환합니다."""

    type: Literal["tool.result"]
    payload: ToolResultPayload


## 종료
class AssistantCloseEvent(ProtocolModel):
    """요리비서 Runtime의 정상 종료를 요청합니다."""

    type: Literal["assistant.close"]
    payload: AssistantClosePayload


## 전체 클라이언트 이벤트
ClientTextEvent: TypeAlias = Annotated[
    SessionAttachEvent
    | InputAudioStartedEvent
    | InputAudioEndedEvent
    | ToolResultEvent
    | AssistantCloseEvent,
    Field(discriminator="type"),
]


__all__ = [
    "AssistantCloseEvent",
    "ClientTextEvent",
    "InputAudioEndedEvent",
    "InputAudioStartedEvent",
    "InputAudioStartedPayload",
    "SessionAttachEvent",
    "SessionAttachPayload",
    "ToolResultEvent",
    "ToolResultPayload",
]
