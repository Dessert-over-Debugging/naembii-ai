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
