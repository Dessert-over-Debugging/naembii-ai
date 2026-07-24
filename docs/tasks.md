# Tasks

작업 상태의 단일 진실 공급원. 상태 변경은 이 파일에서만 한다.
실행 이력과 증거는 docs/progress/T-NNN-*.md, 결정 기록은 docs/adr/.

## Now

## Next
- [ ] T-011 구조화 로깅 인프라 — core structlog 셋업(JSON stdout·레벨 설정 연동·redaction 프로세서), 연결 스코프 문맥 바인딩(bind/contextvars)으로 수명주기 `_log` 반복 제거, `_CloseConnection`의 진단 메시지를 redaction 후 로그에 포함. FastAPI+structlog 표준 구성 관례 준수
- [ ] T-012 에이전트 프롬프트 평가 시나리오 구축(정상·모호·위험 요청, 레시피 텍스트 주입 시도, 도구 실패·클라이언트 명령 실패) — 프롬프트가 실제 모델 트래픽을 받는 T-008 착수 전 또는 동시 완료 필요(코덱스 2차 리뷰 F-003A 보류 조건)

## Later

- [ ] T-008 음성 인터랙션 루프와 barge-in(interaction_id 수명주기, assistant.ready와 Gemini setupComplete 시점 보강 — 계약 문서 open question 참조)
- [ ] T-013 실시간 전사 이벤트(사용자 발화·AI 응답 transcript를 웹에 라이브 표시) — Swagger additive 버전 등록·클라이언트 합의 선행, 구현은 T-008 이벤트 소비 루프에 브리지, blocked-by: T-008
- [ ] T-009 UI 툴 호출 브리지(tool.call/tool.result·client_context 갱신)
- [ ] T-010 종료 경로 완성(assistant.close·SIGTERM drain)

## Done

- [x] T-007 ADK run_live 어댑터·시스템 프롬프트 조립·프로덕션 엔트리포인트 main.py — 2026-07-24
- [x] T-006 SessionRuntime 연결별 bounded 큐·backpressure·태스크 소유권 — 2026-07-23
- [x] T-005 Backend bootstrap 내부 API 클라이언트 어댑터(POST /internal/v1/ai-sessions/bootstrap) — 2026-07-23
- [x] T-004 JWT Access Token 검증 어댑터(JWKS·알고리즘 allowlist·issuer/audience/만료) — 2026-07-23
- [x] T-003 연결 수명주기 유스케이스와 앱 조립(ConnectionHandler 구현·composition root·헬스체크) — 2026-07-23
- [x] T-001 WebSocket v1 쿠킹 어시스턴트 프로토콜 계약 정의 — 2026-07-23
- [x] T-002 에이전트 워크플로 스킬 4종(naembii-tasks/naembii-progress/naembii-docs/codex-review) 구축 — 2026-07-23
