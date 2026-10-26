"""ECS 보호 확인과 연결 수 지표의 실패·정상 경로를 검증합니다."""

import json

import httpx
import pytest
from pydantic import ValidationError

from naembii_ai.config import AutoscalingSettings
from naembii_ai.core.ecs_scaling import ConnectionMetrics, EcsTaskProtection


@pytest.mark.parametrize("enabled", [True, False])
async def test_protection_requires_confirmed_agent_state(enabled: bool) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/agent/task-protection/v1/state"
        data = json.loads(request.content)
        assert data["ProtectionEnabled"] is enabled
        assert ("ExpiresInMinutes" in data) is enabled
        if enabled:
            assert data["ExpiresInMinutes"] == 120
        return httpx.Response(200, json={"protection": {"ProtectionEnabled": enabled}})

    client = httpx.AsyncClient(
        base_url="http://agent.invalid/agent/", transport=httpx.MockTransport(respond)
    )
    protection = EcsTaskProtection(client, expires_in_minutes=120)
    await protection(enabled)
    await protection.aclose()
    assert client.is_closed


@pytest.mark.parametrize(
    "body",
    [
        {"error": {"Code": "AccessDeniedException"}},
        {"failure": {"Reason": "TASK_NOT_VALID"}},
        {"protection": {"ProtectionEnabled": False}},
        {"protection": None},
        {"protection": {"ProtectionEnabled": "true"}},
        {"protection": {"ProtectionEnabled": 1}},
        [],
    ],
)
async def test_http_success_without_protection_is_rejected(body: object) -> None:
    async with httpx.AsyncClient(
        base_url="http://agent.invalid/",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)),
    ) as client:
        with pytest.raises(RuntimeError, match="not confirmed"):
            await EcsTaskProtection(client, expires_in_minutes=120)(True)


async def test_agent_http_error_is_not_reported_as_protection_success() -> None:
    async with httpx.AsyncClient(
        base_url="http://agent.invalid/",
        transport=httpx.MockTransport(lambda request: httpx.Response(503)),
    ) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await EcsTaskProtection(client, expires_in_minutes=120)(True)


def test_metrics_publish_idle_zero_and_busy_counts_with_service_only_dimensions() -> None:
    messages: list[str] = []
    metrics = ConnectionMetrics(
        namespace="Test/AI",
        cluster_name="test-cluster",
        service_name="test-service",
        write=messages.append,
        clock=lambda: 1700000000.0,
    )
    metrics(0)
    metrics(17)
    documents = [json.loads(message) for message in messages]
    assert [document["ActiveConnections"] for document in documents] == [0, 17]
    for document in documents:
        assert document["_aws"]["Timestamp"] == 1700000000000
        metric = document["_aws"]["CloudWatchMetrics"][0]
        assert metric["Dimensions"] == [["ClusterName", "ServiceName"]]
        assert metric["Namespace"] == "Test/AI"
        assert metric["Metrics"] == [{"Name": "ActiveConnections", "Unit": "Count"}]
        assert set(document) == {"_aws", "ClusterName", "ServiceName", "ActiveConnections"}


def test_enabled_scaling_requires_environment_identity() -> None:
    with pytest.raises(ValidationError, match="cluster_name and service_name"):
        AutoscalingSettings(enabled=True)
