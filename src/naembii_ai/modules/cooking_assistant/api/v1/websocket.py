"""저장소의 생성 AsyncAPI 계약에 맞춰 요리비서 WebSocket v1을 제공합니다."""

from dataclasses import dataclass
from typing import Literal, Protocol, cast

from fastapi import APIRouter, FastAPI, WebSocket, WebSocketDisconnect

from .codec import decode_client_text_event, encode_server_text_event
from .contract import COOKING_ASSISTANT_REALTIME_PATH
from .protocol import (
    AssistantAudioChunk,
    ClientAudioChunk,
    ClientTextEvent,
    ServerTextEvent,
)

# 앱 전역에 연결 처리기에 해당하는 속성 이름표 (71 lines)
_HANDLER_STATE_KEY = "cooking_assistant_v1_connection_handler"
_FRAME_LIMITS_STATE_KEY = "cooking_assistant_v1_frame_limits"


class FrameTooLargeError(Exception):
    """원본 WebSocket frame이 배포 설정의 크기 한도를 넘었음을 나타냅니다."""

    def __init__(
        self,
        *,
        frame_kind: Literal["text", "binary"],
        actual_bytes: int,
        maximum_bytes: int,
    ) -> None:
        super().__init__(f"{frame_kind} frame exceeds configured byte limit")
        self.frame_kind = frame_kind
        self.actual_bytes = actual_bytes
        self.maximum_bytes = maximum_bytes


@dataclass(frozen=True, slots=True)
class _FrameLimits:
    max_text_frame_bytes: int
    max_binary_frame_bytes: int


@dataclass(slots=True)
class WebSocketConnection:
    """FastAPI WebSocket을 v1 이벤트와 binary audio 단위로 다룹니다."""

    websocket: WebSocket
    max_text_frame_bytes: int
    max_binary_frame_bytes: int

    @property
    def authorization_header(self) -> str | None:
        """HTTP 101 전에 검증할 Authorization header를 반환합니다."""
        return self.websocket.headers.get("authorization")

    async def accept(self) -> None:
        """인증과 연결 제한 검사가 끝난 WebSocket을 수락합니다."""
        await self.websocket.accept()

    async def receive(self) -> ClientTextEvent | ClientAudioChunk:
        """다음 text event 또는 binary audio frame을 수신합니다."""
        message = await self.websocket.receive()

        if message["type"] == "websocket.disconnect":
            # 클라이언트 단절은 프레임 오류가 아니라 종료 신호로 상위에 전달합니다.
            raise WebSocketDisconnect(code=int(message.get("code") or 1005))

        text_frame = message.get("text")
        if text_frame is not None:
            text_size = len(text_frame.encode("utf-8"))
            if text_size > self.max_text_frame_bytes:
                raise FrameTooLargeError(
                    frame_kind="text",
                    actual_bytes=text_size,
                    maximum_bytes=self.max_text_frame_bytes,
                )
            return decode_client_text_event(text_frame)

        binary_frame = message.get("bytes")
        if binary_frame is not None:
            binary_size = len(binary_frame)
            if binary_size > self.max_binary_frame_bytes:
                raise FrameTooLargeError(
                    frame_kind="binary",
                    actual_bytes=binary_size,
                    maximum_bytes=self.max_binary_frame_bytes,
                )
            return ClientAudioChunk(data=binary_frame)

        raise RuntimeError("expected a WebSocket text or binary frame")

    async def send_event(self, event: ServerTextEvent) -> None:
        """검증된 v1 서버 이벤트를 JSON text frame으로 전송합니다."""
        await self.websocket.send_text(encode_server_text_event(event))

    async def send_audio(self, chunk: AssistantAudioChunk) -> None:
        """AI의 PCM 오디오 조각을 binary frame으로 전송합니다."""
        await self.websocket.send_bytes(chunk.data)

    async def close(self, code: int = 1000) -> None:
        """정상 처리 완료 후 WebSocket을 닫습니다."""
        await self.websocket.close(code=code)


class ConnectionHandler(Protocol):
    """인증부터 Runtime 정리까지 연결 하나의 수명주기를 실행합니다."""

    async def __call__(self, connection: WebSocketConnection) -> None:
        """연결을 검증한 뒤 수락하고 사용자별 Runtime을 실행합니다.
        실제 처리 로직은 이 프로토콜을 구현한 클래스에서 작성합니다."""
        ...


def configure_connection_handler(
    app: FastAPI,
    handler: ConnectionHandler,
    *,
    max_text_frame_bytes: int,
    max_binary_frame_bytes: int,
) -> None:
    """애플리케이션 시작 시 v1 처리기와 transport 제한을 함께 등록합니다."""
    setattr(app.state, _HANDLER_STATE_KEY, handler)
    setattr(
        app.state,
        _FRAME_LIMITS_STATE_KEY,
        _FrameLimits(
            max_text_frame_bytes=max_text_frame_bytes,
            max_binary_frame_bytes=max_binary_frame_bytes,
        ),
    )


def _get_connection_handler(websocket: WebSocket) -> ConnectionHandler:
    """애플리케이션에 등록된 v1 연결 처리기를 반환합니다."""
    return cast(
        ConnectionHandler,
        getattr(websocket.app.state, _HANDLER_STATE_KEY),
    )


def _get_frame_limits(websocket: WebSocket) -> _FrameLimits:
    """애플리케이션에 등록된 원본 frame 크기 제한을 반환합니다."""
    return cast(
        _FrameLimits,
        getattr(websocket.app.state, _FRAME_LIMITS_STATE_KEY),
    )


router = APIRouter()


@router.websocket(COOKING_ASSISTANT_REALTIME_PATH, name="cooking_assistant_realtime_v1")
async def cooking_assistant_realtime(websocket: WebSocket) -> None:
    """요리비서 v1 연결을 application 연결 처리기에 전달합니다."""
    handler = _get_connection_handler(websocket)
    limits = _get_frame_limits(websocket)
    await handler(
        WebSocketConnection(
            websocket=websocket,
            max_text_frame_bytes=limits.max_text_frame_bytes,
            max_binary_frame_bytes=limits.max_binary_frame_bytes,
        )
    )


__all__ = [
    "ConnectionHandler",
    "FrameTooLargeError",
    "WebSocketConnection",
    "configure_connection_handler",
    "router",
]
