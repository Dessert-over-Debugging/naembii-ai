"""요리비서 공개 코드 계약에서 AsyncAPI 문서를 생성합니다."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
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

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = REPOSITORY_ROOT / "docs" / "specs" / "cooking-assistant-websocket-v1.asyncapi.yaml"

_GENERATED_HEADER = """\
# 이 파일은 scripts/generate_cooking_assistant_asyncapi.py가 자동 생성합니다.
# payload 필드는 Pydantic 모델에서 바꾸고, 이벤트 추가·삭제는 ClientTextEvent 또는
# ServerTextEvent union에서 명시적으로 등록한 뒤 생성기를 다시 실행합니다.
"""


@dataclass(frozen=True, slots=True)
class _EventSpec:
    """명시적으로 등록된 텍스트 이벤트 하나의 생성 정보입니다."""

    model_name: str
    event_type: str
    description: str


def _as_mapping(value: object, *, context: str) -> dict[str, Any]:
    """생성기가 기대한 객체 구조가 아니면 조용히 잘못된 명세를 만들지 않습니다."""
    if not isinstance(value, dict):
        raise ValueError(f"{context} must be an object")
    return value


def _as_list(value: object, *, context: str) -> list[Any]:
    """생성기가 기대한 배열 구조를 명시적으로 확인합니다."""
    if not isinstance(value, list):
        raise ValueError(f"{context} must be an array")
    return value


def _registered_events(event_union: Any) -> tuple[list[_EventSpec], dict[str, Any]]:
    """Pydantic discriminator union에 사람이 등록한 이벤트만 읽습니다."""
    union_schema = TypeAdapter(event_union).json_schema()
    definitions = _as_mapping(union_schema.get("$defs"), context="$defs")
    discriminator = _as_mapping(union_schema.get("discriminator"), context="discriminator")
    mapping = _as_mapping(discriminator.get("mapping"), context="discriminator.mapping")
    variants = _as_list(union_schema.get("oneOf"), context="oneOf")

    events: list[_EventSpec] = []
    for variant in variants:
        variant_mapping = _as_mapping(variant, context="oneOf item")
        reference = variant_mapping.get("$ref")
        if not isinstance(reference, str) or not reference.startswith("#/$defs/"):
            raise ValueError("public event variant must reference a Pydantic definition")

        model_name = reference.removeprefix("#/$defs/")
        model_schema = _as_mapping(definitions.get(model_name), context=model_name)
        properties = _as_mapping(model_schema.get("properties"), context=f"{model_name}.properties")
        type_schema = _as_mapping(properties.get("type"), context=f"{model_name}.type")
        event_type = type_schema.get("const")
        description = model_schema.get("description")
        if not isinstance(event_type, str):
            raise ValueError(f"{model_name} must declare a literal type")
        if not isinstance(description, str) or not description:
            raise ValueError(f"{model_name} must have a docstring description")
        if mapping.get(event_type) != reference:
            raise ValueError(f"{event_type} discriminator mapping does not match its variant")

        events.append(
            _EventSpec(
                model_name=model_name,
                event_type=event_type,
                description=description,
            )
        )

    if set(mapping) != {event.event_type for event in events}:
        raise ValueError("discriminator mapping and public event variants must match")
    return events, definitions


def _merge_definitions(*definition_sets: dict[str, Any]) -> dict[str, Any]:
    """양방향 union이 공유 모델을 서로 다르게 정의하면 생성을 중단합니다."""
    merged: dict[str, Any] = {}
    for definitions in definition_sets:
        for name, schema in definitions.items():
            existing = merged.get(name)
            if existing is not None and existing != schema:
                raise ValueError(f"shared schema {name} differs by event direction")
            merged[name] = schema
    return merged


def _rewrite_definition_references(value: Any) -> Any:
    """Pydantic 내부 참조를 AsyncAPI components 경로로 옮깁니다."""
    if isinstance(value, dict):
        rewritten: dict[str, Any] = {}
        for key, item in value.items():
            # Pydantic의 객체형 discriminator는 AsyncAPI Schema Object와 형식이 다릅니다.
            # 각 variant의 const와 oneOf가 같은 판별 제약을 이미 보존합니다.
            if key == "discriminator" and isinstance(item, dict):
                continue
            if key == "$ref" and isinstance(item, str) and item.startswith("#/$defs/"):
                rewritten[key] = item.replace("#/$defs/", "#/components/schemas/", 1)
            else:
                rewritten[key] = _rewrite_definition_references(item)
        return rewritten
    if isinstance(value, list):
        return [_rewrite_definition_references(item) for item in value]
    return value


def _text_message(event: _EventSpec) -> dict[str, Any]:
    """공개 텍스트 이벤트를 JSON 메시지로 표현합니다."""
    return {
        "name": event.event_type,
        "title": event.model_name,
        "summary": event.description,
        "contentType": "application/json",
        "payload": {"$ref": f"#/components/schemas/{event.model_name}"},
    }


def _audio_format(format_value: Any) -> dict[str, Any]:
    """코드의 불변 PCM 값을 공개 문서용 필드로 바꿉니다."""
    return {
        "encoding": format_value.encoding,
        "sampleRateHz": format_value.sample_rate_hz,
        "sampleSizeBits": format_value.sample_size_bits,
        "channels": format_value.channels,
        "byteOrder": format_value.byte_order,
    }


def _audio_message(
    *,
    name: str,
    title: str,
    summary: str,
    audio_format: Any,
) -> dict[str, Any]:
    """JSON wrapper가 없는 WebSocket binary audio frame을 표현합니다."""
    return {
        "name": name,
        "title": title,
        "summary": summary,
        "contentType": "application/octet-stream",
        "payload": {
            "type": "string",
            "format": "binary",
            "description": "JSON wrapper 없이 전송하는 raw PCM binary WebSocket frame입니다.",
        },
        "x-audio-format": _audio_format(audio_format),
    }


def build_asyncapi_document() -> dict[str, Any]:
    """현재 공개 코드와 수동 의미 계약을 하나의 AsyncAPI 3 문서로 조합합니다."""
    client_events, client_definitions = _registered_events(ClientTextEvent)
    server_events, server_definitions = _registered_events(ServerTextEvent)
    schemas = _rewrite_definition_references(
        _merge_definitions(client_definitions, server_definitions)
    )

    client_message_names = [event.event_type for event in client_events]
    server_message_names = [event.event_type for event in server_events]
    client_audio_name = "input_audio.binary"
    server_audio_name = "response.audio.binary"

    messages: dict[str, Any] = {event.event_type: _text_message(event) for event in client_events}
    messages[client_audio_name] = _audio_message(
        name=client_audio_name,
        title="ClientAudioChunk",
        summary="클라이언트가 현재 발화의 raw PCM 조각을 보냅니다.",
        audio_format=CLIENT_INPUT_AUDIO_FORMAT,
    )
    messages.update({event.event_type: _text_message(event) for event in server_events})
    messages[server_audio_name] = _audio_message(
        name=server_audio_name,
        title="AssistantAudioChunk",
        summary="서버가 현재 응답의 raw PCM 조각을 보냅니다.",
        audio_format=ASSISTANT_OUTPUT_AUDIO_FORMAT,
    )

    channel_messages = {name: {"$ref": f"#/components/messages/{name}"} for name in messages}
    client_operation_messages = [
        {"$ref": f"#/channels/cookingAssistantRealtime/messages/{name}"}
        for name in (*client_message_names, client_audio_name)
    ]
    server_operation_messages = [
        {"$ref": f"#/channels/cookingAssistantRealtime/messages/{name}"}
        for name in (*server_message_names, server_audio_name)
    ]

    return {
        "asyncapi": "3.1.0",
        "id": "urn:naembii:cooking-assistant:websocket:v1",
        "info": {
            "title": "Naembii Cooking Assistant Realtime API",
            # 1.1.0: 폐기된 SwaggerHub 1.0.0 등록본과 구분되는 코드 생성 재기준선입니다.
            # (세션 ID 제약 완화, 종료 코드·런타임 의미 공개, 관측 가능한 동작으로 서술 정정)
            # 1.2.0: 호출어 대기로 돌아가는 assistant.standby 명령 추가(하위 호환 확장).
            "version": "1.2.0",
            "description": (
                "Naembii Client와 AI 서비스가 실시간 요리 음성·화면 명령을 교환하는 "
                "WebSocket v1 공개 계약입니다."
            ),
            "externalDocs": {
                "description": "이벤트 순서와 생명주기 의미를 포함한 저장소 계약 문서",
                "url": (
                    "https://github.com/Dessert-over-Debugging/naembii-ai/blob/main/"
                    "docs/contracts/cooking-assistant-websocket-v1.md"
                ),
            },
        },
        "servers": {
            "development": {
                "host": "ai-dev.naembii.com",
                "protocol": "wss",
                "description": "개발 클라이언트 통합 검증 환경입니다.",
                "security": [{"$ref": "#/components/securitySchemes/userAccessToken"}],
            },
            "production": {
                "host": "ai.naembii.com",
                "protocol": "wss",
                "description": "운영 클라이언트 연결 환경입니다.",
                "security": [{"$ref": "#/components/securitySchemes/userAccessToken"}],
            },
        },
        "channels": {
            "cookingAssistantRealtime": {
                "address": COOKING_ASSISTANT_WEBSOCKET_PATH,
                "title": "요리비서 실시간 연결",
                "description": (
                    "하나의 연결에서 JSON text event와 raw PCM binary frame을 함께 교환합니다. "
                    "클라이언트가 보내는 첫 text event는 session.attach여야 합니다. 유일한 "
                    "예외로 attach 전에 assistant.close가 도착하면 서버는 정상 종료 경로"
                    "(assistant.closed 송신 후 close 1000)로 처리합니다."
                ),
                "servers": [
                    {"$ref": "#/servers/development"},
                    {"$ref": "#/servers/production"},
                ],
                "messages": channel_messages,
                "bindings": {
                    "ws": {
                        "method": "GET",
                        "headers": {
                            "type": "object",
                            "properties": {
                                "Authorization": {
                                    "type": "string",
                                    "pattern": "^Bearer [^\\s]+$",
                                    "description": (
                                        "Backend가 발급한 GUEST 또는 MEMBER access JWT입니다. "
                                        "refresh token과 ADMIN token은 허용하지 않습니다."
                                    ),
                                }
                            },
                            "required": ["Authorization"],
                            "additionalProperties": True,
                        },
                        "bindingVersion": "0.1.0",
                    }
                },
            }
        },
        "operations": {
            "receiveClientMessages": {
                "action": "receive",
                "title": "클라이언트 입력 수신",
                "summary": "AI 서비스가 클라이언트 text event와 입력 오디오를 받습니다.",
                "channel": {"$ref": "#/channels/cookingAssistantRealtime"},
                "messages": client_operation_messages,
            },
            "sendServerMessages": {
                "action": "send",
                "title": "요리비서 출력 전송",
                "summary": "AI 서비스가 서버 text event와 응답 오디오를 보냅니다.",
                "channel": {"$ref": "#/channels/cookingAssistantRealtime"},
                "messages": server_operation_messages,
            },
        },
        "components": {
            "securitySchemes": {
                "userAccessToken": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT",
                    "description": (
                        "HS256 서명을 검증하고 exp, sub, iat, role을 요구합니다. "
                        "GUEST와 MEMBER만 허용합니다."
                    ),
                }
            },
            "messages": messages,
            "schemas": schemas,
        },
        "x-websocket-close-codes": [
            {
                "code": NORMAL_CLOSE_CODE,
                "name": "NORMAL_CLOSURE",
                "description": "클라이언트 요청 또는 정상적인 연결 종료입니다.",
            },
            {
                "code": AUTH_OR_PROTOCOL_CLOSE_CODE,
                "name": "AUTH_OR_PROTOCOL_VIOLATION",
                "description": (
                    "attach timeout, 중복 session.attach 또는 공개 순서·형식 위반입니다. "
                    "인증 실패는 WebSocket 수락 전에 판정되어 이 close code가 아니라 "
                    "HTTP 403 handshake 거절로 나타납니다."
                ),
            },
            {
                "code": MESSAGE_TOO_BIG_CLOSE_CODE,
                "name": "MESSAGE_TOO_BIG",
                "description": "텍스트·binary frame 또는 한 발화의 누적 상한을 넘었습니다.",
            },
            {
                "code": INTERNAL_ERROR_CLOSE_CODE,
                "name": "INTERNAL_ERROR",
                "description": "Backend, Provider 또는 서버 내부 처리 실패입니다.",
            },
            {
                "code": OVER_CAPACITY_CLOSE_CODE,
                "name": "OVER_CAPACITY",
                "description": (
                    "프로세스 또는 사용자별 동시 연결 한도를 넘었습니다. 이 판정도 "
                    "WebSocket 수락 전에 이루어지므로 클라이언트에는 close code가 아니라 "
                    "HTTP 403 handshake 거절로 나타납니다."
                ),
            },
        ],
        "x-runtime-semantics": {
            "sessionAttach": (
                "WebSocket 연결 후 첫 text event여야 합니다. 유일한 예외는 attach 전 "
                "assistant.close이며, 이 경우 정상 종료 경로(assistant.closed → close 1000)"
                "로 처리됩니다."
            ),
            "clientVad": (
                "binary 입력은 input_audio.started와 input_audio.ended 사이에서만 허용됩니다."
            ),
            "bargeIn": (
                "새 input_audio.started는 재생 중 응답의 중단을 뜻하며, 중단된 응답에는 "
                "response.audio.ended와 response.completed를 보내지 않습니다."
            ),
            "toolCall": (
                "tool.call의 command_id와 같은 tool.result를 배포 설정의 회신 상한"
                "(client_command_timeout_seconds) 안에서만 기다립니다. 상한 초과 시 "
                "모델에는 CLIENT_TIMEOUT 실패로 전달되고 이후 도착한 tool.result는 "
                "무시됩니다. barge-in과 연결 종료도 대기를 취소합니다."
            ),
            "assistantStandby": (
                "assistant.standby tool.call을 보낸 뒤에는 회신 결과와 상관없이 그 응답과 "
                "다음 input_audio.started 전까지의 응답(그때 진행 중인 응답은 끝날 때까지)에서 "
                "binary audio, response.audio.started, response.transcript를 보내지 않습니다. "
                "response.started, 이미 시작한 오디오의 response.audio.ended, "
                "response.completed는 계속 보냅니다."
            ),
            "terminalEvent": "assistant.closed 뒤에는 서버 text event를 보내지 않습니다.",
        },
        "x-contract-source": {
            "eventRegistry": [
                "ClientTextEvent",
                "ServerTextEvent",
            ],
            "generator": "scripts/generate_cooking_assistant_asyncapi.py",
            # Windows 경로 구분자가 공개 문서에 새지 않도록 항상 POSIX 표기를 씁니다.
            "generatedArtifact": OUTPUT_PATH.relative_to(REPOSITORY_ROOT).as_posix(),
            "editPolicy": (
                "payload schema는 Pydantic 모델에서, 이벤트 추가·삭제는 "
                "방향별 union에서 수정합니다."
            ),
        },
    }


def render_asyncapi() -> str:
    """같은 코드에서 항상 같은 UTF-8 YAML 문자열을 만듭니다."""
    body = yaml.safe_dump(
        build_asyncapi_document(),
        allow_unicode=True,
        sort_keys=False,
        width=100,
    )
    return _GENERATED_HEADER + body


def _check_output(expected: str) -> int:
    """CI에서 생성 산출물이 코드와 다르면 수정 없이 실패합니다."""
    if not OUTPUT_PATH.exists():
        print(f"AsyncAPI artifact is missing: {OUTPUT_PATH}", file=sys.stderr)
        return 1
    # 텍스트 읽기는 개행을 자동 변환해 Windows CRLF 오염을 숨기므로 바이트로 비교합니다.
    if OUTPUT_PATH.read_bytes() != expected.encode("utf-8"):
        print(
            "AsyncAPI artifact is stale. Run: "
            "uv run python scripts/generate_cooking_assistant_asyncapi.py",
            file=sys.stderr,
        )
        return 1
    print(f"AsyncAPI artifact is current: {OUTPUT_PATH.relative_to(REPOSITORY_ROOT)}")
    return 0


def _write_output(rendered: str) -> int:
    """로컬 hook에서 생성 파일만 갱신하고 staging 여부는 사람에게 맡깁니다."""
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    # 개행 변환 없는 바이트 비교·기록이어야 Windows에서도 항상 같은 산출물이 나옵니다.
    rendered_bytes = rendered.encode("utf-8")
    if OUTPUT_PATH.exists() and OUTPUT_PATH.read_bytes() == rendered_bytes:
        print(f"AsyncAPI artifact is unchanged: {OUTPUT_PATH.relative_to(REPOSITORY_ROOT)}")
        return 0
    OUTPUT_PATH.write_bytes(rendered_bytes)
    print(f"AsyncAPI artifact updated: {OUTPUT_PATH.relative_to(REPOSITORY_ROOT)}")
    return 0


def main() -> int:
    """생성 모드와 수정 없는 CI 검사 모드를 제공합니다."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="생성 파일을 수정하지 않고 현재 코드와 같은지만 확인합니다.",
    )
    arguments = parser.parse_args()
    rendered = render_asyncapi()
    if arguments.check:
        return _check_output(rendered)
    return _write_output(rendered)


if __name__ == "__main__":
    raise SystemExit(main())
