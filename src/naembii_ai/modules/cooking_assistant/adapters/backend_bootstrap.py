"""Backend 내부 API에서 신뢰할 수 있는 요리 세션 문맥을 조회합니다."""

from datetime import datetime
from typing import Annotated, Literal, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field

from naembii_ai.config import BackendSettings
from naembii_ai.modules.cooking_assistant.application.ports import (
    SessionBootstrapError,
)
from naembii_ai.modules.cooking_assistant.domain.session_context import (
    BootstrapContext,
    BootstrapSession,
    IngredientContext,
    RecipeContext,
    RecipeStepContext,
)

_BOOTSTRAP_PATH = "/internal/v1/ai-sessions/bootstrap"
_BOOTSTRAP_FAILED = "backend session bootstrap failed"

_NonEmptyString = Annotated[str, Field(min_length=1)]
_NonNegativeInt = Annotated[int, Field(ge=0)]


# Backend PK가 UUID에서 Long으로 마이그레이션되어(2026-08-24) 세션·레시피 ID는
# "606" 같은 숫자 문자열로 오갑니다(백엔드 팀 확인 — 명세 표기 int64는 정정 대상).
# 형식은 해석하지 않고 길이만 제한합니다.
_WireId = Annotated[str, Field(min_length=1, max_length=64)]


class _WireModel(BaseModel):
    """Backend 응답이 합의된 필드만 포함하도록 제한합니다."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


# 세션 검증 클래스
class _SessionWire(_WireModel):
    cooking_session_id: _WireId = Field(alias="cookingSessionId")
    recipe_id: _WireId = Field(alias="recipeId")
    status: Literal["ACTIVE"] = Field(alias="status")
    started_at: datetime = Field(alias="startedAt")


# 레시피 받아오기
class _RecipeWire(_WireModel):
    recipe_id: _WireId = Field(alias="recipeId")
    name: _NonEmptyString = Field(alias="name")
    summary: str | None = Field(default=None, alias="summary")


# 레시피 단계
class _RecipeStepWire(_WireModel):
    step_index: _NonNegativeInt = Field(alias="stepIndex")
    instruction: _NonEmptyString = Field(alias="instruction")
    video_start_ms: _NonNegativeInt | None = Field(default=None, alias="videoStartMs")
    # Backend 계약상 모든 단계에 영상 끝 시각이 있어(2026-08-28 팀 확인) 필수로
    # 검증합니다. seek 상한의 근거라 없으면 bootstrap 자체를 실패시킵니다.
    video_end_ms: _NonNegativeInt = Field(alias="videoEndMs")


# 재료 단계
class _IngredientWire(_WireModel):
    name: _NonEmptyString = Field(alias="name")
    quantity_text: str | None = Field(default=None, alias="quantityText")


class _BootstrapResponseWire(_WireModel):
    session: _SessionWire = Field(alias="session")
    recipe: _RecipeWire = Field(alias="recipe")
    steps: tuple[_RecipeStepWire, ...] = Field(alias="steps", min_length=1)
    ingredients: tuple[_IngredientWire, ...] = Field(alias="ingredients")


class _UnexpectedResponseStatus(Exception):
    """응답 본문을 오류에 포함하지 않고 예상 밖 상태만 구분합니다."""


class BackendSessionBootstrap:
    """Backend REST 계약을 도메인 부트스트랩 포트로 변환합니다."""

    def __init__(
        self,
        backend_settings: BackendSettings,
        client: httpx.AsyncClient,
    ) -> None:
        self._settings = backend_settings
        self._client = client
        self._owns_client = False

    @classmethod
    def create(cls, backend_settings: BackendSettings) -> Self:
        """설정된 주소와 시간 제한을 사용하는 전용 HTTP 클라이언트를 만듭니다."""
        client = httpx.AsyncClient(
            base_url=str(backend_settings.base_url),
            timeout=httpx.Timeout(
                backend_settings.request_timeout_seconds,
                connect=backend_settings.connect_timeout_seconds,
            ),
        )
        adapter = cls(backend_settings, client)
        adapter._owns_client = True
        return adapter

    async def bootstrap(
        self,
        *,
        cooking_session_id: str,
        verified_user_id: str,
        correlation_id: str,
    ) -> BootstrapContext:
        """Backend가 승인한 제품 세션과 공식 레시피 문맥을 반환합니다."""
        try:
            # 재시도는 attach 시간 예산을 포함한 운영 정책이 정해진 뒤 적용합니다.
            # cookingSessionId는 받은 문자열 그대로 보냅니다. 명세 표기는 int64지만
            # 백엔드가 문자열 수신을 확인해 줬고(2026-08-24), 유효성 판정은 백엔드
            # 소유라 서버가 형식을 해석하지 않습니다.
            response = await self._client.post(
                _BOOTSTRAP_PATH,
                headers={
                    "Authorization": (
                        f"Bearer {self._settings.service_credential.get_secret_value()}"
                    ),
                    "X-Correlation-Id": correlation_id,
                },
                json={
                    "cookingSessionId": cooking_session_id,
                    "verifiedUserId": verified_user_id,
                },
            )
            if response.status_code != httpx.codes.OK:
                raise _UnexpectedResponseStatus

            wire_context = _BootstrapResponseWire.model_validate_json(response.content)
            return self._to_domain(wire_context)  # 최종적으로 프롬프트로 변환되어야하는 응답
        except Exception as error:
            raise SessionBootstrapError(_BOOTSTRAP_FAILED) from error

    async def aclose(self) -> None:
        """직접 생성한 HTTP 연결 자원만 정리합니다."""
        if self._owns_client:
            await self._client.aclose()

    @staticmethod
    def _to_domain(wire_context: _BootstrapResponseWire) -> BootstrapContext:
        # ID는 wire 단계에서 문자열로 정규화되어 도메인도 문자열로 보관합니다.
        return BootstrapContext(
            session=BootstrapSession(
                cooking_session_id=wire_context.session.cooking_session_id,
                recipe_id=wire_context.session.recipe_id,
                status=wire_context.session.status,
                started_at=wire_context.session.started_at,
            ),
            recipe=RecipeContext(
                recipe_id=wire_context.recipe.recipe_id,
                name=wire_context.recipe.name,
                summary=wire_context.recipe.summary,
            ),
            steps=tuple(
                RecipeStepContext(
                    step_index=step.step_index,
                    instruction=step.instruction,
                    video_start_ms=step.video_start_ms,
                    video_end_ms=step.video_end_ms,
                )
                for step in wire_context.steps
            ),
            ingredients=tuple(
                IngredientContext(
                    name=ingredient.name,
                    quantity_text=ingredient.quantity_text,
                )
                for ingredient in wire_context.ingredients
            ),
        )


__all__ = ["BackendSessionBootstrap"]
