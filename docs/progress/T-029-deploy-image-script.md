# T-029 배포 이미지 빌드 스크립트와 실서비스 이미지 타깃 분리

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-30T12:06+09:00 이미지 두 타깃으로 분리하고 빌드를 스크립트 하나로

- Decided: 이미지를 `production`·`internal-test` **두 stage**로 나눴습니다.
  사용자 요청이며, ADR-0002가 "프로덕션 이미지 target이 생기면 tests/를
  제외한다"고 예고해 둔 형태입니다. 차이는 `tests/manual/` 세 파일뿐이지만 그
  차이가 보안 경계입니다 — 하네스는 JWT 발급기라 실서비스 이미지에 들어가면
  누구나 토큰을 만들 수 있습니다.
- Decided: `production`을 Dockerfile **마지막 stage**에 둡니다. `--target`
  없이 빌드하면 docker가 마지막 stage를 만드는데, 타깃을 빠뜨렸을 때 토큰
  발급기가 **없는** 쪽이 나오는 편이 안전합니다.
- Decided: 스크립트는 파일 하나(`deploy/build-image`)이고 타깃을 인자로
  받습니다. 두 파일로 나누면 빌드 로직이 복제되고, 한쪽만 고치는 사고가
  구조적으로 가능해집니다. 사용자에게는 여전히 명령 두 개입니다.
- Decided: 스크립트 범위는 **이미지 생성까지**입니다. 태스크 정의 개정 등록과
  서비스 교체는 넣지 않았습니다. 롤아웃은 살아 있는 세션을 전부 끊고
  (uvicorn이 1012로 닫은 뒤에야 앱 drain이 돕니다) 모델 비용을 켜므로, 커밋이
  아니라 사람이 시점을 골라야 합니다. AWS 자동배포는 사용자가 검토 중입니다.
- Decided: 저장소를 타깃별로 나눕니다(`naembii-ai` / `naembii-ai-internal-test`).
  한 저장소에 섞으면 태그만 보고 하네스 포함 여부를 판단해야 합니다.
- Done: 안전장치 네 가지를 스크립트에 넣었습니다.
  · **더러운 작업 트리로는 푸시 금지.** 태그가 커밋 SHA라 커밋되지 않은 변경이
    있으면 태그가 이미지 내용을 가리키지 못하고, ECR 태그는 immutable이라
    되돌릴 수 없습니다. 로컬 빌드만 `--allow-dirty`로 허용하고 태그에
    `-dirty`를 붙입니다.
  · **빌드 플랫폼을 배포 정의에서 읽습니다.** 손으로 고르게 두지 않습니다 —
    아키텍처가 어긋나면 컨테이너가 exec format error로 죽고, 런북이 실제로
    겪은 함정입니다.
  · **푸시 전 ruff·mypy·pytest.** immutable 태그를 깨진 이미지로 태우지 않게.
    로컬 빌드에서는 돌리지 않습니다.
  · **ECR 저장소를 자동 생성하지 않습니다.** 런북이 만드는 저장소는 태그
    immutable과 push 스캔이 켜져 있는데, 기본값으로 만들면 그 두 성질이 조용히
    빠집니다. 없으면 만들 명령을 출력하고 멈춥니다.
- Done: ECR 로그인 비밀번호를 표준입력으로 넘깁니다. 명령행 인자는 같은
  호스트의 다른 프로세스에 그대로 보입니다.
- Next: 두 이미지 실제 빌드 검증, 하네스가 production 이미지에 없음을 확인,
  런북 갱신, codex-review.

## 2026-07-30T12:59+09:00 실빌드 검증과 코덱스 2라운드 — 완료

- Blocked(해소): 첫 빌드가 15분 동안 CPU 0.08초만 쓰고 멈춰 있었습니다.
  Docker 데몬이 먹통이었고(소켓은 연결되나 `/_ping` 무응답), `killall Docker`는
  `com.docker.virtualization`을 건드리지 않아 25시간 된 VM이 그대로 남아
  있었습니다. VM까지 내리고 다시 띄워 해소했습니다. 스크립트 문제가 아니었습니다.
- Done: **두 이미지 실제 빌드 검증**(linux/arm64).
  · production `.venv` + `config.yaml`만, `tests/` 없음
  · internal-test 위에 하네스 3개 파일, +20KB
  · production 이미지에서 하네스 실행 시도 → `No such file or directory`
  · `--target` 없이 빌드 → production stage(안전 기본값 확인)
  · 작업 트리에 `.env`(512B)·`config.local.yaml`(876B)이 **있는 상태에서**
    빌드했고 둘 다 이미지에 없음 — allowlist `.dockerignore`가 실제로 동작
  · 두 이미지 모두 `USER app`, `CMD [naembii-ai]`, 설정 없으면 기동 거부
- Done: codex-review 2라운드(base `dev`, merge-base `624a2e7`, 미커밋 작업분).
  1라운드 6건(high 1·medium 3·low 2) 전건 accept.
  - F-001 **`--repository`가 산출물 경계를 무너뜨렸습니다.** 하네스가 든
    이미지를 실서비스 저장소에 올릴 수 있고, 그 뒤 정상 `production --push`가
    "이미 있음"으로 보고 성공 종료했습니다. 검증을 붙이는 대신 **플래그를
    삭제**했습니다 — 쓸 이유가 없는 유연성이라 없애는 쪽이 경로 자체를 지웁니다.
  - F-002 `--tag`가 더러운 트리 차단을 통째로 우회했습니다(같은 이유로 삭제).
    자체 검토에서 먼저 발견했고 코덱스가 독립적으로 같은 결론을 냈습니다.
  - F-003 깨끗함 확인이 빌드 **전에만** 있어, 빌드 중 저장된 내용이 커밋 태그로
    나갈 수 있었습니다. 빌드와 푸시를 분리(`--load` 후 별도 `docker push`)하고
    사이에 다시 대조합니다. 더불어 `.gitignore`가 `*.so`를 숨겨 `git status`로는
    보이지 않는데 `.dockerignore`는 `!src`로 들여보내던 구멍도 막았습니다.
  - F-004 ECR 조회가 저장소 속성을 확인하지 않고, 모든 실패를 "없음"으로
    읽었습니다. immutable을 강제하고(이 스크립트의 "같은 태그 안 올림"이 서버
    거부에 기대고 있습니다), not-found 예외만 부재로 해석합니다.
  - F-005 런북 준비물에 `uv` 누락(shebang이 `uv run`).
  - F-006 안전장치에 회귀 테스트 없음 → `tests/unit/deploy/test_build_image.py`.
- Done: 검증 라운드에서 회귀·잔여 4건이 더 나와 전건 반영.
  - R-001 태그와 대조 기준이 **각각 git을 읽어** 그 사이 HEAD가 옮겨지면
    커밋 A의 태그로 B의 내용이 나갈 수 있었습니다. 한 번만 읽어 둘 다 파생.
  - R-002 로컬 태그는 덮어쓸 수 있어, 같은 커밋을 다른 `--platform`으로 동시
    빌드하면 남의 이미지를 올릴 수 있었습니다. 잠금 대신 **빌드한 image ID를
    푸시 직전에 재확인**해 조용한 오배포를 시끄러운 실패로 바꿨습니다
    (수동 실행 도구에 직렬화 장치를 넣는 것은 과합니다).
  - R-003 오케스트레이션 미검증 → 빌드→소스대조→이미지대조→푸시 순서와
    "git을 한 번만 읽는다"를 검증하는 테스트 추가.
  - R-004 런북의 `ECR_URI`가 소비처 없는 변수로 남음 → 삭제.
- Decided: 남은 한계는 문서로만 둡니다. 빌드 중 파일을 고쳤다가 **되돌리면**
  대조를 통과합니다. 완전히 막으려면 커밋 트리 스냅샷에서 빌드해야 하는데,
  1인 운영 도구에 그 기계장치를 넣을 근거가 아직 없습니다.
- Done: `./test` 350 passed(기존 326 + 신규 24), ruff·mypy 통과.
- Next: 커밋은 사용자 확인 후. AWS 자동배포는 사용자 검토 중이라 CI 미착수.

## 2026-08-01T20:29:22+0900 production 이미지의 development 실배포와 운영 정본

- Done: 커밋 `55ece37`의 `production` 타깃을 ECR `naembii-ai`에 올리고 digest로
  고정해 ECS Fargate development 서비스 `naembii-ai-dev`에 배포했습니다. harness가
  든 `naembii-ai-internal-test` 저장소와 산출물 경계를 유지했습니다.
- Done: SSM SecureString 3종, 최소 범위 execution role, dev 전용 SG·ALB·대상 그룹,
  CloudWatch 로그 그룹과 `naembii-ai-dev:2` 태스크 정의를 연결했습니다. 실제 검증은
  ECS deployment `COMPLETED`, Task/container `RUNNING/HEALTHY`, ALB target `healthy`,
  새 ALB의 `/healthz`·`/readyz` 200까지 통과했습니다.
- Decided: 환경 구분, 이름 규칙, 동일 digest의 dev→production 승격, DNS 전환,
  설정·비밀값 및 검증 절차의 운영 정본을 `deploy/README.md`로 둡니다. Claude의
  배포 작업도 루트 `CLAUDE.md`가 이 문서를 먼저 읽도록 연결했습니다.
- Pending: `ai-dev.naembii.com`은 기존 internal-test harness 사용자를 보호하기 위해
  아직 이전 ALB를 가리킵니다. `ai-internal-test.naembii.com` 보존 주소를 먼저 만들고
  사용자 전환을 확인한 뒤 새 dev ALB로 바꿉니다. Backend bootstrap 계약이 구현되기
  전에는 인프라 검증 완료와 전체 기능 검증 완료를 구분합니다.
