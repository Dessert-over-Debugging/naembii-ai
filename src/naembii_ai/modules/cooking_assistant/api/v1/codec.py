"""WebSocket text frame과 v1 프로토콜 이벤트를 상호 변환합니다."""

from pydantic import TypeAdapter

from .protocol.client_events import ClientTextEvent
from .protocol.server_events import ServerTextEvent

_CLIENT_TEXT_EVENT_ADAPTER: TypeAdapter[ClientTextEvent] = TypeAdapter(ClientTextEvent)
_SERVER_TEXT_EVENT_ADAPTER: TypeAdapter[ServerTextEvent] = TypeAdapter(ServerTextEvent)


def decode_client_text_event(raw_event: str) -> ClientTextEvent:
    """클라이언트 JSON text frame을 검증된 v1 이벤트로 변환합니다."""
    return _CLIENT_TEXT_EVENT_ADAPTER.validate_json(raw_event)


def encode_server_text_event(event: ServerTextEvent) -> str:
    """검증된 서버 v1 이벤트를 compact JSON text frame으로 변환합니다."""
    return _SERVER_TEXT_EVENT_ADAPTER.dump_json(event).decode("utf-8")


__all__ = ["decode_client_text_event", "encode_server_text_event"]
