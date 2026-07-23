"""WebSocket v1의 입력과 출력 PCM 규격을 확인합니다."""

from naembii_ai.modules.cooking_assistant.api.v1.protocol.audio import (
    ASSISTANT_OUTPUT_AUDIO_FORMAT,
    CLIENT_INPUT_AUDIO_FORMAT,
)


def test_audio_formats_match_realtime_contract() -> None:
    assert CLIENT_INPUT_AUDIO_FORMAT.encoding == "PCM_S16LE"
    assert CLIENT_INPUT_AUDIO_FORMAT.sample_rate_hz == 16_000
    assert CLIENT_INPUT_AUDIO_FORMAT.sample_size_bits == 16
    assert CLIENT_INPUT_AUDIO_FORMAT.channels == 1
    assert CLIENT_INPUT_AUDIO_FORMAT.byte_order == "little-endian"

    assert ASSISTANT_OUTPUT_AUDIO_FORMAT.encoding == "PCM_S16LE"
    assert ASSISTANT_OUTPUT_AUDIO_FORMAT.sample_rate_hz == 24_000
    assert ASSISTANT_OUTPUT_AUDIO_FORMAT.sample_size_bits == 16
    assert ASSISTANT_OUTPUT_AUDIO_FORMAT.channels == 1
    assert ASSISTANT_OUTPUT_AUDIO_FORMAT.byte_order == "little-endian"
