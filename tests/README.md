<div align="center">

# 🧪 로컬 테스트 가이드

**iOS 팀원이 내 맥에서 요리비서 AI 서버를 띄우고 앱으로 붙여보는 방법**

백엔드도, 인증 서버도, DB도, AWS도 필요 없습니다. 맥 한 대에서 전부 로컬 스텁으로 돌아갑니다.

[![대상](https://img.shields.io/badge/대상-iOS%20클라이언트%20개발-000000?style=flat-square&logo=apple&logoColor=white)](#6-ios에서-붙기)
[![소요](https://img.shields.io/badge/최초%20세팅-약%2010분-success?style=flat-square)](#-3분-요약)
[![주의](https://img.shields.io/badge/로컬%20전용-프로덕션%20금지-critical?style=flat-square)](#지켜야-할-것)

[3분 요약](#-3분-요약) · [설정값 의미](#2-설정값이-무슨-의미인지) · [목업 레시피 데이터](#4-목업-레시피홈-데이터-받아오기-db-대신)
· [iOS 연결](#6-ios에서-붙기) · [오디오 규격](#8-오디오-규격-가장-많이-틀리는-부분)
· [트러블슈팅](#10-트러블슈팅) · [아직 없는 기능](#11-아직-서버에-없는-것-기다리지-마세요)

</div>

---

## ⚡ 3분 요약

```bash
# 0. uv 설치 (한 번만) — Homebrew 대신 공식 설치 스크립트
curl -LsSf https://astral.sh/uv/install.sh | sh

# 1. 저장소 준비
git clone https://github.com/Dessert-over-Debugging/naembii-ai.git
cd naembii-ai
uv sync

# 2. config.local.yaml 만들기 (아래 2번 섹션 템플릿 복붙)
# 3. .env 만들기 (GOOGLE_API_KEY=...)

# 4. 터미널 2개로 실행
./tests/manual/harness_server.py      # ① 스텁 서버      :8800
uv run --env-file .env naembii-ai     # ② AI 서버        :8000

# 5. 먼저 브라우저로 확인 → http://127.0.0.1:8800
# 6. 그다음 iOS에서 ws://127.0.0.1:8800/proxy 로 연결
```

**핵심 2가지**

- iOS 앱은 `/proxy`에 붙기만 하면 됩니다. **토큰 발급도, JWT도 앱에서 구현할 필요 없습니다.**
- 레시피·홈 데이터는 `http://127.0.0.1:8800/mock/v1/...`에서 받습니다. **DB 없이도 실제 데이터로 개발할 수 있습니다.**

---

## 1. 전체 구성 이해하기

```mermaid
flowchart LR
    subgraph 맥["🖥 내 맥 (로컬)"]
        direction LR
        H["🧰 하네스 서버 :8800<br/>인증·백엔드·목업 DB 역할"]
        A["🍲 AI 서버 :8000<br/>uv run naembii-ai"]
    end
    I["📱 iOS 앱<br/>(시뮬레이터 or 실기기)"]
    G["☁️ Gemini Live<br/>(실제 호출됨)"]

    I -->|"REST /mock/v1/*<br/>레시피·홈 데이터"| H
    I -->|"ws /proxy<br/>토큰 불필요"| H
    H -->|"ws /v1/ai/realtime<br/>+ Authorization 헤더 자동 부착"| A
    A -->|"세션/레시피 조회"| H
    A -->|"음성 스트림"| G
```

**하네스 서버가 대신하는 4가지** — 실제 팀 서버가 없어도 돌아가는 이유입니다.

| 하네스가 흉내내는 것 | 원래 담당 | 엔드포인트 |
| :--- | :--- | :--- |
| 레시피·홈 데이터 (DB) | 앱 백엔드 + DB | `GET /mock/v1/*` |
| 요리 세션 생성 | 앱 백엔드 | `POST /mock/v1/cooking-sessions` |
| HS256 토큰 발급 (백엔드와 같은 모양) | 백엔드 인증 서버 | `POST /internal-test/v1/access-tokens` |
| 세션·레시피를 AI 서버에 전달 | 앱 백엔드 내부 API | `POST /internal/v1/ai-sessions/bootstrap` |
| 핸드셰이크에 `Authorization` 헤더 부착 | (원래는 클라이언트가 직접) | `WS /proxy` |

> 🔑 토큰은 백엔드와 같은 방식(HS256 공유 비밀)으로 서명합니다. 하네스의
> `HARNESS_JWT_SECRET`과 AI 서버의 `auth.jwt_secret`이 같아야 검증을 통과하며,
> 로컬 기본값은 둘 다 `local-harness-jwt-secret-for-dev-only`입니다.

---

## 2. 설정값이 무슨 의미인지

iOS 입장에서 "이 값이 왜 필요한가"만 정리했습니다.

| 설정 키 | 의미 | 로컬에서 왜 이 값인가 |
| :--- | :--- | :--- |
| `environment` | 배포 환경 이름 | `local`. 값 자체로 동작이 갈리지는 않지만 필수 필드입니다. |
| `auth.jwt_secret` | 토큰 서명을 검증하는 **공유 비밀**. 발급자(하네스/백엔드)의 서명 비밀과 같아야 합니다 | 하네스 기본값과 맞춘 `local-harness-jwt-secret-for-dev-only` |
| `backend.base_url` | 세션·레시피를 물어볼 백엔드 주소 | 하네스의 bootstrap 스텁 |
| `backend.service_credential` | AI 서버가 백엔드에 자신을 증명하는 값 | 하네스는 검사하지 않으므로 아무 문자열 |
| `agent.model` | 사용할 Gemini **Live** 모델 ID | Live API 지원 모델만 동작합니다 |
| `server.host` / `server.port` | AI 서버가 열 주소 | 시뮬레이터는 `127.0.0.1`로 충분 |
| `observability.log_level` | 서버 로그 상세도 | 디버깅 중엔 `DEBUG` 권장 |

<details>
<summary><b>config.local.yaml 전체 템플릿</b> — 저장소 루트에 새로 만드세요 (gitignore 대상)</summary>

```yaml
environment: local

auth:
  # 하네스가 인증 서버 역할을 대신합니다. 하네스의 HARNESS_JWT_SECRET
  # 기본값과 반드시 일치해야 합니다.
  jwt_secret: local-harness-jwt-secret-for-dev-only

backend:
  # 하네스의 bootstrap 스텁을 백엔드로 씁니다.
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

</details>

<details>
<summary><b>.env 템플릿</b> — Gemini 자격 증명 (gitignore 대상)</summary>

```bash
# AI Studio 키를 쓰는 경우
GOOGLE_API_KEY=여기에_본인_키
```

```bash
# Vertex AI를 쓰는 경우 (셋 다 필요)
GOOGLE_GENAI_USE_VERTEXAI=true
GOOGLE_CLOUD_PROJECT=프로젝트_ID
GOOGLE_CLOUD_LOCATION=us-central1
```

이 값들은 `google-genai` 라이브러리가 프로세스 환경에서 직접 읽으므로 `config.local.yaml`이
아니라 `.env`(또는 셸 export)에 둡니다. **키가 없으면 `assistant.ready`까지 못 갑니다.**

</details>

---

## 3. 실행

터미널 2개를 띄웁니다. 하네스를 먼저 켜세요(AI 서버는 뜨더라도 세션 시작 시 하네스의 bootstrap 스텁을 못 찾아 실패합니다).

```bash
# 터미널 ① — 스텁 서버
./tests/manual/harness_server.py
# 출력 예:
#   하네스: http://127.0.0.1:8800  →  AI 서버: ws://127.0.0.1:8000/v1/ai/realtime
#   목업 레시피 8개 — 요리 세션 ID는 재시작해도 동일합니다.
#     1849e157-a043-55f2-8c53-27d6647e4dae  순두부찌개
#     ...

# 터미널 ② — AI 서버
uv run --env-file .env naembii-ai
```

살아있는지 확인:

```bash
curl http://127.0.0.1:8000/healthz   # {"status":"ok"}     프로세스 생존
curl http://127.0.0.1:8000/readyz    # {"status":"ready"}   연결 처리 준비
```

---

## 4. 목업 레시피·홈 데이터 받아오기 (DB 대신)

DB와 백엔드가 아직 없으므로, 하네스가 [`tests/manual/mock_recipes.json`](manual/mock_recipes.json)을
**백엔드 API처럼** 내려줍니다. 레시피 8개(순두부찌개·감바스·아보카도 비빔밥·까르보나라·딸기
티라미수·명란 파스타·로제떡볶이·콘치즈 불닭볶음면)와 홈 화면 인기/추천 목록이 들어 있습니다.

> ⚠️ **이 경로들은 실제 백엔드 계약이 아닙니다.** 클라이언트 개발을 막지 않기 위한 로컬
> 픽스처이고, 진짜 경로·필드명은 백엔드 팀과 확정한 뒤 교체합니다. 앱에서는 이 URL을
> 한 곳(예: `APIEnvironment.baseURL`)에만 두고 나중에 갈아끼울 수 있게 만들어 두세요.

### 엔드포인트

| 메서드 | 경로 | 응답 |
| :--- | :--- | :--- |
| `GET` | `/mock/v1/home` | `{ popular: [카드], recommended: [카드] }` — 홈 화면용 |
| `GET` | `/mock/v1/recipes` | `{ recipes: [카드] }` — 목록 화면용 요약 |
| `GET` | `/mock/v1/recipes/{recipeId}` | 상세 — 단계별 `subs`·영상 구간(`start`/`end` 초) 포함 |
| `GET` | `/mock/v1/catalog` | 위 JSON 파일 **원본 그대로** (한 번에 다 받고 싶을 때) |
| `POST` | `/mock/v1/cooking-sessions` | `{"recipeId": "..."}` → `{ cookingSessionId, recipeId, status, startedAt }` |

카드에는 `id`, `cookingSessionId`, `name`, `title`, `channel`, `servings`, `time`,
`difficulty`, `summary`, `stepCount`가 들어 있습니다.

```bash
curl http://127.0.0.1:8800/mock/v1/home
curl http://127.0.0.1:8800/mock/v1/recipes/VvM59BXz6Bw
curl -X POST http://127.0.0.1:8800/mock/v1/cooking-sessions \
     -H 'Content-Type: application/json' -d '{"recipeId":"VvM59BXz6Bw"}'
```

### 요리 시작 → 음성 연결 흐름

실제 서비스와 같은 순서입니다. **레시피 ID로는 AI 서버에 붙을 수 없고, 요리 세션 ID가 필요합니다.**

```text
① GET  /mock/v1/home            홈 화면에 카드 뿌리기
② 사용자가 레시피 선택
③ POST /mock/v1/cooking-sessions  { recipeId }      → cookingSessionId 발급
④ WS   /proxy 연결
⑤ session.attach 에 ③의 cookingSessionId 를 넣어 전송
⑥ AI 서버가 그 세션을 백엔드(=하네스)에 조회해 해당 레시피로 대화 시작
```

③을 건너뛰고 싶으면 카드의 `cookingSessionId`를 그대로 써도 됩니다 —
레시피마다 고정이라 **하네스를 재시작해도 값이 바뀌지 않습니다.**

| 레시피 ID | 이름 | 단계 | 요리 세션 ID (고정) |
| :--- | :--- | :--- | :--- |
| `CgapOjKdo9I` | 순두부찌개 | 5단계 | `601` |
| `VvM59BXz6Bw` | 감바스 알 아히요 | 5단계 | `602` |
| `eJekYxjFewM` | 아보카도 비빔밥 | 4단계 | `603` |
| `V9KP9Qvb3lI` | 까르보나라 | 5단계 | `604` |
| `sIBG0KjOcBs` | 딸기 티라미수 | 8단계 | `605` |
| `vHU4_QbslRA` | 명란 파스타 | 4단계 | `606` |
| `l7nGCJeAqjw` | 로제떡볶이 | 3단계 | `607` |
| `vlPqkuHIdCc` | 콘치즈 불닭볶음면 | 4단계 | `608` |

백엔드 PK가 UUID에서 Long으로 바뀌어 실제 서비스의 요리 세션 ID는 숫자입니다.
하네스도 같은 형식을 씁니다(카탈로그 순서대로 세션 601부터, bootstrap 응답의
레시피 ID는 101부터). `session.attach`에는 **숫자 문자열**(`"601"`)로 넣으면 되고,
AI 서버는 이 값을 해석하지 않고 그대로 백엔드(=하네스)에 전달합니다. 등록되지
않은 세션 ID(옛 UUID 포함)는 백엔드가 거부해 close 1011로 실패합니다.

등록되지 않은 요리 세션 ID로 붙으면 하네스가 404를 주고, AI 서버는 close `1011`로 끊습니다
(실제 백엔드가 남의 세션을 거부하는 것과 같은 방향).

### 단계 번호는 앱 화면과 1:1입니다

하네스가 목업 데이터를 AI 서버 계약으로 변환할 때 이렇게 매핑합니다.

| 목업 데이터 | AI 서버가 받는 값 |
| :--- | :--- |
| `steps[]`의 순서 (A, B, C…) | `stepIndex` 0, 1, 2… |
| `title` + `subs[]` | `instruction` 한 문장으로 합침 |
| `start`, `end` (초) | `videoStartMs`, `videoEndMs` (밀리초) |
| `ingredients.main` + `.seasoning` | `ingredients[]` (main 먼저) |

즉 **`client_context.current_step_index`는 화면에 보이는 단계와 같은 0-기반 번호**를 보내면
됩니다. A단계를 보고 있으면 `0`, C단계면 `2`입니다. 이렇게 보내면 AI가
"3단계, 마늘 기름 내기" 처럼 정확히 그 단계 기준으로 답합니다.

### 데이터를 바꾸고 싶으면

`tests/manual/mock_recipes.json`을 수정하고 하네스만 재시작하면 됩니다. AI 서버는 건드리지
않아도 됩니다. 레시피를 추가하면 요리 세션 ID도 자동으로 생기고, 하네스 시작 로그에 출력됩니다.

### Swift 예시

```swift
struct RecipeCard: Decodable {
    let id: String
    let cookingSessionId: String
    let name: String
    let title: String
    let channel: String
    let servings: String
    let time: String
    let difficulty: String
    let summary: String
    let stepCount: Int
}

struct HomeResponse: Decodable {
    let popular: [RecipeCard]
    let recommended: [RecipeCard]
}

enum MockAPI {
    // 백엔드가 준비되면 이 한 줄만 교체합니다.
    static let baseURL = URL(string: "http://127.0.0.1:8800")!

    static func home() async throws -> HomeResponse {
        let (data, _) = try await URLSession.shared.data(from: baseURL.appending(path: "mock/v1/home"))
        return try JSONDecoder().decode(HomeResponse.self, from: data)
    }

    static func startCooking(recipeId: String) async throws -> String {
        var request = URLRequest(url: baseURL.appending(path: "mock/v1/cooking-sessions"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(["recipeId": recipeId])

        let (data, _) = try await URLSession.shared.data(for: request)
        struct Session: Decodable { let cookingSessionId: String }
        return try JSONDecoder().decode(Session.self, from: data).cookingSessionId
    }
}
```

---

## 5. 먼저 브라우저로 확인 (iOS 문제와 서버 문제 구분용)

**iOS 코드를 건드리기 전에 반드시 이걸 먼저 통과시키세요.** 여기서 소리가 나면
서버·키·설정은 정상이고, 이후 문제는 앱 쪽입니다.

1. `http://127.0.0.1:8800` 접속
2. 상단 드롭다운에서 레시피를 고르고 **연결** 클릭 → 로그에 `session.attached` → `assistant.ready` 확인
3. **누르는 동안 말하기** 버튼을 누른 채로 "지금 뭐 해야 돼?" 라고 말하고 손 떼기
4. 전사 패널에 내 말이 뜨고, 고른 레시피 내용으로 AI 음성이 들리고, 아래 순서가 보이면 성공

```text
response.started → response.audio.started → (binary + response.transcript…)
→ response.audio.ended → response.completed
```

---

## 6. iOS에서 붙기

### 방법 A — 하네스 프록시 (권장 · 토큰 구현 불필요)

브라우저가 WebSocket 핸드셰이크에 헤더를 못 넣기 때문에 만들어둔 프록시인데,
iOS 초기 개발에도 그대로 쓰면 편합니다. **앱은 인증을 전혀 몰라도 됩니다.**

| 실행 환경 | 접속 주소 | 추가 준비 |
| :--- | :--- | :--- |
| 🖥 **시뮬레이터** | `ws://127.0.0.1:8800/proxy` | 없음 (맥의 네트워크를 그대로 씀) |
| 📱 **실기기** | `ws://<맥의 LAN IP>:8800/proxy` | 하네스를 LAN에 열고 ATS 예외 추가 (아래) |

프록시는 AI 서버가 보낸 **종료 코드를 그대로 전달**합니다. 즉 프록시로 붙어도
[10번 트러블슈팅](#10-트러블슈팅)의 `1008` / `1009` / `1011`을 앱에서 그대로 볼 수 있습니다.

<details>
<summary><b>실기기로 붙을 때</b></summary>

```bash
# 맥의 LAN IP 확인
ipconfig getifaddr en0        # 예: 192.168.0.12

# 하네스를 이 기기 밖에서도 접속 가능하게 실행 (기본은 127.0.0.1 전용)
HARNESS_HOST=0.0.0.0 ./tests/manual/harness_server.py
```

AI 서버는 그대로 `127.0.0.1:8000`에 둬도 됩니다 — 하네스가 같은 맥에서 중계하니까요.
목업 REST도 같은 주소(`http://<맥의 LAN IP>:8800/mock/v1/...`)로 받습니다.

`Info.plist`에 로컬 평문 통신 예외를 추가합니다(**개발 빌드에서만**, 배포 설정에 넣지 마세요):

```xml
<key>NSAppTransportSecurity</key>
<dict>
    <key>NSAllowsLocalNetworking</key>
    <true/>
</dict>
```

iOS 14+는 로컬 네트워크 접근 권한도 물어봅니다 — `Info.plist`에
`NSLocalNetworkUsageDescription` 문구를 넣고, 최초 실행 시 팝업을 허용하세요.
맥과 아이폰이 **같은 Wi-Fi**에 있어야 합니다.

</details>

### 방법 B — AI 서버에 직접 (프로덕션과 같은 형태)

실제 출시 경로입니다. iOS는 브라우저와 달리 `URLRequest`에 헤더를 넣을 수 있으므로
**프록시 없이 직접 붙는 게 최종 형태**입니다. 토큰은 하네스에서 받아옵니다.

**① 토큰 받기** — `X-Naembii-Test-Key`는 서버 담당자에게 따로 받으세요
(**앱 소스에 하드코딩하지 말고** build configuration이나 xcconfig로 주입).

```http
POST /internal-test/v1/access-tokens
X-Naembii-Test-Key: <서버 담당자에게 받은 값>
Content-Type: application/json

{ "installation_id": "<앱 설치마다 하나, Keychain에 보관>" }
```

```json
{ "access_token": "eyJ...", "token_type": "Bearer", "expires_in": 900 }
```

`installation_id`는 **기기마다 다르고 재설치 전까지 같은 값**이어야 합니다.
서버가 이 값으로 사용자를 구분하므로, 매번 새로 만들면 동시 연결 제한이 무의미해지고
모든 테스터가 같은 값을 쓰면 한 번에 한 명만 붙을 수 있습니다. `UUID().uuidString`을
최초 1회 만들어 Keychain에 저장하세요. 사람을 식별하는 값(이메일 등)은 넣지 마세요 —
서버는 이 값을 해시해서 씁니다.

| 응답 | 뜻 |
| :--- | :--- |
| `401` | 테스트 키가 틀렸습니다 |
| `422` | `installation_id` 형식 오류 (8자 이상, 영숫자와 `._:-`만) |
| `503` | 서버에 테스트 키가 설정되지 않았습니다 → 서버 담당자에게 문의 |

**② 그 토큰으로 연결**

```swift
var request = URLRequest(url: URL(string: "ws://127.0.0.1:8000/v1/ai/realtime")!)
request.setValue("Bearer \(accessToken)", forHTTPHeaderField: "Authorization")

let task = URLSession(configuration: .default).webSocketTask(with: request)
task.maximumMessageSize = 1 << 20   // 서버 프레임 상한 64 KiB보다 넉넉하게
task.resume()
```

**토큰 갱신 규칙은 하나입니다 — 만료 전까지 재사용하고, 거부당하면 한 번만 새로 받습니다.**

```text
토큰이 남아 있음   → 그대로 재사용 (재연결할 때도 새로 받지 마세요)
만료됨             → 새로 발급
핸드셰이크가 403   → 새로 발급해서 1회만 재시도, 또 403이면 중단하고 담당자에게 문의
```

만료(`expires_in`)는 **핸드셰이크 때만** 검사합니다. 이미 열린 연결은 만료돼도
끊기지 않습니다. 서명 비밀이 바뀐 배포 직후에는 이전 토큰이 `403`이 되는데,
위의 3번째 줄이 그 경우입니다. 발급에는 속도 상한(기본 30회/분)이 있어
연결마다 새로 받으면 `429`에 걸립니다.

> ℹ️ 로컬에서 이 방법을 쓰려면 하네스를 `HARNESS_TEST_ACCESS_KEY=<아무 값>`으로
> 띄우세요. 설정하지 않으면 토큰 엔드포인트가 닫혀 있습니다(`503`).
> 백엔드 dev 인증 서버의 진짜 토큰을 쓸 거라면 `config.local.yaml`의
> `auth.jwt_secret`을 그 서버의 사용자 `JWT_SECRET` 값으로 바꿔야 합니다.

---

## 7. 앱에서 구현할 최소 순서

```text
☐ 1. WebSocket 연결
☐ 2. session.attach 전송            ← 연결 후 가장 먼저. 안 보내면 5초 뒤 끊깁니다
☐ 3. session.attached 수신          ← 아직 오디오 보내면 안 됨
☐ 4. assistant.ready 수신           ← 여기부터 마이크 시작
☐ 5. input_audio.started 전송 → binary PCM 반복 → input_audio.ended 전송
☐ 6. response.* 이벤트에 맞춰 24 kHz 오디오 재생
☐ 7. 끝낼 때 assistant.close 전송 → assistant.closed 수신 후 소켓 닫기
```

**보내는 JSON** (필드 이름은 `snake_case`, 계약에 없는 필드를 넣으면 즉시 끊깁니다)

```jsonc
// ② 연결 직후 1회 — cooking_session_id는 4번 섹션에서 받은 숫자 문자열입니다.
{
  "type": "session.attach",
  "payload": {
    "cooking_session_id": "602",
    "client_context": {
      "current_step_index": 0,
      "video_position_ms": 0,
      "playback_state": "paused",
      "timer": null
    }
  }
}

// ⑤ 발화 시작 — 매번 최신 진행 상태를 같이 보냅니다.
{
  "type": "input_audio.started",
  "payload": {
    "client_context": {
      "current_step_index": 2,
      "video_position_ms": 140000,
      "playback_state": "playing",
      "timer": { "state": "running", "remaining_ms": 300000 }
    }
  }
}

// ⑤ 발화 종료
{ "type": "input_audio.ended", "payload": {} }

// ⑦ 정상 종료 — reason은 "user_closed" 또는 "cooking_completed"만 허용
{ "type": "assistant.close", "payload": { "reason": "user_closed" } }
```

> ℹ️ `playback_state`는 현재 계약에 허용값 정의가 없는 자유 문자열입니다(빈 문자열만 금지).
> `"playing"` / `"paused"` 로 쓰고, 확정되면 계약에 올립니다.
> `timer`는 없으면 `null`, 있으면 `state`(빈 문자열 불가)와 `remaining_ms`(0 이상)가 모두 필요합니다.

**받는 프레임 구분** — 텍스트면 이벤트 JSON, 바이너리면 재생할 PCM입니다.

```swift
func receive() {
    task.receive { [weak self] result in
        switch result {
        case .success(.string(let json)):   self?.handleEvent(json)      // 이벤트
        case .success(.data(let pcm)):      self?.enqueuePlayback(pcm)   // 24 kHz PCM
        case .failure(let error):           self?.handleClose(error)
        default: break
        }
        self?.receive()          // 재귀 호출 — 한 번 받으면 다시 걸어야 합니다
    }
}
```

---

## 8. 오디오 규격 (가장 많이 틀리는 부분)

| | 업로드 (내 목소리) | 다운로드 (AI 목소리) |
| :--- | :--- | :--- |
| 인코딩 | PCM signed 16-bit **little-endian** | 동일 |
| 샘플레이트 | **16,000 Hz** | **24,000 Hz** |
| 채널 | mono (1) | mono (1) |
| 초당 바이트 | 32,000 B/s | 48,000 B/s |
| 헤더 | ❌ 없음 (WAV 헤더 붙이면 안 됨) | ❌ 없음 |

**주의점**

- ⚠️ **샘플레이트 변환은 앱이 해야 합니다.** iOS 마이크 기본 포맷은 보통 44.1/48 kHz float32라서,
  그대로 보내면 AI가 알아듣지 못합니다. `AVAudioConverter`로 16 kHz Int16 mono로 바꿔서 보내세요.
  재생도 24 kHz Int16 포맷의 `AVAudioPCMBuffer`로 만들어야 합니다.
- 🎙 `AVAudioSession`은 `.playAndRecord` + **`mode: .voiceChat`** 로 설정하세요.
  에코 캔슬링이 켜지지 않으면 **스피커로 나가는 AI 목소리를 마이크가 다시 주워서 스스로 말을 끊습니다.**
- 📦 한 프레임은 **20~100 ms 분량**(640~3,200 바이트)을 권장합니다.
  프레임 상한은 64 KiB(= 약 2초)이고, 넘으면 close `1009`입니다.
- ⏱ 한 번의 발화(`started`~`ended`) 누적 상한은 **1 MiB ≈ 32초**입니다. 넘으면 close `1009`.
  긴 발화는 중간에 끊어 보내지 말고 발화를 나누세요.

---

## 9. 끼어들기(barge-in) — 앱이 지켜야 할 규칙

AI가 말하는 중에 사용자가 말을 시작하면, **별도의 중단 이벤트는 오지 않습니다.**
`input_audio.started`를 보내는 것이 곧 "이전 응답 중단"입니다. 그래서 앱이 할 일이 있습니다.

```text
사용자가 말하기 시작 →
  ① 재생 중인 AI 음성을 즉시 멈추고 재생 버퍼를 비운다
  ② 지금까지 본 interaction_id 를 기억해 둔다
  ③ input_audio.started 를 보낸다
  ④ 재생 재개 조건을 만족하는 response.audio.started 까지 도착하는 바이너리는 버린다
       조건: 기억해 둔 id 집합에 없는 새 interaction_id  AND  input_audio.ended 를 보낸 뒤
```

④가 필요한 이유: 서버가 이미 소켓에 써 버린 옛 턴 오디오는 되돌릴 수 없습니다.
서버는 아직 나가지 않은 출력(오디오 + 진행 중 응답의 이벤트)을 무효화하지만
(`input_audio.started` 수신 시점과 Provider 중단 신호 시점), 실측에서 중단 직후
몇십 ms 안에 도착하는 프레임이 남았습니다.
**재생 버퍼를 비우는 쪽이 체감 barge-in의 핵심이고, 이건 앱만 할 수 있습니다.**

재개 조건이 두 개인 이유: 끼어들기 직전에 이미 전송된 옛 턴의
`response.audio.started`가 끼어들기 **이후에** 도착할 수 있습니다. 이벤트 종류만 보고
재개하면 끊었던 음성이 다시 나옵니다. id 집합으로 "이미 본 응답"을 걸러내고,
"발화가 끝난 뒤"라는 조건으로 아직 못 본 옛 응답까지 걸러냅니다(새 응답은 서버가
`input_audio.ended`를 받은 뒤에만 시작됩니다).

> ⚠️ 이 두 조건은 완화책이고 완벽한 보장은 아닙니다. 옛 응답 이벤트가 발화 시간보다
> 더 지연되어 도착하면 구분할 방법이 지금 계약에는 없습니다(공개 이벤트에 발화 세대
> 같은 인과 표식이 없음). 계약 문서의 open question으로 올려두었으니, 앱에서 이 케이스로
> 이상 재생을 겪으면 알려주세요 — 이벤트에 표식을 추가하는 논의로 이어집니다.

중단된 턴에는 `response.audio.ended`와 `response.completed`가 오지 않으니, 이 이벤트를
기다리는 상태 기계를 만들면 멈춥니다. 반대로 **AI가 말을 이미 끝낸 직후에 끼어들면**
그 턴은 중단이 아니라 정상 완료라서 종단 이벤트가 옵니다(서버는 Provider 기준으로
판단합니다). 두 경우를 모두 견디게 만드세요.

동작하는 레퍼런스는 `tests/manual/harness.html`의 `stopPlayback()`,
`beginSpeaking()`, `ignoreAssistantAudio`·`awaitingUtteranceEnd` 처리입니다. 브라우저 하네스에서 AI가
말하는 중에 마이크 버튼을 누르면 이벤트 로그에 `binary audio 폐기`와 `재생 재개`가
찍히므로, 앱 구현 결과와 비교할 수 있습니다.

---

## 9-1. `tool.call` — AI가 화면을 조작할 때

AI가 영상·타이머·단계를 직접 바꾸지는 못합니다. **명령을 앱에 보내고 결과를
기다립니다.** 앱이 회신하기 전까지 AI는 말하지 않습니다.

받을 수 있는 명령은 9개입니다.

| `name` | `arguments` | 앱이 할 일 |
| :--- | :--- | :--- |
| `player.play` | 없음 | 현재 위치에서 재생 |
| `player.pause` | 없음 | 현재 위치에서 일시정지 |
| `player.seek` | `position_ms` | 그 절대 위치로 이동 |
| `timer.start` | `duration_ms` | 그 시간으로 타이머 시작 |
| `timer.pause` | 없음 | 타이머 일시정지 |
| `timer.resume` | 없음 | 타이머 재개 |
| `timer.cancel` | 없음 | 타이머 제거 |
| `cooking.step.go_to` | `step_index` (0부터) | 그 단계로 화면 이동 |
| `assistant.standby` | 없음 | 듣기를 끄고 곧바로 호출어 대기로 돌아감 (API 1.2.0) |

`assistant.standby`는 사용자가 "알았어 종료"처럼 대화를 마치려는 뜻을 보이면
AI가 보냅니다. 연결과 요리 세션은 그대로이고, 호출어로 다시 부르면 이어집니다.

1. 받은 즉시 `SUCCEEDED`로 회신하세요. 응답이 끝나기를 기다리면 AI가 3초 동안
   멈춥니다.
2. 재생 버퍼를 비우고, 듣기를 끄고, 화면을 대기 상태로 바꾸세요.
3. 다음 `input_audio.started`를 보내기 전까지는 이 응답과 뒤따르는 응답의
   오디오·자막을 표시하지 말고, `response.completed`가 와도 follow-up 창을 다시
   열지 마세요. 서버도 이 구간의 음성과 자막을 보내지 않습니다.
4. 사용자가 말하는 중에(`input_audio.started`를 보낸 뒤) 받은 대기 전환은 끼어들기
   전에 나간 옛 명령입니다. 실행하지 말고 회신만 하세요.

**반드시 지켜야 할 3가지**

1. **무조건 회신하세요.** 성공이든 실패든, 앱이 모르는 명령이든 `tool.result`를
   보내야 합니다. 안 보내면 AI가 3초 동안 말을 못 합니다.
2. **3초 안에 회신하세요.** 서버가 명령 하나에 쓰는 전체 시간이 3초라,
   앱에 남는 시간은 그보다 조금 짧을 수 있습니다. 넘기면 AI에게 "실패"로
   전달됩니다(연결은 유지됩니다).
3. **실행한 뒤의 상태를 담아 보내세요.** `client_context`는 명령을 반영한
   **이후** 값이어야 합니다. AI는 이 값으로 결과를 확인합니다.

```jsonc
// 성공 — error_code에 null을 "명시"해야 합니다 (생략하면 거부됩니다)
{ "type": "tool.result",
  "payload": {
    "command_id": "<받은 값 그대로>",
    "result": { "status": "SUCCEEDED", "error_code": null },
    "client_context": { "current_step_index": 4, "video_position_ms": 61000,
                        "playback_state": "PLAYING", "timer": null }
  } }

// 실패 — error_code는 대문자·숫자·밑줄만 (예: TIMER_NOT_FOUND)
{ "type": "tool.result",
  "payload": {
    "command_id": "<받은 값 그대로>",
    "result": { "status": "FAILED", "error_code": "TIMER_NOT_FOUND" },
    "client_context": { /* 실패해도 현재 상태를 보냅니다 */ }
  } }
```

알아두면 좋은 것:

- `tool.call`은 항상 그 응답의 `response.started` **뒤에** 옵니다. 음성 없이
  명령만 있는 턴도 있고, 그 턴은 `response.audio.started` 없이 끝납니다.
- 사용자가 말을 시작하면 서버는 아직 전송을 시작하지 않은 명령을 취소합니다.
  다만 **전송이 시작된 명령은 취소되지 않으므로** 앱에 도착할 수 있습니다.
  그대로 실행하고 결과를 회신하면 됩니다.
- 늦게 보낸 `tool.result`는 서버가 조용히 버립니다. 연결이 끊기지는 않습니다.

레퍼런스 구현은 `tests/manual/harness.html`의 `TOOL_HANDLERS`와
`handleToolCall()`입니다. 브라우저 하네스에서 "영상 재생해줘", "5분 타이머
맞춰줘"라고 말하면 이벤트 로그에 `UI 명령 실행`과 `플레이어 상태`가 찍힙니다.

---

## 10. 트러블슈팅

| 증상 | 원인 | 해결 |
| :--- | :--- | :--- |
| 핸드셰이크에서 **HTTP 403** | 토큰 없음/검증 실패, 또는 동시 연결 한도 초과 | 방법 A(프록시)로 붙었는지 확인. 직접 붙는 경우 `Authorization` 헤더와 `auth.*` 설정 일치 확인 |
| 403인데 토큰은 맞음 | **같은 사용자는 동시 1연결**이 기본값 | 이전 연결을 완전히 닫고 다시 시도 (`max_connections_per_principal`) |
| 연결 5초 뒤 close **1008** | `session.attach`를 안 보냈거나 늦음 | 연결 직후 즉시 전송 |
| attach 직후 close **1011** | 등록되지 않은 `cooking_session_id` (하네스가 404) | 4번 섹션의 고정 ID 또는 `POST /mock/v1/cooking-sessions` 응답값 사용 |
| 엉뚱한 레시피로 답함 | 다른 레시피의 세션 ID를 보냄 | 카드의 `cookingSessionId`와 화면 레시피가 같은지 확인 |
| 오디오 보냈는데 close **1008** | `input_audio.started` 없이 바이너리를 보냄, 또는 `started` 중복 | 발화 경계 이벤트 순서 점검 |
| JSON 보냈는데 close **1008** | 계약에 없는 필드를 넣었거나 타입 불일치 | 서버는 `extra="forbid"`입니다. 필드 철자·snake_case 확인 |
| close **1009** | 프레임 64 KiB 초과, 또는 한 발화 1 MiB 초과 | 프레임을 20~100 ms로 쪼개기 |
| close **1011** | 서버 내부 오류 — 대개 Gemini 연결 실패 | AI 서버 터미널 로그 확인. `GOOGLE_API_KEY`, `agent.model`이 Live 지원 모델인지 |
| `session.attached`까지 오고 멈춤 | Gemini 연결이 안 됨 | `.env`가 실제로 전달됐는지 (`uv run --env-file .env`). `assistant.ready`는 업스트림이 입력을 받을 준비를 마친 뒤에 오므로 보통 0.5초 이내이고, 10초를 넘기면 close 1011로 끊습니다 |
| `assistant.ready`는 오는데 응답이 없음 | 오디오 포맷 불일치 (샘플레이트/엔디안/헤더) | 16 kHz Int16 LE mono, 헤더 없이 보내는지 확인 |
| AI가 자기 말에 계속 끊김 | 에코 캔슬링 미설정 | `AVAudioSession` mode `.voiceChat` |
| 소리가 빠르거나 느리게 들림 | 재생 포맷을 24 kHz가 아닌 값으로 만듦 | 출력은 **24 kHz**, 입력은 16 kHz |
| 유효해 보이는 토큰이 계속 `403` | 하네스와 AI 서버의 서명 비밀이 서로 다름 | 하네스 `HARNESS_JWT_SECRET`과 AI 서버 `auth.jwt_secret`이 같은 값인지 확인 |
| 토큰 요청이 `429` | 발급 속도 상한(기본 30회/분) 초과 | 1분 기다렸다 재시도. 토큰을 매 연결마다 새로 받지 말고 만료 전까지 재사용하세요 |

로그를 볼 때는 AI 서버 터미널의 `error_code`(예: `PROTOCOL_VIOLATION`, `INPUT_LIMIT_EXCEEDED`,
`SESSION_BOOTSTRAP_FAILED`)를 보면 원인이 바로 나옵니다.

---

## 11. 아직 서버에 없는 것 (기다리지 마세요)

| 기능 | 현재 상태 |
| :--- | :--- |
| 발화마다 보낸 `client_context`의 모델 반영 | 🟡 부분 구현. 모델은 **`session.attach` 시점의 단계**와 **`tool.result`에 실린 실행 후 상태**만 압니다. 도구를 쓰지 않고 3단계에서 5단계로 넘어간 뒤 "지금 뭐 넣어요?"라고 물으면 옛 단계로 답하는 게 현재 정상 동작입니다. |
| 서버 측 끼어들기 출력 무효화 | ✅ 구현됨(대기 오디오 + 진행 중 응답의 대기 이벤트) — 단 이미 소켓에 나간 것은 되돌릴 수 없어 [9번 섹션](#9-끼어들기barge-in--앱이-지켜야-할-규칙)의 앱 측 재생 버퍼 폐기는 여전히 필요합니다 |
| WebSocket 재연결 정책 | ⛔ 계약 범위 밖. 끊기면 새로 연결하세요 |
| 오류 이벤트 | ⛔ 없음. 실패는 close code로만 전달됩니다 |

이 목록의 진행 상황은 [docs/tasks.md](../docs/tasks.md)에서 확인할 수 있습니다.

---

## 지켜야 할 것

- 🚫 하네스를 **프로덕션·스테이징 엔드포인트에 절대 연결하지 마세요.** 로컬 개발 전용 도구입니다.
- 🚫 `config.local.yaml`, `.env`, 토큰, API 키를 **커밋하지 마세요.** (`.gitignore`에 있지만 확인 습관)
- 🚫 `HARNESS_HOST=0.0.0.0`은 실기기 테스트 중에만 쓰고, 공용 Wi-Fi에서는 쓰지 마세요.
- ⚠️ `/mock/v1/*`는 **실제 백엔드 계약이 아닙니다.** 앱 코드에서 URL을 한 곳에 모아 두세요.
- ✅ 실제 Gemini를 호출하므로 **API 사용량이 발생합니다.** 테스트가 끝나면 프로세스를 종료하세요.

---

## 12. 자동 테스트 실행 (서버 개발자용)

```bash
./test                                          # 전체
./test tests/unit/modules/cooking_assistant     # 일부 경로
./test tests/unit -k websocket                  # 이름 필터
uv run pytest                                    # CI·자동화에서는 직접 호출
```

`tests/manual/`은 사람이 눈과 귀로 확인하는 도구라서 pytest 대상이 아닙니다
(파일명이 `test_*`가 아니고 외부 네트워크를 호출합니다).

테스트 작성 규칙은 [tests/AGENTS.md](AGENTS.md)에 있습니다 — 실제 백엔드·ADK·AWS를
호출하지 않고, 토큰·원본 음성·실제 사용자 정보를 fixture나 실패 메시지에 넣지 않습니다.

---

<div align="center">

막히면 서버 터미널 로그(`error_code`)와 함께 AI 서버 담당자에게 물어보세요.

[⬆ 맨 위로](#-로컬-테스트-가이드) · [📖 전체 아키텍처](../README.md) · [📜 WebSocket 계약](../docs/contracts/cooking-assistant-websocket-v1.md)

</div>
