# Documentation Index

- [tasks.md](tasks.md) — 작업 상태 단일 진실 공급원 (Now/Next/Later/Done)
- [progress/](progress/) — 태스크별 append-only 실행 기록 (`T-NNN-<slug>.md`)
- [adr/](adr/) — 결정 기록 (재작성 금지, supersede로만 변경)
  - [0001 — Agent workflow skills and worklog](adr/0001-agent-workflow-skills-and-worklog.md)
  - [0002 — Internal iOS test deployment on ECS](adr/0002-internal-test-deployment-on-ecs.md)
  - [0003 — HS256 local token verification](adr/0003-hs256-local-token-verification.md)
  - [0006 — Cooking companion conversation scope](adr/0006-cooking-companion-conversation-scope.md)
  - [0007 — Protect live connections during scale-in](adr/0007-protect-live-connections-during-scale-in.md)
  - [0008 — Silent standby client command](adr/0008-silent-standby-client-command.md)
  - [0009 — Retire dev and deploy main to production](adr/0009-retire-dev-and-deploy-main-to-production.md)
- [contracts/](contracts/) — WebSocket 프로토콜·backend internal API 계약 문서
  - [Cooking Assistant WebSocket v1 정상 흐름](contracts/cooking-assistant-websocket-v1.md)
  - [Backend Internal API — AI Session Bootstrap](contracts/backend-internal-api.md)
- [specs/](specs/) — 코드에서 생성해 GitHub로 공개하는 기계 판독 API 명세
  - [Cooking Assistant WebSocket AsyncAPI](specs/cooking-assistant-websocket-v1.asyncapi.yaml)
- [runbooks/](runbooks/) — 운영 절차
  - [AI autoscaling](runbooks/ai-autoscaling.md) — 1~5개 확장·축소, 활성 음성 연결 보호와 rollback
  - [API contract maintenance](runbooks/api-contract-maintenance.md) — AsyncAPI 생성·검증과 HTTP 문서 접근 정책
  - [Local run](runbooks/local-run.md) — 로컬 실행과 설정 계층(config.yaml + config.local.yaml)
  - [Internal test deploy](runbooks/internal-test-deploy.md) — 내부 테스트용 ECS Fargate 배포 절차
- [Deployment policy](../deploy/README.md) — 환경 분리, AWS 리소스 이름,
  이미지 승격, DNS 전환 및 현재 배포 상태의 운영 정본
