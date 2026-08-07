"""공개 v1 계약에서 모델에 노출할 도구 카탈로그를 만듭니다.

명령 이름과 인자 스키마의 진실 원천은 `protocol/tool_events.py`의 계약 모델
하나뿐입니다. 모델용 설명은 에이전트 행동이라 조립 시점에 주입받아, 이 모듈이
에이전트 정책에 의존하지 않게 합니다.
"""

from collections.abc import Mapping
from typing import Any, Literal, get_args, get_origin

from naembii_ai.modules.cooking_assistant.application.ports import ClientCommandSpec

from .protocol.shared import EmptyPayload, ProtocolModel
from .protocol.tool_events import ToolCallPayload


def client_command_names() -> frozenset[str]:
    """계약이 허용하는 전체 명령 이름을 반환합니다."""
    return frozenset(name for name, _ in _contract_commands())


def build_client_command_specs(descriptions: Mapping[str, str]) -> tuple[ClientCommandSpec, ...]:
    """계약의 이름·인자 스키마와 주어진 설명을 하나의 카탈로그로 합칩니다.

    설명 집합이 계약과 정확히 일치하지 않으면 프로세스 시작 시점에 실패합니다.
    모델에 설명 없는 도구가 노출되거나, 계약에 없는 도구가 섞이는 것을 막습니다.
    """
    commands = _contract_commands()
    contract_names = {name for name, _ in commands}
    described_names = set(descriptions)
    if contract_names != described_names:
        missing = sorted(contract_names - described_names)
        unknown = sorted(described_names - contract_names)
        raise ValueError(
            f"client command descriptions do not match the v1 contract "
            f"(missing={missing}, unknown={unknown})"
        )

    return tuple(
        ClientCommandSpec(
            name=name,
            description=descriptions[name],
            parameters_json_schema=_arguments_schema(arguments_model),
        )
        for name, arguments_model in commands
    )


def _contract_commands() -> tuple[tuple[str, type[ProtocolModel]], ...]:
    """계약 union에서 (명령 이름, 인자 모델) 쌍을 꺼냅니다."""
    return tuple(
        (_command_name(member), _arguments_model(member)) for member in _tool_call_members()
    )


def _tool_call_members() -> tuple[type[ProtocolModel], ...]:
    """`Annotated[A | B | ..., Field(discriminator=...)]`에서 각 모델을 꺼냅니다."""
    annotated_args = get_args(ToolCallPayload)
    if not annotated_args:
        raise TypeError("ToolCallPayload must be an annotated discriminated union")
    members = get_args(annotated_args[0])
    if not members:
        raise TypeError("ToolCallPayload must contain at least one command model")
    return tuple(members)


def _command_name(member: type[ProtocolModel]) -> str:
    annotation = member.model_fields["name"].annotation
    if get_origin(annotation) is not Literal:
        raise TypeError(f"{member.__name__}.name must be a Literal command name")
    name = get_args(annotation)[0]
    if not isinstance(name, str):
        raise TypeError(f"{member.__name__}.name must be a string literal")
    return name


def _arguments_model(member: type[ProtocolModel]) -> type[ProtocolModel]:
    annotation = member.model_fields["arguments"].annotation
    if not (isinstance(annotation, type) and issubclass(annotation, ProtocolModel)):
        raise TypeError(f"{member.__name__}.arguments must be a contract model")
    return annotation


def _arguments_schema(arguments_model: type[ProtocolModel]) -> Mapping[str, Any] | None:
    """인자 없는 명령은 None으로, 나머지는 계약 모델의 JSON Schema로 표현합니다."""
    if arguments_model is EmptyPayload:
        return None
    return arguments_model.model_json_schema()


__all__ = ["build_client_command_specs", "client_command_names"]
