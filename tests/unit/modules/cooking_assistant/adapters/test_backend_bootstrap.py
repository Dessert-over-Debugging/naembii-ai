"""Backend 세션 부트스트랩 어댑터의 HTTP 계약 경계를 검증합니다."""

import json
from datetime import UTC, datetime

import httpx
import pytest

from naembii_ai.config import BackendSettings
from naembii_ai.modules.cooking_assistant.adapters.backend_bootstrap import (
    BackendSessionBootstrap,
)
from naembii_ai.modules.cooking_assistant.application.ports import (
    SessionBootstrapError,
)
from naembii_ai.modules.cooking_assistant.domain.session_context import BootstrapContext

BASE_URL = "https://backend.example.test"
SERVICE_CREDENTIAL = "test-service-credential"
# Backend PK Long 마이그레이션 후 세션·레시피 ID는 숫자 문자열로 오갑니다.
COOKING_SESSION_ID = "606"
RECIPE_ID = "101"
VERIFIED_USER_ID = "verified-user"
CORRELATION_ID = "correlation-id"
STARTED_AT = "2026-07-23T10:30:00Z"


def create_backend_settings() -> BackendSettings:
    """외부 네트워크를 가리키지 않는 테스트용 Backend 설정을 만듭니다."""
    return BackendSettings(
        base_url=BASE_URL,
        service_credential=SERVICE_CREDENTIAL,
        connect_timeout_seconds=1.0,
        request_timeout_seconds=3.0,
    )


def create_valid_payload() -> dict[str, object]:
    """합의된 응답 필드와 선택 필드를 모두 포함합니다."""
    return {
        "session": {
            "cookingSessionId": COOKING_SESSION_ID,
            "recipeId": RECIPE_ID,
            "status": "ACTIVE",
            "startedAt": STARTED_AT,
        },
        "recipe": {
            "recipeId": RECIPE_ID,
            "name": "된장찌개",
            "summary": "채소와 두부를 넣어 끓이는 찌개",
        },
        "steps": [
            {
                "stepIndex": 0,
                "instruction": "채소를 손질합니다.",
                "videoStartMs": 100,
                "videoEndMs": 900,
            },
            {
                "stepIndex": 1,
                "instruction": "재료를 끓입니다.",
                "videoStartMs": 1000,
                "videoEndMs": 3000,
            },
        ],
        "ingredients": [
            {"name": "된장", "quantityText": "2큰술"},
            {"name": "두부", "quantityText": "반 모"},
        ],
    }


async def bootstrap_with_handler(
    handler: httpx.MockTransport,
) -> BootstrapContext:
    """주입한 전송 계층으로 한 번의 부트스트랩 요청을 실행합니다."""
    async with httpx.AsyncClient(base_url=BASE_URL, transport=handler) as client:
        adapter = BackendSessionBootstrap(create_backend_settings(), client)
        return await adapter.bootstrap(
            cooking_session_id=COOKING_SESSION_ID,
            verified_user_id=VERIFIED_USER_ID,
            correlation_id=CORRELATION_ID,
        )


async def test_success_sends_exact_contract_and_maps_domain_context() -> None:
    def handle_request(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/internal/v1/ai-sessions/bootstrap"
        assert request.headers["Authorization"] == f"Bearer {SERVICE_CREDENTIAL}"
        assert request.headers["X-Correlation-Id"] == CORRELATION_ID
        # 받은 세션 ID 문자열을 해석하지 않고 그대로 전송합니다(백엔드 수신 확인).
        assert json.loads(request.content) == {
            "cookingSessionId": COOKING_SESSION_ID,
            "verifiedUserId": VERIFIED_USER_ID,
        }
        return httpx.Response(200, json=create_valid_payload())

    context = await bootstrap_with_handler(httpx.MockTransport(handle_request))

    assert context.session.cooking_session_id == COOKING_SESSION_ID
    assert context.session.recipe_id == RECIPE_ID
    assert context.session.status == "ACTIVE"
    assert context.session.started_at == datetime(2026, 7, 23, 10, 30, tzinfo=UTC)
    assert context.recipe.recipe_id == RECIPE_ID
    assert context.recipe.name == "된장찌개"
    assert context.recipe.summary == "채소와 두부를 넣어 끓이는 찌개"
    assert [step.step_index for step in context.steps] == [0, 1]
    assert context.steps[0].instruction == "채소를 손질합니다."
    assert context.steps[0].video_start_ms == 100
    assert context.steps[0].video_end_ms == 900
    assert context.steps[1].instruction == "재료를 끓입니다."
    assert context.steps[1].video_start_ms == 1000
    assert context.steps[1].video_end_ms == 3000
    assert context.ingredients[0].name == "된장"
    assert context.ingredients[0].quantity_text == "2큰술"
    assert context.ingredients[1].name == "두부"
    assert context.ingredients[1].quantity_text == "반 모"


async def test_absent_optional_fields_map_to_none() -> None:
    payload = create_valid_payload()
    recipe = payload["recipe"]
    steps = payload["steps"]
    ingredients = payload["ingredients"]
    assert isinstance(recipe, dict)
    assert isinstance(steps, list)
    assert isinstance(ingredients, list)
    recipe.pop("summary")
    steps[0].pop("videoStartMs")
    ingredients[0].pop("quantityText")

    context = await bootstrap_with_handler(
        httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    )

    assert context.recipe.summary is None
    assert context.steps[0].video_start_ms is None
    assert context.ingredients[0].quantity_text is None


async def test_missing_video_end_ms_raises_session_bootstrap_error() -> None:
    # 모든 단계의 videoEndMs는 seek 상한의 근거라 필수입니다(2026-08-28 팀 확인).
    # 없는 응답은 조용히 통과시키지 않고 bootstrap 자체를 실패시킵니다.
    payload = create_valid_payload()
    steps = payload["steps"]
    assert isinstance(steps, list)
    steps[1].pop("videoEndMs")

    with pytest.raises(SessionBootstrapError):
        await bootstrap_with_handler(
            httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
        )


@pytest.mark.parametrize("status_code", [401, 500])
async def test_non_200_error_response_raises_session_bootstrap_error(
    status_code: int,
) -> None:
    error_response = {
        "code": "BOOTSTRAP_REJECTED",
        "message": "request rejected",
        "correlationId": CORRELATION_ID,
        "details": {"reason": "test"},
    }
    transport = httpx.MockTransport(
        lambda request: httpx.Response(status_code, json=error_response)
    )

    with pytest.raises(SessionBootstrapError):
        await bootstrap_with_handler(transport)


async def test_connect_timeout_raises_session_bootstrap_error() -> None:
    def raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("connect timed out", request=request)

    with pytest.raises(SessionBootstrapError):
        await bootstrap_with_handler(httpx.MockTransport(raise_timeout))


@pytest.mark.parametrize("steps_contract", ["missing", "empty"])
async def test_contract_violating_steps_raise_session_bootstrap_error(
    steps_contract: str,
) -> None:
    payload = create_valid_payload()
    if steps_contract == "missing":
        payload.pop("steps")
    else:
        payload["steps"] = []
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))

    with pytest.raises(SessionBootstrapError):
        await bootstrap_with_handler(transport)


@pytest.mark.parametrize(
    "invalid_session_id",
    [606, None, "", "6" * 65],
    ids=["json_number", "null", "empty_string", "oversized"],
)
async def test_contract_violating_session_id_raises_session_bootstrap_error(
    invalid_session_id: object,
) -> None:
    # 백엔드는 세션 ID를 문자열로 보냅니다(2026-08-24 팀 확인). 숫자·null·
    # 빈 문자열·길이 초과는 응답 검증 단계에서 거부합니다.
    payload = create_valid_payload()
    session = payload["session"]
    assert isinstance(session, dict)
    session["cookingSessionId"] = invalid_session_id
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))

    with pytest.raises(SessionBootstrapError):
        await bootstrap_with_handler(transport)


async def test_error_message_does_not_leak_credential_or_response_body() -> None:
    response_body = "sensitive backend response body"
    transport = httpx.MockTransport(lambda request: httpx.Response(500, text=response_body))

    with pytest.raises(SessionBootstrapError) as caught:
        await bootstrap_with_handler(transport)

    error_message = str(caught.value)
    assert SERVICE_CREDENTIAL not in error_message
    assert response_body not in error_message


async def test_create_builds_and_closes_owned_client() -> None:
    adapter = BackendSessionBootstrap.create(create_backend_settings())
    client = adapter._client

    assert not client.is_closed
    assert client.base_url == httpx.URL(f"{BASE_URL}/")
    assert client.timeout.connect == 1.0
    assert client.timeout.read == 3.0
    assert client.timeout.write == 3.0
    assert client.timeout.pool == 3.0

    await adapter.aclose()

    assert client.is_closed
