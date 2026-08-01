# Backend Internal API — AI Session Bootstrap

- Upstream source: SwaggerHub `asm-308/naembii-cooking-assistant-rest` 1.0.0 (OpenAPI 3.1.0)
- Last verified: 2026-07-23
- Consumer in this repository: `SessionBootstrap` port
  (`src/naembii_ai/modules/cooking_assistant/application/ports.py`) and its HTTP
  adapter.

## Scope

The AI service calls exactly one backend internal endpoint in Phase 1:

```
POST /internal/v1/ai-sessions/bootstrap
```

Client-facing cooking-session endpoints (`/v1/cooking-sessions`, `.../complete`)
are documented in the same OpenAPI spec but are **not** called by the AI
service; they are listed there for end-to-end context only.

## Semantics the schema cannot express

- The AI service calls bootstrap **once per WebSocket attach**, after fully
  verifying the client access token. `verifiedUserId` is always the verified
  token subject — never a value taken from a client event or model output.
- `cookingSessionId` is untrusted client input; the backend is the authority
  that validates ownership, `ACTIVE` status, and its own TTL policy.
- Authentication uses a dedicated AI service identity
  (`serviceBearerAuth`); client refresh tokens are never forwarded.
- `X-Correlation-Id` is required on every call and echoed in responses; the AI
  service generates one UUID per attach and reuses it across related logs.
- The call is a validation-and-read operation with no durable side effects, so
  it is treated as idempotent: bounded retry with backoff is allowed within the
  attach timeout. Timeouts come from `BackendSettings`
  (`connect_timeout_seconds`, `request_timeout_seconds`).
- A bootstrap failure closes only the WebSocket attach attempt. It must never
  mutate or be interpreted as a change to the product cooking session.

## Error contract

Error bodies follow `ErrorResponse` (`code`, `message`, `correlationId`,
optional `details`). `code` is the only machine-readable field; `message` is
diagnostic text and must not be parsed or logged verbatim if it could contain
user data.

## Open questions

- HTTP status ↔ domain `code` mapping is explicitly "to be agreed" in the
  upstream spec (`DraftError`). Until agreed, the adapter maps any non-200 to
  an internal `SessionBootstrapError` without branching on `code`.
  (Owner: backend team; status: unresolved)
- The service-identity mechanism behind `serviceBearerAuth` is deployment
  configuration; the concrete issuance/rotation flow is undecided.
  (Owner: backend/infra; status: unresolved)
- ~~Client access-token claim contract~~ resolved 2026-08-01: the backend
  signs access JWTs with HS256 (user `JWT_SECRET`) and issues exactly `sub`
  (user UUID), `role`, `iat`, `exp` — no `iss`, `aud`, `token_type`, or `kid`.
  Refresh tokens are opaque values and never reach the AI service. The AI
  service verifies locally with the shared user secret and accepts only
  `GUEST`/`MEMBER` roles (see the repository `AGENTS.md` security section for
  the accepted trust-boundary trade-off).
