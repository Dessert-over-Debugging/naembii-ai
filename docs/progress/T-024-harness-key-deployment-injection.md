# T-024 하네스 서명키를 배포 주입(Secrets Manager)으로 전환

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-01T17:30:00+0900 T-030에서 함께 해소되어 완료

- Done: T-030의 HS256 정렬로 하네스가 RSA 메모리 키 대신 배포가 주입하는
  `HARNESS_JWT_SECRET`으로 서명하고, AI 서버는 같은 값(`auth.jwt_secret`)으로
  로컬 검증한다. `deploy/ecs/task-definition.json`이 Secrets Manager 값
  하나(`USER_JWT_SECRET_ARN`)를 두 컨테이너에 주입 — Task가 둘 이상이어도
  서로의 토큰을 검증하고, 재시작해도 발급된 토큰이 만료 전까지 유효하다.
  변경 상세와 검증 증거: docs/progress/T-030-backend-jwt-alignment.md,
  adr: docs/adr/0003-hs256-local-token-verification.md
- Decided: 별도 작업 없이 T-030에 흡수 — 원래 범위(비대칭 키의 배포 주입)가
  계약 정렬로 대칭 키 공유로 바뀌면서 같은 변경 안에서 자연 해소되었기 때문.
