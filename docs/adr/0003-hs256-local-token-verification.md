# 0003. Verify backend access tokens locally with the shared HS256 user secret

- Status: accepted
- Date: 2026-08-01
- Task: T-030
- Supersedes: the token issuance/verification arrangement of ADR 0002
  (JWKS endpoint, RS256, fingerprint `kid`, in-memory harness signing key,
  and stop-before-start as a token-correctness requirement). ADR 0002's
  deployment topology otherwise stands.

## Context

The AI service was built against an assumed auth contract (RS256, JWKS,
`iss`/`aud`/`token_type` claims) before the backend's real contract existed.
The backend (`../naembii-be`) now issues access JWTs signed with **HS256**
using a user-scoped `JWT_SECRET`, with claims exactly `sub` (user UUID),
`role`, `iat`, `exp` — no `iss`, `aud`, `token_type`, or `kid`, and no JWKS
or introspection endpoint. `ADMIN` tokens use a separate `ADMIN_SECRET`, and
refresh tokens are opaque values that never reach this service. The goal,
decided by the user on 2026-08-01, is to run backend and AI together with
minimal changes on both sides: the backend keeps its issuer as is, and the
AI adapts its verification.

## Decision

1. The AI service verifies client access tokens **locally** with the same
   user `JWT_SECRET` as the backend, injected through typed settings
   (`auth.jwt_secret`) and deployment-managed secrets. No JWKS fetch, no
   network dependency in the verify path.
2. The algorithm allowlist is a **code invariant** pinned to exactly HS256
   in the verifier adapter, not a setting — the backend contract admits one
   value, and a configurable list would only enable silent misconfiguration.
3. Verification requires `exp`, `sub`, `iat`, `role`; validates `sub` as a
   UUID; accepts only `GUEST` and `MEMBER`; rejects `ADMIN` and unknown
   roles. Claims outside the contract (`iss`, `aud`, `token_type`) are
   ignored so an additive backend change cannot become a full auth outage.
4. `auth.jwt_secret` enforces a 32-character minimum, mirroring the
   backend's jjwt 256-bit floor, and clock skew tolerance is a bounded
   setting (`clock_skew_leeway_seconds`, default 30s, max 300s).
5. The internal-test harness mints backend-shaped HS256 tokens with
   `HARNESS_JWT_SECRET`; deployment injects one shared value
   (`user-jwt-secret`, SSM Parameter Store — chosen over Secrets Manager on
   2026-08-01: free standard parameters, no rotation machinery needed) into
   both containers. Tokens now survive task replacement, multiple tasks can
   verify each other's tokens (T-024 resolved), and stop-before-start remains
   only as a cost choice.

## Consequences

- **Accepted trade-off (user decision):** the AI process holds symmetric
  signing material, so its compromise exposes the ability to sign
  ordinary-user JWTs even though the AI exposes no token-issuing feature.
  For this integration, the AI service and the backend's ordinary-user token
  issuer are one trust boundary; the admin key stays outside it. Mitigations
  today: separate `ADMIN_SECRET` never injected here, 30-minute access TTL,
  and secret rotation via coordinated backend+AI rollout.
- Rotating `JWT_SECRET` invalidates outstanding access tokens and requires
  both services to receive the new value together.
- Moving back to asymmetric verification (JWKS) is a deliberate backend
  contract revision, not a configuration change.
