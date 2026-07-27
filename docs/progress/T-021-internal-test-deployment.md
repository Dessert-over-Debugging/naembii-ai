# T-021 내부 테스트용 컨테이너 이미지와 ECS 배포 정의

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-26T15:40:59+0900 배포 스펙 확정·이미지 구현·실행 검증·코덱스 2라운드

- Decided: 토폴로지와 제약을 adr: docs/adr/0002-internal-test-deployment-on-ecs.md에
  확정했습니다. 사용자 확정값 — 도메인 없이 ALB DNS 평문(보안그룹 IP 허용목록이
  유일한 보상 통제), AI Studio API key + Secrets Manager, 하네스 fixture가 레시피
  정본(iOS와 같은 원본 확인됨), 테스터 5명·세션 30분 이내.
- Decided: 사용자 인식 정정 — "레시피는 iOS mock이라 상관없다"는 성립하지 않습니다.
  모델이 보는 레시피는 bootstrap 응답이 유일한 출처이고(`agent/prompt.py`),
  `cooking.step.go_to`의 유효 단계 집합도 여기서 옵니다. 하네스 bootstrap 스텁은
  선택이 아니라 필수이며 iOS fixture와 대조가 필요합니다(T-023).
- Done: 이미지와 배포 정의를 구현했습니다. 변경: `Dockerfile`, `.dockerignore`,
  `deploy/ecs/task-definition.json`, `docs/runbooks/internal-test-deploy.md`,
  `src/naembii_ai/config.py`(`ServerSettings.graceful_shutdown_timeout_seconds`),
  `src/naembii_ai/main.py`(uvicorn `ws_max_size`·`timeout_graceful_shutdown`),
  `tests/manual/harness_server.py`(`GET /healthz`).
- Done: 실행으로 검증했습니다. `docker buildx build --platform linux/arm64` 성공;
  이미지에 `.env`·`config.local.yaml` 없음, uid 10001, `/app/tests/manual`에 3개
  파일만. 두 컨테이너를 하나의 netns로 동시 실행(`--network container:`)해 ECS
  awsvpc 모양 재현 — ai-server가 `http://127.0.0.1:8800/jwks.json`을 읽고
  `/healthz`·`/readyz` 200, 인증 없는 WS 핸드셰이크는 101 전에 403, SIGTERM 종료
  코드 0. `uv run pytest` → 213 passed, ruff·mypy 통과.
- Done: 설정 소스 동작을 확인했습니다. `NAEMBII_AI_REALTIME__MAX_CONNECTIONS`
  하나만 주입해도 나머지 realtime 값이 config.yaml에서 유지됩니다(deep merge).
  `config.yaml`은 상대경로로 읽히므로 이미지 WORKDIR에 복사해야 합니다.
- Decided: uvicorn `timeout_graceful_shutdown`은 연결 태스크 대기만 감싸고
  lifespan shutdown은 그 뒤에 별도로 실행됩니다(`uvicorn/server.py`의
  `Server.shutdown`). 최악 30+15+15≈60초라 ECS `stopTimeout`을 120으로 두고
  산술 근거를 런북에 남겼습니다.
- Done: codex-review 2라운드. 1라운드 7건(medium 5·low 2) 전건 accepted —
  `.dockerignore` 중첩 비밀값 재제외, stopTimeout 60→120, 런북 최초 배포 순서
  분리, scale-to-zero 복귀 명령 부재, 메모리 알람 미프로비저닝, max_connections
  10→5, 리스너 규칙 prefix→정확 경로. 2라운드에서 7건 확인, 잔여 3건(권한 목록·
  teardown 누락·최초 배포 종결 안내) 반영. rejected/deferred 없음.
- Blocked: 이 배포만으로는 iOS 테스트가 불가능합니다. 토큰 발급 엔드포인트가 없어
  클라이언트가 토큰을 얻을 수 없습니다(T-022).
- Next: PR 생성 후 T-022(하네스 승격) 착수. 첫 배포 전 T-023 fixture 대조.

## 2026-07-26T16:53:02+0900 배포 입력 파일을 deploy/ 아래로 모음

- Done: `Dockerfile`을 `deploy/Dockerfile`로 옮겨 배포 입력을 `deploy/` 한 곳에
  모았습니다(`deploy/ecs/task-definition.json`과 나란히). 빌드는 저장소 루트에서
  `-f deploy/Dockerfile`로 실행하며, 런북 빌드 명령과 ADR "Build inputs"를 함께
  갱신했습니다. 새 위치로 재빌드해 이미지 내용이 이전과 동일함을 확인했습니다 —
  `.env`·`config.local.yaml` 없음, uid 10001, `/app/tests/manual` 3개 파일.
- Decided: **`.dockerignore`는 저장소 루트에 남깁니다.** 제외 목록은 Dockerfile이
  아니라 빌드 컨텍스트의 속성이고, Dockerfile 옆에 두는 `<이름>.dockerignore`는
  BuildKit 전용입니다. Docker 28.5.1에서 실측: `DOCKER_BUILDKIT=0`으로 빌드하면
  그 파일이 **무시되고 컨텍스트 루트의 `.env`가 경고 없이 이미지에 들어갔습니다**.
  파일 배치를 위해 조용한 비밀값 유출 경로를 만들 수는 없습니다. 근거를
  `.dockerignore`와 `deploy/Dockerfile` 주석, adr:
  docs/adr/0002-internal-test-deployment-on-ecs.md에 남겼습니다.
- Next: 변동 없음 — T-022(하네스 승격)가 여전히 iOS 테스트의 선행 조건입니다.

## 2026-07-26T18:48:54+0900 하네스 토큰 발급 API 구현·코덱스 2라운드

- Decided: 사용자 지적대로 T-022를 통째로 선행 과제로 두지 않고, **iOS 테스트를
  막는 유일한 조각인 토큰 발급 API만** 이번 변경에 포함했습니다. 나머지(배포 주입
  서명키)는 아래 근거로 이번 배포 모양에서는 불필요하다고 판단해 T-024로 좁혔습니다.
- Done: `POST /internal-test/v1/access-tokens` 구현 — 공유 키 게이트(상수 시간 비교,
  키 미설정 시 503 fail-closed), 설치 식별자 해시로 만든 가명 `sub`, `no-store`,
  발급 속도 상한(기본 30회/분, 초과 429), 토큰·키 비로그. 변경:
  `tests/manual/harness_server.py`, `deploy/ecs/task-definition.json`,
  `docs/runbooks/internal-test-deploy.md`, `tests/README.md`.
- Done: fixture 검증을 **파생 표를 만들기 전 원본 카탈로그**로 옮겼습니다. 파생
  표는 recipe id로 키를 잡아 중복을 조용히 덮어쓰기 때문입니다. 실측: 중복 ID·단계
  없음·재료 없음·레시피 0개 모두 기동 거부.
- Decided: `kid`를 공개 키 지문 전체로 바꿨습니다. 고정 kid는 하네스만 재시작하면
  AI 서버의 만료 없는 키 캐시가 죽은 키를 들고 있어 조용히 깨집니다. PyJWT 소스에서
  미지의 kid는 JWKS 재조회를 유발함을 확인하고 실측했습니다 — 하네스만 재시작 후
  새 토큰이 검증 통과(AI 서버 재시작 불필요). 이로써 ECS 제약도 사라져 T-024는
  "Task 2개 이상으로 늘릴 때만 필요"로 좁아졌습니다.
- Done: 이미지에서 실경로 검증 — 토큰 발급 → WS 핸드셰이크 101, 토큰 없으면 403,
  하네스 로그에 토큰·키 0건. `pytest` 213 passed, ruff·mypy·pre-commit 통과.
- Done: codex-review 2라운드. 1라운드 6건(medium 3·low 3) 전건 accepted —
  자기신고 sub 명시, 발급 속도 상한, fixture 검증 시점, kid 지문화, 런북 키 노출,
  T-022 참조. 2라운드에서 전건 확인, 추가 4건(medium 1·low 3) 반영 — README 갱신
  규칙 자기모순, rate limit 범위 검증, ADR 서술 정정, kid 지문 길이. reject 없음.
- Next: 커밋·푸시 후 PR 본문 갱신. 첫 배포 전 T-023 fixture 대조.

## 2026-07-27T11:54:33+0900 서울 리전 실배포 완료·엔드투엔드 확인

- Done: ap-northeast-2에 배포하고 카나리로 전 구간을 확인했습니다. 토큰 발급 →
  WebSocket 101 → `session.attached` → **`assistant.ready`** → `assistant.closed`.
  `assistant.ready` 도달이 Gemini Live 연결과 API 키 유효성을 증명합니다 —
  `/readyz`로는 확인되지 않는 부분입니다. 실제 음성 왕복만 미검증(마이크 필요).
- Done: 만든 자원 — VPC(`10.0.0.0/16`, 퍼블릭 서브넷 2 AZ, IGW), 보안그룹 2개,
  ALB(idle 300초) + 대상그룹 2개 + 경로 규칙, ECR, 로그그룹, ECS 클러스터·서비스.
  태스크 정의 개정 2, 두 컨테이너 모두 healthy.
- Decided: 계정이 Innovation Sandbox(ISB-77)라 서울에 기본 VPC가 없어 직접
  생성했습니다. 대여 기간이 만료되면 자원이 회수될 수 있어 장기 운영 불가.
- Decided: 사용자 결정으로 Secrets Manager 대신 태스크 정의 환경변수에 값을
  직접 넣었습니다(짧은 테스트 한정). 그 결과 실행 역할은 콘솔이 자동 생성한
  `ecsTaskExecutionRole`로 충분해졌습니다. adr: 0002의 "deployment-managed secret
  injection"과 어긋나는 지점이므로, 기간이 늘거나 재배포하면 되돌려야 합니다.
- Decided: ALB 인바운드를 `0.0.0.0/0`으로 열었습니다(사용자 결정 2026-07-27) —
  테스터 IP 등록 부담과 ALB DNS 비공개·예산 상한을 근거로. 그래서 실질 관문은
  공유 테스트 키 하나이며, 키 유출이 곧 모델 비용 노출입니다.
- Blocked: 콘솔 서비스 생성 마법사는 로드밸런서에 컨테이너를 하나만 연결할 수
  있어, 서비스는 CLI `create-service --load-balancers` 2개로 만들었습니다.
- Next: iOS 실기기 음성 왕복 검증. 첫 테스트 전 T-023(fixture 대조).
  테스트 미사용 시 `--desired-count 0`.

## 2026-07-27T16:14:35+0900 실배포 자원 목록과 인수인계 상태

- Done: 서울(ap-northeast-2) 계정 348425780075(ISB-77)에 배포된 자원입니다.
  재개하거나 정리하려면 이 목록이 출발점입니다.
  · VPC `vpc-0475abc97aae2577b` (10.0.0.0/16)
  · 서브넷 `subnet-0d801ee1e6201088e`(2a) · `subnet-0b6fe9275132f631d`(2b), 둘 다 퍼블릭
  · IGW `igw-0722b3d27a2c5980f`
  · 보안그룹 alb `sg-078866800feffc46f` / task `sg-02d05c1aaf67e7870`
  · ALB `naembii-ai-internal-test-1695915456.ap-northeast-2.elb.amazonaws.com` (idle 300s)
  · 대상그룹 `-ai`(8000, /readyz) · `-harness`(8800, /healthz)
  · ECR `348425780075.dkr.ecr.ap-northeast-2.amazonaws.com/naembii-ai-internal-test`
  · 태스크 정의 `naembii-ai-internal-test:2` (이미지 태그 `b3b656e`)
  · 로그그룹 `/ecs/naembii-ai-internal-test` (보존 7일)
- Done: 합성 음성(macOS `say` → 16kHz PCM)으로 실제 왕복을 3회 검증했습니다.
  전사 "지금 몇 단계야?" 정확, 응답 "지금 1단계, 파기름 내기 중이에요." 계열로
  매번 한 문장. 순두부찌개 1단계 내용을 정확히 말해 bootstrap→프롬프트 경로가,
  `current_step_index: 0` → "1단계" 변환이 확인됐습니다. 24kHz 응답 오디오 2.4~3.1초
  수신. 프롬프트 변경(물어본 것만 짧게)이 실제 응답에서 관측됩니다.
- Done: iOS 인수인계 문서를 사용자에게 전달했습니다(접속 주소·토큰 절차·
  cookingSessionId 8종·오디오 규격·ATS 예외·종료 코드 표). 테스트 키는 문서에
  넣지 않고 사설 채널로 별도 전달하기로 했습니다.
- Blocked: 실기기 마이크 캡처만 미검증입니다. 서버 경로는 전부 확인됐습니다.
- Next: T-023 fixture 대조 후 iOS 실기기 테스트. 미사용 시 desiredCount 0.
