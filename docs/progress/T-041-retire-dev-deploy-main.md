# T-041 AI dev 환경 삭제와 main 머지 시 prod 자동 배포

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-10-26T16:58:09+0900 범위 변경과 저장소 준비

- Decided: 사용자가 2026-10-26에 AI dev 환경을 더는 쓰지 않으니 AWS에서 삭제하고, main 머지 시 바로 prod로 나가게 하거나 CD를 없애라고 했다. 기존 계획(dev 브랜치 → dev 서버 자동 배포, main → 검증 digest의 prod 자동 승격, issue #36)은 이 결정으로 대체된다.
- Decided: CD를 없애는 대신 main 머지 → 빌드 → prod 자동 배포를 택했다. 수동 배포만 남기면 main과 운영이 어긋난 채 남기 쉽고, 롤아웃 안전장치(실행 중 태스크 정의에서 이미지만 교체, circuit breaker 롤백, PRIMARY 확인, /healthz·/readyz)는 그대로 쓸 수 있기 때문이다. 빌드는 ECR 전용 사용자, 배포는 prod 전용 사용자로 나눈다. dev 실행 digest를 읽는 수동 승격 워크플로는 쓸 수 없어 없앤다.
- Done: build-and-deploy 워크플로의 배포 잡을 prod로 바꾸고, ADR-0009(ADR-0004 대체), README·autoscaling runbook·부하 테스트 설정 주석, AsyncAPI servers의 개발 서버 항목을 정리했다.
- Blocked: AWS CLI SSO 세션이 만료되어 dev 리소스 조회·삭제와 prod CI 사용자의 PassRole 범위 확인을 하지 못했다. 사용자 재로그인(`aws sso login`)이 필요하다.
- Next: 로그인 뒤 읽기 전용으로 dev 전용 리소스와 공유 리소스(같은 ALB를 prod가 씀)를 확인하고 dev 전용만 삭제한다. deploy/README 운영 기록을 갱신하고 커밋·push한다. GitHub issue #36의 범위 갱신 문구는 쓰기 승인 없이 수정하지 않는다.

## 2026-10-26T17:56:04+0900 dev 중지 확인과 배포 권한 공백

- Decided: 사용자가 AI dev를 지우지 않고 서비스를 desired 0으로 내렸다. 꺼 두면 비용이 거의 없으므로 남은 리소스는 지우지 않는다고 정했다. 우선순위는 AI 서버 기능 배포이고, 앱(iOS·Android) 구현은 나중에 한다.
- Validated: SSO 재로그인 뒤 읽기 전용 조회로 `naembii-ai-dev` ACTIVE·desired 0·running 0을 확인했다. 클러스터 `naembii-dev`와 SSM `/naembii/dev/jwt-secret`·`ai-service-credential`·`google-api-key`는 실행 중인 `naembii-be-dev`도 쓴다. 문서 표현을 '삭제'에서 '중지'로 고쳤다(ADR-0009, README, runbook, deploy/README §2·§5·§9·§13).
- Blocked: `naembii-ai-ci-prod` 정책의 `iam:PassRole` 대상에 `naembii-ai-prod-task-role`이 없어(정책 문서, 시뮬레이션 implicitDeny) main 자동 롤아웃이 태스크 정의 등록에서 실패한다. 추가하려던 `put-user-policy`는 이 세션의 auto 모드 안전장치가 막았으므로 사용자가 직접 적용해야 한다.
- Next: 사용자가 PassRole 정책을 적용하면 dev→main PR을 병합해 prod 자동 배포를 실행하고 결과를 기록한다.

## 2026-10-26T21:15:32+0900 PR CI 실패 수정 — AsyncAPI에 남은 dev 서버 참조

- Found: PR #48의 CI(b5c5b61, push run 40295834209, pull_request run 40295944651)가 공식 AsyncAPI CLI 검증에서 실패했다. servers에서 개발 서버를 지웠지만 채널의 servers 목록에 `#/servers/development` 참조가 남아 있었다(`invalid-ref`와 그 결과인 `asyncapi-document-resolved` 오류). 로컬 테스트는 생성 결과와 커밋된 명세가 같은지만 보고 공식 CLI는 CI에서만 돌아서 놓쳤다.
- Done: 생성기에서 그 참조를 지우고 명세를 다시 생성했다. 명세 안의 모든 `#/...` 참조가 실제 항목을 가리키는지 보는 계약 테스트를 추가했고, 고치기 전 명세에서는 `#/servers/development` 때문에 실패하는 것을 확인했다.
- Validated: `uv run pre-commit run --all-files` 통과, `uv run ruff format --check .`·`uv run ruff check .`·`uv run mypy src` 통과, `uv run pytest` 478 passed. 공식 CLI 검증은 push 뒤 CI 결과로 확인한다(이 기록을 쓸 때는 아직 확인 전).
- Next: CI 통과 확인. prod CI 사용자의 task role PassRole 적용 대기는 그대로다.
