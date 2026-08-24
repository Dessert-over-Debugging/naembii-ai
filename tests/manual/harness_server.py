#!/usr/bin/env -S uv run --locked --script
"""로컬 개발용 웹 테스트 하네스 서버입니다. 프로덕션 코드가 아닙니다.

`adk web`처럼 브라우저에서 요리비서 서버와 음성 왕복을 눈으로 확인하는
수동 테스트 도구입니다. 실제 백엔드·인증 서버 없이 로컬에서 다음을 대신합니다.

- Backend와 같은 모양(HS256 서명, sub·role·iat·exp claim)의 access token 발행 —
  서명 비밀은 HARNESS_JWT_SECRET으로 주입하며 AI 서버의 auth.jwt_secret과
  같아야 검증을 통과합니다.
- 레시피·홈 목업 API(/mock/v1/*) — DB가 아직 없으므로 mock_recipes.json을
  앱 백엔드가 내려주는 데이터처럼 제공합니다. 실제 백엔드 계약이 아니라
  클라이언트 개발용 로컬 픽스처이며, 경로와 필드는 합의 후 교체합니다.
- 백엔드 bootstrap 내부 API(POST /internal/v1/ai-sessions/bootstrap) 스텁 —
  요청받은 요리 세션 ID를 목업 레시피로 해석해 돌려줍니다.
- 브라우저는 WebSocket 핸드셰이크에 Authorization 헤더를 넣을 수 없으므로,
  헤더를 붙여 AI 서버로 중계하는 프록시(/proxy).

실행 절차는 docs/runbooks/local-run.md의 "웹 하네스" 섹션을 따릅니다.
pytest 대상이 아니며(파일명이 test_*가 아님) 자동 테스트에서 외부 네트워크를
호출하지 않는다는 규칙에 영향을 주지 않습니다.
"""

import asyncio
import contextlib
import json
import os
import secrets
import time
from collections import deque
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

import jwt
import uvicorn
import websockets
from fastapi import FastAPI, Header, HTTPException, Response, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

# 하네스 전용 로컬 값들입니다. AI 서버의 config.local.yaml과 맞춰야 합니다.
HARNESS_PORT = int(os.environ.get("HARNESS_PORT", "8800"))
# 기본은 이 기기에서만 접속 가능합니다. iOS 실기기처럼 같은 네트워크의 다른 기기가
# 붙어야 할 때만 0.0.0.0으로 바꿉니다(로컬 개발 네트워크 한정).
HARNESS_HOST = os.environ.get("HARNESS_HOST", "127.0.0.1")
AI_SERVER_WS_URL = os.environ.get("HARNESS_AI_SERVER_WS_URL", "ws://127.0.0.1:8000/v1/ai/realtime")
TOKEN_TTL_SECONDS = int(os.environ.get("HARNESS_TOKEN_TTL_SECONDS", "3600"))
# Backend의 사용자용 JWT_SECRET을 대신하는 HS256 서명 비밀입니다. AI 서버의
# auth.jwt_secret과 같은 값이어야 하며, 기본값은 로컬 개발 전용입니다.
# 배포는 두 컨테이너에 같은 값을 주입합니다(주입 절차는 배포 런북 참고) —
# 주입을 잊으면 AI 서버가 이 기본값을 신뢰하지 않아 인증이 눈에 보이게 실패합니다.
HARNESS_JWT_SECRET = os.environ.get("HARNESS_JWT_SECRET", "local-harness-jwt-secret-for-dev-only")
if len(HARNESS_JWT_SECRET) < 32:
    # AI 서버·Backend(jjwt)와 같은 하한입니다. 짧은 비밀로도 서명은 그럴듯하게
    # 되므로, 잘못 주입된 약한 키가 조용히 굴러가지 않게 기동을 막습니다.
    raise RuntimeError("HARNESS_JWT_SECRET은 32자 이상이어야 합니다")
# 토큰 발급 API를 여는 공유 키입니다. 배포 환경이 주입하며, 비어 있으면 그
# 엔드포인트를 아예 닫습니다(로컬은 /proxy를 쓰므로 키가 필요 없습니다).
TEST_ACCESS_KEY = os.environ.get("HARNESS_TEST_ACCESS_KEY", "")
# 1분 동안 발급할 수 있는 토큰 수입니다. 서명은 이벤트 루프에서 동기로 돌고
# 발급된 토큰은 유료 모델 세션을 열 수 있으므로, 폭주하는 클라이언트 하나가
# 목업·bootstrap 처리를 굶기거나 비용을 밀어올리지 못하게 막습니다.
TOKEN_RATE_LIMIT_PER_MINUTE = int(os.environ.get("HARNESS_TOKEN_RATE_LIMIT_PER_MINUTE", "30"))
if not 1 <= TOKEN_RATE_LIMIT_PER_MINUTE <= 600:
    # 0 이하면 아무도 토큰을 못 받고, 지나치게 크면 상한이 없는 것과 같습니다.
    # 둘 다 조용히 굴러가면 안 되므로 기동을 막습니다.
    raise RuntimeError(
        f"HARNESS_TOKEN_RATE_LIMIT_PER_MINUTE은 1~600이어야 합니다: {TOKEN_RATE_LIMIT_PER_MINUTE}"
    )
# 백엔드가 요리 세션을 만들어 준 시각을 대신하는 고정값입니다.
SESSION_STARTED_AT = "2026-07-25T00:00:00+09:00"
# 문서와 하네스 페이지가 쓰는 기본 세션 ID입니다. 첫 레시피로 이어집니다.
# Backend PK가 UUID에서 Long으로 바뀌어(2026-08-24) 세션 ID는 "601" 같은
# 숫자 문자열로 오갑니다.
COOKING_SESSION_ID = "601"

# DB 대신 사용하는 레시피·홈 목업 데이터입니다.
_MOCK_DATA_PATH = Path(__file__).parent / "mock_recipes.json"


def _validate_catalog(catalog: dict[str, Any]) -> None:
    """목업이 bootstrap 계약을 만족하는지, 파생 표를 만들기 전에 확인합니다.

    이 데이터는 AI가 보는 레시피의 유일한 출처라, 깨진 채로 뜨면 증상이 조용합니다
    (모델이 엉뚱하게 답하거나 단계 이동이 거부되는 식). 그래서 뜨지 않게 막습니다.
    파생 표(_RECIPES)는 중복 ID를 조용히 덮어써 버리므로 원본에서 먼저 봅니다.
    """
    recipes = catalog.get("recipes")
    if not recipes:
        raise RuntimeError("목업 레시피가 하나도 없습니다")

    recipe_ids = [recipe["id"] for recipe in recipes]
    duplicates = {rid for rid in recipe_ids if recipe_ids.count(rid) > 1}
    if duplicates:
        # 중복이 남으면 앞의 레시피가 사라져 iOS 화면과 AI 문맥이 어긋납니다.
        raise RuntimeError(f"레시피 ID가 중복됩니다: {sorted(duplicates)}")

    for recipe in recipes:
        if not recipe.get("steps"):
            raise RuntimeError(f"레시피 {recipe['id']}에 단계가 없습니다")
        ingredients = recipe.get("ingredients", {})
        if not any(ingredients.get(group) for group in ("main", "seasoning")):
            raise RuntimeError(f"레시피 {recipe['id']}에 재료가 없습니다")


_CATALOG: dict[str, Any] = json.loads(_MOCK_DATA_PATH.read_text(encoding="utf-8"))
_validate_catalog(_CATALOG)
_RECIPES: dict[str, Any] = {recipe["id"]: recipe for recipe in _CATALOG["recipes"]}


# 카탈로그 순서대로 세션 601~, 레시피 101~을 배정합니다. 카탈로그가 같으면
# 재시작해도 같은 값입니다. 실제 백엔드처럼 Long PK의 숫자 문자열 형식입니다.
_SESSION_ID_BY_RECIPE: dict[str, str] = {
    recipe_id: str(601 + index) for index, recipe_id in enumerate(_RECIPES)
}
_RECIPE_PK_BY_RECIPE: dict[str, str] = {
    recipe_id: str(101 + index) for index, recipe_id in enumerate(_RECIPES)
}


def _cooking_session_id_for(recipe_id: str) -> str:
    """레시피 하나에 대응하는, 재시작해도 변하지 않는 요리 세션 ID입니다."""
    return _SESSION_ID_BY_RECIPE[recipe_id]


# 요리 세션 ID → 레시피 ID 역방향 표입니다. AI 서버의 bootstrap 요청을 해석합니다.
_RECIPE_ID_BY_SESSION: dict[str, str] = {
    session_id: recipe_id for recipe_id, session_id in _SESSION_ID_BY_RECIPE.items()
}

app = FastAPI(title="naembii-ai local voice harness")


def _recipe_card(recipe: dict[str, Any]) -> dict[str, Any]:
    """목록·홈 화면이 쓰는 요약 필드만 고르고 요리 세션 ID를 함께 줍니다."""
    return {
        "id": recipe["id"],
        "cookingSessionId": _cooking_session_id_for(recipe["id"]),
        "name": recipe["name"],
        "title": recipe["title"],
        "channel": recipe["channel"],
        "servings": recipe["servings"],
        "time": recipe["time"],
        "difficulty": recipe["difficulty"],
        "summary": recipe["summary"],
        "stepCount": len(recipe["steps"]),
    }


def _bootstrap_payload(recipe: dict[str, Any], cooking_session_id: str) -> dict[str, Any]:
    """목업 레시피를 백엔드 bootstrap 계약(camelCase) 모양으로 바꿉니다.

    단계 번호는 앱이 보여주는 단계(A, B, C…)와 1:1로 맞춥니다. 클라이언트가 보내는
    client_context.current_step_index와 기준이 같아야 대화가 어긋나지 않습니다.
    """
    steps = [
        {
            "stepIndex": index,
            # 프롬프트는 한 단계를 한 줄로 읽으므로 소제목과 세부 동작을 이어 붙입니다.
            # 음성으로 읽히는 문장이라 콜론 대신 마침표로 끊습니다.
            "instruction": f"{step['title']}. " + ". ".join(step["subs"]) + ".",
            "videoStartMs": step["start"] * 1000,
            "videoEndMs": step["end"] * 1000,
        }
        for index, step in enumerate(recipe["steps"])
    ]
    ingredients = [
        {"name": item["name"], "quantityText": item["amount"]}
        for group in ("main", "seasoning")
        for item in recipe["ingredients"][group]
    ]
    # 실제 백엔드처럼 세션·레시피 ID를 숫자 문자열로 내려줍니다.
    return {
        "session": {
            "cookingSessionId": cooking_session_id,
            "recipeId": _RECIPE_PK_BY_RECIPE[recipe["id"]],
            "status": "ACTIVE",
            "startedAt": SESSION_STARTED_AT,
        },
        "recipe": {
            "recipeId": _RECIPE_PK_BY_RECIPE[recipe["id"]],
            "name": recipe["name"],
            "summary": recipe["summary"],
        },
        "steps": steps,
        "ingredients": ingredients,
    }


# 최근 1분 동안의 발급 시각입니다. 상한만큼만 남기므로 크기가 늘지 않습니다.
_recent_issues: deque[float] = deque()


def _reserve_issue_slot() -> bool:
    """1분 상한 안에서 발급 자리를 하나 확보합니다."""
    now = time.monotonic()
    while _recent_issues and now - _recent_issues[0] >= 60.0:
        _recent_issues.popleft()
    if len(_recent_issues) >= TOKEN_RATE_LIMIT_PER_MINUTE:
        return False
    _recent_issues.append(now)
    return True


# Backend가 사용자 UUID를 sub로 발급하듯, 설치 식별자를 UUID 가명으로 바꿀 때
# 쓰는 고정 이름공간입니다. 재시작해도 같은 기기는 같은 UUID를 받습니다.
_PRINCIPAL_NAMESPACE = UUID("a7c8f0d2-4b1e-4b7a-9c3d-2f6e8a1b5c94")
# 브라우저 프록시 연결이 공유하는 로컬 전용 사용자 UUID입니다.
_PROXY_USER_ID = str(uuid5(_PRINCIPAL_NAMESPACE, "local-harness-proxy-user"))


def _principal_for(installation_id: str) -> str:
    """설치 식별자를 토큰에 그대로 담지 않고 안정적인 UUID 가명으로 바꿉니다.

    AI 서버가 sub를 사용자 UUID로 검증하므로 가명도 UUID 형태여야 합니다.
    같은 기기는 재요청해도 같은 값이 나옵니다. AI 서버가 사용자별 동시 연결 수를
    이 값으로 세므로, 요청마다 새 값을 주면 그 셈이 의미를 잃습니다.

    이 값은 **자기 신고**라 신뢰 경계가 아닙니다. 공유 키를 가진 호출자는 설치
    식별자를 바꿔가며 다른 주체인 척할 수 있습니다. 진짜 상한은 AI 서버의 프로세스
    전체 연결 수(max_connections)이고, 사용자별 제한은 테스터끼리의 협조 장치일
    뿐입니다. 실제 인증 서버가 생기면 이 함수는 통째로 사라집니다.
    """
    return str(uuid5(_PRINCIPAL_NAMESPACE, installation_id))


def _mint_access_token(user_id: str) -> str:
    """Backend access token과 같은 모양(sub·role·iat·exp, HS256)의 토큰을 만듭니다."""
    now = int(time.time())
    return jwt.encode(
        {
            "sub": user_id,
            "role": "MEMBER",
            "iat": now,
            "exp": now + TOKEN_TTL_SECONDS,
        },
        HARNESS_JWT_SECRET,
        algorithm="HS256",
    )


class AccessTokenRequest(BaseModel):
    """앱이 임시 토큰을 요청할 때 보내는 본문입니다."""

    model_config = ConfigDict(extra="forbid")

    # 앱 설치마다 하나씩 만들어 기기에 보관하는 불투명한 식별자입니다.
    # 사람을 식별하는 값(이메일·전화번호 등)을 넣지 않습니다.
    installation_id: str = Field(min_length=8, max_length=200, pattern=r"^[A-Za-z0-9._:-]+$")


class AccessTokenResponse(BaseModel):
    """발급된 토큰과 사용 방법을 알려 줍니다."""

    access_token: str
    token_type: str = "Bearer"
    expires_in: int


@app.post("/internal-test/v1/access-tokens", response_model=AccessTokenResponse)
async def issue_access_token(
    payload: AccessTokenRequest,
    response: Response,
    x_naembii_test_key: str = Header(default=""),
) -> AccessTokenResponse:
    """내부 테스트용 임시 Access Token을 발급합니다.

    실제 인증 서버가 없는 동안 클라이언트가 WebSocket 핸드셰이크에 쓸 토큰을
    구할 유일한 경로입니다. 진짜 로그인이 아니라 테스트 기간 한정 대역이므로,
    공유 키를 요구하고 발급 대상을 가명으로만 남깁니다.
    """
    if not TEST_ACCESS_KEY:
        # 키를 주입하지 않은 환경에서는 열지 않습니다(fail-closed).
        raise HTTPException(status_code=503, detail="access token issuing is disabled")
    # 길이 차이로 키를 추측하지 못하게 상수 시간으로 비교합니다.
    if not secrets.compare_digest(x_naembii_test_key, TEST_ACCESS_KEY):
        raise HTTPException(status_code=401, detail="invalid test key")
    if not _reserve_issue_slot():
        raise HTTPException(status_code=429, detail="token issuing rate exceeded")

    # 토큰이 중간 캐시에 남지 않게 합니다.
    response.headers["Cache-Control"] = "no-store"
    return AccessTokenResponse(
        access_token=_mint_access_token(_principal_for(payload.installation_id)),
        expires_in=TOKEN_TTL_SECONDS,
    )


@app.get("/healthz")
async def healthz() -> JSONResponse:
    """하네스가 요청을 받을 수 있는지만 알립니다."""
    return JSONResponse({"status": "ok"})


@app.get("/mock/v1/catalog")
async def mock_catalog() -> JSONResponse:
    """목업 데이터를 파일 그대로 반환합니다(레시피 전체 + 홈 구성 ID 목록)."""
    return JSONResponse(_CATALOG)


@app.get("/mock/v1/recipes")
async def mock_recipe_list() -> JSONResponse:
    """레시피 목록 화면용 요약 카드입니다."""
    return JSONResponse({"recipes": [_recipe_card(recipe) for recipe in _CATALOG["recipes"]]})


@app.get("/mock/v1/recipes/{recipe_id}")
async def mock_recipe_detail(recipe_id: str) -> JSONResponse:
    """레시피 상세입니다. 단계별 영상 구간과 세부 동작이 그대로 들어 있습니다."""
    recipe = _RECIPES.get(recipe_id)
    if recipe is None:
        return JSONResponse(
            {"code": "RECIPE_NOT_FOUND", "recipeId": recipe_id},
            status_code=404,
        )
    return JSONResponse({**recipe, "cookingSessionId": _cooking_session_id_for(recipe_id)})


@app.get("/mock/v1/home")
async def mock_home() -> JSONResponse:
    """홈 화면의 인기·추천 목록을 카드로 채워 반환합니다."""
    home = _CATALOG["home"]
    return JSONResponse(
        {
            "popular": [
                _recipe_card(_RECIPES[recipe_id])
                for recipe_id in home["popularIds"]
                if recipe_id in _RECIPES
            ],
            "recommended": [
                _recipe_card(_RECIPES[recipe_id])
                for recipe_id in home["recommendedIds"]
                if recipe_id in _RECIPES
            ],
        }
    )


@app.post("/mock/v1/cooking-sessions")
async def mock_start_cooking_session(payload: dict[str, str]) -> JSONResponse:
    """앱이 요리를 시작할 때 백엔드가 요리 세션을 만들어 주는 절차를 흉내냅니다.

    응답의 cookingSessionId를 그대로 session.attach에 넣으면, AI 서버가 그 레시피로
    대화합니다.
    """
    recipe_id = payload.get("recipeId", "")
    if recipe_id not in _RECIPES:
        return JSONResponse(
            {"code": "RECIPE_NOT_FOUND", "recipeId": recipe_id},
            status_code=404,
        )
    return JSONResponse(
        {
            "cookingSessionId": _cooking_session_id_for(recipe_id),
            "recipeId": recipe_id,
            "status": "ACTIVE",
            "startedAt": SESSION_STARTED_AT,
        },
        status_code=201,
    )


@app.post("/internal/v1/ai-sessions/bootstrap")
async def bootstrap_stub(payload: dict[str, Any]) -> JSONResponse:
    """AI 서버가 요청한 요리 세션을 목업 레시피로 해석해 반환합니다."""
    # 세션 ID는 숫자 문자열로 오갑니다. 형태가 달라도 조회는 되도록 문자열로
    # 정규화해 역방향 표 키와 맞춥니다.
    cooking_session_id = str(payload.get("cookingSessionId", ""))
    recipe_id = _RECIPE_ID_BY_SESSION.get(cooking_session_id)
    if recipe_id is None:
        # 실제 백엔드도 사용자 소유가 아닌 세션은 거부하므로 같은 방향으로 실패시킵니다.
        return JSONResponse(
            {"code": "COOKING_SESSION_NOT_FOUND", "cookingSessionId": cooking_session_id},
            status_code=404,
        )
    return JSONResponse(_bootstrap_payload(_RECIPES[recipe_id], cooking_session_id))


@app.get("/")
async def index() -> HTMLResponse:
    page = (Path(__file__).parent / "harness.html").read_text(encoding="utf-8")
    return HTMLResponse(page)


@app.websocket("/proxy")
async def proxy(browser_ws: WebSocket) -> None:
    """브라우저 ↔ AI 서버 사이에서 프레임을 그대로 중계합니다.

    브라우저 WebSocket API는 핸드셰이크 헤더를 지정할 수 없어, 하네스가
    Authorization 헤더를 붙여 대신 연결합니다.
    """
    await browser_ws.accept()
    token = _mint_access_token(user_id=_PROXY_USER_ID)
    # AI 서버가 알려준 종료 코드를 그대로 내려보내야 클라이언트가 원인을 구분할 수 있습니다.
    upstream_close_code = 1000
    try:
        async with websockets.connect(
            AI_SERVER_WS_URL,
            additional_headers={"Authorization": f"Bearer {token}"},
            max_size=2**22,
        ) as server_ws:

            async def browser_to_server() -> None:
                while True:
                    message = await browser_ws.receive()
                    if message.get("type") == "websocket.disconnect":
                        return
                    if message.get("bytes") is not None:
                        await server_ws.send(message["bytes"])
                    elif message.get("text") is not None:
                        await server_ws.send(message["text"])

            async def server_to_browser() -> None:
                async for frame in server_ws:
                    if isinstance(frame, bytes):
                        await browser_ws.send_bytes(frame)
                    else:
                        await browser_ws.send_text(frame)

            upstream = asyncio.create_task(server_to_browser())
            downstream = asyncio.create_task(browser_to_server())
            done, pending = await asyncio.wait(
                {upstream, downstream}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                with contextlib.suppress(Exception):
                    task.result()
            # AI 서버가 먼저 닫았다면 그 종료 코드를 브라우저·앱에 그대로 전달합니다.
            if server_ws.close_code is not None:
                upstream_close_code = server_ws.close_code
    except (OSError, websockets.WebSocketException) as error:
        with contextlib.suppress(RuntimeError):
            await browser_ws.send_text(json.dumps({"type": "harness.error", "detail": str(error)}))
    finally:
        with contextlib.suppress(RuntimeError):
            await browser_ws.close(code=upstream_close_code)


def main() -> None:
    print(f"하네스: http://{HARNESS_HOST}:{HARNESS_PORT}  →  AI 서버: {AI_SERVER_WS_URL}")
    print(f"목업 레시피 {len(_RECIPES)}개 — 요리 세션 ID는 재시작해도 동일합니다.")
    for recipe in _CATALOG["recipes"]:
        print(f"  {_cooking_session_id_for(recipe['id'])}  {recipe['name']}")
    print(f"기본 세션 ID {COOKING_SESSION_ID} → {_CATALOG['recipes'][0]['name']}")
    uvicorn.run(app, host=HARNESS_HOST, port=HARNESS_PORT, log_level="warning")


if __name__ == "__main__":
    main()
