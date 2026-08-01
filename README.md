<div align="center">

# 🍲 Naembii AI

**실시간 음성 요리비서 AI 서비스**

요리하는 동안 손을 쓰지 않고 대화하는 음성 어시스턴트입니다.
WebSocket 하나로 마이크 오디오를 받아 Gemini Live로 흘리고, 응답 음성과 전사를
같은 연결로 되돌려 보냅니다.

[![Python](https://img.shields.io/badge/Python-3.11%20~%203.14-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![uv](https://img.shields.io/badge/uv-managed-DE5FE9?style=flat-square&logo=uv&logoColor=white)](https://docs.astral.sh/uv/)
[![FastAPI](https://img.shields.io/badge/FastAPI-WebSocket-009688?style=flat-square&logo=fastapi&logoColor=white)](src/naembii_ai/api/app.py)
[![Google ADK](https://img.shields.io/badge/Google%20ADK-run__live-4285F4?style=flat-square&logo=google&logoColor=white)](src/naembii_ai/modules/cooking_assistant/adapters/adk_agent_session.py)
[![Gemini Live](https://img.shields.io/badge/Gemini-Live%20API-8E75B2?style=flat-square&logo=googlegemini&logoColor=white)](docs/contracts/cooking-assistant-websocket-v1.md)
[![Checks](https://img.shields.io/badge/checks-ruff%20%C2%B7%20mypy%20%C2%B7%20pytest-success?style=flat-square)](#-개발-워크플로)
[![Status](https://img.shields.io/badge/status-pre--production-orange?style=flat-square)](#-현재-구현-상태)

[**빠른 시작**](#-빠른-시작) · [**아키텍처**](#-아키텍처) · [**WebSocket 계약**](#-websocket-계약-v1)
· [**iOS · 로컬 테스트 가이드**](tests/README.md) · [**문서**](docs/README.md)

</div>

---

## 📌 이 서비스의 경계

| 원칙 | 의미 |
| :--- | :--- |
| 🚫 **제품 DB에 직접 접근하지 않는다** | ORM·드라이버·마이그레이션이 없습니다. 세션과 레시피는 **백엔드 내부 API**로만 받습니다. |
| 🔌 **전송에 종속되지 않는다** | 지금은 WebSocket 음성이지만, 코어는 HTTP·비동기 작업 기능을 나중에 붙일 수 있게 분리돼 있습니다. |
| 👥 **연결마다 완전히 독립적이다** | 큐·태스크·취소 상태·신뢰 문맥이 연결별로 생성됩니다. 전역 mutable 런타임이 없습니다. |
| 📜 **계약이 먼저다** | 공개 이벤트는 [SwaggerHub Realtime 1.0.0](docs/contracts/cooking-assistant-websocket-v1.md) 기준이고, 모든 경계는 Pydantic으로 검증합니다. |
| 🔐 **모델이 말한 ID는 신뢰하지 않는다** | 사용자·세션 식별은 검증된 Access Token의 `sub`와 백엔드 bootstrap 결과에서만 옵니다. |

---

## 🏗 아키텍처

### 레이어 구조

각 층은 아래 층의 **인터페이스**에만 의존합니다. ADK·Gemini 타입은 `adapters/`를 넘어오지 못합니다.

```text
        ┌────────────────────┐        ┌────────────────────┐
        │   iOS 앱 (클라이언트) │        │  웹 테스트 하네스   │
        └─────────┬──────────┘        └─────────┬──────────┘
                  │                              │
                  └──────────────┬───────────────┘
                                 │
              WSS  /v1/ai/realtime   +  Authorization: Bearer <access token>
              ├─ text  : JSON 이벤트 (snake_case, 알 수 없는 필드는 거부)
              └─ binary: PCM_S16LE mono  ↑ 16 kHz  /  ↓ 24 kHz
                                 │
══════════════════════════════════▼═══════════════════════════════════ AI 서버
                                                                       ╷
  api/v1/websocket.py       전송 경계 — 프레임 크기 검증, JSON 디코딩,   │  얇게
  api/v1/protocol/          공개 계약 모델 (extra="forbid", frozen)     │  유지
  api/v1/codec.py           text frame ↔ 검증된 이벤트                 ╵
 ─────────────────────────────────────────────────────────────────────────────
  application/                                                         ╷
    connection_lifecycle.py 상태 기계 · 턴 프레이밍 · 단일 cleanup 경로  │  업무
    session_runtime.py      연결별 bounded 큐 · 태스크 소유권 · 역압     │  규칙
    registry.py             프로세스/사용자별 동시 연결 한도             │
    ports.py                ◀── SDK 차단선 (Protocol 정의)             ╵
 ─────────────────────────────────────────────────────────────────────────────
  domain/session_context.py  신뢰된 세션 문맥      agent/prompt.py  프롬프트 조립
 ─────────────────────────────────────────────────────────────────────────────
  adapters/                                                            ╷
    jwt_token_verifier.py   HS256 공유 비밀 · exp/sub/iat/role 검증    │  외부
    backend_bootstrap.py    POST /internal/v1/ai-sessions/bootstrap     │  연동
    adk_agent_session.py    ADK run_live · LiveRequestQueue            ╵
══════════╪═══════════════════════╪══════════════════════╪═══════════════════
          ▼                       ▼                      ▼
      (로컬 검증)            앱 백엔드 내부 API      Google ADK Runtime
                          (제품 DB는 백엔드만 접근)          └─▶ Gemini Live
```

### 연결 1개 = 독립 런타임

느린 연결 하나가 다른 사용자에게 영향을 주지 못하도록, 모든 큐에 상한이 있고
초과하면 조용히 버리지 않고 **타입이 있는 실패**로 연결을 정리합니다.

```text
  ┌─ 클라이언트 ──┐                                    ┌─ Gemini Live ─┐
  │              │                                    │               │
  │   마이크  ────┼──▶ _receive ──▶ LiveRequestQueue ──┼──▶  모델 입력  │
  │              │    (발화 경계 검증)      (≤ 256)     │               │
  │              │                                    │               │
  │   스피커 ◀────┼─── outbound queue ◀── output pump ◀┼─── 모델 출력   │
  │              │       (≤ 32)          (턴 프레이밍)  │               │
  └──────────────┘            ▲                       └───────────────┘
                              │  adapter output queue (≤ 64)
                              │
              어느 큐든 초과 → typed 실패 → 단일 cleanup 경로
                              → 에이전트 세션 종료 → 레지스트리 슬롯 반환
```

### 정상 흐름 타임라인

```text
클라이언트                         AI 서버                        Gemini Live
    │                                │                                │
    │──[핸드셰이크 + Bearer 토큰]────▶│ 토큰 검증 → 연결 슬롯 획득       │
    │◀────────── HTTP 101 ───────────│ 상태: AWAITING_ATTACH           │
    │                                │                                │
    │──── session.attach ───────────▶│ 백엔드 bootstrap (세션·레시피)   │
    │◀─ session.attached ────────────│ accepting_audio: false          │
    │                                │──── run_live 시작 ────────────▶│
    │◀─ assistant.ready ─────────────│ accepting_audio: true           │
    │                                │                                │
    │──── input_audio.started ──────▶│ (여기서 이전 응답은 중단됨)       │
    │──── binary PCM 16 kHz ───────▶ │───────────────────────────────▶│
    │──── input_audio.ended ────────▶│                                │
    │◀─ input_audio.transcript ──────│                                │
    │                                │◀────────── 응답 스트림 ─────────│
    │◀─ response.started ────────────│ interaction_id 발급             │
    │◀─ response.audio.started ──────│                                │
    │◀─ binary PCM 24 kHz ×N ────────│ (response.transcript 섞여 도착)  │
    │◀─ response.audio.ended ────────│                                │
    │◀─ response.completed ──────────│                                │
    │                                │                                │
    │──── assistant.close ──────────▶│ 런타임 정리                     │
    │◀─ assistant.closed ────────────│                                │
    │◀────────── close 1000 ─────────│                                │
```

> 💡 **끼어들기(barge-in)** 는 별도 이벤트가 없습니다. `input_audio.started`가
> "이전 응답 중단 + 새 발화 시작"을 동시에 뜻하며, 중단된 턴에는
> `response.audio.ended`와 `response.completed`를 보내지 않습니다.

---

## 📁 디렉터리 구조

```text
naembii-ai/
├── src/naembii_ai/
│   ├── main.py                     프로덕션 엔트리포인트 (조립 + uvicorn)
│   ├── config.py                   타입 기반 설정 단일 진입점 (시작 시 검증)
│   ├── api/app.py                  FastAPI 앱 · lifespan · /healthz · /readyz
│   ├── core/                       기능 간 공통 인프라 (현재 비어 있음)
│   └── modules/cooking_assistant/  ◀── 첫 번째 AI 기능 모듈
│       ├── api/v1/                 공개 WebSocket 계약과 전송 경계
│       ├── application/            유스케이스 · 런타임 · 레지스트리 · 포트
│       ├── domain/                 신뢰된 세션 문맥
│       ├── agent/                  시스템 프롬프트 조립
│       └── adapters/               JWT · 백엔드 · ADK 어댑터
├── tests/                          단위 테스트 + 수동 하네스 → tests/README.md
├── docs/                           계약 · ADR · 진행 기록 · 런북 → docs/README.md
├── config.yaml                     공유 운영 기본값 (커밋 대상, 비밀값 금지)
└── config.local.yaml               개인 로컬 값 (gitignore, 직접 생성)
```

새 AI 기능은 `modules/` 아래 **별도 모듈**로 추가합니다. 요리비서 전용 프롬프트·도구·
정책을 `core/`로 올리지 않습니다.

---

## 🚀 빠른 시작

```bash
# 1. 의존성 설치 (uv 전용 — pip 사용 금지)
uv sync

# 2. 커밋/푸시 훅 설치 (최초 1회)
uv run pre-commit install --install-hooks

# 3. 로컬 설정 파일 생성 (gitignore 대상)
#    필수 키: environment, auth.*, backend.*, agent.model
#    템플릿은 docs/runbooks/local-run.md 참고
$EDITOR config.local.yaml

# 4. 실행
uv run naembii-ai

# 5. 확인
curl http://127.0.0.1:8000/healthz   # {"status":"ok"}
curl http://127.0.0.1:8000/readyz    # {"status":"ready"}
```

<details>
<summary><b>실제 음성 왕복까지 확인하려면</b> (마이크 → AI → 스피커)</summary>

브라우저 하네스 또는 iOS 앱으로 端-to-端을 확인할 수 있습니다.
백엔드·인증 서버·DB 없이 로컬 스텁으로 동작하며, 레시피 8개가 담긴 목업 데이터
(`tests/manual/mock_recipes.json`)를 백엔드 API처럼 내려줍니다.

```bash
./tests/manual/harness_server.py    # 터미널 1 — 스텁 서버 :8800
uv run --env-file .env naembii-ai   # 터미널 2 — AI 서버 :8000
```

절차와 설정값 의미는 👉 **[tests/README.md](tests/README.md)** 에 정리돼 있습니다.

</details>

---

## 🔌 WebSocket 계약 v1

**엔드포인트** `wss://<host>/v1/ai/realtime` — 핸드셰이크에 `Authorization: Bearer <access token>` 필요

<table>
<tr><th align="left">클라이언트 → 서버</th><th align="left">서버 → 클라이언트</th></tr>
<tr valign="top"><td>

| 이벤트 | 시점 |
| :--- | :--- |
| `session.attach` | 연결 직후 1회 (필수) |
| `input_audio.started` | 발화 시작 + 이전 응답 중단 |
| `input_audio.ended` | 발화 종료 |
| `tool.result` | UI 명령 실행 결과 |
| `assistant.close` | 정상 종료 요청 |
| *binary* | PCM_S16LE **16 kHz** mono |

</td><td>

| 이벤트 | 의미 |
| :--- | :--- |
| `session.attached` | 세션 검증 완료 (아직 오디오 불가) |
| `assistant.ready` | **여기부터 오디오 전송 가능** |
| `response.started` | 새 `interaction_id` 발급 |
| `response.audio.started` / `.ended` | 오디오 구간 경계 |
| `response.completed` | 턴 정상 완료 |
| `input_audio.transcript` / `response.transcript` | 실시간 전사 조각 |
| `tool.call` | UI 명령 실행 요청 |
| `assistant.closed` | 텍스트 이벤트의 종단 |
| *binary* | PCM_S16LE **24 kHz** mono |

</td></tr>
</table>

**한도와 종료 코드**

| 항목 | 값 | 초과 시 |
| :--- | :--- | :--- |
| text / binary 프레임 | 64 KiB (`max_*_frame_bytes`) | close `1009` |
| 한 발화 누적 오디오 | 1 MiB ≈ 16 kHz 기준 32초 | close `1009` |
| 프로토콜 위반 · attach 시간 초과 | — | close `1008` |
| 서버 내부 오류 | — | close `1011` |
| 정상 종료 | — | close `1000` |
| 인증 실패 · 동시 연결 한도 초과 | — | **핸드셰이크 HTTP 403** (소켓 수락 전이라 close code 없음) |

> ⚠️ 종료 코드 매핑은 아직 클라이언트 팀과 **미합의**입니다. 공개 명세는 오류 이벤트를
> 의도적으로 제외하고 있어, 위 코드는 현재 AI 서버 내부 정책입니다.
> 자세한 내용은 [계약 문서의 Open questions](docs/contracts/cooking-assistant-websocket-v1.md#open-questions).

---

## ⚙️ 설정

설정 입구는 `config.py` 하나이며, 시작 시 검증에 실패하면 **프로세스가 뜨지 않습니다**(fail-closed).

우선순위 (높은 것이 이김):

```text
1. 환경변수     NAEMBII_AI_*   (중첩은 __ 로 연결: NAEMBII_AI_AGENT__MODEL)
2. Secret 파일  배포 환경이 주입
3. config.local.yaml            개인 로컬 값 · gitignore
4. config.yaml                  공유 기본값 · 커밋 대상 · 비밀값 금지
```

Gemini 자격 증명(`GOOGLE_API_KEY` 또는 Vertex 변수)은 `google-genai`가 프로세스
환경에서 직접 읽으므로 **의도적으로 `NAEMBII_AI_*` 설정에 포함하지 않습니다**.

`.env` · `config.local.yaml` · 자격 증명은 절대 커밋하지 않습니다. `.env.example`도 만들지 않습니다.

---

## 🧪 개발 워크플로

```bash
uv run pre-commit run --all-files   # 훅 전체
uv run ruff format --check .        # 포맷
uv run ruff check .                 # 린트
uv run mypy src                     # 타입 (strict 계열 옵션)
./test                              # 전체 테스트 (= uv run pytest -v tests)
./test tests/unit/... -k websocket  # 일부만
```

`pre-commit`이 커밋 시 ruff, 푸시 시 mypy·pytest를 실행합니다.
가상환경을 직접 활성화하지 말고 항상 `uv run`을 사용합니다.

**변경 원칙** — 외부에서 관찰 가능한 동작을 바꾸면 같은 변경에서 계약 문서와 테스트를
함께 고칩니다. 프롬프트·도구·안전 정책 변경은 평가 시나리오를 동반합니다.
자세한 규칙은 [AGENTS.md](AGENTS.md).

---

## 📊 현재 구현 상태

| 기능 | 상태 |
| :--- | :--- |
| WebSocket v1 정상 흐름 (attach → ready → 턴 → closed) | ✅ 완료 |
| 실시간 양방향 전사 | ✅ 완료 |
| JWT 인증 (HS256 공유 비밀 로컬 검증 · exp/sub/iat/role · GUEST/MEMBER만 허용) | ✅ 완료 |
| 백엔드 bootstrap 연동 | ✅ 완료 |
| 연결별 격리 · bounded 큐 · 동시 연결 한도 | ✅ 완료 |
| ADK `run_live` · Gemini Live 음성 왕복 | ✅ 완료 |
| 끼어들기 | ✅ 완료 (대기 오디오·응답 이벤트 선별 폐기, 대기 UI 명령 취소) |
| `tool.call` UI 명령 브리지 | ✅ 완료 — 영상·타이머·단계 이동 8종을 클라이언트가 실행하고 결과를 회신 |
| 발화마다 갱신되는 `client_context`를 모델에 반영 | 🟡 도구 결과에 실린 실행 후 상태만 반영 — 발화 시점 문맥 주입은 미구현 |
| 구조화(JSON) 로깅 · 메트릭 | ⛔ 미구현 |
| 컨테이너 이미지 · CI · AWS 배포 | ⛔ 미구현 |

전체 백로그와 우선순위는 [docs/tasks.md](docs/tasks.md)에 있습니다.

---

## 📚 문서

| 문서 | 내용 |
| :--- | :--- |
| [tests/README.md](tests/README.md) | **iOS·로컬 테스트 가이드** — 서버 띄우기부터 앱 연결까지 |
| [docs/contracts/cooking-assistant-websocket-v1.md](docs/contracts/cooking-assistant-websocket-v1.md) | 공개 WebSocket 계약과 이벤트 순서 |
| [docs/contracts/backend-internal-api.md](docs/contracts/backend-internal-api.md) | 백엔드 내부 API 계약 |
| [docs/runbooks/local-run.md](docs/runbooks/local-run.md) | 로컬 실행 런북 |
| [docs/tasks.md](docs/tasks.md) | 작업 상태 단일 진실 공급원 |
| [docs/adr/](docs/adr/) | 결정 기록 (재작성 금지, supersede만) |
| [AGENTS.md](AGENTS.md) | 엔지니어링 규칙 (아키텍처·보안·배포·품질) |

---

<div align="center">
<sub>Dessert over Debugging · Naembii</sub>
</div>
