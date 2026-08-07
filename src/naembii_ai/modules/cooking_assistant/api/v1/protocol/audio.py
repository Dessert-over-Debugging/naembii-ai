"""요리비서 WebSocket v1의 고정 PCM 오디오 계약입니다."""

from dataclasses import dataclass
from typing import ClassVar, Literal


@dataclass(frozen=True, slots=True)
class PcmAudioFormat:
    """방향별 raw PCM 형식을 하나의 변경 불가능한 값으로 표현합니다."""

    encoding: Literal["PCM_S16LE"]
    sample_rate_hz: int
    sample_size_bits: Literal[16]
    channels: Literal[1]
    byte_order: Literal["little-endian"]


CLIENT_INPUT_AUDIO_FORMAT = PcmAudioFormat(
    encoding="PCM_S16LE",
    sample_rate_hz=16_000,
    sample_size_bits=16,
    channels=1,
    byte_order="little-endian",
)

ASSISTANT_OUTPUT_AUDIO_FORMAT = PcmAudioFormat(
    encoding="PCM_S16LE",
    sample_rate_hz=24_000,
    sample_size_bits=16,
    channels=1,
    byte_order="little-endian",
)


@dataclass(frozen=True, slots=True)
class ClientAudioChunk:
    """클라이언트가 16kHz PCM으로 보낸 binary audio frame입니다."""

    audio_format: ClassVar[PcmAudioFormat] = CLIENT_INPUT_AUDIO_FORMAT
    data: bytes


@dataclass(frozen=True, slots=True)
class AssistantAudioChunk:
    """AI가 24kHz PCM으로 보낼 binary audio frame입니다."""

    audio_format: ClassVar[PcmAudioFormat] = ASSISTANT_OUTPUT_AUDIO_FORMAT
    data: bytes


__all__ = [
    "ASSISTANT_OUTPUT_AUDIO_FORMAT",
    "CLIENT_INPUT_AUDIO_FORMAT",
    "AssistantAudioChunk",
    "ClientAudioChunk",
    "PcmAudioFormat",
]
