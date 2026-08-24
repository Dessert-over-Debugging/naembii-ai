"""요리비서 WebSocket v1의 정상 메시지 변환을 확인합니다."""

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
from naembii_ai.modules.cooking_assistant.api.v1.protocol.server_events import (
    InputAudioTranscriptEvent,
    ResponseTranscriptEvent,
    ToolCallEvent,
    TranscriptPayload,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.shared import ClientContext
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
    assert event.payload.cooking_session_id == "01926abc-1234-7890-abcd-123456789001"
    assert event.payload.client_context.current_step_index == 2


def _session_attach_raw_event(cooking_session_id: object) -> str:
    return json.dumps(
        {
            "type": "session.attach",
            "payload": {
                "cooking_session_id": cooking_session_id,
                "client_context": {
                    "current_step_index": 0,
                    "video_position_ms": 0,
                    "playback_state": "PLAYING",
                    "timer": None,
                },
            },
        }
    )


def test_decode_session_attach_event_accepts_numeric_string_session_id() -> None:
    # 회귀: Backend PK가 Long으로 바뀌어 "606" 같은 숫자 문자열이 와도
    # attach가 거부되면 안 됩니다.
    event = decode_client_text_event(_session_attach_raw_event("606"))

    assert isinstance(event, SessionAttachEvent)
    assert event.payload.cooking_session_id == "606"


def test_decode_session_attach_event_rejects_json_number_session_id() -> None:
    # 계약상 세션 ID는 JSON 문자열입니다. 숫자로 오면 그대로 거부해
    # 문자열 계약이 조용히 흐려지지 않게 합니다.
    with pytest.raises(ValidationError):
        decode_client_text_event(_session_attach_raw_event(606))


def test_decode_session_attach_event_rejects_empty_session_id() -> None:
    with pytest.raises(ValidationError):
        decode_client_text_event(_session_attach_raw_event(""))


def test_decode_session_attach_event_rejects_oversized_session_id() -> None:
    # 신뢰하지 않는 클라이언트 입력이라 길이 상한(64자)을 넘으면 거부합니다.
    with pytest.raises(ValidationError):
        decode_client_text_event(_session_attach_raw_event("6" * 65))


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


def test_encode_input_audio_transcript_event() -> None:
    event = InputAudioTranscriptEvent(
        type="input_audio.transcript",
        payload=TranscriptPayload(text="다음 단계 알려줘", finished=False),
    )

    raw_event = json.loads(encode_server_text_event(event))

    assert raw_event == {
        "type": "input_audio.transcript",
        "payload": {"text": "다음 단계 알려줘", "finished": False},
    }


def test_encode_response_transcript_event_allows_finished_only_chunk() -> None:
    event = ResponseTranscriptEvent(
        type="response.transcript",
        payload=TranscriptPayload(text="", finished=True),
    )

    raw_event = json.loads(encode_server_text_event(event))

    assert raw_event == {
        "type": "response.transcript",
        "payload": {"text": "", "finished": True},
    }


def test_cooking_step_go_to_accepts_step_index_zero() -> None:
    arguments = CookingStepGoToArguments(step_index=0)

    assert arguments.step_index == 0


def test_client_context_accepts_step_index_zero() -> None:
    # Realtime 계약의 current_step_index는 0부터 시작합니다.
    context = ClientContext(
        current_step_index=0,
        video_position_ms=0,
        playback_state="PAUSED",
        timer=None,
    )

    assert context.current_step_index == 0
