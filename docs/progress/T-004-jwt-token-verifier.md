# T-004 JWT Access Token 검증 어댑터

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-23T22:51:57+0900 JWT 검증 어댑터 구현 완료

- Done: JwtAccessTokenVerifier + JwksSigningKeyResolver(PyJWT PyJWKClient, 키 캐싱, 타임아웃, to_thread로
  이벤트 루프 비차단). 서명·알고리즘 allowlist·issuer·audience·exp·sub·토큰 종류 claim 검증, 모든 실패는
  토큰을 노출하지 않는 TokenVerificationError. AuthSettings에 token_type_claim("token_type")·
  jwks_fetch_timeout_seconds(5.0) 추가. HS256 공개키 혼동 공격 거부, 토큰 누출 가드, 스레드 격리 포함
  테스트 14건. changed: src/naembii_ai/modules/cooking_assistant/adapters/, src/naembii_ai/config.py,
  tests/. 검증: ruff/mypy(27 files)/`uv run pytest -q` 41 passed.
- Decided: Codex(gpt-5.6-sol, xhigh) 초안 → Claude 검토 방식 유지, 이번 라운드는 수정 없이 수용.
  JWKS 조회 장애도 TokenVerificationError(1008 종료)로 수렴 — fail-closed 단순화, 운영에서 1011 구분이
  필요해지면 재검토. 토큰 종류 claim 이름은 백엔드 합의 전 open question
  (docs/contracts/backend-internal-api.md 참조).
- Next: T-005 Backend bootstrap HTTP 클라이언트 어댑터.
