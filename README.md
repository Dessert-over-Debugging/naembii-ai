<div align="center">

<img src="docs/assets/naembii-app-icon.png" width="168" alt="Naembii 앱 아이콘" />

# Naembii AI

**요리하는 순간을 함께하는 실시간 음성 요리 어시스턴트**

Naembii AI는 사용자의 말을 실시간으로 이해하고, 현재 레시피와 화면 상태에 맞춰
음성 안내와 앱 동작을 제공하는 프로덕션 AI 서비스입니다.

[![Python](https://img.shields.io/badge/Python-3.11–3.14-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-realtime-009688?style=flat-square&logo=fastapi&logoColor=white)](src/naembii_ai/api/app.py)
[![Google ADK](https://img.shields.io/badge/Google_ADK-Gemini_Live-4285F4?style=flat-square&logo=google&logoColor=white)](src/naembii_ai/modules/cooking_assistant)
[![AWS](https://img.shields.io/badge/AWS-ECS_Fargate-FF9900?style=flat-square&logo=amazonwebservices&logoColor=white)](deploy/README.md)
[![Production](https://img.shields.io/badge/production-online-2EA44F?style=flat-square)](#현재-상태)

[서비스 흐름](#서비스-흐름) · [빠른 시작](#빠른-시작) · [환경과 설정](#환경과-설정) · [배포](#배포) · [문서](#문서)

</div>

---

## Naembii AI 한눈에 보기

| | 하는 일 |
| :---: | :--- |
| 🎙️ | 사용자의 음성을 받아 Gemini Live와 실시간으로 대화합니다. |
| 🍳 | Backend에서 검증된 요리 세션과 레시피를 받아 상황에 맞게 안내합니다. |
| 📱 | 재생·단계 이동·타이머 같은 UI 명령을 보내고, 실제 실행 결과는 Client에서 돌려받습니다. |
| 🔒 | Access Token을 로컬 검증하며 제품 DB에는 직접 연결하지 않습니다. |
| 👥 | 사용자 연결마다 큐·태스크·취소 상태를 분리해 여러 세션을 동시에 처리합니다. |

현재 첫 번째 기능은 **실시간 요리 음성 어시스턴트**입니다. 이후 AI 기능도 서로의
도메인이나 공개 동작을 건드리지 않고 독립 모듈로 추가할 수 있도록 구성되어 있습니다.

## 서비스 흐름

```mermaid
flowchart LR
    C["📱 Naembii Client"] -->|"Access Token · 음성 · 화면 상태"| A["🍲 Naembii AI<br/>FastAPI · Realtime"]
    A -->|"세션·레시피 조회"| B["🧱 Naembii Backend"]
    B -->|"검증된 요리 문맥"| A
    A <-->|"실시간 음성 대화"| G["✨ Google ADK<br/>Gemini Live"]
    A -->|"음성 응답 · UI 명령"| C
```

1. Client가 Backend에서 로그인하고 요리 세션을 시작합니다.
2. Client가 Access Token과 함께 AI에 연결하면 AI가 토큰 서명을 로컬에서 검증합니다.
3. AI는 Backend 내부 API로 세션과 레시피를 조회해 신뢰할 수 있는 요리 문맥을 만듭니다.
4. 사용자의 음성과 최신 화면 상태를 Gemini Live에 전달하고 실시간 응답을 받습니다.
5. 화면 조작이 필요하면 Client가 명령을 실행하며, AI는 그 결과를 바탕으로 대화를 이어갑니다.

### 서비스별 책임

| 구성 요소 | 소유하는 것 | 소유하지 않는 것 |
| :--- | :--- | :--- |
| **Client** | 영상 위치, 현재 단계, 타이머, UI 명령 실행 결과 | 사용자 인증과 영구 요리 데이터 |
| **Backend** | 인증·인가, 사용자, 레시피, 요리 세션의 영구 상태 | AI 실시간 연결과 모델 런타임 |
| **AI** | 토큰 검증, 실시간 대화, 연결별 임시 런타임, 안전한 UI 명령 | 제품 DB와 영구 세션 상태 |

> AI는 제품 DB에 직접 접근하지 않습니다. 사용자·레시피·세션 정보는 항상 Backend가
> 검증한 내부 API 응답으로만 받습니다.

## 빠른 시작

처음 실행할 때는 로컬 테스트 하네스를 함께 사용하는 경로를 권장합니다. 하네스가
로컬용 인증과 Backend 응답을 제공하므로 실제 Backend 없이도 음성 흐름을 확인할 수
있습니다.

### 1. 준비물

- [uv](https://docs.astral.sh/uv/) — Python과 의존성 관리
- Google AI Studio API Key 또는 Google Cloud Vertex AI 자격증명
- 음성 테스트가 가능한 최신 브라우저

### 2. 설치

```bash
git clone https://github.com/Dessert-over-Debugging/naembii-ai.git
cd naembii-ai
uv sync
uv run pre-commit install --install-hooks
```

### 3. 로컬 설정 만들기

저장소 루트에 `config.local.yaml`을 만듭니다. 이 파일은 `config.yaml`의 공통
기본값 위에 로컬 값만 덮어씁니다.

```yaml
environment: local

auth:
  jwt_secret: local-harness-jwt-secret-for-dev-only

backend:
  base_url: http://127.0.0.1:8800
  service_credential: local-dev-credential

agent:
  model: gemini-3.1-flash-live-preview

server:
  host: 127.0.0.1
  port: 8000

observability:
  log_level: DEBUG
```

Google AI Studio를 사용한다면 저장소 루트의 `.env`에 API Key를 넣습니다.

```dotenv
GOOGLE_API_KEY=your-google-api-key
```

`config.local.yaml`과 `.env`는 Git에서 제외됩니다. 실제 키나 토큰을 커밋하지 마세요.

### 4. 실행

터미널 두 개를 열고 저장소 루트에서 각각 실행합니다.

```bash
# Terminal 1 — 로컬 Backend·웹 테스트 하네스
./tests/manual/harness_server.py
```

```bash
# Terminal 2 — AI 서비스
uv run --env-file .env naembii-ai
```

브라우저에서 [http://127.0.0.1:8800](http://127.0.0.1:8800)을 열고 토큰 발급부터
마이크 입력, 음성 응답, UI 명령까지 확인할 수 있습니다.

### 5. 상태 확인

```bash
curl http://127.0.0.1:8000/healthz
curl http://127.0.0.1:8000/readyz
```

두 요청이 각각 `{"status":"ok"}`와 `{"status":"ready"}`를 반환하면 프로세스가
정상적으로 요청을 받을 준비가 된 상태입니다.

## 환경과 설정

### 설정 우선순위

실행 시에는 아래 순서로 앞의 값이 뒤의 값을 덮어씁니다.

```text
환경변수  >  배포 Secret 파일  >  config.local.yaml  >  config.yaml
```

- `config.yaml`: 저장소에 커밋되는 비밀이 아닌 공통 기본값
- `config.local.yaml`: 개발자 PC에서만 사용하는 주소·모델·로컬 인증값
- `NAEMBII_AI_*`: ECS나 CI처럼 파일 대신 환경변수로 주입하는 실행 설정
- `.env`: 애플리케이션이 직접 읽지 않으며 `uv run --env-file .env ...`로 프로세스
  환경변수에 올립니다.

모든 설정은 시작할 때 타입과 필수값을 검사합니다. 필수 설정이 없거나 형식이 틀리면
잘못된 상태로 실행하지 않고 즉시 종료합니다.

### 꼭 알아야 할 설정

| YAML 설정 | 환경변수 | 역할 |
| :--- | :--- | :--- |
| `environment` | `NAEMBII_AI_ENVIRONMENT` | `local`, `development`, `staging`, `production` 구분 |
| `auth.jwt_secret` | `NAEMBII_AI_AUTH__JWT_SECRET` | Backend가 일반 사용자 JWT에 쓰는 환경별 `JWT_SECRET`과 같은 값 |
| `backend.base_url` | `NAEMBII_AI_BACKEND__BASE_URL` | AI가 호출할 Backend의 기본 주소 |
| `backend.service_credential` | `NAEMBII_AI_BACKEND__SERVICE_CREDENTIAL` | AI → Backend 내부 API 호출 전용 자격증명 |
| `agent.model` | `NAEMBII_AI_AGENT__MODEL` | 사용할 Gemini Live 모델 |
| `agent.voice_name` | `NAEMBII_AI_AGENT__VOICE_NAME` | 요리비서 목소리. 공유 기본값은 `Sulafat` |
| `server.host` / `server.port` | `NAEMBII_AI_SERVER__HOST` / `NAEMBII_AI_SERVER__PORT` | API 서버 바인딩 주소와 포트 |
| `observability.log_level` | `NAEMBII_AI_OBSERVABILITY__LOG_LEVEL` | 애플리케이션 로그 수준 |

`auth.jwt_secret`과 `backend.service_credential`은 용도가 다릅니다. 전자는 Client가
보낸 사용자 토큰을 검증하고, 후자는 AI가 Backend를 호출할 때 자신을 인증합니다.

뽀글이는 요리를 돕는 대화를 중심으로 자기소개, 기능 설명, 인사와 가벼운 잡담에도
답합니다. 기본 답변은 짧게 하고, 자세한 설명을 요청하면 필요한 만큼 설명합니다.
조리 안전과 화면 조작 결과 확인 규칙은 유지합니다.

### 환경별 실행 방식

| 환경 | 설정·비밀 주입 | 실행 위치 | 용도 |
| :--- | :--- | :--- | :--- |
| **local** | `config.local.yaml` + `.env` | 개발자 PC, `uv run` | 빠른 개발·디버깅과 하네스 테스트 |
| **production** | prod 전용 ECS 설정 + prod 전용 SSM 경로 | AWS ECS Fargate | 실제 사용자 트래픽 |

운영 환경 주소는 [https://ai.naembii.com](https://ai.naembii.com)입니다. AI 개발
환경(`ai-dev.naembii.com`)은 2026-10-26부터 꺼 두었습니다(서비스 desired 0, 리소스 유지). `main`에 이미지 입력이나 배포
워크플로가 바뀌는 커밋이 들어가면 CI가 이미지를 한 번 빌드해 그 digest를 운영에 바로 배포합니다
(ADR 0009). 리소스와 배포 규칙은 [deploy/README.md](deploy/README.md)를 따릅니다.

배포 환경의 비밀값은 애플리케이션이 SSM을 직접 조회하지 않습니다. ECS가 Task를
시작할 때 IAM execution role로 SecureString을 읽어 컨테이너 환경변수로 주입합니다.

### 실제 Backend에 연결할 때

로컬 하네스 대신 실제 Backend를 사용하려면 아래 세 값이 같은 환경을 바라보게
설정해야 합니다.

1. `backend.base_url`: 대상 Backend 주소
2. `backend.service_credential`: Backend와 합의한 AI 서비스 전용 자격증명
3. `auth.jwt_secret`: 해당 Backend의 일반 사용자용 `JWT_SECRET`과 같은 값

관리자용 `ADMIN_SECRET`이나 refresh token은 AI에 전달하지 않습니다.

### 로그와 추적

- 모든 애플리케이션 로그는 stdout/stderr에 구조화된 JSON으로 기록됩니다.
- AWS에서는 CloudWatch Logs가 컨테이너 로그를 수집합니다.
- 서드파티 로그 원문은 `local`에서만 보입니다. 배포 환경의
  `<foreign log body withheld>`는 오류가 아니라 민감 정보 노출을 막는 정상 동작입니다.
- Langfuse 추적은 기본적으로 꺼져 있습니다. 활성화할 때는 public/secret key,
  리전별 base URL, 세션 가명화 키, transcript 전송 여부를 모두 명시해야 합니다.

## 프로젝트 구조

```text
naembii-ai/
├── src/naembii_ai/
│   ├── api/                       # FastAPI 앱과 공통 API 경계
│   ├── core/                      # 서비스 공통 인프라
│   ├── modules/
│   │   └── cooking_assistant/     # 요리 음성 어시스턴트 기능 전체
│   │       ├── api/               # 실시간 전송 어댑터
│   │       ├── application/       # 연결 생명주기와 유스케이스
│   │       ├── domain/            # 신뢰 문맥과 도메인 규칙
│   │       ├── agent/             # 프롬프트와 도구 정의
│   │       └── adapters/          # Backend·JWT·ADK 외부 연동
│   ├── config.py                  # 타입 기반 설정의 단일 진입점
│   └── main.py                    # 프로세스 시작점
├── tests/                         # 단위·통합·계약·수동 테스트
├── docs/                          # 설계 결정, 운영 기록, 상세 가이드
├── deploy/                        # Docker 이미지와 AWS 배포 규칙
├── config.yaml                    # 환경 공통 기본값
└── pyproject.toml                 # 의존성과 개발 도구 설정
```

## 개발 명령어

```bash
# 포맷·린트·타입·보안 등 전체 pre-commit 검사
uv run pre-commit run --all-files

# 개별 정적 검사
uv run ruff format --check .
uv run ruff check .
uv run mypy src

# 프로젝트 검증 스크립트
./test
```

의존성은 `uv`로만 관리합니다. 패키지를 추가할 때는 `uv add`, 개발 전용 패키지는
`uv add --dev`를 사용하고 `pyproject.toml`과 `uv.lock`을 함께 커밋합니다.

## 배포

하네스가 빠진 배포용 이미지는 아래 명령으로 빌드하고 ECR에 올립니다.

```bash
./deploy/build-image production --push
```

이 스크립트는 clean worktree, 커밋 SHA 태그, 테스트, ECR 설정, CPU 플랫폼을
검증합니다. `main`에 이미지 입력이 바뀌는 커밋이 병합되면 CI가 이 스크립트로
빌드·푸시하고, 같은 digest로 운영 태스크 정의 개정과 서비스 롤아웃까지 합니다(ADR 0009).

- production은 main CI가 한 번 빌드한 `production` Docker target digest를 그대로
  씁니다. development는 2026-10-26부터 중지했습니다.
- 하네스가 포함된 `internal-test` 이미지는 개발·운영 환경으로 승격하지 않습니다.
- `latest` 대신 immutable 커밋 태그와 digest를 사용합니다.

환경 분리, AWS 이름 규칙, SSM 주입, ALB·ECS 검증 절차는
[배포 운영 규칙](deploy/README.md)을 따릅니다.

## 현재 상태

| 영역 | 상태 |
| :--- | :--- |
| 실시간 음성 런타임, 토큰 검증, Backend bootstrap 어댑터, Client UI 명령 | ✅ AI 구현 완료 |
| 구조화 로그, 안전한 배포 로그, Langfuse 추적 어댑터 | ✅ 구현 완료 |
| AWS development 환경 | ⏸️ 2026-10-26부터 중지(desired 0, 리소스 유지 — ADR 0009) |
| 실제 Backend bootstrap 인증 및 Client 연결 전체 흐름 | 🚧 팀 간 통합 진행 중 |
| production 환경 | ✅ 운영 중 — `main` 머지 시 CI가 빌드한 digest를 자동 배포 (ADR 0009) |

기능별 작업 현황과 남은 항목은 [작업 목록](docs/tasks.md)에서 관리합니다.

## 문서

| 문서 | 언제 보면 되나요? |
| :--- | :--- |
| [WebSocket AsyncAPI](docs/specs/cooking-assistant-websocket-v1.asyncapi.yaml) | 클라이언트 이벤트·payload·PCM·close code 계약을 볼 때 |
| [API 계약 운영](docs/runbooks/api-contract-maintenance.md) | 이벤트 변경, AsyncAPI 생성, CI 검증과 문서 공개 정책을 확인할 때 |
| [로컬 실행 가이드](docs/runbooks/local-run.md) | 실제 Backend 연결, Vertex AI, 하네스 동작까지 자세히 볼 때 |
| [테스트 가이드](tests/README.md) | 자동 테스트와 iOS·브라우저 수동 검증을 실행할 때 |
| [배포 운영 규칙](deploy/README.md) | 이미지 push, 환경 분리, ECS·ALB·도메인 운영 시 |
| [문서 인덱스](docs/README.md) | 설계 결정과 세부 기술 문서를 찾을 때 |
| [Engineering Guide](AGENTS.md) | 서비스 경계, 보안, 개발 규칙을 확인할 때 |

---

<div align="center">

**Hands-free cooking, with context.**

</div>
