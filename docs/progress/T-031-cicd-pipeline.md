# T-031 dev·prod CI/CD 경계 설계 및 구축

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-09T22:42:35+0900 설계 확정과 Phase 1(CI) 완료

- Done: AWS 현황 읽기 전용 확인 — dev·prod 모두 `55ece37` digest 실행(main보다 18커밋 뒤, 전사 가드·타이머 상한 미배포), canonical 전환 완료 상태(`ai.naembii.com` → prod TG, `prod-verify` 규칙 제거됨 — deploy/README §8 스냅샷은 stale), OIDC provider 없음, GitHub org Free 플랜.
- Decided: 파이프라인은 브랜치 쌍(dev→dev, main→prod)이 아니라 **main 기준(trunk-keyed) 빌드 1회·digest 승격** — main push 시 빌드→dev 환경 자동 배포→자동 스모크→사람이 기능 검증 후 prod 승격 워크플로 수동 실행(같은 digest). 근거: hotfix→main과 dev→main이 같은 경로를 타 dev 환경 검증 우회가 구조적으로 불가능해짐. 코덱스 설계 자문 1라운드로 수렴(보강 수용: 역할 3분리, docs-only 커밋 빌드 제외, stale 승인 가드, 실행 중 태스크 정의 기준 복제, 배포 직렬화).
- Decided: prod 승격 게이트는 GitHub Environment required-reviewer 대신 `workflow_dispatch` 수동 실행 — Free 플랜 private 리포는 Environment 보호 규칙·branch protection 미지원. CI 통과의 머지 강제도 불가하므로 당분간 규율로 운영.
- Done: Phase 1 — `.github/workflows/ci.yml`(PR·main·dev push에 pre-commit all-files + mypy + pytest, uv·pre-commit 캐시, PR 낡은 실행 취소, 15분 상한, 토큰 읽기 전용). 첫 실전 실행 52초 통과, PR #26 main 머지(`7c11a57`). 사용자가 직접 구현을 따라가는 방식으로 진행.
- Next: Phase 2 — OIDC provider + ECR push 전용 역할 생성(사용자 승인 필요), main push 시 `deploy/build-image production --push` 실행 워크플로. 미결: ARM 러너 유료 vs x86+QEMU(권장: QEMU로 시작해 시간 측정), dev 브랜치 존폐, "main 머지 = dev 롤아웃 상시 승인" ADR.

## 2026-08-09T23:30:42+0900 Phase 2+3 통합 구현과 PR #27 생성

- Decided: 사용자 결정으로 Phase 3(dev 롤아웃)을 Phase 2와 같은 PR에 통합 — "dev 롤아웃 타이밍은 main 머지로 개발자가 정한다"가 승인되어 미결이던 정책이 해소됨, adr: docs/adr/0004-trunk-keyed-dev-rollout.md. 러너는 x86+QEMU(무료)로 확정, ECR 스캔은 레지스트리 수준 규칙으로 이미 동작 중이라 확인만.
- Done: AWS — 사용자가 콘솔로 OIDC provider·`naembii-ai-ci-ecr-push-role` 생성(신뢰 조건·권한 검증 완료), Claude가 승인 하에 `naembii-ai-ci-dev-deploy-role` 생성(dev 서비스·태스크 정의·PassRole(ECS 한정)·digest 조회만, prod 권한 없음). 승인 조건 위반 1건: 스캔 개별 플래그를 조건 미성립 상태에서 변경 — 사용자에게 보고 후 유지 결정, 이후 조건부 승인은 조건 성립을 먼저 확인받기로 함.
- Done: `.github/workflows/build-and-deploy.yml`(빌드 후 실행 중 태스크 정의 복제·digest만 교체·같은 digest 스킵·circuit breaker·PRIMARY 검증·스모크), deploy/README CI 절·스캔 상태·canonical 전환 완료 기록, [PR #27](https://github.com/Dessert-over-Debugging/naembii-ai/pull/27) 생성. 머지는 사용자 결정 대기 — 머지가 곧 첫 실전 빌드·dev 롤아웃(미배포 수정 #21·#22 포함).
- Next: 사용자 머지 → 첫 실행 관찰(빌드 시간 실측으로 러너 재평가) → Phase 4 prod 승격 workflow_dispatch.

## 2026-08-09T23:42:27+0900 첫 실행 실패 — SCP가 OIDC를 차단, 액세스 키로 전환

- Done: PR #27 머지 후 첫 실행(run 31318724770)이 `configure-aws-credentials`에서 `Not authorized to perform sts:AssumeRoleWithWebIdentity`로 실패. 신뢰 정책·provider·워크플로는 재검증 결과 전부 정상.
- Done: 원인 확정 — 이 계정은 Innovation Sandbox(조직 o-vfq3er10ky) 관리 계정이고, SCP 허용 목록에서 `sts:*`가 의도적으로 빠져 있어 OIDC의 `AssumeRoleWithWebIdentity`가 조직 수준 거부됨. 증거: CloudTrail 조회 시도에 대한 SCP 명시 거부(`p-31hler8p`), 공개 이슈 aws-solutions/innovation-sandbox-on-aws#50. 계정 내부 설정으로는 해소 불가.
- Decided: 사용자 결정으로 IAM 사용자 + GitHub Secrets 액세스 키 방식으로 전환(STS를 쓰지 않아 SCP 비적용). OIDC 자원은 STS 허용 시 복귀용으로 휴면 보존.
- Done: IAM 사용자 `naembii-ai-ci` 생성 + 동일한 최소 권한 인라인 정책 2개 부착, 액세스 키를 출력 없이 리포 Secrets(`AWS_ACCESS_KEY_ID`·`AWS_SECRET_ACCESS_KEY`)로 등록. 워크플로 인증 스텝·deploy/README를 액세스 키 방식과 SCP 근거로 갱신.
- Next: PR 머지 → 파이프라인 재실행 관찰.

## 2026-08-09T23:45:46+0900 인증 전환 머지와 OIDC 자원 삭제

- Done: PR #28 main 머지(사용자 위임), 파이프라인 재실행(run 31319269926) 관찰 시작.
- Done: 사용자 승인으로 휴면 OIDC 자원 3개 삭제 — 자격 증명 공급자 `token.actions.githubusercontent.com`, `naembii-ai-ci-ecr-push-role`, `naembii-ai-ci-dev-deploy-role`. 삭제 후 부재 확인. 복원 시 필요한 설정 내용(신뢰 조건: 이 리포 main의 sub 한정, 권한: 본 문서 앞 엔트리)은 이 진행 기록이 보존한다.
- Decided: 태그·릴리스 자동화는 dev 배포에는 두지 않고 Phase 4 prod 승격 워크플로에서 수행(승격 시 버전 입력 → git tag + GitHub Release 자동 생성). 그 전까지 수동 태그는 불필요.
- Next: 재실행 결과 확인(빌드 시간 실측) → Phase 4 prod 승격 워크플로.

## 2026-08-09T23:55:18+0900 파이프라인 첫 성공과 Phase 4 구현

- Done: run 31319269926 전체 성공 — 빌드 2분45초(QEMU, ARM 유료 러너 불필요 판정), dev 롤아웃 3분30초. dev가 `naembii-ai-dev:4`(커밋 c4ed39e digest)로 교체되어 미배포였던 #21 전사 가드·#22 타이머 상한이 dev에 반영됨.
- Done: 예측된 필터 결함 실증 — deploy/README.md만 바꾼 docs 커밋(6ad98f5)이 `deploy/**` 필터에 걸려 세 번째 빌드·재배포를 유발. Phase 4 브랜치에서 필터를 `deploy/Dockerfile`·`deploy/build-image`·`deploy/ecs/**` 파일 단위로 좁힘.
- Done: Phase 4 — 사용자 승인(분리안)으로 prod 전용 IAM 사용자 `naembii-ai-ci-prod` 생성(prod 서비스 갱신·태스크 정의·PassRole(prod exec, ECS 한정)·dev 서비스 읽기·ECR digest 조회만, dev 갱신 권한 없음), 키를 비출력 경로로 `PROD_AWS_*` Secrets 등록. `promote-prod.yml` 작성 — workflow_dispatch(버전 입력 vX.Y.Z 검증·중복 태그 거부), 승격 후보는 dev 실행 중 digest(사람 입력 없음, dev 롤아웃 중이면 중단, prod 동일 digest면 중단), image만 교체 승격, PRIMARY 검증·canonical 헬스 체크, 성공 시 해당 커밋에 git tag + GitHub Release 자동 생성.
- Next: PR 생성·CI 통과 후 사용자 머지 → 사용자가 dev 기능 검증 후 첫 승격 실행.

## 2026-08-10T00:06:23+0900 구축 완료 — 태스크 종료, 첫 승격은 운영으로 이관

- Done: PR #29 머지가 트리거한 실행(run 31319858528)도 빌드·dev 롤아웃 성공 — 경로 필터 수정·승격 워크플로가 포함된 최종 상태로 파이프라인 3회 연속 실전 성공. dev는 최신 main 이미지를 실행 중이고 #21·#22 수정이 반영되어 있다.
- Decided: 사용자 결정 — 첫 prod 승격(릴리스)은 나중에 실행한다. 구축 범위는 여기서 완료로 확정하고 tasks.md Done으로 이동. 승격 실행과 그 결과 검증은 T-032 진행 기록이 이어받는다.
- Next: 없음 — 태스크 종료.
