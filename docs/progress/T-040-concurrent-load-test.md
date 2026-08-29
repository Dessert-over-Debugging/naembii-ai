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
