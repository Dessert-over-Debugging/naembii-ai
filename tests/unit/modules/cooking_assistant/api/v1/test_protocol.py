"""요리비서 WebSocket v1의 정상 메시지 변환과 계약 위반 거부를 확인합니다."""

import json
from uuid import UUID

import pytest
from pydantic import ValidationError

from naembii_ai.modules.cooking_assistant.api.v1.codec import (
    decode_client_text_event,
    encode_server_text_event,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.client_events import (
    SessionAttachEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.server_events import ToolCallEvent
from naembii_ai.modules.cooking_assistant.api.v1.protocol.tool_events import (
    CookingStepGoToArguments,
    PlayerSeekArguments,
    PlayerSeekToolCall,
)


def test_decode_session_attach_event() -> None:
    raw_event = json.dumps(
        {
            "type": "session.attach",
            "payload": {
                "cooking_session_id": "01926abc-1234-7890-abcd-123456789001",
                "client_context": {
                    "current_step_index": 2,
                    "video_position_ms": 90000,
                    "playback_state": "PLAYING",
                    "timer": None,
                },
            },
        }
    )

    event = decode_client_text_event(raw_event)

    assert isinstance(event, SessionAttachEvent)
    assert event.payload.cooking_session_id == UUID("01926abc-1234-7890-abcd-123456789001")
    assert event.payload.client_context.current_step_index == 2


def test_encode_tool_call_event() -> None:
    event = ToolCallEvent(
        type="tool.call",
        payload=PlayerSeekToolCall(
            command_id=UUID("01926abc-1234-7890-abcd-123456789012"),
            name="player.seek",
            arguments=PlayerSeekArguments(position_ms=90000),
        ),
    )

    raw_event = json.loads(encode_server_text_event(event))

    assert raw_event == {
        "type": "tool.call",
        "payload": {
            "command_id": "01926abc-1234-7890-abcd-123456789012",
            "name": "player.seek",
            "arguments": {"position_ms": 90000},
        },
    }


def test_cooking_step_go_to_rejects_step_index_zero() -> None:
    # 요리 단계 번호는 1부터 시작하므로 0은 계약 위반입니다.
    with pytest.raises(ValidationError):
        CookingStepGoToArguments(step_index=0)
