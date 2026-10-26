# 0004. Trunk-keyed pipeline: a main merge authorizes development rollout

- Status: superseded by [0009](0009-retire-dev-and-deploy-main-to-production.md)
- Date: 2026-08-09
- Task: T-031

## Context

`deploy/build-image` deliberately stops at build+push: rollouts terminate
live cooking-voice sessions (graceful SIGTERM drain, T-010, is incomplete),
so rollout timing was reserved for a human. `deploy/README.md` additionally
requires explicit user approval for deployments. Meanwhile the CI/CD design
for T-031 settled on a trunk-keyed pipeline — one build per image-affecting
`main` commit, promoted by digest — because branch-pair mapping (dev branch →
dev env, main → prod) lets hotfixes that land on `main` directly reach
production without ever running in the development environment, which the
repository's actual history shows does happen.

A fully automatic pipeline needs an answer to: may it roll out to the
development environment without a per-deploy human approval?

## Decision

1. The pipeline is trunk-keyed. Every image-affecting push to `main` builds
   once, pushes the immutable commit-tagged image to ECR, and rolls that
   exact digest out to the **development environment** automatically
   (`.github/workflows/build-and-deploy.yml`).
2. **Merging to `main` is the developer's rollout-timing decision for
   development** (user decision, 2026-08-09). No separate per-deploy
   approval exists for the development environment; interrupting live
   development sessions is accepted there.
3. Production rollout stays human-timed and separately approved: a manually
   dispatched promotion workflow deploys the development-verified digest.
   Nothing in this ADR weakens `deploy/README.md`'s explicit-approval rule
   for production, and this decision is not a precedent for automating it.
4. `deploy/build-image` keeps excluding rollout. The rollout logic lives in
   the workflow, and the script's contract is unchanged.

## Consequences

- Documentation-only commits neither build nor deploy (workflow path
  filter), so merging docs does not restart the development service.
- A failed or rolled-back development rollout leaves the workflow red and
  blocks promotion; there is no second automatic recovery layer beyond the
  ECS deployment circuit breaker.
- Development configuration changes are not automated: the pipeline copies
  the currently running task definition and changes only the image digest.
  Config and secret changes remain a human path per `deploy/README.md`.
- When production promotion is automated (T-031 Phase 4), it must consume
  the digest verified in development, never rebuild.
