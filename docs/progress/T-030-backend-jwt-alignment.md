# T-030 현행 Backend JWT 계약으로 AI 인증 최소 정렬

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-01T16:56:11+0900 HS256 로컬 검증 구현과 하네스·배포 전환

- Done: `AuthSettings`를 `jwt_secret`(NonEmptySecret) 하나로 교체하고
  `JwksSigningKeyResolver` 삭제, HS256 고정 로컬 검증으로 변경(`exp`·`sub`·
  `iat`·`role` 필수, `sub` UUID 검증, `GUEST|MEMBER`만 허용·`ADMIN` 거부).
  변경: src/naembii_ai/config.py, .../adapters/jwt_token_verifier.py,
  .../adapters/__init__.py, src/naembii_ai/main.py
- Done: 하네스를 Backend 모양 HS256 발급으로 전환(RSA·JWKS 제거,
  `HARNESS_JWT_SECRET` 주입, sub는 UUID 가명), 배포 task definition에
  `USER_JWT_SECRET_ARN` 하나를 두 컨테이너에 주입 — T-024 범위 함께 해소.
  변경: tests/manual/harness_server.py, deploy/ecs/task-definition.json
- Done: Backend 모양 검증 테스트 재작성(유효 MEMBER/GUEST·만료·다른 키·
  ADMIN 두 경로·알고리즘 혼동 RS256/none·claim 누락 4종·오형식 sub/iat·
  토큰 비노출) 및 설정·조립 테스트 갱신, 문서 4종 갱신
  (runbooks/local-run·internal-test-deploy, contracts/backend-internal-api,
  tests/README). `uv run pytest` → 356 passed; ruff·mypy·pre-commit 통과;
  하네스 발급 토큰이 실검증기를 통과하는 스모크와 task definition 렌더 확인.
- Decided: 허용 알고리즘을 설정이 아닌 어댑터 코드 불변식으로 고정 —
  Backend 계약이 HS256 하나라 값이 둘 이상일 수 없고, 설정으로 열어 두면
  잘못된 값이 조용한 오작동이 되기 때문. 계약 개정 시 코드로 변경.
- Decided: 하네스 서명 비밀의 로컬 기본값(`local-harness-jwt-secret-for-dev-only`)
  허용 — AI 서버는 기본값을 신뢰하지 않아 배포에서 주입 누락이 보이는 실패가
  되고, 로컬 첫 실행 절차를 그대로 유지하기 위함.
- Next: 코덱스 리뷰 라운드, 결과 반영 후 커밋

## 2026-08-01T17:25:47+0900 자체 리뷰·코덱스 리뷰 수렴

- Done: 멀티에이전트 자체 리뷰(보안·일관성·커버리지 3방향 + 반박 검증)
  확정 8건 전건 반영 — clock-skew leeway 도입, `jwt_secret` 32자 하한
  (Backend jjwt 256비트 하한과 동일), README·런북 잔존 JWKS 서술 제거,
  실검증기 배선 테스트를 서명된 ADMIN 토큰 거부로 교체, 계약 외 추가
  claim(aud 등) 무시 처리와 테스트, 수동 인코더 제거(부정확한 근거 주석).
- Done: 코덱스 리뷰 1라운드 4건(F-001 medium leeway 무상한 → 수용: le=300,
  F-002 low iat/exp 형 강제 → 기각: RFC 7519 NumericDate는 float 허용·신뢰된
  서명자만 생성 가능(코덱스 철회 동의), F-003 low 문서 불일치 → 수용:
  websocket-v1 갱신·ADR-0003 신설(ADR-0002 인증 부분 supersede),
  F-004 low crypto extra → 수용: PyJWT 런타임·cryptography dev 그룹 분리).
  검증 라운드에서 4건 확정, 추가 R-001(docs/README.md ADR 색인 누락) 반영.
- Done: `uv run pytest` → 362 passed; ruff format·check, mypy, pre-commit
  전부 통과; 하네스 발급 토큰 → 실검증기 스모크, task definition 렌더 확인.
- Next: 사용자 확인 후 커밋·PR(dev), SwaggerHub bearer-auth 설명 재확인
  (클라이언트 가시 계약은 무변경이라 수정 없이 확인만 필요할 것으로 판단)

## 2026-08-01T17:31:30+0900 완료 — Done 이동과 PR 준비

- Done: docs/tasks.md에서 T-030·T-024를 Done으로 이동(T-024는 이 작업에
  흡수되어 해소, 별도 완료 기록: docs/progress/T-024-harness-key-deployment-injection.md).
  최종 검증: 362 passed, ruff format·check, mypy, pre-commit 전부 통과.
- Next: feat/backend-jwt-alignment → dev PR 생성

## 2026-08-01T17:35:35+0900 배포 비밀 저장소를 Parameter Store로 변경

- Decided: 배포 비밀 주입을 Secrets Manager 대신 SSM Parameter Store
  (SecureString, 기본 aws/ssm 키)로 — 사용자 결정(2026-08-01). 근거: 표준
  파라미터는 무료이고 이 배포에 로테이션 기능이 불필요. ECS `valueFrom`
  주입 방식은 동일해 task definition 템플릿은 무변경, IAM은
  `ssm:GetParameters`로 교체. adr: docs/adr/0003-hs256-local-token-verification.md
- Done: 런북(internal-test-deploy) 절차 전체 교체, ADR-0003 문구 갱신,
  하네스 주석은 저장소 중립 표현으로 변경. PR #18에 포함.
