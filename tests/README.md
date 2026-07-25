<div align="center">

# 🧪 로컬 테스트 가이드

**iOS 팀원이 내 맥에서 요리비서 AI 서버를 띄우고 앱으로 붙여보는 방법**

백엔드도, 인증 서버도, AWS도 필요 없습니다. 맥 한 대에서 전부 로컬 스텁으로 돌아갑니다.

[![대상](https://img.shields.io/badge/대상-iOS%20클라이언트%20개발-000000?style=flat-square&logo=apple&logoColor=white)](#5-ios에서-붙기)
[![소요](https://img.shields.io/badge/최초%20세팅-약%2010분-success?style=flat-square)](#-3분-요약)
[![주의](https://img.shields.io/badge/로컬%20전용-프로덕션%20금지-critical?style=flat-square)](#지켜야-할-것)

[3분 요약](#-3분-요약) · [설정값 의미](#2-설정값이-무슨-의미인지) · [iOS 연결](#5-ios에서-붙기)
· [오디오 규격](#7-오디오-규격-가장-많이-틀리는-부분) · [트러블슈팅](#9-트러블슈팅)
· [아직 없는 기능](#10-아직-서버에-없는-것-기다리지-마세요)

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

# 2. config.local.yaml 만들기 (아래 3번 섹션 템플릿 복붙)
# 3. .env 만들기 (GOOGLE_API_KEY=...)

# 4. 터미널 2개로 실행
./tests/manual/harness_server.py      # ① 스텁 서버      :8800
uv run --env-file .env naembii-ai     # ② AI 서버        :8000

# 5. 먼저 브라우저로 확인 → http://127.0.0.1:8800
# 6. 그다음 iOS에서 ws://127.0.0.1:8800/proxy 로 연결
```

**핵심**: iOS 앱은 `/proxy`에 붙기만 하면 됩니다. **토큰 발급도, JWT도 앱에서 구현할 필요 없습니다.**
하네스가 대신 붙여줍니다.

---

## 1. 전체 구성 이해하기

```mermaid
flowchart LR
    subgraph 맥["🖥 내 맥 (로컬)"]
        direction LR
        H["🧰 하네스 서버 :8800<br/>tests/manual/harness_server.py"]
        A["🍲 AI 서버 :8000<br/>uv run naembii-ai"]
    end
    I["📱 iOS 앱<br/>(시뮬레이터 or 실기기)"]
    G["☁️ Gemini Live<br/>(실제 호출됨)"]

    I -->|"ws /proxy<br/>토큰 불필요"| H
    H -->|"ws /v1/ai/realtime<br/>+ Authorization 헤더 자동 부착"| A
    A -->|"JWKS 조회 · 세션/레시피 조회<br/>(둘 다 하네스가 스텁)"| H
    A -->|"음성 스트림"| G
```

**하네스 서버가 대신하는 3가지** — 실제 팀 서버가 없어도 돌아가는 이유입니다.

| 하네스가 흉내내는 것 | 원래 담당 | 엔드포인트 |
| :--- | :--- | :--- |
| RS256 토큰 발급 + 공개키 목록 | 백엔드 인증 서버 | `GET /jwks.json` |
| 요리 세션·레시피 조회 | 앱 백엔드 내부 API | `POST /internal/v1/ai-sessions/bootstrap` |
| WebSocket 핸드셰이크에 `Authorization` 헤더 부착 | (클라이언트가 직접 할 일) | `WS /proxy` |

> 🔑 서명 키는 하네스가 **시작할 때 메모리에서 만들고 어디에도 저장하지 않습니다.**
> 하네스를 재시작하면 이전 토큰은 전부 무효가 됩니다.

레시피는 고정입니다 — **김치찌개 3단계**. "지금 몇 단계야?", "다음 단계 알려줘" 같은 질문으로 확인하세요.

---

## 2. 설정값이 무슨 의미인지

iOS 입장에서 "이 값이 왜 필요한가"만 정리했습니다.

| 설정 키 | 의미 | 로컬에서 왜 이 값인가 |
| :--- | :--- | :--- |
| `environment` | 배포 환경 이름 | `local`. 값 자체로 동작이 갈리지는 않지만 필수 필드입니다. |
| `auth.issuer` | 토큰 발급자 확인용 문자열. 토큰의 `iss`와 **글자 단위로 같아야** 합니다 | 하네스가 발급자 역할이므로 `http://127.0.0.1:8800` |
| `auth.audience` | 이 토큰이 향한 대상. 토큰의 `aud`와 같아야 합니다 | 하네스 기본값과 맞춘 `naembii-ai` |
| `auth.jwks_url` | 서버가 **토큰 서명을 검증할 공개키를 가져올 주소** | 하네스가 키를 만들었으니 하네스 주소 |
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
  # 하네스가 발급자·JWKS 역할을 대신합니다. 하네스 기본값과 반드시 일치해야 합니다.
  issuer: http://127.0.0.1:8800
  audience: naembii-ai
  jwks_url: http://127.0.0.1:8800/jwks.json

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

터미널 2개를 띄웁니다. 순서는 하네스 먼저입니다(AI 서버가 시작 시 JWKS를 못 찾아도 뜨긴 하지만, 첫 연결에서 실패합니다).

```bash
# 터미널 ① — 스텁 서버
./tests/manual/harness_server.py
# 출력 예:
#   하네스: http://127.0.0.1:8800  →  AI 서버: ws://127.0.0.1:8000/v1/ai/realtime
#   고정 cooking_session_id: 01926abc-1234-7890-abcd-123456789001

# 터미널 ② — AI 서버
uv run --env-file .env naembii-ai
```

살아있는지 확인:

```bash
curl http://127.0.0.1:8000/healthz   # {"status":"ok"}     프로세스 생존
curl http://127.0.0.1:8000/readyz    # {"status":"ready"}   연결 처리 준비
```

---

## 4. 먼저 브라우저로 확인 (iOS 문제와 서버 문제 구분용)

**iOS 코드를 건드리기 전에 반드시 이걸 먼저 통과시키세요.** 여기서 소리가 나면
서버·키·설정은 정상이고, 이후 문제는 앱 쪽입니다.

1. `http://127.0.0.1:8800` 접속
2. **연결** 클릭 → 로그에 `session.attached` → `assistant.ready` 확인
3. **누르는 동안 말하기** 버튼을 누른 채로 "김치찌개 어떻게 만들어?" 라고 말하고 손 떼기
4. 전사 패널에 내 말이 뜨고, AI 음성이 들리고, 로그에 아래 순서가 보이면 성공

```text
response.started → response.audio.started → (binary + response.transcript…)
→ response.audio.ended → response.completed
```

---

## 5. iOS에서 붙기

### 방법 A — 하네스 프록시 (권장 · 토큰 구현 불필요)

브라우저가 WebSocket 핸드셰이크에 헤더를 못 넣기 때문에 만들어둔 프록시인데,
iOS 초기 개발에도 그대로 쓰면 편합니다. **앱은 인증을 전혀 몰라도 됩니다.**

| 실행 환경 | 접속 주소 | 추가 준비 |
| :--- | :--- | :--- |
| 🖥 **시뮬레이터** | `ws://127.0.0.1:8800/proxy` | 없음 (맥의 네트워크를 그대로 씀) |
| 📱 **실기기** | `ws://<맥의 LAN IP>:8800/proxy` | 하네스를 LAN에 열고 ATS 예외 추가 (아래) |

<details>
<summary><b>실기기로 붙일 때</b></summary>

```bash
# 맥의 LAN IP 확인
ipconfig getifaddr en0        # 예: 192.168.0.12

# 하네스를 이 기기 밖에서도 접속 가능하게 실행 (기본은 127.0.0.1 전용)
HARNESS_HOST=0.0.0.0 ./tests/manual/harness_server.py
```

AI 서버는 그대로 `127.0.0.1:8000`에 둬도 됩니다 — 하네스가 같은 맥에서 중계하니까요.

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
**프록시 없이 직접 붙는 게 최종 형태**입니다. 다만 로컬에서는 토큰을 구할 곳이 필요합니다
(하네스에는 토큰 발급 엔드포인트가 따로 없고 프록시 내부에서만 발급합니다).
백엔드 dev 인증 서버에서 받은 Access Token이 있을 때 사용하세요.

```swift
var request = URLRequest(url: URL(string: "ws://127.0.0.1:8000/v1/ai/realtime")!)
request.setValue("Bearer \(accessToken)", forHTTPHeaderField: "Authorization")

let task = URLSession(configuration: .default).webSocketTask(with: request)
task.maximumMessageSize = 1 << 20   // 서버 프레임 상한 64 KiB보다 넉넉하게
task.resume()
```

이때 `config.local.yaml`의 `auth.issuer` / `auth.audience` / `auth.jwks_url`을
**그 인증 서버 값으로** 바꿔야 합니다. 안 바꾸면 토큰 검증에서 막힙니다.

---

## 6. 앱에서 구현할 최소 순서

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
// ② 연결 직후 1회 — cooking_session_id는 UUID 형식이어야 합니다.
//    하네스는 요청 본문을 무시하고 항상 김치찌개를 돌려주므로 어떤 UUID든 연결됩니다.
//    로그 대조가 쉬우니 하네스가 출력한 ID를 쓰는 걸 권장합니다.
{
  "type": "session.attach",
  "payload": {
    "cooking_session_id": "01926abc-1234-7890-abcd-123456789001",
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
      "current_step_index": 1,
      "video_position_ms": 42000,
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

## 7. 오디오 규격 (가장 많이 틀리는 부분)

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

## 8. 끼어들기(barge-in) — 앱이 지켜야 할 규칙

AI가 말하는 중에 사용자가 말을 시작하면, **별도의 중단 이벤트는 오지 않습니다.**
`input_audio.started`를 보내는 것이 곧 "이전 응답 중단"입니다. 그래서 앱이 할 일이 있습니다.

```text
사용자가 말하기 시작 →
  ① 재생 중인 AI 음성을 즉시 멈추고 재생 버퍼를 비운다
  ② input_audio.started 를 보낸다
  ③ 다음 response.audio.started 가 오기 전까지 도착하는 바이너리는 버린다
```

③이 필요한 이유: 서버가 이미 보낸 옛 턴의 오디오가 네트워크에 남아 있을 수 있습니다.
현재 서버는 송신 큐의 옛 오디오를 선별 폐기하지 않으므로(후속 작업), **이 방어는 앱이 해야 합니다.**
중단된 턴에는 `response.audio.ended`와 `response.completed`가 오지 않으니, 이 이벤트를
기다리는 상태 기계를 만들면 멈춥니다.

---

## 9. 트러블슈팅

| 증상 | 원인 | 해결 |
| :--- | :--- | :--- |
| 핸드셰이크에서 **HTTP 403** | 토큰 없음/검증 실패, 또는 동시 연결 한도 초과 | 방법 A(프록시)로 붙었는지 확인. 직접 붙는 경우 `Authorization` 헤더와 `auth.*` 설정 일치 확인 |
| 403인데 토큰은 맞음 | **같은 사용자는 동시 1연결**이 기본값 | 이전 연결을 완전히 닫고 다시 시도 (`max_connections_per_principal`) |
| 연결 5초 뒤 close **1008** | `session.attach`를 안 보냈거나 늦음 | 연결 직후 즉시 전송 |
| 오디오 보냈는데 close **1008** | `input_audio.started` 없이 바이너리를 보냄, 또는 `started` 중복 | 발화 경계 이벤트 순서 점검 |
| JSON 보냈는데 close **1008** | 계약에 없는 필드를 넣었거나 타입 불일치 | 서버는 `extra="forbid"`입니다. 필드 철자·snake_case 확인 |
| close **1009** | 프레임 64 KiB 초과, 또는 한 발화 1 MiB 초과 | 프레임을 20~100 ms로 쪼개기 |
| close **1011** | 서버 내부 오류 — 대개 Gemini 연결 실패 | AI 서버 터미널 로그 확인. `GOOGLE_API_KEY`, `agent.model`이 Live 지원 모델인지 |
| `session.attached`까지 오고 멈춤 | Gemini 연결이 안 됨 | `.env`가 실제로 전달됐는지 (`uv run --env-file .env`) |
| `assistant.ready`는 오는데 응답이 없음 | 오디오 포맷 불일치 (샘플레이트/엔디안/헤더) | 16 kHz Int16 LE mono, 헤더 없이 보내는지 확인 |
| AI가 자기 말에 계속 끊김 | 에코 캔슬링 미설정 | `AVAudioSession` mode `.voiceChat` |
| 소리가 빠르거나 느리게 들림 | 재생 포맷을 24 kHz가 아닌 값으로 만듦 | 출력은 **24 kHz**, 입력은 16 kHz |
| 하네스 재시작 후 기존 연결 실패 | 서명 키가 새로 생성됨 | 앱에서 재연결 |

로그를 볼 때는 AI 서버 터미널의 `error_code`(예: `PROTOCOL_VIOLATION`, `INPUT_LIMIT_EXCEEDED`)를
보면 원인이 바로 나옵니다.

---

## 10. 아직 서버에 없는 것 (기다리지 마세요)

| 기능 | 현재 상태 |
| :--- | :--- |
| `tool.call` (영상 재생/일시정지·타이머·단계 이동 명령) | ⛔ **발행되지 않습니다.** 서버에 등록된 도구가 없습니다. 앱에서 핸들러를 만들어도 호출되지 않습니다. |
| `tool.result` 전송 | 🟡 서버가 받아서 **무시합니다**(로그만). 보내도 부작용은 없습니다. |
| 발화마다 보낸 `client_context`의 모델 반영 | ⛔ 미구현. 모델은 **`session.attach` 시점의 단계**로만 답합니다. 3단계에서 5단계로 넘어간 뒤 "지금 뭐 넣어요?"라고 물으면 옛 단계로 답하는 게 현재 정상 동작입니다. |
| 서버 측 끼어들기 오디오 선별 폐기 | 🟡 미완 — [8번 섹션](#8-끼어들기barge-in--앱이-지켜야-할-규칙)의 앱 측 방어가 필요합니다 |
| WebSocket 재연결 정책 | ⛔ 계약 범위 밖. 끊기면 새로 연결하세요 |
| 오류 이벤트 | ⛔ 없음. 실패는 close code로만 전달됩니다 |

이 목록의 진행 상황은 [docs/tasks.md](../docs/tasks.md)에서 확인할 수 있습니다.

---

## 지켜야 할 것

- 🚫 하네스를 **프로덕션·스테이징 엔드포인트에 절대 연결하지 마세요.** 로컬 개발 전용 도구입니다.
- 🚫 `config.local.yaml`, `.env`, 토큰, API 키를 **커밋하지 마세요.** (`.gitignore`에 있지만 확인 습관)
- 🚫 `HARNESS_HOST=0.0.0.0`은 실기기 테스트 중에만 쓰고, 공용 Wi-Fi에서는 쓰지 마세요.
- ✅ 실제 Gemini를 호출하므로 **API 사용량이 발생합니다.** 테스트가 끝나면 프로세스를 종료하세요.

---

## 11. 자동 테스트 실행 (서버 개발자용)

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
