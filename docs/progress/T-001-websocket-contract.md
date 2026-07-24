# T-001 WebSocket v1 쿠킹 어시스턴트 프로토콜 계약 정의

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-23T22:26:22+0900 계약 정의 완료 및 dev 통합

- Done: WebSocket v1 공개 계약 정의 완료. SwaggerHub `asm-308/naembii-cooking-assistant-realtime` 1.0.0(AsyncAPI)과
  `asm-308/naembii-cooking-assistant-rest` 1.0.0(OpenAPI)에 등록, 시퀀스·barge-in 의미는
  docs/contracts/cooking-assistant-websocket-v1.md에 문서화. 코드는 v1 프로토콜 Pydantic 모델·codec·얇은
  WebSocket transport(`src/naembii_ai/modules/cooking_assistant/api/v1/`)와 typed settings(`src/naembii_ai/config.py`).
  검증: `uv run ruff format --check .` / `uv run ruff check .` / `uv run mypy src`(18 files 통과) /
  `uv run pytest -q`(10 passed). `feat/websocket-contract`을 dev에 fast-forward 머지(6cafd3d).
- Decided: 오류 이벤트·재연결·heartbeat는 Phase 1 계약에서 의도적으로 제외 — 명세 description에 명시,
  인증 실패·타임아웃 시 WS close code 정책은 open question으로 후속 태스크(T-003)에서 문서화.
- Next: T-003 연결 수명주기 유스케이스 구현(브랜치 feat/connection-lifecycle)에서 `ConnectionHandler` 실물 구현 시작.
