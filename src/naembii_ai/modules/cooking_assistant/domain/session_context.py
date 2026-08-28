"""검증된 요리 세션과 클라이언트 진행 상태를 표현합니다."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

# 같은 선언이 다른 파일에도 있지만 공유하지 않는 것 추천 -> 의미는 같지만 책임이 다르다
NonEmptyString = Annotated[str, Field(min_length=1)]
NonNegativeInt = Annotated[int, Field(ge=0)]
NonEmptySteps = Annotated[tuple["RecipeStepContext", ...], Field(min_length=1)]
# Backend PK가 UUID에서 Long으로 바뀌어 세션 ID를 문자열로 보관합니다.
# 형식은 Backend 소유라 해석하지 않고 길이 상한만 강제합니다.
CookingSessionId = Annotated[str, Field(min_length=1, max_length=64)]


class _DomainModel(BaseModel):
    """도메인 문맥이 생성된 뒤 예기치 않게 바뀌지 않도록 제한합니다."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class VerifiedPrincipal(_DomainModel):
    """완전히 검증된 Access Token에서 얻은 사용자 주체입니다."""

    user_id: NonEmptyString


class BootstrapSession(_DomainModel):
    """Backend가 소유권과 활성 상태를 검증한 제품 요리 세션입니다."""

    cooking_session_id: CookingSessionId
    recipe_id: NonEmptyString
    status: Literal["ACTIVE"]
    started_at: datetime


class RecipeContext(_DomainModel):
    """Backend가 제공한 공식 레시피의 기본 문맥입니다."""

    recipe_id: NonEmptyString
    name: NonEmptyString
    summary: str | None = None


class RecipeStepContext(_DomainModel):
    """Backend 레시피의 순서가 지정된 단일 조리 단계입니다."""

    step_index: NonNegativeInt
    instruction: NonEmptyString  # 조리 지시 내용
    video_start_ms: NonNegativeInt | None = None
    # Backend 계약상 모든 단계에 영상 끝 시각이 있습니다(2026-08-28 팀 확인).
    # seek 상한의 근거가 되므로 없는 응답은 bootstrap에서 거부합니다.
    # NOTE: 없는게 말이 안됨 -> 레시피 파싱할 때 무조건 들어가 있음 (설령 구간이 겹치더라도)
    video_end_ms: NonNegativeInt


class IngredientContext(_DomainModel):
    """Backend 레시피에 포함된 단일 재료입니다."""

    name: NonEmptyString
    quantity_text: str | None = None


class BootstrapContext(_DomainModel):
    """검증된 제품 세션과 전체 공식 레시피 문맥입니다."""

    session: BootstrapSession
    recipe: RecipeContext
    steps: NonEmptySteps
    ingredients: tuple[IngredientContext, ...]


class ClientTimerState(_DomainModel):
    """클라이언트가 소유하는 현재 타이머 상태입니다."""

    state: NonEmptyString
    remaining_ms: NonNegativeInt


class ClientCookingContext(_DomainModel):
    """클라이언트가 전달한 현재 조리 화면과 재생 상태입니다."""

    current_step_index: NonNegativeInt
    video_position_ms: NonNegativeInt
    playback_state: NonEmptyString
    timer: ClientTimerState | None


class PromptContext(_DomainModel):
    """공식 레시피와 연결 시점의 클라이언트 상태를 함께 보관합니다."""

    bootstrap_context: BootstrapContext
    initial_client_context: ClientCookingContext


__all__ = [
    "BootstrapContext",
    "BootstrapSession",
    "ClientCookingContext",
    "ClientTimerState",
    "IngredientContext",
    "PromptContext",
    "RecipeContext",
    "RecipeStepContext",
    "VerifiedPrincipal",
]
