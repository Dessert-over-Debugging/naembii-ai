#!/usr/bin/env -S uv run --locked --script
"""로컬 개발용 웹 테스트 하네스 서버입니다. 프로덕션 코드가 아닙니다.

`adk web`처럼 브라우저에서 요리비서 서버와 음성 왕복을 눈으로 확인하는
수동 테스트 도구입니다. 실제 백엔드·인증 서버 없이 로컬에서 다음을 대신합니다.

- JWKS 발급(/jwks.json)과 RS256 access token 발행 — 키는 프로세스 시작 시
  메모리에서 생성하며 어디에도 저장하지 않습니다.
- 백엔드 bootstrap 내부 API(POST /internal/v1/ai-sessions/bootstrap) 스텁.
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
import time
from pathlib import Path

import jwt
import uvicorn
import websockets
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse

# 하네스 전용 로컬 값들입니다. AI 서버의 config.local.yaml과 맞춰야 합니다.
HARNESS_PORT = int(os.environ.get("HARNESS_PORT", "8800"))
# 기본은 이 기기에서만 접속 가능합니다. iOS 실기기처럼 같은 네트워크의 다른 기기가
# 붙어야 할 때만 0.0.0.0으로 바꿉니다(로컬 개발 네트워크 한정).
HARNESS_HOST = os.environ.get("HARNESS_HOST", "127.0.0.1")
AI_SERVER_WS_URL = os.environ.get("HARNESS_AI_SERVER_WS_URL", "ws://127.0.0.1:8000/v1/ai/realtime")
ISSUER = os.environ.get("HARNESS_ISSUER", "http://127.0.0.1:8800")
AUDIENCE = os.environ.get("HARNESS_AUDIENCE", "naembii-ai")
TOKEN_TTL_SECONDS = 3600
KEY_ID = "local-harness-key"
COOKING_SESSION_ID = "01926abc-1234-7890-abcd-123456789001"

# 시작 시 메모리에서만 생성하는 서명 키입니다. 절대 파일로 저장하지 않습니다.
_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

app = FastAPI(title="naembii-ai local voice harness")


def _mint_access_token(user_id: str) -> str:
    """AI 서버의 검증 규칙(iss·aud·sub·exp·token_type)을 통과하는 토큰을 만듭니다."""
    now = int(time.time())
    return jwt.encode(
        {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": user_id,
            "exp": now + TOKEN_TTL_SECONDS,
            "iat": now,
            "token_type": "access",
        },
        _PRIVATE_KEY,
        algorithm="RS256",
        headers={"kid": KEY_ID},
    )


@app.get("/jwks.json")
async def jwks() -> JSONResponse:
    """AI 서버의 JwksSigningKeyResolver가 조회하는 공개 키 목록입니다."""
    public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(_PRIVATE_KEY.public_key()))
    public_jwk.update({"kid": KEY_ID, "alg": "RS256", "use": "sig"})
    return JSONResponse({"keys": [public_jwk]})


@app.post("/internal/v1/ai-sessions/bootstrap")
async def bootstrap_stub() -> JSONResponse:
    """백엔드 bootstrap 계약(camelCase)과 같은 모양의 고정 레시피를 반환합니다."""
    return JSONResponse(
        {
            "session": {
                "cookingSessionId": COOKING_SESSION_ID,
                "recipeId": "recipe-kimchi-jjigae",
                "status": "ACTIVE",
                "startedAt": "2026-07-25T00:00:00+09:00",
            },
            "recipe": {
                "recipeId": "recipe-kimchi-jjigae",
                "name": "김치찌개",
                "summary": "돼지고기와 신김치로 끓이는 기본 김치찌개",
            },
            "steps": [
                {"stepIndex": 0, "instruction": "김치 300g을 한입 크기로 썬다."},
                {"stepIndex": 1, "instruction": "돼지고기와 김치를 냄비에 넣고 5분간 볶는다."},
                {"stepIndex": 2, "instruction": "물 500ml를 붓고 15분간 끓인 뒤 두부를 넣는다."},
            ],
            "ingredients": [
                {"name": "신김치", "quantityText": "300g"},
                {"name": "돼지고기", "quantityText": "200g"},
                {"name": "두부", "quantityText": "반 모"},
            ],
        }
    )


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
    token = _mint_access_token(user_id="local-harness-user")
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
    except (OSError, websockets.WebSocketException) as error:
        with contextlib.suppress(RuntimeError):
            await browser_ws.send_text(json.dumps({"type": "harness.error", "detail": str(error)}))
    finally:
        with contextlib.suppress(RuntimeError):
            await browser_ws.close()


def main() -> None:
    print(f"하네스: http://{HARNESS_HOST}:{HARNESS_PORT}  →  AI 서버: {AI_SERVER_WS_URL}")
    print(f"고정 cooking_session_id: {COOKING_SESSION_ID}")
    uvicorn.run(app, host=HARNESS_HOST, port=HARNESS_PORT, log_level="warning")


if __name__ == "__main__":
    main()
