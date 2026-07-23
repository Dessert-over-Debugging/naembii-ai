"""AI 서버가 클라이언트로 보내는 WebSocket v1 이벤트입니다."""

from typing import Annotated, Literal, TypeAlias

from pydantic import Field

from .shared import AssistantClosePayload, InteractionPayload, ProtocolModel
from .tool_events import ToolCallPayload


## 세션 준비
class SessionAttachedPayload(ProtocolModel):
    """Backend 검증이 끝났지만 아직 음성을 받을 수 없는 상태입니다."""

    # Live Provider(음성 모델)가 연결되기 전까지는 음성 수신 불가
    accepting_audio: Literal[False]


class SessionAttachedEvent(ProtocolModel):
    """요리 세션 검증과 prompt 문맥 준비가 끝났음을 알립니다."""

    type: Literal["session.attached"]
    payload: SessionAttachedPayload


class AssistantReadyPayload(ProtocolModel):
    """Live Provider가 연결되어 음성을 받을 수 있는 상태입니다."""

    accepting_audio: Literal[True]


class AssistantReadyEvent(ProtocolModel):
    """클라이언트가 음성 전송을 시작할 수 있음을 알립니다."""

    type: Literal["assistant.ready"]
    payload: AssistantReadyPayload


## 응답 시작
class ResponseStartedEvent(ProtocolModel):
    """AI 응답과 공개 interaction 식별자의 생성을 알립니다."""

    type: Literal["response.started"]
    payload: InteractionPayload


## Tool Call 실행 요청
class ToolCallEvent(ProtocolModel):
    """클라이언트에 허용된 UI 명령 하나의 실행을 요청합니다."""

    type: Literal["tool.call"]
    payload: ToolCallPayload


## 응답 음성과 완료
class ResponseAudioStartedEvent(ProtocolModel):
    """해당 interaction의 binary PCM 응답 시작을 알립니다."""

    type: Literal["response.audio.started"]
    payload: InteractionPayload


class ResponseAudioEndedEvent(ProtocolModel):
    """해당 interaction의 binary PCM 응답 종료를 알립니다."""

    type: Literal["response.audio.ended"]
    payload: InteractionPayload


class ResponseCompletedEvent(ProtocolModel):
    """해당 interaction의 전체 응답 완료를 알립니다."""

    type: Literal["response.completed"]
    payload: InteractionPayload


## 종료
class AssistantClosedEvent(ProtocolModel):
    """요리비서 Runtime 정리가 끝났음을 알립니다."""

    type: Literal["assistant.closed"]
    payload: AssistantClosePayload


## 전체 서버 이벤트
ServerTextEvent: TypeAlias = Annotated[
    SessionAttachedEvent
    | AssistantReadyEvent
    | ResponseStartedEvent
    | ToolCallEvent
    | ResponseAudioStartedEvent
    | ResponseAudioEndedEvent
    | ResponseCompletedEvent
    | AssistantClosedEvent,
    Field(discriminator="type"),
]


__all__ = [
    "AssistantClosedEvent",
    "AssistantReadyEvent",
    "AssistantReadyPayload",
    "ResponseAudioEndedEvent",
    "ResponseAudioStartedEvent",
    "ResponseCompletedEvent",
    "ResponseStartedEvent",
    "ServerTextEvent",
    "SessionAttachedEvent",
    "SessionAttachedPayload",
    "ToolCallEvent",
]
