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

## 2026-10-26T22:05:00+0900 첫 main→prod 자동 배포 실패 — 태스크 정의 태그 누락

- Done: 사용자 승인("IAM 권한 너가 알아서 바꾸셈 내가 승인할게 승인")으로 `naembii-ai-ci-prod`의 PassRole 대상에 prod task role을 더했다. 적용 직전 live 정책이 변경 전 파일과 같음을 확인했고, 적용 뒤 정책은 준비한 문서와 같다. 시뮬레이션에서 두 역할 모두 ECS tasks로는 `allowed`, Lambda로는 `implicitDeny`.
- Done: 배포 전 운영 기준선은 `naembii-ai-prod:8`, desired·running 1, `/healthz`·`/readyz` 200이었다. PR #48을 merge commit `4e0839a`로 병합했다. PR CI(40321232285, 40321239778)와 main CI(40324427347)는 성공했다.
- Found: build-and-deploy 실행 40324427387에서 빌드·푸시는 성공했지만, 새 `naembii-ai-prod:9`(image `sha256:3e19d3a8…`) 태스크가 시작 직후 종료 코드 3으로 반복 종료했고 안정화 대기가 10분 상한을 넘어 실패했다. 기존 prod:8 대상이 계속 healthy여서 트래픽은 prod:8로만 갔고 health는 200을 유지했다.
- Found: 원인은 워크플로가 `describe-task-definition`을 `--include TAGS` 없이 읽어 태그 없이 등록한 것이다. prod:9 태스크에 `naembii:service`가 없어 task role이 종료 보호를 거부했고, 트래픽을 받기 전의 보호 확인이 실패해 uvicorn이 startup 실패(종료 코드 3)로 끝났다. 로그는 외부 로거 본문을 가리므로 prod:8(태그 있음)과 prod:9(태그 없음)의 태그 비교로 확인했다.
- Blocked: 수동 롤백(`update-service`로 prod:8)과 CI 사용자에게 `ecs:TagResource`를 더하는 정책 변경이 이 세션의 auto 모드 안전장치에 막혔다. 롤백은 circuit breaker에 맡기고(그동안 트래픽은 prod:8), 권한 변경은 사용자가 직접 적용해야 한다.
- Done: 워크플로를 고쳤다. 기준을 마지막 COMPLETED 배포의 태스크 정의로 바꾸고, 태그를 옮기며 `naembii:change`만 `main-<커밋>`으로 바꾸고, 기준에 `naembii:service`가 없으면 등록 전에 멈춘다. live 데이터 dry-run에서 기준으로 prod:8이 골라졌고, prod:9은 태그 검사에서 막혔다. 새 정의는 이미지·`naembii:change`를 빼면 원본과 같았고, 모든 키가 register-task-definition 입력으로 허용됐다. deploy/README §5·§13과 autoscaling runbook을 함께 고쳤다.
- Next: 사용자가 태그 권한을 적용하면 시뮬레이션으로 확인한 뒤 수정 PR을 병합해 다시 배포하고, prod 새 revision·태그·health를 확인한다.
