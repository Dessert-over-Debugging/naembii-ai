"""요리비서 v1 WebSocket 전송 계층의 정상 흐름을 확인합니다."""

import math
import struct
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient

from naembii_ai.modules.cooking_assistant.api.router import router
from naembii_ai.modules.cooking_assistant.api.v1.protocol.audio import (
    ASSISTANT_OUTPUT_AUDIO_FORMAT,
    CLIENT_INPUT_AUDIO_FORMAT,
    AssistantAudioChunk,
    ClientAudioChunk,
    PcmAudioFormat,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.client_events import (
    InputAudioEndedEvent,
    InputAudioStartedEvent,
    SessionAttachEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.server_events import (
    AssistantReadyEvent,
    AssistantReadyPayload,
    ResponseAudioEndedEvent,
    ResponseAudioStartedEvent,
    ResponseCompletedEvent,
    ResponseStartedEvent,
    SessionAttachedEvent,
    SessionAttachedPayload,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.shared import InteractionPayload
from naembii_ai.modules.cooking_assistant.api.v1.websocket import (
    WebSocketConnection,
    configure_connection_handler,
)


def create_sine_pcm(
    audio_format: PcmAudioFormat,
    *,
    duration_ms: int,
    frequency_hz: int = 440,
) -> bytes:
    """고정된 형식과 길이의 작은 합성 PCM 신호를 만듭니다."""
    sample_count = audio_format.sample_rate_hz * duration_ms // 1_000
    amplitude = (2 ** (audio_format.sample_size_bits - 1) - 1) // 4
    return b"".join(
        struct.pack(
            "<h",
            round(
                amplitude
                * math.sin(2 * math.pi * frequency_hz * index / audio_format.sample_rate_hz)
            ),
        )
        for index in range(sample_count)
    )


def test_websocket_delegates_normal_connection_flow() -> None:
    received_events: list[SessionAttachEvent] = []
    client_pcm = create_sine_pcm(CLIENT_INPUT_AUDIO_FORMAT, duration_ms=100)
    assistant_pcm = create_sine_pcm(ASSISTANT_OUTPUT_AUDIO_FORMAT, duration_ms=100)

    async def handle_connection(connection: WebSocketConnection) -> None:
        assert connection.authorization_header == "Bearer test-access-token"
        await connection.accept()

        event = await connection.receive()
        assert isinstance(event, SessionAttachEvent)
        received_events.append(event)

        await connection.send_event(
            SessionAttachedEvent(
                type="session.attached",
                payload=SessionAttachedPayload(accepting_audio=False),
            )
        )
        await connection.send_event(
            AssistantReadyEvent(
                type="assistant.ready",
                payload=AssistantReadyPayload(accepting_audio=True),
            )
        )

        input_started = await connection.receive()
        assert isinstance(input_started, InputAudioStartedEvent)

        audio_chunk = await connection.receive()
        assert isinstance(audio_chunk, ClientAudioChunk)
        assert audio_chunk.audio_format is CLIENT_INPUT_AUDIO_FORMAT
        assert audio_chunk.data == client_pcm

        input_ended = await connection.receive()
        assert isinstance(input_ended, InputAudioEndedEvent)

        interaction = InteractionPayload(
            interaction_id=UUID("01926abc-1234-7890-abcd-123456789099")
        )
        await connection.send_event(
            ResponseStartedEvent(type="response.started", payload=interaction)
        )
        await connection.send_event(
            ResponseAudioStartedEvent(type="response.audio.started", payload=interaction)
        )
        await connection.send_audio(AssistantAudioChunk(data=assistant_pcm))
        await connection.send_event(
            ResponseAudioEndedEvent(type="response.audio.ended", payload=interaction)
        )
        await connection.send_event(
            ResponseCompletedEvent(type="response.completed", payload=interaction)
        )
        await connection.close()

    app = FastAPI()
    app.include_router(router)
    configure_connection_handler(
        app,
        handle_connection,
        max_text_frame_bytes=4096,
        max_binary_frame_bytes=4096,
    )

    with (
        TestClient(app) as client,
        client.websocket_connect(
            "/v1/ai/realtime",
            headers={"Authorization": "Bearer test-access-token"},
        ) as websocket,
    ):
        websocket.send_json(
            {
                "type": "session.attach",
                "payload": {
                    "cooking_session_id": "01926abc-1234-7890-abcd-123456789001",
                    "client_context": {
                        "current_step_index": 1,
                        "video_position_ms": 0,
                        "playback_state": "PAUSED",
                        "timer": None,
                    },
                },
            }
        )

        assert websocket.receive_json() == {
            "type": "session.attached",
            "payload": {"accepting_audio": False},
        }
        assert websocket.receive_json() == {
            "type": "assistant.ready",
            "payload": {"accepting_audio": True},
        }

        websocket.send_json(
            {
                "type": "input_audio.started",
                "payload": {
                    "client_context": {
                        "current_step_index": 1,
                        "video_position_ms": 0,
                        "playback_state": "PAUSED",
                        "timer": None,
                    }
                },
            }
        )
        websocket.send_bytes(client_pcm)
        websocket.send_json({"type": "input_audio.ended", "payload": {}})

        interaction_id = "01926abc-1234-7890-abcd-123456789099"
        assert websocket.receive_json() == {
            "type": "response.started",
            "payload": {"interaction_id": interaction_id},
        }
        assert websocket.receive_json() == {
            "type": "response.audio.started",
            "payload": {"interaction_id": interaction_id},
        }
        assert websocket.receive_bytes() == assistant_pcm
        assert websocket.receive_json() == {
            "type": "response.audio.ended",
            "payload": {"interaction_id": interaction_id},
        }
        assert websocket.receive_json() == {
            "type": "response.completed",
            "payload": {"interaction_id": interaction_id},
        }

    assert len(received_events) == 1
    assert len(client_pcm) == 3_200  # 16kHz, 16-bit mono PCM의 100ms 크기입니다.
    assert len(assistant_pcm) == 4_800  # 24kHz, 16-bit mono PCM의 100ms 크기입니다.
