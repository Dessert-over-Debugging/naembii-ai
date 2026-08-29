# T-040 동시 사용자 스트레스 테스트

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-29T14:42:00+0900 외부 dev E2E 단계 부하 실행기 구현

- Done: `tests/manual/cooking_assistant_load.py`에 실행 가능한 `uv` shebang 기반
  수동 부하 러너를 추가했다. YAML 설정의 `1→5→10→20→30` 단계마다 dev
  Backend 공개 API로 서로 다른 게스트와 소유권이 있는 요리 세션을 만들고,
  첫 게스트의 인증 토큰으로 레시피 목록을 한 번 조회해 사용자마다 무작위
  레시피를 배정한 뒤 외부 WSS에 독립 연결한다. `session.attach`부터
  `assistant.ready`, 선택 음성 전송, `tool.call` 성공 read-back, 정상 종료와
  cooking session 완료까지 수행한다.
- Done: 연결·준비·첫 음성 지연의 p50/p95/p99, 이벤트 수, binary 수신량,
  close/error code를 JSON으로 남기되 Access/Refresh Token, 사용자·요리 세션 ID,
  전사와 원본 오디오는 기록하지 않는다. dev DB 쓰기 명시 확인과 dev/test/local
  외 대상 기본 거부를 넣었다.
- Done: `tests/manual/cooking_assistant_load.yaml`을 기본 설정으로 두어
  `./tests/manual/cooking_assistant_load.py` 한 줄로 실행할 수 있게 했다. 개인 M4A
  5개는 `tests/manual/fixtures/private/`로 옮겨 Git에서 제외하고, 실행 시 macOS
  `afconvert` 또는 `ffmpeg`로 16kHz mono PCM_S16LE로 변환해 단계마다 순환한다.
  원본 음성은 저장소 이력과 결과 파일에 들어가지 않는다.
- Validated: `uv run ruff format --check tests/manual/cooking_assistant_load.py`,
  `uv run ruff check tests/manual/cooking_assistant_load.py`,
  `uv run mypy tests/manual/cooking_assistant_load.py`,
  `uv run python -m py_compile tests/manual/cooking_assistant_load.py`, 실행 파일
  `--help`, YAML 로드와 M4A 5개 변환(PCM 62,806~84,650 bytes), 변경 파일 대상
  `uv run pre-commit run --files ...` 통과. 실제 Backend·AI·Gemini 부하는 사용자
  지시 전이라 실행하지 않았다.
- Decided: 이번 변경은 부하 발생 도구의 준비만 완료했으므로 T-040과 issue #38은
  열린 상태로 유지한다. 게스트·동의·refresh hash는 Backend에 남고 공개 삭제
  API가 없으며, 스크립트는 제품 cooking session만 완료한다. 개인 음성 자산은
  로컬 전용이고 커밋하지 않는다.
- Next: 최신 후보 digest를 dev에 배포한 뒤 공유 사용자 없는 시간대에 1명 smoke,
  오디오 없는 단계 부하, 오디오 포함 최악 조건을 순서대로 실행한다. CloudWatch의
  ECS CPU·메모리, ALB 연결, Task 재시작과 애플리케이션 오류를 함께 기록하고,
  느린 consumer·강제 disconnect·barge-in·Provider 실패 및 종료 후 슬롯 재사용
  검증을 추가한 뒤 Task당 안전 동시 연결 수와 Auto Scaling 후속 범위를 결정한다.

## 2026-08-29T14:49:32+0900 커밋 전 전체 검증 완료

- Validated: `uv run pre-commit run --all-files` 전체 훅 통과,
  `uv run pytest` 425 passed(기존 의존성 경고 5건),
  `uv run mypy src tests/manual/cooking_assistant_load.py` 42개 파일 통과,
  `uv run python -m py_compile tests/manual/cooking_assistant_load.py` 통과.
  기본 YAML을 외부 요청 없이 로드해 `stages=(1,5,10,20,30)`, 인증된 첫 페이지
  무작위 레시피 선택 seed, 로컬 M4A 5개 PCM 변환을 다시 확인했다.
- Decided: 이 검증은 실행기 자체와 기존 회귀 suite의 정적·결정적 게이트이며 실제
  dev Backend 쓰기, AI WebSocket, Gemini 호출은 포함하지 않는다. 실제 부하 결과가
  없으므로 T-040 완료 조건과 issue #38은 계속 열린 상태다.

## 2026-08-29T15:21:58+0900 dev 배포·실부하 1차 실행 — 10명 통과, 20명 전 중단

- Done: PR #42를 main에 병합한 workflow `33237203032`가 이미지 빌드 2분 33초,
  dev 롤아웃 2분 59초로 성공했다. `naembii-ai-dev:10` Task 1개(1 vCPU/2GiB),
  health/readiness 정상, Auto Scaling 없음 상태에서 외부 노트북 부하를 실행했다.
- Done: 1명 smoke에서 Backend 준비 120.819ms, WSS handshake 46.324ms,
  `session.attached` 100.889ms, `assistant.ready` 733.281ms, 발화 종료→첫 음성
  1,569.597ms, binary 12프레임/89,790bytes, 정상 close 1000과 cooking session
  완료를 확인했다. 같은 구간 ECS CPU 최대 약 3%, 메모리 최대 약 6.1%, ALB
  거절 0, 애플리케이션 오류 0이었다.
- Found: 5분 idle 유지 시 첫 연결의 Gemini stream이 약 2분 38초 뒤
  `google.genai.errors.APIError` → `AGENT_STREAM_FAILED`/`AGENT_SESSION_FAILED`로
  종료됐다. 신규 4명 Backend session start를 동시 실행하자 3건이 HTTP 500이었고,
  `/ecs/naembii-be-dev` 예외 집계는 `MySQLTransactionRollbackException` →
  `CannotAcquireLockException` 3건이었다. 서로 다른 신규 사용자도 기존 ACTIVE를
  찾는 `PESSIMISTIC_WRITE` 조회가 빈 범위/gap lock에서 경합하는 것으로 추론한다.
- Done: 원인 분리를 위해 Backend provisioning을 1개씩 순차화하고 단계당 60초,
  ramp 30초로 capacity ramp를 재실행했다. 1명·5명·10명은 ready/open 전원,
  실패 0으로 통과했다. 20명 ramp에서 최초 연결 하나가 시작 4분 12초 뒤 다시
  Provider `APIError`로 종료되어 음성 전송 대상이 19명으로 줄었고, 30명으로
  올리지 않고 중단했다.
- Observed: capacity ramp 전체 ECS CPU 최대 6.30%, 메모리 최대 8.64%, ALB
  ActiveConnectionCount 최대 43(양쪽 TCP 연결 포함), ALB 거절 0, Task 재시작 0.
  중단 뒤 ALB 활성 연결은 다음 1분에 baseline 2로 돌아왔고 health/readiness는
  유지됐다. 인프라 포화 증거는 없고 현재 확인된 정상 동시 처리량은 10명이며,
  20명은 Provider 실패 때문에 판정 불가다.
- Found: 운영자 Ctrl-C가 19개 클라이언트 소켓을 먼저 닫아 서버의
  `assistant.closed` 전송에 `RuntimeWriterError` 19건을 만들고 partial JSON 및
  Backend session 완료를 남기지 못했다. 실행기에 목표 연결 손실 자동 중단과
  SIGINT 흡수 후 정상 WebSocket 정리·session 완료·partial report 생성을 추가했다.
- Data: 진단과 두 실행으로 dev에 테스트 게스트 약 28건이 생성됐고, 중단 때문에
  제품 요리 세션 약 21건은 완료 호출 없이 남았다. 공개 삭제 API가 없으므로
  Backend 팀의 dev 정리 대상이다. 토큰·사용자 ID·세션 ID·전사·원본 음성은
  로컬 결과나 진행 기록에 저장하지 않았다.
- Next: Provider `APIError`의 안전한 상태 코드 관측을 보강하고 동일 연결의 조기
  종료가 preview Live API 제한·quota·ADK resumption 중 어디서 발생하는지 분리한다.
  Backend는 신규 사용자 동시 start lock 경합을 별도 수정해야 한다. 두 blocker가
  해소되기 전 20→30 재실행과 Auto Scaling 결정은 보류한다.

## 2026-08-29T15:23:15+0900 실부하 피드백 반영 후 회귀 검증

- Done: Backend가 recipe/session Long ID를 JSON 숫자 문자열로 내보내는 실제 계약을
  공통 양의 ID 파서에 반영했다. 목표 연결 손실을 음성 전송 전·hold 후 자동 감지해
  다음 단계로 올리지 않고, 운영자 SIGINT도 잡아 열린 WebSocket과 Backend session을
  정리한 뒤 partial report를 만들도록 수정했다. capacity 기본 설정은 Backend lock
  경합을 피하는 순차 provisioning과 60초 hold/30초 ramp로 확정했다.
- Validated: `uv run pre-commit run --all-files`, `uv run pytest` 425 passed(기존
  의존성 경고 5건), `uv run mypy src tests/manual/cooking_assistant_load.py` 42개
  파일, `uv run python -m py_compile tests/manual/cooking_assistant_load.py` 통과.

## 2026-08-29T16:24:20+0900 Provider API 오류 코드 안전 관측 hotfix

- Done: ADK가 최종적으로 다시 던진 `google.genai.errors.APIError`에 한해 숫자
  `code`를 `provider_error_code` 구조화 로그 필드로 남긴다. 예외 메시지, `status`,
  `details`, 응답 객체는 읽거나 기록하지 않고 기존 배포 환경의 예외 메시지 제거도
  유지한다.
- Validated: 해당 어댑터 회귀 테스트 61개, 전체 `uv run pytest` 426개(기존 의존성
  경고 5건), `uv run mypy src` 41개 파일, 변경 Python 파일의 Ruff format/check가
  통과했고 `uv run pre-commit run --all-files` 전체 훅도 통과했다. 회귀 테스트는
  가짜 409 응답의 숫자 코드만 남고 Provider 메시지와 요청 내용은 JSON 로그에
  포함되지 않음을 확인한다.
- Decided: 이번 hotfix는 로그 관측만 추가하며 Provider/ADK 재시도 조건, Client
  WebSocket 종료, 공개 계약을 바꾸지 않는다. 따라서 T-040과 issue #38은 열린
  상태로 유지하고, main dev 롤아웃 뒤 동일한 30명 장기 부하에서 실제 종료 코드를
  확인한 후 복구 정책을 결정한다.

## 2026-08-29T20:04:09+0900 장기 부하 1008 원인 분리와 periodic-audio 실행기 보강

- Done: 단계 유지 중 `audio_interval_seconds`마다 열린 사용자에게만 M4A 음성을
  반복 전송하고 사용자·회차별 fixture를 순환하도록 실행기를 보강했다. `0`은 기존
  동작처럼 단계 시작 음성만 보내므로 범용 capacity 기본값은 `1→5→10→20→30`,
  60초 hold, periodic 비활성으로 복원했다. 실제 interval은 안전한 결과 JSON에
  기록하고 반복 전송 실패도 사용자별 기계 오류 코드로만 남긴다.
- Observed: 30명·60초 단기 부하는 ready/open 30명, 실패 0, close 1000 전원으로
  통과했다(CPU 최대 19.06%, 메모리 최대 11.30%, ALB 거절·Task 재시작 0). 이후
  Task 11에서 30명·10분·60초 간격 동일 음성을 보내자 ready 30명 뒤 Provider
  `1008` 30건이 3분 33초~7분 45초에 발생해 Client `1011` 30건으로 끝났다. CPU
  최대 15.48%, 메모리 최대 10.84%, ALB 거절·Task 재시작 증거는 없었다.
- Observed: 같은 10분·60초 간격 음성을 1명에게만 보낸 대조군도 응답 4회와
  `tool.call` 2회 뒤 4분 4초에 Provider `1008` → Client `1011`로 종료됐다. 따라서
  ECS 포화나 동시 사용자 수는 이 종료의 필수 원인이 아니다. 음성 스트리밍과
  function calling 중 1008을 보고한 upstream
  `https://github.com/google/adk-python/issues/4679`과 유사하지만 인과는 미확정이다.
- Validated: 변경 Python 파일의 `uv run ruff format --check`, `uv run ruff check`,
  `uv run mypy`, `uv run python -m py_compile`과 실행 파일 `--help`가 통과했다. YAML을
  외부 요청 없이 로드해 stages `(1,5,10,20,30)`, hold 60초, interval 0초, 로컬
  M4A 5개와 범용 결과 경로를 확인했다. 이어서 `uv run pre-commit run --all-files`,
  `uv run pytest` 430 passed(기존 의존성 경고 5건),
  `uv run mypy src tests/manual/cooking_assistant_load.py` 42개 파일도 통과했다.
- Next: Gemini Developer API와 Vertex AI 경로 A/B 또는 tool.call 없는 음성 대조로
  1008 원인을 더 분리한다. issue #38은 열린 상태로 유지하며, 최신 결과는
  `https://github.com/Dessert-over-Debugging/naembii-ai/issues/38#issuecomment-5461242319`에
  동기화했다.

## 2026-08-29T20:06:48+0900 main hotfix를 dev에 역병합

- Done: `origin/main`의 Provider 숫자 오류 코드 hotfix를 dev에 병합하고,
  `docs/tasks.md`는 완료된 T-038을 Done에 유지하면서 최신 T-040 상태를 선택했다.
  T-040 progress는 dev 실부하·실행기 기록과 main hotfix 기록을 시간순으로 모두
  보존해 append-only 이력을 잃지 않았다.
- Validated: 통합 상태에서 `uv run pre-commit run --all-files`,
  `uv run pytest` 431 passed(기존 의존성 경고 5건),
  `uv run mypy src tests/manual/cooking_assistant_load.py` 42개 파일이 통과했다.
- Decided: 이 병합은 dev와 main의 hotfix 기준을 맞추기 위한 역병합이며, 사용자
  확인 전 PR #43을 main에 병합하거나 AWS 배포하지 않는다.
