# T-003 연결 수명주기 유스케이스와 앱 조립

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-23T22:44:39+0900 연결 수명주기·조립 구현 완료

- Done: ConnectionHandler 실구현(상태 머신 AWAITING_ATTACH→…→CLOSED, attach 타임아웃, 단일 cleanup 경로),
  포트 3종(AccessTokenVerifier/SessionBootstrap/AgentSessionFactory), ConnectionRegistry(프로세스·사용자별
  동시 연결 제한, close_all/drain), create_app(lifespan drain·/healthz·/readyz), 도메인 문맥 모델.
  changed: src/naembii_ai/modules/cooking_assistant/{domain,application}/, src/naembii_ai/api/app.py,
  api/v1/websocket.py(단절을 WebSocketDisconnect로 전달), api/v1/protocol/shared.py(step index 0-based 정합),
  docs/contracts/cooking-assistant-websocket-v1.md(상태 전이표·close code open question).
  검증: `uv run ruff format --check .`/`ruff check`/`mypy src`(25 files)/`pytest -q` 25 passed.
- Decided: 사용자 지시로 이번 라운드는 Codex(gpt-5.6-sol, effort xhigh)가 초안 구현, Claude가 판정·수정하는
  역할 교대 리뷰로 진행 — ADR-0001의 읽기 전용 리뷰 원칙은 별도 라운드 재개 전까지 이 구간에 한해 조정.
  교차 리뷰에서 수용한 수정 3건: v1 receive()의 disconnect를 RuntimeError 문자열 매칭 대신
  WebSocketDisconnect로 정식 전달, ClientContext.current_step_index ge=1→ge=0(7501538이 놓친 잔존 결함,
  회귀 테스트 추가), cleanup 재취소 시에도 레지스트리 슬롯 반환 보장(내부 try/finally).
- Decided: application이 v1 protocol 모델(순수 Pydantic)을 직접 사용 — v2 등장 시 edge 번역으로 이동.
  close code 매핑(1000/1008/1011/1013)은 서버 내부 정책, 계약 문서 Open questions에 기록.
- Next: T-004 JWT 검증 어댑터 구현(같은 브랜치), READY 루프의 input_audio/tool 이벤트는 T-008/T-009에서 처리.
