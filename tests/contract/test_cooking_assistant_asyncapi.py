"""생성된 AsyncAPI가 공개 코드 계약과 같은 메시지를 설명하는지 확인합니다."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml
from pydantic import TypeAdapter

from naembii_ai.modules.cooking_assistant.api.v1.contract import (
    COOKING_ASSISTANT_WEBSOCKET_PATH,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol import (
    ASSISTANT_OUTPUT_AUDIO_FORMAT,
    CLIENT_INPUT_AUDIO_FORMAT,
    ClientTextEvent,
    ServerTextEvent,
)
from naembii_ai.modules.cooking_assistant.application.connection_lifecycle import (
    AUTH_OR_PROTOCOL_CLOSE_CODE,
    INTERNAL_ERROR_CLOSE_CODE,
    MESSAGE_TOO_BIG_CLOSE_CODE,
    NORMAL_CLOSE_CODE,
    OVER_CAPACITY_CLOSE_CODE,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_PATH = REPOSITORY_ROOT / "docs" / "specs" / "cooking-assistant-websocket-v1.asyncapi.yaml"


def _registered_event_types(event_union: Any) -> set[str]:
    """Pydantic union이 공개 판별자로 등록한 이벤트 이름을 읽습니다."""
    schema = TypeAdapter(event_union).json_schema()
    return set(schema["discriminator"]["mapping"])


def _operation_message_names(document: dict[str, Any], operation_name: str) -> set[str]:
    """operation이 참조하는 channel message 이름만 추출합니다."""
    messages = document["operations"][operation_name]["messages"]
    return {message["$ref"].rsplit("/", 1)[-1] for message in messages}


def _local_references(node: Any) -> list[str]:
    """문서 안을 가리키는 `#/...` 참조를 모두 모읍니다."""
    if isinstance(node, dict):
        reference = node.get("$ref")
        found = [reference] if isinstance(reference, str) and reference.startswith("#/") else []
        return found + [item for value in node.values() for item in _local_references(value)]
    if isinstance(node, list):
        return [item for value in node for item in _local_references(value)]
    return []


def _points_to_existing_entry(document: dict[str, Any], reference: str) -> bool:
    """JSON Pointer 참조가 문서 안의 실제 항목에 닿는지 확인합니다."""
    node: Any = document
    for raw_segment in reference.removeprefix("#/").split("/"):
        segment = raw_segment.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and segment in node:
            node = node[segment]
        elif isinstance(node, list) and segment.isdigit() and int(segment) < len(node):
            node = node[int(segment)]
        else:
            return False
    return True


def test_generated_asyncapi_artifact_is_current() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "scripts/generate_cooking_assistant_asyncapi.py",
            "--check",
        ],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_asyncapi_operations_match_explicit_event_unions() -> None:
    document = yaml.safe_load(OUTPUT_PATH.read_text(encoding="utf-8"))

    client_messages = _operation_message_names(document, "receiveClientMessages")
    server_messages = _operation_message_names(document, "sendServerMessages")

    assert client_messages == _registered_event_types(ClientTextEvent) | {"input_audio.binary"}
    assert server_messages == _registered_event_types(ServerTextEvent) | {"response.audio.binary"}
    assert document["channels"]["cookingAssistantRealtime"]["address"] == (
        COOKING_ASSISTANT_WEBSOCKET_PATH
    )


def test_asyncapi_audio_and_close_policies_match_code_constants() -> None:
    document = yaml.safe_load(OUTPUT_PATH.read_text(encoding="utf-8"))
    messages = document["components"]["messages"]

    assert messages["input_audio.binary"]["x-audio-format"] == {
        "encoding": CLIENT_INPUT_AUDIO_FORMAT.encoding,
        "sampleRateHz": CLIENT_INPUT_AUDIO_FORMAT.sample_rate_hz,
        "sampleSizeBits": CLIENT_INPUT_AUDIO_FORMAT.sample_size_bits,
        "channels": CLIENT_INPUT_AUDIO_FORMAT.channels,
        "byteOrder": CLIENT_INPUT_AUDIO_FORMAT.byte_order,
    }
    assert messages["response.audio.binary"]["x-audio-format"] == {
        "encoding": ASSISTANT_OUTPUT_AUDIO_FORMAT.encoding,
        "sampleRateHz": ASSISTANT_OUTPUT_AUDIO_FORMAT.sample_rate_hz,
        "sampleSizeBits": ASSISTANT_OUTPUT_AUDIO_FORMAT.sample_size_bits,
        "channels": ASSISTANT_OUTPUT_AUDIO_FORMAT.channels,
        "byteOrder": ASSISTANT_OUTPUT_AUDIO_FORMAT.byte_order,
    }
    assert {item["code"] for item in document["x-websocket-close-codes"]} == {
        NORMAL_CLOSE_CODE,
        AUTH_OR_PROTOCOL_CLOSE_CODE,
        MESSAGE_TOO_BIG_CLOSE_CODE,
        INTERNAL_ERROR_CLOSE_CODE,
        OVER_CAPACITY_CLOSE_CODE,
    }


def test_asyncapi_internal_references_point_to_existing_entries() -> None:
    # 공식 CLI는 CI에서만 돌므로, 지운 서버를 계속 가리키는 참조를 로컬에서도 잡습니다.
    document = yaml.safe_load(OUTPUT_PATH.read_text(encoding="utf-8"))

    dangling = [
        reference
        for reference in _local_references(document)
        if not _points_to_existing_entry(document, reference)
    ]

    assert dangling == []
