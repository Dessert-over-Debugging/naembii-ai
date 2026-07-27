# T-026 Langfuse 연결(전사·토큰 사용량 내보내기)

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-27T20:55+09:00 배선·안전장치·사용량 노출까지 완료, 기록 계층은 미완

- Done: 설정(`LangfuseSettings`)·클라이언트 수명주기(`core/langfuse.py`)·
  가명 식별자·`NO_CONTENT`·사용량 타입 노출까지 마쳤습니다. `./test` 246 passed,
  ruff·mypy 통과. 커밋 `730780d`, `9f2ed7a`.
- Decided: Langfuse 클라이언트가 전역 OTel provider를 소유하게 합니다. ADK의
  `google.adk.telemetry.tracer`가 import 시점에 ProxyTracer임을 실측 확인해
  (전역 provider도 ProxyTracerProvider), 기동 중 provider가 설치되면 ADK가
  이미 만드는 span이 그대로 흘러갑니다. 우리가 ADK를 다시 계측하지 않습니다.
- Decided: ADK에 넘기는 user/session ID를 HMAC 가명으로 바꿨습니다. 확인해
  보니 `NO_CONTENT`는 본문만 막고 식별자 속성은 막지 않아, 원본
  `cookingSessionId`와 `userId`가 자동 span에 실려 국외로 나갑니다.
  같은 세션을 하나로 묶는 성질은 가명으로도 유지됩니다.
- Decided: 콘텐츠 차단은 `TelemetryConfig(NO_CONTENT)` 한 겹만 둡니다(사용자
  결정). 근거는 우리가 고른 내용만 명시적으로 올리는 설계라는 점입니다.
  남은 위험은 두 가지로, 문서로만 남깁니다: ① Langfuse의
  `LANGFUSE_MEDIA_UPLOAD_ENABLED`가 기본 True라 콘텐츠에 base64 오디오가
  섞이면 업로드될 수 있음, ② `should_export_span`을 쓰지 않아 ADK 자동 span과
  그 속성은 그대로 나감.
- Decided: 토큰 값의 의미(누적/증분)를 어댑터에서 해석하지 않고 관측한 그대로
  `AgentTokenUsage`로 옮깁니다. 합산 규칙은 사용자 결정대로 "연결별 마지막
  값"이며, 실제 청구액 대조는 사용자가 직접 수행합니다.
- Blocked: 기록 계층이 남았습니다. `CookingAssistantTelemetry` 포트는 정의했지만
  구현(`adapters/langfuse_observability.py`)과 `connection_lifecycle` 배선이
  없어, **아직 Langfuse 화면에 전사도 토큰도 나타나지 않습니다.**
- Next: ① Langfuse 매핑 어댑터(session=가명 요리 세션, trace=연결,
  generation=발화) ② 수명주기에서 발화 열기/닫기·전사 누적(델타를 스스로
  이어붙여야 함 — `_forward_transcripts`가 중복 방지로 finished를 빈 문자열로
  보냄)·사용량 귀속 ③ 상한(전사 문자 수·스냅샷 개수·열린 발화 수)
  ④ 모듈 `AGENTS.md`의 "관측에 전사 남기지 않음" 조항 갱신과 ADR
  ⑤ codex-review 후 실배포 검증.

## 2026-07-27T22:10+09:00 기록 계층 설계를 코덱스 검증 — 계획의 실제 버그 3건 발견

- Done: 모듈 `AGENTS.md`에 대화 내용 기록 예외를 명시했습니다(전사·토큰은
  내보내고 오디오는 어떤 경로로도 내보내지 않음, kill switch, 레시피 제목·단계
  포함). 커밋 `95d3521`.
- Done: 구현 전 설계를 코덱스에 검증받았고, 그대로 만들었으면 잘못된 데이터를
  기록했을 문제 3건이 나왔습니다.
- Blocked: 아래를 반영한 뒤 구현해야 합니다. 지금 계획대로 짜면 안 됩니다.

  1. **텔레메트리 상태는 연결마다 새로 만들어야 합니다.**
     `ConnectionLifecycleHandler`는 `create_app`에서 한 번 만들어 모든 연결이
     공유하고(`api/app.py:75`), 연결별 상태는 `_ConnectionFlow`에 있습니다
     (`connection_lifecycle.py:194`). 포트 메서드에 연결 식별자가 없어서
     핸들러에 상태를 두면 동시 세션이 섞입니다. 팩토리를 주입해 flow마다
     하나씩 만들어야 합니다.
  2. **최종 전사가 항상 비어 있지 않습니다.** `adk_agent_session.py:753`은
     델타를 이미 보냈을 때만 `finished`를 빈 문자열로 바꿉니다. 델타 없이
     최종만 오는 경우에는 전문이 그대로 실립니다. "finished 텍스트는 무시"로
     짰으면 그 전사를 통째로 잃었습니다. 포트도 `finished`를 못 받는 형태라
     `record_transcript(transcript: AgentTranscript)`로 바꿔야 합니다.
  3. **완료가 중단으로 재분류되는 경로를 놓쳤습니다.**
     `connection_lifecycle.py:885`에서 이미 무효화된 턴에 완료 신호가 늦게
     오면 중단으로 마감합니다. `AgentTurnCompleted → "completed"` 단순 매핑은
     이 경우를 잘못 기록합니다(사용자 결정과 어긋남).

- Decided: 추가로 반영할 설계 수정입니다.
  · generation은 `AgentTurnStarted` 분기가 아니라 `_start_response`의
    `_open_interaction()` 직후에 엽니다(`:928`). 오디오만 온 방어 경로
    (`:836`)까지 한 곳에서 덮고, await 사이에 단계가 바뀌어 이름이 어긋나는
    것도 막습니다.
  · 발화 시작(`_begin_utterance`, `:723`)에 알림 한 줄이 필요합니다. 입력
    전사는 `AgentTurnStarted` 없이도 나올 수 있고, 끼어들기 시
    `invalidated_interaction_id`가 provider 신호보다 먼저 정해집니다.
    이 신호가 없으면 사용량 귀속이 추정에 그칩니다.
  · 사용량은 절대 합산하지 않고 최신 스냅샷으로 덮어씁니다. 상한을 넘으면
    오래된 것을 버리고 최신을 남깁니다(반대로 하면 "마지막 값이 총량"이라는
    결정이 깨집니다).
  · Langfuse 4.14는 `.end()` 이후 observation을 갱신할 수 없습니다. 늦게 온
    사용량을 받으려면 논리적으로만 닫고 SDK `.end(end_time=...)`는 축출·연결
    종료 시점으로 미뤄야 합니다.
  · `begin_connection`은 bootstrap 성공 직후(`_run_flow`, `:340`),
    `end_connection`은 출력 펌프 drain 이후 `_cleanup`의 안쪽 `finally`.
  · `end_connection(outcome: str)`은 `Literal` 집합으로 좁힙니다.
- Next: 위 반영해 `adapters/langfuse_observability.py` 구현 → 코덱스 리뷰 →
  키 받아 실제 Langfuse 화면 확인.
