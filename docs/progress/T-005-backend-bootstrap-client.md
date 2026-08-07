# T-005 Backend bootstrap 내부 API 클라이언트 어댑터

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-23T22:57:56+0900 bootstrap HTTP 클라이언트 구현 완료

- Done: BackendSessionBootstrap(SessionBootstrap 포트 구현, httpx AsyncClient, 설정 기반 connect/request
  타임아웃, camelCase 사설 wire 모델 → 도메인 매핑, 모든 실패를 credential 비노출 SessionBootstrapError로
  수렴, create()/aclose() 소유권 구분). 계약 문서 docs/contracts/backend-internal-api.md 신설(오류 코드
  매핑·서비스 자격 발급·토큰 claim 계약 open questions 포함), docs/README.md 색인 갱신. 테스트 7건
  (정확한 요청 계약, 옵션 필드, 비200, 타임아웃, 계약 위반 본문, 누출 가드, 클라이언트 정리).
  검증: ruff/mypy(28 files)/`uv run pytest -q` 50 passed.
- Decided: 자동 재시도는 이번 범위에서 의도적으로 제외 — attach 시간 예산을 포함한 재시도 운영 정책이
  정해진 뒤 적용(계약 문서에 idempotent 재시도 허용 근거 기록). Codex(xhigh) 초안 수정 없이 수용.
- Next: T-006 SessionRuntime 연결별 bounded 큐·backpressure·태스크 소유권.
