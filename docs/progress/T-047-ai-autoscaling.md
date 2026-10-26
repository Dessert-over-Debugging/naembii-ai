# T-047 AI 자동 확장과 음성 연결 종료 보호

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-10-17T21:08:00+09:00 구현과 배포 준비

- Done: 첫 연결 수락 전 ECS 종료 보호 확인, 30초 주기 보호 갱신·유휴 해제, 서비스별 ActiveConnections EMF 보고 구현. 보호 실패 시 새 슬롯을 만들지 않고 실패를 0명 지표로 바꾸지 않는다.
- Validated: 격리 소스에서 `uv run --no-sync pytest tests -q` 453 passed, `uv run --no-sync mypy src` 42 source files, Ruff 통과. 실제 저장소 pre-commit 전체·신규 파일 검사 통과. ARM64 컨테이너 안에서도 보호→해제·EMF smoke 통과.
- Decided: 사용자는 최소 1개·최대 5개 자동 확장을 승인했다. IAM 역할 추가의 자동 승인 검토 거부 후, 사용자가 종료 보호 IAM 역할·권한 추가까지 명시적으로 재승인했다.
- Done: AI dev/prod 전용 task role 생성, GetTaskProtection·UpdateTaskProtection만 해당 환경·서비스 태그의 태스크로 제한. 프로덕션 데이터 쓰기·시크릿 조회 없음.
- Done: 기존 미커밋 config.py 메모 내용 보존(린트 줄 길이만 두 줄로 분리). 운영 cc5267f와 HEAD의 실행 코드 동일 확인 후 별도 소스에서 빌드했다. 커밋·GitHub 변경은 하지 않았다.
- Next: dev revision 15 기동·EMF 확인 → 동일 digest 운영 배포 → 자동 확장 1~5개와 경보 검증.

## 2026-10-17T21:10:23+09:00 배포 검증과 범위 재확인

- Done: dev revision 15 배포 COMPLETED, RUNNING/HEALTHY, 대상 healthy, /readyz 200, 실제 CloudWatch Naembii/AI ActiveConnections 0명 지표와 태스크 보호 해제 상태 확인. 같은 digest의 prod revision 7 rolling 배포 시작, 새 태스크 RUNNING 1·기존 revision 6 RUNNING 0 확인.
- Decided: 사용자가 Docker 이미지 재빌드·재배포 필요성에 이의를 제기했다. 자동 확장 자체는 AWS 설정만으로 가능하며, 코드 추가는 연결 수 지표와 대화 중 축소 보호를 위한 선택이라는 점을 설명했다. 추가 AWS 변경을 멈추고 기존 이미지 복원+AWS 설정만 적용 또는 보호 코드 포함 계속 중 범위 확인을 요청했다.
- Done: 자동 확장 target·3개 정책 JSON은 준비했으나 AWS에 등록하지 않았다. dev/prod task role 생성·서비스 태그 전파와 새 이미지 배포는 이미 적용됐다.
- Next: 사용자 범위 답변에 따라 복원 또는 검증·정책 등록을 완료한다.
- Correction: 첫 준비 항목의 21:08 표기는 수동 기재한 시간으로 정확한 실행 시각 증거가 아니다. 이후 항목부터 시스템 시각을 기록한다.

## 2026-10-17T23:13:57+09:00 자동 확장 적용·실제 유휴 축소 검증

- Decided: 사용자가 새 이미지와 음성 연결 보호를 포함해 계속 배포하고 목표 전체를 반영하라고 명시적으로 승인했다.
- Done: prod revision 7 배포 COMPLETED·RUNNING/HEALTHY 1개, /readyz 200, ActiveConnections 0명 주기 보고와 capacity report 오류 0건 확인.
- Done: 운영 scalable target min 1/max 5, 연결 20개·CPU 60%·메모리 70% 목표 추적 정책 3개와 관리 경보 6개 등록·read-back 확인. 확장 60초·축소 300초 cooldown, DisableScaleIn=false.
- Validated: 축소만 잠시 유예하고 desired 2로 늘려 두 태스크·두 대상 healthy 확인 후 유예 해제. 수동 축소 없이 memory70 정책이 23:08:50에 desired 1로 조정, 23:09:26 Successful, ECS running 1·pending 0 확인. 전체 부하를 합성하거나 사용자 데이터를 생성하지 않았다.
- Done: 네트워크 경계 규칙에 맞춰 ECS 요청·응답을 Pydantic 모델로 검증, 문자열·정수 boolean 거부 회귀 추가. `uv run --no-sync pytest -q` 455 passed, 대상 37 passed, `uv run --no-sync mypy src` 42 source files 통과.
- Done: 최종 v2 image sha256:1455df559e5accecfee3e35f62a943f371b30d138d25a02f1f19a9426329242f 빌드·push 및 컨테이너 typed ECS smoke 통과. dev 선검증 후 동일 digest 운영 승격 중.
- Note: Codex MCP가 이 세션 도구 목록에 없어 독립 MCP 검토는 실행하지 못했다. 자체 점검을 독립 검토로 표기하지 않으며 커밋·PR·GitHub 변경은 수행하지 않았다.
- Next: 최종 v2 dev/prod 배포 완료와 정책 활성 상태 확인, 운영 snapshot 갱신.

## 2026-10-17T23:22:22+09:00 최종 운영 배포 완료

- Done: dev revision 16·prod revision 8 모두 배포 COMPLETED. 동일 최종 digest, 운영 desired/running 1/1·pending 0·HEALTHY, 공개 /readyz 200, 연결 수 지표·capacity 오류 0건 확인.
- Validated: snapshot을 읽어 min 1/max 5, 동적 확장·축소 중지 없음, 세 정책 DisableScaleIn=false, 여섯 경보 활성, 2→1 자동 축소 Successful를 확인했다. JSON 증거: `docs/progress/artifacts/ai-autoscaling-2026-10-17.json`.
- Done: `deploy/README.md` §12, 영문 runbook·ADR-0007·정책 JSON과 검증 기록 동기화. 변경 파일 전체 pre-commit·git diff --check 통과. 임시 Docker 설정의 ECR 자격증명 제거.
- Remaining: 운영 요청은 적용 완료했다. 소스는 로컬 작업 트리에 남겨 두었으며 독립 Codex MCP 검토·커밋·병합은 수행하지 않았다. 다음 CI/CD 배포 전에 소스 반영이 필요하므로 T-047은 소스 인계 상태로 유지한다.

## 2026-10-26T16:13:02+09:00 dev 브랜치에 소스 반영

- Decided: 사용자가 작업 기준을 dev 브랜치로 정했다. dev에는 main에 없는 커밋이 없어 main(`ec4862e`)까지 fast-forward한 뒤, 운영 중인 T-047 소스를 dev에 커밋한다. 런타임 코드는 10-17 배포 이미지를 만든 작업 트리와 같다.
- Validated: `uv run pytest -q -p no:cacheprovider` 455 passed, `uv run mypy src` 42 source files 이상 없음.
- Note: 사용자가 미리 적어 둔 config.py 메모 두 줄은 T-047 범위가 아니어서 커밋에서 빼고 작업 트리에 그대로 둔다.
- Note: Codex MCP가 여전히 연결되지 않아(CONNECTION_CLOSED) 독립 MCP 검토는 실행하지 못했다.
- Next: main 병합 전에 AI dev 환경 정리(T-041)에 맞춰 dev 관련 운영 기록을 갱신한다.

## 2026-10-27T00:39:24+09:00 main 빌드 이미지로 운영 교체

- Validated: 자동 확장 소스가 들어간 main 빌드(`d14984d`, `sha256:d6ab703c…`)가 파이프라인으로 `naembii-ai-prod:10`이 됐다. 태스크 정의 태그 `naembii:service=naembii-ai-prod`가 태스크에 전파됐고, 트래픽 전 종료 보호 확인을 통과해 RUNNING/HEALTHY가 됐다(유휴라 보호는 꺼진 상태, `get-task-protection` failures 없음). 새 태스크 로그에 30초마다 `ActiveConnections` EMF가 있고 `ECS_CAPACITY_REPORT_FAILED`와 오류·경고 로그는 없다. 서비스 지표 `Naembii/AI ActiveConnections`가 계속 들어오고(최대 0), 자동 확장 대상 1~5, 정책 3개(connections20·cpu60·memory70), 동적 확장·축소 유예 없음은 그대로다.
- Note: 2026-10-17 운영 이미지는 로컬 작업 트리 빌드였다. 이제 운영 이미지가 main에서 나오므로, 소스가 없는 main으로 파이프라인 배포해 보호·연결 수 보고가 사라지는 위험은 해소됐다. 2026-10-26 첫 시도(`prod:9`)는 이 태그가 빠져 시작 보호 확인에서 종료 코드 3으로 실패했다(T-041).
- Remaining: 독립 Codex MCP 검토는 연결 실패(CONNECTION_CLOSED)로 여전히 실행하지 못했다.
