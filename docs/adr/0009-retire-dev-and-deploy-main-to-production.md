# 0009. Retire the AI development environment and let a main merge deploy production

- Status: accepted
- Date: 2026-10-26
- Task: T-041
- Supersedes: [0004](0004-trunk-keyed-dev-rollout.md)

## Context

ADR 0004 made every image-affecting push to `main` roll out to the AI
development environment. Production was then promoted by hand from the digest
that development was running. On 2026-10-26 the user decided that the AI
development environment is no longer used and stopped its service to save
cost.
The user asked for either of two outcomes: a `main` merge deploys production
directly, or continuous deployment is removed.

The manual promotion workflow reads the digest the development service runs,
so it cannot work without that environment. Removing deployment automation
altogether would leave `main` and production drifting until someone remembers
to deploy. Production already sits behind the same safety checks the
development rollout used: the running task definition is copied with only the
image digest changed, the deployment circuit breaker rolls back failures, and
the canonical host must answer `/healthz` and `/readyz`.

## Decision

1. Stop the AI development runtime instead of deleting it. Its ECS service runs
   zero tasks and no pipeline deploys to it. Its other resources stay because
   they cost almost nothing while stopped, and the backend development service
   shares some of them (the `naembii-dev` cluster and three `/naembii/dev/` SSM
   parameters). The separate internal-test environment is not part of this
   decision.
2. Every image-affecting push to `main` builds the image once and rolls that
   digest out to production automatically. Merging to `main` is the human
   decision that times a production rollout.
3. The build job uses the ECR-only CI user and the rollout job uses the
   production-only CI user. The manual promotion workflow is removed.
4. Rollout mechanics stay as they were: copy the running task definition,
   change only the image digest, keep the circuit breaker with rollback,
   require the new revision to be PRIMARY, and check the canonical host.

## Consequences

- There is no pre-production runtime. Integration problems now surface in
  production, so verification moves before the merge: PR and `dev` branch CI,
  the local harness, and targeted real-model checks.
- Every image-affecting `main` merge replaces production tasks. Active voice
  connections keep their task alive through task protection (ADR 0007), so a
  rollout can wait for them and the workflow's stability wait can run long.
- GitHub Releases are no longer created on each production rollout. Rollout
  history is the Actions run, the ECS deployment history, and the
  commit-tagged ECR image.
- The development deployment permissions of the CI users become unused. They
  can be removed if the development resources are ever deleted.
- Revisit when a second runtime is needed again, for example for client
  integration or load testing, or when a failed production rollout shows that
  a staging step is worth its cost.
