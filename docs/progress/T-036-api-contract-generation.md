# T-036 코드 기반 API 명세 생성·공개

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-27T21:03:47+0900 코드→AsyncAPI 생성과 HTTP 문서 접근 정책 구현

- Decided: 공개 WebSocket 계약은 Pydantic `ClientTextEvent`·`ServerTextEvent`
  union, 경로·PCM·close code 코드 상수가 소유하고, 생성된 AsyncAPI 3.1.0 YAML을
  GitHub `main`에서 공개한다. 이벤트 추가·삭제는 방향별 union에 사람이 명시적으로
  등록하며 payload schema는 코드에서 자동 생성한다.
- Decided: 과거 SwaggerHub 등록은 무료 플랜 종료 후 접근할 수 없어 폐기한다.
  앞으로 SwaggerHub와 SwaggerHub MCP를 계약 조회·편집·게시 경로로 사용하지 않는다.
  팀 공유용 안정 링크는
  `https://github.com/Dessert-over-Debugging/naembii-ai/blob/main/docs/specs/cooking-assistant-websocket-v1.asyncapi.yaml`이다.
- Done: `scripts/generate_cooking_assistant_asyncapi.py`와 생성 산출물
  `docs/specs/cooking-assistant-websocket-v1.asyncapi.yaml` 추가 — 5개 client text
  event, 10개 server text event, 양방향 raw PCM, bearer JWT, dev·prod server,
  `/v1/ai/realtime`, close code와 핵심 runtime 의미를 현재 코드에서 조합한다.
- Done: pre-commit은 관련 코드 변경 시 YAML을 다시 만들되 staging은 사람에게
  남기고, CI는 `--check` drift 검사와 Node 24의 공식 AsyncAPI CLI 6.0.2 규격
  검증을 실행하도록 연결했다. 별도 외부 게시 workflow와 자격증명은 추가하지 않았다.
- Done: production에서 FastAPI `/docs`·`/redoc`·`/openapi.json`만 404로 닫고,
  local·test·development·staging 문서와 모든 환경의 `/healthz`·`/readyz`·WebSocket
  route는 유지했다.
- Done: 계약 정본, 변경 절차, CI, 버전, 공개 링크와 접근 정책을
  `docs/contracts/cooking-assistant-websocket-v1.md`,
  `docs/runbooks/api-contract-maintenance.md`, root·module·test 가이드에 동기화했다.
- Verified: `uv run python scripts/generate_cooking_assistant_asyncapi.py --check` →
  artifact current; `npx --yes @asyncapi/cli@6.0.2 validate ... --fail-severity error` →
  valid, governance issue 없음; `uv run pre-commit run --all-files` → 생성 hook 포함
  13개 hook 통과; `uv run mypy src` → 41 source files, no issues;
  `uv run pytest` → 414 passed, dependency deprecation warning 5건.
- Next: 변경 검토 후 commit·dev 대상 PR에서 깨끗한 GitHub Actions CI를 확인한다.
  production 문서 비활성화의 실제 반영은 승인된 production 승격 뒤 확인하며,
  생성 AsyncAPI의 GitHub `main` 링크를 클라이언트 팀에 공유한다.

## 2026-08-27T21:12:33+0900 사용자 리뷰 승인·PR 준비

- Decided: 사용자가 변경 파일과 핵심 리뷰 지점을 확인한 뒤 문서 정리와 commit,
  push, `dev` 대상 PR 생성을 승인했다.
- Verified: `git diff --check` 통과, 같은 head branch의 기존 PR 없음, 연결된
  GitHub #33은 OPEN 상태임을 확인했다.
- Next: 구현 변경을 commit·push하고 `dev` 대상 PR을 만든 뒤, PR 링크와 GitHub
  issue의 낡은 SwaggerHub 기준을 현재 저장소 생성 계약으로 동기화한다.

## 2026-08-27T21:14:23+0900 구현 commit·push와 dev 대상 PR 생성

- Done: 구현·계약·테스트·task/progress를 commit `e566b33`으로 묶어
  `feat/swagger-api-spec-alignment`에 push하고 [PR #39](https://github.com/Dessert-over-Debugging/naembii-ai/pull/39)를
  `dev` 대상으로 생성했다. 브랜치 생성 전 사용자 지시에 따라 최신 `main`을 로컬
  `dev`에 fast-forward했으므로, PR에는 `origin/dev`에 아직 없던 완료된 T-044
  변경 동기화 규칙도 함께 들어간다.
- Done: GitHub #33 본문을 저장소 생성 AsyncAPI 정본, SwaggerHub·SwaggerHub MCP
  영구 미사용, production HTTP 문서 비활성화, 검증 결과와 남은 완료 조건으로
  갱신했다. PR은 미해결 issue를 자동 종료하지 않도록 `Relates to #33`으로 연결했다.
- Verified: commit hook의 생성·형식·보안 hook 통과, push hook의 mypy·pytest 통과,
  원격 branch tracking 설정과 PR base/head(`dev` ← `feat/swagger-api-spec-alignment`)
  확인.
- Next: PR #39의 깨끗한 GitHub Actions CI를 확인하고 리뷰 결과를 반영한다.

## 2026-08-27T21:18:17+0900 PR clean-runner CI 통과

- Verified: PR #39의 GitHub Actions CI run
  [33070988288](https://github.com/Dessert-over-Debugging/naembii-ai/actions/runs/33070988288)
  `verify`가 2분 20초에 성공 — clean runner에서 locked sync, 13개 pre-commit hook,
  AsyncAPI artifact drift, Node 24·CLI 6.0.2 규격 검증, mypy, 414 tests가 모두
  통과했다.
- Next: PR 리뷰 결과를 반영하고 `dev` merge 후, 후속 `main` 반영과 승인된
  production 승격에서 공개 링크·HTTP 문서 접근 정책을 확인한다.
