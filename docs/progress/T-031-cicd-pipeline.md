# T-031 dev·prod CI/CD 경계 설계 및 구축

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-09T22:42:35+0900 설계 확정과 Phase 1(CI) 완료

- Done: AWS 현황 읽기 전용 확인 — dev·prod 모두 `55ece37` digest 실행(main보다 18커밋 뒤, 전사 가드·타이머 상한 미배포), canonical 전환 완료 상태(`ai.naembii.com` → prod TG, `prod-verify` 규칙 제거됨 — deploy/README §8 스냅샷은 stale), OIDC provider 없음, GitHub org Free 플랜.
- Decided: 파이프라인은 브랜치 쌍(dev→dev, main→prod)이 아니라 **main 기준(trunk-keyed) 빌드 1회·digest 승격** — main push 시 빌드→dev 환경 자동 배포→자동 스모크→사람이 기능 검증 후 prod 승격 워크플로 수동 실행(같은 digest). 근거: hotfix→main과 dev→main이 같은 경로를 타 dev 환경 검증 우회가 구조적으로 불가능해짐. 코덱스 설계 자문 1라운드로 수렴(보강 수용: 역할 3분리, docs-only 커밋 빌드 제외, stale 승인 가드, 실행 중 태스크 정의 기준 복제, 배포 직렬화).
- Decided: prod 승격 게이트는 GitHub Environment required-reviewer 대신 `workflow_dispatch` 수동 실행 — Free 플랜 private 리포는 Environment 보호 규칙·branch protection 미지원. CI 통과의 머지 강제도 불가하므로 당분간 규율로 운영.
- Done: Phase 1 — `.github/workflows/ci.yml`(PR·main·dev push에 pre-commit all-files + mypy + pytest, uv·pre-commit 캐시, PR 낡은 실행 취소, 15분 상한, 토큰 읽기 전용). 첫 실전 실행 52초 통과, PR #26 main 머지(`7c11a57`). 사용자가 직접 구현을 따라가는 방식으로 진행.
- Next: Phase 2 — OIDC provider + ECR push 전용 역할 생성(사용자 승인 필요), main push 시 `deploy/build-image production --push` 실행 워크플로. 미결: ARM 러너 유료 vs x86+QEMU(권장: QEMU로 시작해 시간 측정), dev 브랜치 존폐, "main 머지 = dev 롤아웃 상시 승인" ADR.
