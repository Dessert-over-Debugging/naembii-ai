"""공개 계약에서 파생되는 도구 카탈로그를 확인합니다."""

import pytest

from naembii_ai.modules.cooking_assistant.agent.command_descriptions import (
    CLIENT_COMMAND_DESCRIPTIONS,
)
from naembii_ai.modules.cooking_assistant.api.v1.tool_catalog import (
    build_client_command_specs,
    client_command_names,
)

# 계약이 허용하는 명령입니다. 계약이 바뀌면 이 목록도 함께 검토해야 합니다.
EXPECTED_COMMAND_NAMES = frozenset(
    {
        "player.play",
        "player.pause",
        "player.seek",
        "timer.start",
        "timer.pause",
        "timer.resume",
        "timer.cancel",
        "cooking.step.go_to",
        "assistant.standby",
    }
)


def test_catalog_names_match_the_registered_contract() -> None:
    assert client_command_names() == EXPECTED_COMMAND_NAMES


def test_agent_descriptions_cover_exactly_the_contract_commands() -> None:
    # 설명 없는 도구가 모델에 노출되거나 계약에 없는 도구가 섞이면 안 됩니다.
    assert set(CLIENT_COMMAND_DESCRIPTIONS) == EXPECTED_COMMAND_NAMES


def test_specs_derive_argument_schemas_from_the_contract_models() -> None:
    specs = {spec.name: spec for spec in build_client_command_specs(CLIENT_COMMAND_DESCRIPTIONS)}

    seek = specs["player.seek"].parameters_json_schema
    assert seek is not None
    assert seek["required"] == ["position_ms"]
    assert seek["properties"]["position_ms"]["minimum"] == 0
    # 인자 없는 명령은 스키마를 만들지 않습니다.
    assert specs["timer.pause"].parameters_json_schema is None
    assert specs["assistant.standby"].parameters_json_schema is None
    assert specs["player.seek"].description == CLIENT_COMMAND_DESCRIPTIONS["player.seek"]


def test_missing_description_fails_at_assembly_time() -> None:
    incomplete = dict(CLIENT_COMMAND_DESCRIPTIONS)
    del incomplete["player.seek"]

    with pytest.raises(ValueError, match=r"missing=\['player.seek'\]"):
        build_client_command_specs(incomplete)


def test_description_for_unknown_command_fails_at_assembly_time() -> None:
    extra = dict(CLIENT_COMMAND_DESCRIPTIONS) | {"kitchen.explode": "계약에 없는 명령"}

    with pytest.raises(ValueError, match=r"unknown=\['kitchen.explode'\]"):
        build_client_command_specs(extra)
