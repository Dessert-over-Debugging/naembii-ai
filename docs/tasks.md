# Tasks

작업 상태의 단일 진실 공급원. 상태 변경은 이 파일에서만 한다.
실행 이력과 증거는 docs/progress/T-NNN-*.md, 결정 기록은 docs/adr/.

## Now

- [ ] T-003 연결 수명주기 유스케이스와 앱 조립(ConnectionHandler 구현·composition root·헬스체크) — owner: claude, branch: feat/connection-lifecycle, spec: docs/contracts/cooking-assistant-websocket-v1.md

## Next

- [ ] T-004 JWT Access Token 검증 어댑터(JWKS·알고리즘 allowlist·issuer/audience/만료)
- [ ] T-005 Backend bootstrap 내부 API 클라이언트 어댑터(POST /internal/v1/ai-sessions/bootstrap)
- [ ] T-006 SessionRuntime 연결별 bounded 큐·backpressure·태스크 소유권

## Later

- [ ] T-007 ADK run_live 어댑터(Gemini Live·RunConfig·AgentSettings 추가)
- [ ] T-008 음성 인터랙션 루프와 barge-in(interaction_id 수명주기)
- [ ] T-009 UI 툴 호출 브리지(tool.call/tool.result·client_context 갱신)
- [ ] T-010 종료 경로 완성(assistant.close·SIGTERM drain)

## Done

- [x] T-001 WebSocket v1 쿠킹 어시스턴트 프로토콜 계약 정의 — 2026-07-23
- [x] T-002 에이전트 워크플로 스킬 4종(naembii-tasks/naembii-progress/naembii-docs/codex-review) 구축 — 2026-07-23
