# Tasks

작업 상태의 단일 진실 공급원. 상태 변경은 이 파일에서만 한다.
실행 이력과 증거는 docs/progress/T-NNN-*.md, 결정 기록은 docs/adr/.

## Now

- [ ] T-009 UI 툴 호출 브리지 — ADK 등록 도구가 클라이언트 실행을 대기하는 동기(blocking) 브리지(tool.call 발급→tool.result 회신을 command_id로 상관, 결과·취소·타임아웃 3자 race, 끼어들기 시 대기 명령 취소와 미전송 tool.call 폐기, 모델 인자 불신 검증, client_context read-back, 프롬프트의 도구 사용 지침) — 평가 시나리오는 이 태스크 범위 밖이며 T-012가 생기기 전까지 미충족 상태로 남음 — owner: claude, branch: feat/client-tool-bridge, spec: docs/contracts/cooking-assistant-websocket-v1.md

## Next
- [ ] T-011 구조화 로깅 인프라 — core structlog 셋업(JSON stdout·레벨 설정 연동·redaction 프로세서), 연결 스코프 문맥 바인딩(bind/contextvars)으로 수명주기 `_log` 반복 제거, `_CloseConnection`의 진단 메시지를 redaction 후 로그에 포함. FastAPI+structlog 표준 구성 관례 준수
- [ ] T-019 발화마다 갱신되는 client_context를 모델 대화에 주입 — 현재는 attach 시점 스냅샷과 `tool.result`의 실행 후 상태(그 도구 결과에 실림)만 모델에 도달하고, `input_audio.started`가 보내는 최신 문맥은 저장만 됨(`ports.AgentSession`에 문맥 갱신 동작 없음). 계약은 각 interaction이 최신 문맥 기준이라고 적고 있어 도구를 쓰지 않는 대화에서 어긋남 (spec: docs/contracts/cooking-assistant-websocket-v1.md 270-274행, 코덱스 T-009 F-004)
- [ ] T-012 에이전트 프롬프트 평가 시나리오 구축(정상·모호·위험 요청, 레시피 텍스트 주입 시도, 도구 실패·클라이언트 명령 실패) — 사용자 결정(2026-07-25)으로 T-008 선행 조건 해제, 사용자가 별도 평가 파이프라인 구축 예정

## Later

- [ ] T-018 끼어들기 이후 "새 응답" 구분용 인과 표식 제안 — 클라이언트가 옛 응답 이벤트를 로컬 근거(id 집합·발화 종료 시점)로만 걸러내고 있어, 지연이 발화 길이를 넘으면 구분 불가. 응답 이벤트에 발화 세대를 싣거나 발화 경계 처리 확인 이벤트를 두는 안을 클라이언트·백엔드와 합의 후 계약 반영 (spec: docs/contracts/cooking-assistant-websocket-v1.md open questions)
- [ ] T-017 준비 단계 전체에서 종료 요청 관측 — T-015가 업스트림 대기 구간을 해결했지만 backend bootstrap 호출 구간(최대 request_timeout_seconds)은 여전히 `assistant.close`·연결 해제를 관측하지 못함. 같은 race 패턴을 bootstrap에도 적용할지 결정
- [ ] T-016 ADK 입력 오디오 캐시 메모리 성장 대응 — ADK 2.5.0이 입력 오디오를 세션 내내 무제한 리스트에 캐시함(base_llm_flow.py:808, 코덱스 F-002 검증). SDK 업그레이드 추적 또는 live 연결 주기적 갱신 정책으로 세션 메모리 상한 확보
- [ ] T-010 종료 경로 완성(assistant.close·SIGTERM drain)

## Done

- [x] T-015 barge-in 마무리와 ready 시점 보강(중단 응답의 대기 출력 선별 폐기, 하네스 재생 중단 레퍼런스, assistant.ready와 업스트림 준비 정렬, 실모델 검증) — 2026-07-25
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
