# Tasks

작업 상태의 단일 진실 공급원. 상태 변경은 이 파일에서만 한다.
실행 이력과 증거는 docs/progress/T-NNN-*.md, 결정 기록은 docs/adr/.

## Now

## Next
- [ ] T-011 구조화 로깅 인프라 — core structlog 셋업(JSON stdout·레벨 설정 연동·redaction 프로세서), 연결 스코프 문맥 바인딩(bind/contextvars)으로 수명주기 `_log` 반복 제거, `_CloseConnection`의 진단 메시지를 redaction 후 로그에 포함. FastAPI+structlog 표준 구성 관례 준수
- [ ] T-012 에이전트 프롬프트 평가 시나리오 구축(정상·모호·위험 요청, 레시피 텍스트 주입 시도, 도구 실패·클라이언트 명령 실패) — 사용자 결정(2026-07-25)으로 T-008 선행 조건 해제, 사용자가 별도 평가 파이프라인 구축 예정

## Later

- [ ] T-015 barge-in 마무리와 ready 시점 보강 — ① 중단 시 runtime 송신 큐의 옛 턴 binary 선별 폐기(계약 "대기 중인 audio 폐기" 완전 이행), ② 웹 하네스에 재생 중단·버퍼 폐기 레퍼런스 구현(클라이언트 팀 전달용), ③ assistant.ready와 Gemini setupComplete 정렬, ④ 실모델 끼어들기 시나리오 검증 — 중단 엔진(감지·폐기 규칙·이벤트)은 T-008에 포함됨
- [ ] T-016 ADK 입력 오디오 캐시 메모리 성장 대응 — ADK 2.5.0이 입력 오디오를 세션 내내 무제한 리스트에 캐시함(base_llm_flow.py:808, 코덱스 F-002 검증). SDK 업그레이드 추적 또는 live 연결 주기적 갱신 정책으로 세션 메모리 상한 확보
- [ ] T-009 UI 툴 호출 브리지 — ADK 등록 함수가 클라이언트 실행을 대기하는 비동기 브리지(tool.call 발급→tool.result 회신을 command_id로 상관, 대기 타임아웃, 실패 전파, 모델 인자 불신 검증, client_context 갱신). 도구 실행 주체는 클라이언트이므로 단순 함수 등록으로 끝나지 않음
- [ ] T-010 종료 경로 완성(assistant.close·SIGTERM drain)

## Done

- [x] T-008 음성 인터랙션 루프 — 오디오 왕복·활동 신호·턴 이벤트·interaction_id·최소 barge-in, 코덱스 4라운드 수렴 — 2026-07-25
- [x] T-014 웹 로컬 테스트 하네스(스텁 서버+프록시+브라우저 페이지, 프록시 경유 assistant.ready 실검증) — 2026-07-25
- [x] T-013 실시간 전사 이벤트 — Swagger 1.1.0 additive 등록·서버 전사 파이프라인 구현 — 2026-07-24
- [x] T-007 ADK run_live 어댑터·시스템 프롬프트 조립·프로덕션 엔트리포인트 main.py — 2026-07-24
- [x] T-006 SessionRuntime 연결별 bounded 큐·backpressure·태스크 소유권 — 2026-07-23
- [x] T-005 Backend bootstrap 내부 API 클라이언트 어댑터(POST /internal/v1/ai-sessions/bootstrap) — 2026-07-23
- [x] T-004 JWT Access Token 검증 어댑터(JWKS·알고리즘 allowlist·issuer/audience/만료) — 2026-07-23
- [x] T-003 연결 수명주기 유스케이스와 앱 조립(ConnectionHandler 구현·composition root·헬스체크) — 2026-07-23
- [x] T-001 WebSocket v1 쿠킹 어시스턴트 프로토콜 계약 정의 — 2026-07-23
- [x] T-002 에이전트 워크플로 스킬 4종(naembii-tasks/naembii-progress/naembii-docs/codex-review) 구축 — 2026-07-23
