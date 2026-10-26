# Naembii AI 배포 운영 규칙

이 문서는 Naembii AI 서비스의 **환경 분리, AWS 리소스 이름, 이미지 승격,
DNS 전환 및 검증 절차의 운영 정본**이다. 반복 배포 시 적용할 규칙과 현재 상태는
이 문서가 소유한다. Dockerfile의 세부 설계 근거는
[`docs/adr/`](../docs/adr/), internal-test의 전체 구축 절차는
[`docs/runbooks/internal-test-deploy.md`](../docs/runbooks/internal-test-deploy.md)를
따른다.

- 적용 리전: `ap-northeast-2` (서울)
- 현재 AWS 계정: `348425780075`
- 마지막 실제 상태 확인: `2026-10-27` — AI dev 중지와 main→production 배포 전환, 첫 자동 배포 실패(`prod:9`)와 재배포 성공(`naembii-ai-prod:10`)은 §13, 자동 확장은 §12 참조
- 비밀값은 이 문서, Git, 이미지, 태스크 정의의 일반 환경변수에 기록하지 않는다.
- AWS 리소스 생성·변경·삭제와 실제 배포는 사용자 명시 승인 후에만 수행한다.

## 1. 용어부터 분리한다

`production 이미지`와 `production 환경`은 다른 개념이다.

- Docker의 `production` 타깃은 테스트 하네스가 빠진 **배포 가능한 서비스
  이미지**라는 뜻이다. development와 production 환경이 같은 이미지 digest를
  사용할 수 있다.
- `development`와 `production`은 실행 시 주입되는 설정·비밀값과 AWS 리소스가
  다른 **배포 환경**이다.
- Docker의 `internal-test` 타깃은 토큰 발급기와 Backend 스텁인 harness를 포함한
  테스트 전용 이미지다. development나 production으로 승격하지 않는다.

## 2. 환경 계약

| 구분 | 목적 | `NAEMBII_AI_ENVIRONMENT` | 이미지 | AI 주소 | Backend 주소 |
| --- | --- | --- | --- | --- | --- |
| local | 개인 개발·디버깅 | `local` | 로컬 소스 또는 `production` 로컬 빌드 | `http://127.0.0.1:8000` | 명시한 로컬 harness 또는 dev Backend |
| internal-test | iOS/통합 테스트용 harness | 현재 `development` | `naembii-ai-internal-test` 저장소의 `internal-test` 이미지 | 전용 ALB; canonical 도메인 미할당 | 같은 Task의 `http://127.0.0.1:8800` harness |
| development | 2026-10-26부터 중지(서비스 desired 0, 리소스 유지, 배포 없음 — §13) | `development` | 마지막 배포 이미지 유지 | `https://ai-dev.naembii.com`(응답 없음) | `https://api-dev.naembii.com` |
| production | 실제 사용자 트래픽 | `production` | main CI가 빌드한 digest(§5) | `https://ai.naembii.com` | `https://api.naembii.com` |

`ai-dev.naembii.com`과 `ai.naembii.com`은 같은 AI ALB를, `api-dev.naembii.com`과
`api.naembii.com`은 같은 Backend ALB를 가리킨다. 환경별 트래픽은 DNS 레코드를
교체하는 대신 HTTPS listener의 Host 규칙으로 나눈다. 전환 전 canonical prod
호스트는 각 ALB의 default 규칙을 따라 development로 향하고, Backend와 AI의 prod
Host 규칙을 함께 추가하는 순간 production으로 전환한다. AI 쪽 전환은 2026-08-09에
끝났다(§8). 2026-10-26부터 AI ALB default 규칙의 development 대상 그룹은 비어 있으므로
AI prod Host 규칙을 지우면 안 된다(§10, §13).

### 로그 가시성

- 서드파티 로그 원문을 남기는 환경은 `local` 하나뿐이다.
- `development`, `staging`, `production` 및 그 밖의 배포 환경에서는 Uvicorn과
  의존성 로그 본문을 `<foreign log body withheld>`로 바꾼다.
- `naembii_ai.*`가 남기는 구조화 로그의 안전한 필드는 배포 환경에서도 유지한다.
- 배포 진단을 위해 환경을 `local`로 바꾸지 않는다. 필요한 운영 이벤트는
  애플리케이션 소유의 안전한 구조화 로그로 추가한다.

## 3. 공유하는 것과 분리하는 것

### 환경 간 공유해도 되는 것

- AWS 계정과 서울 리전
- Route 53 호스팅 영역 `naembii.com`
- ACM 와일드카드 인증서 `*.naembii.com`
- harness가 없는 ECR 저장소 `naembii-ai`
- development에서 검증한 production 이미지의 immutable digest
- 현재 팀이 승인한 VPC와 두 public subnet
- 환경을 Host 규칙으로 나누는 AI ALB와 ALB 보안 그룹

### 환경마다 반드시 분리할 것

- ECS 클러스터, 서비스 및 태스크 정의 패밀리
- 대상 그룹과 Task 보안 그룹
- SSM Parameter Store 경로와 실제 값
- CloudWatch 로그 그룹, 경보 및 보존 정책
- desired count, Auto Scaling, 네트워크 egress 및 배포 정책

같은 ECS 클러스터에 있어야 서비스끼리 통신할 수 있는 것은 아니다. AI는
`backend.base_url`의 versioned HTTP API로 Backend와 통신한다. 같은 환경의
네트워크와 인증 계약이 맞으면 되고, 클러스터 공유를 기능 전제로 삼지 않는다.

development와 production은 현재 과거 internal-test 때 만든 VPC와 두 public
subnet을 함께 사용한다. 이름에 `internal-test`가 남아 있지만 ID 기준으로 사용하고,
각 Task에는 public IP를 할당한다. Backend production과 같은 모양으로 빠르게
전환하고 NAT 비용을 피하기 위해 승인한 과도기 선택이다. Task 보안 그룹과 대상
그룹은 환경별로 분리한다. private subnet과 NAT 또는 VPC endpoint로 옮길 때는 비용,
외부 Provider egress, 장애 범위를 함께 다시 결정한다.

## 4. 리소스 이름 규칙

새 리소스는 아래 패턴을 따른다.

| 리소스 | development | production |
| --- | --- | --- |
| ECS 클러스터 | `naembii-dev` | `naembii-prod` |
| AI 서비스 | `naembii-ai-dev` | `naembii-ai-prod` |
| 태스크 정의 | `naembii-ai-dev` | `naembii-ai-prod` |
| ALB | `naembii-ai-dev` | `naembii-ai-dev` 공유(legacy 이름) |
| 대상 그룹 | `naembii-ai-dev` | `naembii-ai-prod` |
| ALB 보안 그룹 | `naembii-ai-dev-alb-sg` | `naembii-ai-dev-alb-sg` 공유 |
| Task 보안 그룹 | `naembii-ai-dev-task-sg` | `naembii-ai-prod-sg` |
| 로그 그룹 | `/ecs/naembii-ai-dev` | `/ecs/naembii-ai-prod` |
| SSM 경로 prefix | `/naembii/dev/` | `/naembii/prod/` |

internal-test는 기존 이름 `naembii-ai-internal-test-*`를 유지한다. 새 dev/prod
Task가 internal-test Task 보안 그룹이나 대상 그룹을 참조하지 않게 한다. 공유 ALB의
legacy `dev` 이름은 변경할 수 없으므로 실제 환경 경계는 listener 규칙, 대상 그룹,
Task 보안 그룹을 기준으로 판단한다.

## 5. 이미지와 승격 규칙

### 저장소 경계

- `naembii-ai`: harness가 없는 `production` 타깃. development와 production이
  함께 사용한다.
- `naembii-ai-internal-test`: harness가 들어 있는 `internal-test` 타깃 전용이다.

두 저장소 모두 immutable 태그를 유지하고 `latest`를 배포 기준으로 사용하지 않는다.
push 시 이미지 스캔은 2026-08-09부터 켜져 있다 — 레지스트리 수준 기본 스캔
규칙(`SCAN_ON_PUSH`, `*` 필터)이 실질 동작을 정하고, `naembii-ai` 저장소의
개별 `scanOnPush` 플래그도 같은 날 `true`로 정렬했다(`build-image`가 이 플래그를
읽어 경고 여부를 정한다). 발견 항목 처리는
[GitHub issue #19](https://github.com/Dessert-over-Debugging/naembii-ai/issues/19)에서
추적한다.

### 빌드와 푸시

저장소 루트에서 실행한다.

```bash
./deploy/build-image production --push
```

스크립트가 clean worktree, 커밋 SHA 태그, 테스트, ECR 속성 및 ARM64 플랫폼을
검증한다. 태스크 정의에는 태그보다 ECR digest를 넣어 실행 이미지가 바뀌지 않게
고정한다.

production 배포는 main CI가 한 번 빌드한 digest를 그대로 사용하며 같은 커밋을
다시 빌드하지 않는다. 다시 빌드하면 같은 소스처럼 보여도 다른 산출물이 될 수 있다.

### CI 자동 빌드와 production 롤아웃 (GitHub Actions)

2026-10-26부터 `main`에 이미지 입력(`src/`, `pyproject.toml`, `uv.lock`,
`config.yaml`, `deploy/Dockerfile`·`deploy/build-image`·`deploy/ecs/`, `.dockerignore`)이나
이 워크플로 파일이 바뀌는 push가 도착하면
`.github/workflows/build-and-deploy.yml`이 빌드·푸시 후 **같은 digest를
production 환경에 롤아웃**한다. main 머지가 곧 production 롤아웃 시점 결정이다
(ADR 0009, ADR 0004 대체). 워크플로만 바꾼 병합도 같은 소스를 새 digest로 다시 빌드해
롤아웃한다(2026-10-27 `naembii-ai-prod:10`). 2026-08-09~2026-10-26에는 같은 워크플로가
development에 롤아웃했다. `dev` 브랜치 push는 CI 검사만 하고 배포하지 않는다.

- AWS 인증은 IAM 사용자 `naembii-ai-ci`의 액세스 키를 GitHub 리포 Secrets
  (`AWS_ACCESS_KEY_ID`·`AWS_SECRET_ACCESS_KEY`)로 주입해 쓴다. 원래 설계는
  OIDC였지만, 이 계정을 통제하는 Innovation Sandbox SCP가 STS
  (`AssumeRoleWithWebIdentity`)를 조직 수준에서 거부해 계정 안에서는 풀 수
  없음을 2026-08-09 첫 실행 실패와 CloudTrail 거부로 확인했다.
- 빌드 잡은 `naembii-ai-ci`, 롤아웃 잡은 prod 전용 `naembii-ai-ci-prod`
  (Secrets `PROD_AWS_ACCESS_KEY_ID`·`PROD_AWS_SECRET_ACCESS_KEY`)를 쓴다.
- `naembii-ai-ci` 사용자 권한은 두 인라인 정책뿐이다: `naembii-ai` 저장소
  조회·푸시(`naembii-ai-internal-test`에는 푸시 불가)와, 지금은 쓰지 않는 dev
  서비스 조회·갱신 + 태스크 정의 조회·등록 + dev execution role `iam:PassRole`.
  production 리소스에는 어떤 권한도 없다.
- `naembii-ai-ci-prod` 권한(`ecs-promote-prod`): prod 서비스 조회·갱신, 태스크 정의
  조회·등록, prod 역할 `iam:PassRole`(ECS tasks 한정), 등록하는 prod 태스크 정의에
  태그 붙이기(`ecs:TagResource`, `ecs:CreateAction=RegisterTaskDefinition` 한정), digest
  조회, 지금은 쓰지 않는 dev 서비스 읽기. 태스크 정의가 prod task role(§12)을 담으므로
  PassRole 대상에 execution role과 task role이 **모두** 있어야 한다(§13).
- 장기 키의 트레이드오프: Free 플랜 private 리포라 Secrets를 브랜치로 제한할
  수 없고 키 회전은 수동이다. 키 회전 시 새 액세스 키 발급 → Secrets 갱신 →
  옛 키 비활성화 순서로 한다.
- OIDC 자원(자격 증명 공급자, `naembii-ai-ci-ecr-push-role`,
  `naembii-ai-ci-dev-deploy-role`)은 2026-08-09 사용자 결정으로 삭제했다.
  SCP가 STS를 허용하게 되면 OIDC 구성을 새로 만들어 되돌린다(설정 내용은
  docs/progress/T-031-cicd-pipeline.md 기록 참조).
- 롤아웃 기준은 마지막으로 배포가 끝난(COMPLETED) 태스크 정의이며 새 revision은
  image digest 하나만 바꾼다. 태그는 그대로 옮기고 `naembii:change`만 `main-<커밋>`으로
  바꾼다. 기준에 `naembii:service` 태그가 없으면 등록 전에 멈춘다(§13). 같은 digest면
  재배포하지 않는다. circuit breaker 롤백을 켠 채 안정화를 기다린 뒤, PRIMARY가 새
  revision인지와 `/healthz`·`/readyz`를 확인해야 성공이다.
- `aws ecs wait services-stable`은 최대 10분(15초×40회)만 기다린다. 보호된 태스크가 남아
  롤아웃이 그보다 길어지면 실행은 실패로 끝나도 ECS 롤아웃은 계속되므로, 이때는 ECS
  배포 상태를 직접 확인한다.

### production 승격 (수동 버튼) — 2026-10-26 삭제

`.github/workflows/promote-prod.yml`은 development가 실행 중인 digest를 읽어 production에
올리는 구조라, development를 멈춘 뒤에는 쓸 수 없어 삭제했다(ADR 0009). 그 워크플로가
만들던 git tag·GitHub Release(마지막 `v0.2.1`)도 더는 자동으로 생기지 않는다. 배포 이력은
Actions 실행, ECS 배포 이력, 커밋 태그가 붙은 ECR 이미지로 확인한다.

## 6. 설정과 비밀값 규칙

애플리케이션은 SSM API를 직접 호출하지 않는다. ECS가 Task 시작 시 execution
role로 SSM SecureString을 읽어 컨테이너 환경변수로 주입한다.

development에서 사용하는 SSM 이름은 다음과 같다.

| 컨테이너 환경변수 | Parameter Store 이름 | 계약 |
| --- | --- | --- |
| `GOOGLE_API_KEY` | `/naembii/dev/google-api-key` | Gemini provider 호출 |
| `NAEMBII_AI_AUTH__JWT_SECRET` | `/naembii/dev/jwt-secret` | dev Backend의 일반 사용자용 `JWT_SECRET`과 동일; `ADMIN_SECRET` 금지 |
| `NAEMBII_AI_BACKEND__SERVICE_CREDENTIAL` | `/naembii/dev/ai-service-credential` | AI → Backend 내부 API 전용 Bearer 자격증명 |
| `NAEMBII_AI_OBSERVABILITY__LANGFUSE__SECRET_KEY` | `/naembii/dev/langfuse-secret-key` | Langfuse 일본 리전 프로젝트 인증 |
| `NAEMBII_AI_OBSERVABILITY__LANGFUSE__SESSION_PSEUDONYM_KEY` | `/naembii/dev/langfuse-session-pseudonym-key` | 세션·사용자 식별자 HMAC 가명화 |

production은 같은 이름 구조의 `/naembii/prod/...`를 사용해 **경로와 접근 권한을
development에서 분리**한다. JWT secret 회전은 기존 access token을 무효화하므로
Backend와 AI를 조정 배포한다. service credential은 현재 팀 계약에 따라 환경 간
같은 값일 수 있어도 각 환경 경로에 별도로 저장하며, 사용자 JWT secret과는
재사용하지 않는다.

일반 설정은 태스크 정의에 명시적으로 넣는다. 현재 development 값은 다음과 같다.

```text
NAEMBII_AI_ENVIRONMENT=development
NAEMBII_AI_SERVER__HOST=0.0.0.0
NAEMBII_AI_SERVER__PORT=8000
NAEMBII_AI_BACKEND__BASE_URL=https://api-dev.naembii.com
NAEMBII_AI_AGENT__MODEL=gemini-3.1-flash-live-preview
NAEMBII_AI_REALTIME__MAX_CONNECTIONS=30
NAEMBII_AI_OBSERVABILITY__LANGFUSE__ENABLED=true
NAEMBII_AI_OBSERVABILITY__LANGFUSE__BASE_URL=https://jp.cloud.langfuse.com
NAEMBII_AI_OBSERVABILITY__LANGFUSE__TRANSCRIPT_EXPORT_ENABLED=true
```

현재 production은 같은 모델과 연결 상한을 사용하되 아래 값을 다르게 주입한다.

```text
NAEMBII_AI_ENVIRONMENT=production
NAEMBII_AI_BACKEND__BASE_URL=https://api.naembii.com
NAEMBII_AI_OBSERVABILITY__LANGFUSE__ENABLED=true
NAEMBII_AI_OBSERVABILITY__LANGFUSE__BASE_URL=https://jp.cloud.langfuse.com
NAEMBII_AI_OBSERVABILITY__LANGFUSE__TRANSCRIPT_EXPORT_ENABLED=true
```

production Langfuse는 별도 프로젝트를 사용한다. public key는 일반 환경변수,
secret key와 production 전용 session pseudonym key는 `/naembii/prod/` SecureString으로
주입한다. 2026-08-07 승인에 따라 production도 development와 동일하게 사용자·AI
전사와 도구 인자·결과를 내보낸다. 원본 오디오, access token, 원본 사용자·요리 세션
식별자는 내보내지 않는다. 현재 Langfuse Hobby 플랜은 30일 자동 삭제 정책을 제공하지
않으므로 보존 정책을 충족하려면 유료 retention 설정 또는 별도 삭제 절차가 필요하다.

Langfuse public key는 일반 태스크 환경변수로 주입하되 프로젝트 식별값을 이 문서에
복제하지 않는다. secret key와 session pseudonym key만 위 SecureString 경로에서
주입한다.

`auth.jwt_secret`은 들어오는 client access JWT를 로컬 검증하고,
`backend.base_url`과 `backend.service_credential`은 나가는 Backend 내부 API를
호출한다. 방향이 다르므로 하나를 설정했다고 다른 하나가 대체되지 않는다.

## 7. 2026-08-01 development 배포 기록

### 배포한 산출물

- Git 브랜치/커밋: `dev` / `55ece37`
- ECR 저장소: `naembii-ai`
- ECR 태그: `55ece37`
- 이미지 digest:
  `sha256:611d7c30de820a590e355ef628502ec9235faf7e6844784711f8b8e8ee20388d`
- 이미지 타깃: `production` (harness 없음)

### 2026-08-01 당시 development 리소스(이후 상태는 §12·§13)

| 항목 | 값 |
| --- | --- |
| VPC | `vpc-0475abc97aae2577b` (`10.0.0.0/16`, legacy internal-test 이름) |
| 퍼블릭 서브넷 | `subnet-0d801ee1e6201088e` (2a), `subnet-0b6fe9275132f631d` (2b) |
| ECS 클러스터 | `naembii-dev` |
| ECS 서비스 | `naembii-ai-dev`, desired count `1` |
| 태스크 정의 | `naembii-ai-dev:3`, Fargate Linux/ARM64, CPU 1024, memory 2048 |
| execution role | `naembii-ai-dev-execution-role` |
| ALB | `naembii-ai-dev` (internet-facing) |
| 리스너 | HTTP 80 → HTTPS 443 redirect, HTTPS 443 → dev 대상 그룹 |
| ALB 속성 | idle timeout 3600초, client keepalive 3600초 |
| 대상 그룹 | `naembii-ai-dev`, IP target, HTTP 8000, health `/readyz` |
| ALB 보안 그룹 | `naembii-ai-dev-alb-sg` (`sg-06305bd65ab8ba28f`) |
| Task 보안 그룹 | `naembii-ai-dev-task-sg` (`sg-0044c03f24c3db9e0`), 8000번을 ALB SG에만 허용 |
| 로그 그룹 | `/ecs/naembii-ai-dev`, 보존 7일 |

현재 VPC에는 NAT Gateway나 필요한 VPC endpoint 세트가 없어 Task의 public IP를
켜서 ECR, SSM, Google API 및 외부 HTTPS 주소로 egress한다. public IP가 있어도
Task SG inbound는 ALB SG의 8000번만 허용한다. 이 선택은 development 한정이며
production 기본값으로 복사하지 않는다.

### 실제 검증 결과

- ECS deployment: `COMPLETED`, failed task `0`
- Task/container: `RUNNING`, `HEALTHY`
- ALB target `10.0.16.229:8000`: `healthy`
- 새 ALB를 도메인 SNI로 직접 호출:
  - `GET /healthz` → `200`, `{"status":"ok"}`
  - `GET /readyz` → `200`, `{"status":"ready"}`
- CloudWatch에는 Uvicorn INFO 로그가 JSON으로 수집된다. 배포 환경의 서드파티
  원문이 `<foreign log body withheld>`인 것은 실패가 아니라 의도한 redaction이다.

### 2026-08-04 Langfuse 설정 배포

- 기존 이미지 digest를 유지하고 Langfuse 설정과 SSM 참조만 추가한
  `naembii-ai-dev:3`으로 rolling update했다.
- ECS deployment `COMPLETED`, Task/container `RUNNING/HEALTHY`, 새 ALB target
  `10.0.25.227:8000` `healthy`를 확인했다.
- 새 dev ALB를 SNI로 직접 호출해 `/healthz`, `/readyz`가 모두 200임을 확인했다.
- Langfuse 일본 리전 자격증명 검증에 성공했고 CloudWatch에
  `LANGFUSE_INIT_FAILED`가 없음을 확인했다. 실제 trace 생성은 다음 실제 요리
  세션에서 별도로 확인한다.
- 교체가 끝난 `naembii-ai-dev:2`는 실행 태스크가 없음을 확인한 뒤
  `INACTIVE`로 전환했다.

### 현재 development 라우팅

- `ai-dev.naembii.com`과 `ai.naembii.com`은 모두 `naembii-ai-dev` ALB를 가리킨다.
- HTTPS listener의 default 규칙은 `naembii-ai-dev` 대상 그룹으로 전달하므로,
  production 전환 전 두 호스트 모두 development Task가 처리한다.
- internal-test ALB와 Task는 별도 리소스로 남아 있다. 기존 테스트 사용자를 확인하기
  전에는 정리하지 않는다.

## 8. 2026-08-07 production 인프라 배포 기록

### 승격한 산출물과 실행 설정

- development에서 검증한 커밋 `55ece37`, 이미지 digest
  `sha256:611d7c30de820a590e355ef628502ec9235faf7e6844784711f8b8e8ee20388d`를
  다시 빌드하지 않고 승격했다.
- `NAEMBII_AI_ENVIRONMENT=production`, Backend URL은
  `https://api.naembii.com`이다.
- Google과 Langfuse는 production 전용 자격증명을 사용한다. Langfuse 콘텐츠
  반출은 승인에 따라 `true`로 운영한다.

### 2026-08-07 당시 production 리소스(이후 상태는 §12·§13)

| 항목 | 값 |
| --- | --- |
| VPC | `vpc-0475abc97aae2577b` (development와 공유) |
| public subnet | `subnet-0d801ee1e6201088e` (2a), `subnet-0b6fe9275132f631d` (2b) |
| ECS 클러스터 | `naembii-prod` |
| ECS 서비스 | `naembii-ai-prod`, desired count `1` |
| 태스크 정의 | `naembii-ai-prod:2`, Fargate Linux/ARM64, CPU 1024, memory 2048 |
| execution role | `naembii-ai-prod-execution-role`, 필요한 SSM 5개 ARN만 읽기 허용 |
| ALB | `naembii-ai-dev` 공유(legacy 이름) |
| 임시 listener 규칙 | priority 10, `prod-verify.naembii.com` → `naembii-ai-prod` |
| 대상 그룹 | `naembii-ai-prod`, IP target, HTTP 8000, health `/readyz` |
| Task 보안 그룹 | `naembii-ai-prod-sg` (`sg-055e0607ba9d629e9`), 8000번을 공유 ALB SG에만 허용 |
| 로그 그룹 | `/ecs/naembii-ai-prod`, 보존 7일 |

### 실제 검증 결과

- ECS desired/running `1/1`, pending `0`, deployment `COMPLETED`, failed task `0`.
- 현재 `naembii-ai-prod:2` Task/container `RUNNING/HEALTHY`, failed task `0`.
- 현재 ALB target `10.0.5.106:8000` `healthy`.
- `prod-verify.naembii.com`을 ALB에 직접 연결해 `/healthz`와 `/readyz` 모두 200 확인.
- CloudWatch 시작 로그는 INFO뿐이며 설정·SSM·Langfuse 초기화 오류가 없다.

### 2026-08-07 Langfuse 콘텐츠 반출 활성화

- `naembii-ai-prod:1`을 그대로 복제하고
  `NAEMBII_AI_OBSERVABILITY__LANGFUSE__TRANSCRIPT_EXPORT_ENABLED`만 `true`로 바꾼
  `naembii-ai-prod:2`를 등록해 rolling update했다.
- ECS deployment `COMPLETED`, desired/running `1/1`, pending `0`, failed task `0`과
  `prod-verify`의 `/healthz`, `/readyz` 200을 다시 확인했다.
- 이 설정은 사용자·AI 전사 텍스트와 도구 인자·결과를 production Langfuse
  프로젝트로 내보낸다. 토큰·비용·상태 지표는 기존과 동일하게 유지한다.
- Hobby 플랜의 30일 data access window는 자동 삭제 보장이 아니다. 서비스 약관의
  30일 보존 요구를 만족하려면 Langfuse retention 지원 플랜 또는 검증 가능한 삭제
  절차를 별도로 적용해야 한다.

### 전환 경계와 남은 검증

- 2026-08-09 읽기 전용 확인: canonical 전환이 완료됐다. 공유 ALB 443 리스너에
  `ai.naembii.com` → `naembii-ai-prod` 대상 그룹 Host 규칙(priority 10)이 있고
  임시 `prod-verify` 규칙은 제거됐다. 실사용자 트래픽은 production Task가
  처리한다. 아래 두 항목은 전환 이전 시점의 기록이다.
- AI production 서버와 development 서버는 동시에 실행 중이다.
- 현재 `ai.naembii.com`은 default 규칙으로 development를 향한다. Backend 팀이
  `api.naembii.com`과 `ai.naembii.com`의 prod Host 규칙을 함께 추가해야 전환된다.
- 전환 전 production AI는 `api.naembii.com`의 development Backend를 보므로 prod
  JWT·product session을 이용한 완전한 E2E를 할 수 없다. 전환 직후 Backend 팀과
  `session.attach`부터 음성·도구 왕복까지 확인한다.
- E2E 성공 뒤 임시 `prod-verify` 규칙을 삭제한다.
- 초기 서비스는 Task 1개, 프로세스 연결 상한 30개이며 Auto Scaling, alarm, WAF,
  private egress는 아직 구성하지 않았다. 실제 트래픽 확대 전에 별도로 결정한다.
  (Auto Scaling과 경보는 2026-10-17에 구성했다 — §12)

### 알려진 이미지 위험

- ECR 스캔은 CRITICAL 3, HIGH 5, MEDIUM 3을 보고했다. 대부분 runtime base의
  Perl/OS 패키지 발견 항목이며 애플리케이션은 Perl을 직접 사용하지 않는다.
- 사용자 승인으로 이 배포에서는 기존 검증 digest를 그대로 사용했다. 실제 도달
  가능성 평가, 불필요한 Perl 제거 또는 base image 변경, scan-on-push 복구는
  [GitHub issue #19](https://github.com/Dessert-over-Debugging/naembii-ai/issues/19)에서
  후속 처리한다.

## 9. 반복 배포 절차

2026-10-26부터 production 배포는 main 머지가 시작한다(§5). 아래 A는 development를 다시
켤 때만 쓰고, C는 2026-08-09에 끝난 1회성 전환 기록이며, D는 main 머지 전 확인 목록으로 읽는다.

### A. development에 새 버전 배포

1. 배포할 커밋과 변경 범위를 확정하고 검증을 통과시킨다.
2. `./deploy/build-image production --push`로 ECR에 올린다.
3. ECR 태그의 digest와 vulnerability scan 결과를 확인한다.
4. `naembii-ai-dev` 태스크 정의의 새 revision을 만들고 **digest**를 교체한다.
5. 일반 설정과 필요한 SSM 참조를 대조한다. 비밀값 자체는 조회하거나 복사하지 않는다.
6. ECS 서비스 `naembii-ai-dev`를 새 revision으로 rolling update한다.
7. deployment circuit breaker와 rollback을 켠다.
8. 아래 검증을 통과하기 전에는 DNS나 기존 환경을 변경하지 않는다.

### B. 배포 검증 순서

1. ECS: desired/running `1/1`, pending `0`, deployment `COMPLETED`.
2. Task: `RUNNING/HEALTHY`, 중지 이유와 재시작 없음.
3. ALB 대상 그룹: target `healthy`.
4. CloudWatch: 시작 오류, SSM `AccessDenied`, 설정 검증 실패 없음.
5. HTTPS: `/healthz`와 `/readyz` 모두 200.
6. WebSocket: TLS handshake, access JWT 검증, `session.attach`.
7. 전체 기능: `assistant.ready`, 한 번의 음성/도구 왕복, 정상 종료.

1~5는 인프라 배포 완료 조건이고, 6~7은 기능 배포 완료 조건이다. Backend 계약이
준비되지 않았다면 두 상태를 섞지 말고 기능 검증 대기 사유를 기록한다.

### C. canonical Host 전환

1. production 대상 그룹을 임시 `prod-verify` Host 규칙으로 공유 ALB에 연결한다.
2. DNS 변경 없이 SNI/Host 기준으로 health와 readiness를 먼저 검증한다.
3. Backend와 AI ALB에 각각 `api.naembii.com`, `ai.naembii.com` prod Host 규칙을
   같은 점검 시간대에 추가한다. default 규칙은 development로 유지한다.
4. canonical 도메인으로 health, readiness, WebSocket 및 실제 prod session을
   다시 검증한다.
5. 성공 뒤 임시 `prod-verify` 규칙을 삭제한다.
6. rollback은 prod Host 규칙을 제거해 canonical 호스트가 다시 default development
   대상 그룹으로 향하게 한다. development가 실행 중일 때만 유효하며, 2026-10-26부터는
   §10을 따른다.

### D. production 승격

1. main CI가 빌드한 image digest를 쓴다. 기능 검증은 머지 전 CI·로컬 하네스·실모델 확인으로 한다.
2. production 전용 클러스터/서비스/태스크 정의/TG/Task SG/SSM/log group과,
   명시적으로 승인한 공유 ALB·VPC 경계를 사용한다.
3. production Backend URL, JWT secret 및 service credential을 별도로 확인한다.
4. desired count, Auto Scaling, alarm, private egress, WAF 및 로그 보존 기간을
   실제 트래픽 기준으로 확정한다. development 값을 그대로 복사하지 않는다.
5. production 변경은 별도 사용자 승인과 점검 시간대를 거친다.
6. canonical Host 규칙은 2026-08-09에 전환을 마쳤다. main 머지는 Host 규칙을 바꾸지 않는다.

## 10. rollback과 정리

- 애플리케이션 rollback: ECS 서비스를 직전의 검증된 task definition revision으로
  되돌린다. 이미지는 digest로 고정되어 있어야 한다.
- 트래픽 rollback: 2026-10-26부터 AI development가 중지되어 공유 ALB HTTPS default
  규칙의 `naembii-ai-dev` 대상 그룹에는 대상이 없다(§13). prod Host 규칙(priority 10,
  `ai.naembii.com` → `naembii-ai-prod`)을 지우면 운영 트래픽이 응답 없는 대상 그룹으로
  가므로 지우지 않는다. 운영 문제는 위 애플리케이션 rollback으로 되돌린다. Host 규칙을
  되돌려야 한다면 먼저 `naembii-ai-dev`를 다시 켜고 대상이 healthy인지 확인한다.
  Route 53 alias를 바꾼 별도 변경이 있다면 그 대상도 복원한다.
- secret 문제: 값을 로그나 문서로 복사하지 않는다. 잘못된 Parameter revision을
  복구하고 새 Task를 배포한다. JWT secret 변경은 Backend와 조정한다.
- internal-test 삭제: 팀원이 `ai-dev` 기반 harness URL을 더 이상 사용하지 않고
  보존 도메인 전환까지 확인한 뒤에만 ALB, 대상 그룹, ECS, SG를 정리한다.
- 삭제는 대상과 의존성을 읽기 전용으로 재확인하고 사용자 명시 승인 후 수행한다.

## 11. 배포 기록 유지 방식

실제 배포가 끝날 때마다 아래 형식으로 짧은 기록을 추가하고, 헤더의 마지막 실제
상태 확인일을 갱신한다. §7·§8의 리소스 표는 당시 snapshot이며 이후 상태는 날짜별
기록(§12·§13)에 있다.

```text
YYYY-MM-DD / environment / commit / image digest / task revision
- 변경 이유:
- 검증 결과:
- DNS 변경:
- 미완료 또는 rollback 기준:
```

도메인, 환경 경계, 이름 규칙 또는 승격 정책이 바뀌면 이 문서와 관련 ADR·runbook을
같은 변경에서 함께 갱신한다. 문서의 AWS 상태는 마지막 확인 시점의 snapshot이므로,
실제 변경 직전에는 AWS를 읽기 전용으로 다시 조회한다.

## 12. 2026-10-17 AI 자동 확장과 음성 연결 보호

사용자가 운영 최소 1개·최대 5개 자동 확장과 음성 연결 보호용 IAM 역할·권한,
이를 위한 코드·이미지 배포를 명시적으로 승인했다. 관련 작업은 T-047이며
상세 절차는 [AI autoscaling runbook](../docs/runbooks/ai-autoscaling.md)을 따른다.

| 항목 | development | production |
| --- | --- | --- |
| 클러스터 / 서비스 | `naembii-dev` / `naembii-ai-dev` | `naembii-prod` / `naembii-ai-prod` |
| 최종 태스크 정의 | `naembii-ai-dev:16` | `naembii-ai-prod:8` |
| 태스크 역할 | `naembii-ai-dev-task-role` | `naembii-ai-prod-task-role` |
| 설정 | 보호·연결 수 보고 활성, desired 1 | 보호·연결 수 보고 활성, min 1 / max 5 |
| 자동 확장 정책 | 등록하지 않음 | 연결 수 평균 20개, CPU 평균 60%, 메모리 평균 70% |
| 태그 전파 | `TASK_DEFINITION` | `TASK_DEFINITION` |

- 최종 ECR 태그: `naembii-ai:autoscaling-20261017-v2`.
- 동일 이미지 digest를 dev에서 검증한 후 prod로 승격:
  `sha256:1455df559e5accecfee3e35f62a943f371b30d138d25a02f1f19a9426329242f`.
- 태스크 사양은 기존 1 vCPU / 2GB를 유지했다. 기존 연결 상한·모델·음성·Backend·시크릿은 변경하지 않았다.
- 태스크 역할은 `ecs:GetTaskProtection`·`ecs:UpdateTaskProtection`만 각 환경의 task ARN에 허용하고,
  `aws:ResourceTag/naembii:service`가 해당 AI 서비스 이름과 일치해야 한다. 실행 역할의 시크릿 권한은 추가하지 않았다.
- 최초 음성 연결을 수락하기 전에 보호를 확인하고, 30초마다 120분 보호를 갱신한다.
  연결이 없어지면 보호를 해제한다. stdout EMF의 `Naembii/AI / ActiveConnections`는
  `ClusterName`·`ServiceName` 차원만 사용하며 유휴 0명도 보고한다.
- 운영 정책은 확장 cooldown 60초·축소 cooldown 300초, `DisableScaleIn=false`다.
  모든 관리 경보를 활성화했다. CloudWatch 평가 시간과 보호·드레인 때문에 축소는 즉시 일어나지 않는다.
- 유휴 상태에서 2개 태스크·2개 대상 healthy를 확인한 뒤 축소 유예를 해제했다.
  수동 축소 없이 `naembii-ai-prod-memory70` 정책이 23:08:50 KST에 desired 1로 조정했고,
  23:09:26에 scaling activity `Successful`, running 1·pending 0을 확인했다.
- 전체 455 tests, mypy 42 source files, Ruff·pre-commit, ARM64 컨테이너 보호/해제 smoke를 통과했다.
  실제 대규모 음성 부하의 확장 검증은 수행하지 않았다.
- 이번 이미지는 `ec4862e` 기준의 검증된 로컬 작업 트리에서 빌드했다. 같은 소스를 2026-10-26 `dev` 브랜치에
  커밋했고 PR #48로 main에 병합했다. 2026-10-27부터 운영은 이 소스가 들어간 main 빌드(`naembii-ai-prod:10`, §13)로 돈다.
- 이전 호환 이미지로만 되돌릴 때는 초기 보호 기능 없는 prod `:6` / dev `:14`와 구분한다.
  보호 기능 없는 이미지로 rollback할 경우 자동 축소부터 중지해야 한다.

최종 실행 상태·정책·경보·자동 축소 증거는
[운영 검증 snapshot](../docs/progress/artifacts/ai-autoscaling-2026-10-17.json)에 저장한다.

## 13. 2026-10-26 AI development 중지와 main→production 배포 전환

사용자가 비용을 줄이려고 AI development 서비스를 desired 0으로 내렸고, main 머지가 곧
production 배포가 되도록 파이프라인을 바꿨다(ADR 0009, T-041). 리소스는 지우지 않았다.

| 항목 | 상태(2026-10-26 읽기 전용 확인) |
| --- | --- |
| `naembii-ai-dev` 서비스 | ACTIVE, desired 0 / running 0, 마지막 태스크 정의 `naembii-ai-dev:16` |
| 남겨 둔 dev 리소스 | 대상 그룹, 공유 ALB HTTPS default 규칙(→ 대상 없는 dev 대상 그룹), `ai-dev.naembii.com` alias, Task SG, dev 역할 2개, 경보 2개, 로그 그룹, SSM |
| backend dev와 공유 | 클러스터 `naembii-dev`(`naembii-be-dev` 실행 중), SSM `/naembii/dev/jwt-secret`·`/naembii/dev/ai-service-credential`·`/naembii/dev/google-api-key` |
| AI dev 전용 SSM | `/naembii/dev/langfuse-secret-key`, `/naembii/dev/langfuse-session-pseudonym-key` |

- AI dev를 나중에 실제로 지우더라도 backend dev와 공유하는 클러스터와 SSM 세 개는 남긴다.
- 중지된 동안 `ai-dev.naembii.com`은 대상이 없는 대상 그룹으로 가서 응답하지 않는다.
  `ai.naembii.com`은 priority 10 Host 규칙으로 production 대상 그룹에 간다.
- 파이프라인: `main` push(이미지 입력 변경) → `naembii-ai-ci`로 빌드·ECR 푸시 →
  `naembii-ai-ci-prod`로 prod 롤아웃. `promote-prod.yml`은 삭제했다.
- 확인한 권한 공백(같은 날 병합 전에 해소 — 아래 기록): `naembii-ai-ci-prod`의 `iam:PassRole` 대상에 prod execution role만 있고,
  T-047에서 붙인 `naembii-ai-prod-task-role`이 없다(정책 문서 확인, IAM 정책 시뮬레이션
  `implicitDeny`). 새 revision 등록이 task role을 넘기므로 이대로는 자동 롤아웃이 태스크 정의
  등록에서 실패한다. 서비스 갱신 전에 멈추므로 운영 영향은 없다. main 병합 전에 PassRole
  대상에 task role을 추가해야 한다.

### 2026-10-26 첫 main→production 자동 배포 실패와 수정

2026-10-26 / production / `4e0839a` / `sha256:3e19d3a80e9b99a1bcb98ff6a16e841fca38c77b5989f43e368f5835fef6559e` / `naembii-ai-prod:9`(실패)

- 변경 이유: PR #48(호출어 대기 전환, 자동 확장 소스, main→production 배포 전환) 병합.
- 병합 전에 사용자 승인으로 PassRole 공백을 메웠다. Sid `PassProdRolesToEcsTasks`가 prod
  execution role과 task role을 모두 허용하고 `iam:PassedToService=ecs-tasks.amazonaws.com`
  조건은 그대로다. 정책 시뮬레이션에서 두 역할 모두 ECS tasks로는 `allowed`, Lambda로는
  `implicitDeny`였다.
- 검증 결과: 빌드·푸시는 성공했다. 새 revision `naembii-ai-prod:9`의 태스크는 시작하자마자
  종료 코드 3(`EssentialContainerExited`)으로 반복해서 종료했고, 안정화 대기가 10분 상한에
  걸려 실행이 실패했다. 기존 `naembii-ai-prod:8` 대상이 계속 healthy여서 ALB는 새 태스크로
  트래픽을 보내지 않았고, `/healthz`·`/readyz`는 내내 200이었다.
- 원인: 워크플로가 태스크 정의를 복사하면서 태그를 옮기지 않았다(`describe-task-definition`은
  `--include TAGS` 없이는 태그를 돌려주지 않는다). `prod:9`에 `naembii:service` 태그가 없어
  task role이 종료 보호를 거부했고, 앱은 트래픽을 받기 전의 보호 확인에서 시작을 멈췄다
  (uvicorn startup 실패 = 종료 코드 3). 로그는 외부 로거 본문을 가리므로 태스크 정의 태그
  비교로 원인을 확인했다.
- 수정: 워크플로가 마지막으로 배포가 끝난 태스크 정의를 기준으로 태그까지 옮기고
  (`naembii:change`는 `main-<커밋>`), 기준에 `naembii:service`가 없으면 등록 전에 멈춘다.
  CI 사용자에게 등록할 때만 태그를 붙이는 권한(`ecs:TagResource`, prod 태스크 정의 패밀리,
  `ecs:CreateAction=RegisterTaskDefinition`)을 더한다. 이 권한은 수정 병합 전에 있어야 한다.
- DNS 변경: 없음.
- rollback 기준: `naembii-ai-prod:8`. 수동 롤백은 하지 않고 circuit breaker 자동 롤백에 맡겼다.
  `prod:8`은 보호·연결 수 보고가 있는 이미지라 자동 축소를 멈출 필요가 없다.

### 2026-10-27 main→production 재배포 성공

2026-10-27 / production / `d14984d` / `sha256:d6ab703c3ea60c146d155a2da1cbd52d8b6707e915dd90965ec8cdd7feba3b38` / `naembii-ai-prod:10`

- 변경 이유: 태스크 정의 태그를 옮기도록 고친 워크플로(PR #49) 병합. 이미지는 PR #48의 호출어
  대기 전환(`assistant.standby`, 계약 1.2.0)과 자동 확장 소스를 담은 main 빌드다.
- 병합 전에 사용자가 `naembii-ai-ci-prod` 정책에 Sid `TagProdTaskDefinitionsOnRegister`를
  적용했다. live 정책은 준비한 문서와 같았고, 정책 시뮬레이션에서 prod 태스크 정의 등록 시
  태그는 `allowed`, `ecs:CreateAction` 조건이 없는 태그와 dev 패밀리는 `implicitDeny`였다.
- 검증 결과: build-and-deploy 실행 40349502617 성공(빌드·푸시 약 2분, 롤아웃 약 3분), main CI
  40349502503 성공. `prod:10`은 `naembii-ai-ci-prod`가 등록했고 `prod:8`과 다른 값은 image와
  `naembii:change`(`main-d14984d`)뿐이다. image는 ECR 태그 `d14984d`의 digest와 같다. 새 태스크에
  `naembii:service` 태그가 전파됐고 RUNNING/HEALTHY다. 트래픽을 받기 전 종료 보호 확인을
  통과했고(유휴라 보호는 꺼진 상태), 30초마다 `ActiveConnections`를 보고하며
  `ECS_CAPACITY_REPORT_FAILED`와 오류·경고 로그는 없다. deployment COMPLETED·failed 0, ALB에는
  새 대상 하나만 healthy, `/healthz`·`/readyz` 200. 자동 확장 대상 1~5와 정책 3개는 그대로다.
- 배포 동안 서비스 활성 연결은 최대 0이었다. 보호된 태스크가 없어 기존 `prod:8` 태스크는 보호
  대기 없이 내려갔고(컨테이너 종료 코드 0), 롤아웃은 10분 안정화 대기 상한 안에 끝났다.
- 운영 이미지가 이제 main에서 빌드되므로, main에 소스가 없어 보호·연결 수 보고가 빠질
  위험은 없어졌다(§12).
- 미완료: 운영 WebSocket·음성 왕복(§9.B 6~7)은 Google 호출을 줄이라는 요청에 따라 하지
  않았다. 기능 근거는 같은 소스의 main CI(40349502503)와 2026-10-26 실모델 평가다.
- DNS 변경: 없음.
- rollback 기준: `naembii-ai-prod:8`. 보호·연결 수 보고는 있지만 호출어 대기 전환(계약 1.2.0)은
  없는 이미지다. 되돌려도 자동 축소를 멈출 필요는 없다.
