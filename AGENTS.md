# Naembii AI Service Engineering Guide

## Purpose and scope

This repository contains the AI service for Naembii. It is a production service,
not a prototype or an ADK demo. The first capability is a real-time cooking voice
assistant over WebSocket; later capabilities may use HTTP, asynchronous jobs,
scheduled work, or other transports.

Build the service so that a new AI capability can be added as an isolated
application module without changing the cooking-assistant domain or its public
contracts.

The cooking assistant is only the first capability of this AI server. Do not
design shared application infrastructure around cooking-only assumptions. Keep
capability-specific prompts, tools, policies, contracts, and runtime behavior
inside their module, while sharing only infrastructure that is genuinely common
across capabilities.

## Production concurrency and isolation

- This service must support many users cooking concurrently in production; it
  must never be designed as a single-user or single-session process.
- Each active cooking-assistant runtime must own isolated inbound and outbound
  queues, tasks, cancellation state, and trusted session context. Never use one
  mutable global queue or runtime object for all users.
- A slow, disconnected, or failing runtime must not block, cancel, corrupt, or
  leak data into another runtime. Apply per-runtime backpressure and bounded
  queues so one connection cannot consume unbounded process memory.
- Connection and runtime registries are process-local operational state only.
  Scope entries to an authorized live session, make concurrent access safe, and
  remove them deterministically on disconnect, cancellation, provider failure,
  and shutdown.
- Configure and enforce process-wide and per-principal concurrency limits, then
  reject or shed excess load with stable machine-readable errors. Do not rely on
  a single process or sticky routing for correctness.
- Per-runtime in-memory streaming queues are not a durable message-queue
  architecture. Do not introduce a shared broker, distributed queue, or generic
  orchestration framework unless a concrete capability requires one.

## Non-negotiable system boundaries

- The AI service **must not connect to the product database**. Do not add an ORM,
  database driver, migrations, repository layer, or database credentials here.
- The backend owns durable product state: authentication, authorization, users,
  cooking-session lifecycle, recipes, and completion transactions.
- The AI service obtains authorized session and recipe context only through
  versioned backend internal APIs. If a backend contract does not exist, define a
  typed port and document the required contract; never guess database fields or
  bypass the backend.
- The client owns player state. Video position, current step, timer state, and
  command results must come from client snapshots/read-backs, not be treated as
  durable AI-server state.
- Never trust a user ID, recipe ID, or session ID supplied in a model tool call.
  Derive identity and authorization from the verified access token and backend
  bootstrap result, then inject the trusted context server-side.

## Session terminology

Keep these three concepts separate in code, documentation, metrics, and logs.

1. **Product cooking session**: durable backend-owned lifecycle record.
2. **ADK session**: agent conversation/event state; Phase 1 may be process-local.
3. **Live provider connection**: a physical ADK-to-model connection that may be
   renewed independently of the product session and client WebSocket.

A client WebSocket or model-provider failure must not, by itself, change a
product cooking session to completed, cancelled, or expired.

## Architecture rules

- Keep transport, application use cases, domain rules, agent behavior, and
  external adapters separate. WebSocket handlers must be thin adapters, not the
  home of business logic.
- Keep ADK and model-provider details behind an adapter boundary. Application
  code must depend on explicit interfaces rather than a specific SDK object.
- Add capabilities under an explicit capability/module boundary. Do not introduce
  a generic multi-agent supervisor, plugin framework, event bus, cache, or queue
  until a concrete second use case requires it.
- Use typed Pydantic models at every network boundary. Version public WebSocket
  events and backend internal contracts from their first production use.
- Use stable machine-readable error codes and correlation IDs. Clients must not
  parse human-readable error messages.
- Design retries only for idempotent requests. Apply timeouts, cancellation, and
  bounded backoff to every external call.
- Treat process-local runtime state as disposable. It must be cleaned up on
  disconnect, cancellation, deployment shutdown, and provider failure.

## Configuration, secrets, and hard-coding

- Do not scatter mutable values in source code. Model IDs, provider settings,
  endpoint URLs, JWT verification algorithms and shared-secret references,
  feature flags, audio limits, rate limits, timeouts, retry policies, and
  operational thresholds belong in typed settings or deployment configuration.
- Configuration has one typed entry point. Validate it at process startup and
  fail closed when required production configuration is missing.
- Never commit credentials, tokens, private keys, AWS access keys, production
  URLs, or real user data. Do not create or commit an `.env.example` unless the
  project decision changes.
- For AWS, use workload identity/IAM roles and deployment-managed secret
  injection such as Secrets Manager or Parameter Store. Application code must not
  embed cloud credentials or depend on a developer machine profile.
- Do not make immutable domain invariants configurable merely to avoid literals.
  Put invariant rules in one named domain policy with tests; put genuinely
  environment- or product-variable values in configuration.

## Security and privacy

- Align client access-token verification with the current `../naembii-be`
  contract until that backend contract is deliberately revised:
  - The backend signs access JWTs with HS256. Its committed configuration uses a
    30-minute access-token TTL, while the token's `exp` claim remains the source
    of truth for an individual token.
  - Access JWTs contain `sub` (user UUID), `role`, `iat`, and `exp`. They do not
    currently contain `iss`, `aud`, `token_type`, or `kid`.
  - `GUEST` and `MEMBER` tokens use the backend's user `JWT_SECRET`. `ADMIN`
    tokens use a separate `ADMIN_SECRET`, and the backend rejects an `ADMIN`
    role signed with the user key as well as a non-admin role signed with the
    admin key.
  - Refresh tokens are opaque 256-bit random values, not JWTs. The backend stores
    only their SHA-256 hashes, and refresh tokens must never be sent to or
    accepted by the AI service.
- Verify WebSocket bearer tokens locally with the same user `JWT_SECRET` as the
  backend. Pin the algorithm allowlist to exactly HS256; verify the signature and
  require valid `exp`, `sub`, `iat`, and `role` claims; validate `sub` as a UUID;
  accept only `GUEST` or `MEMBER`; and reject `ADMIN`. Never decode a token
  without signature verification.
- Do not add a JWKS endpoint, token-introspection API, or client-token forwarding
  path solely for this integration. Do not require claims the backend does not
  issue. Keep the existing local-verification boundary and inject the shared
  secret through typed settings and deployment-managed secret configuration.
- Give the AI service only the user `JWT_SECRET`, never `ADMIN_SECRET`. Both
  services must receive the same environment-specific secret value, and a
  rotation requires coordinated backend and AI rollout because existing access
  tokens become invalid.
- The accepted HS256 trade-off is explicit: compromise of the AI process can
  expose the cryptographic ability to sign ordinary-user JWTs even though the AI
  application exposes no token-issuing feature. For the current minimal backend
  integration, treat the AI service and the backend's ordinary-user token issuer
  as one trust boundary; the separate admin signing key remains outside it.
- Authenticate backend internal API calls with a dedicated service identity; do
  not forward refresh tokens to the AI service.
- Do not persist raw audio, transcripts, access tokens, authorization headers, or
  unredacted prompts unless an explicit retention policy and product requirement
  are approved.
- Use structured logs. Redact secrets and PII; use a hashed/pseudonymous user
  identifier for observability where user correlation is needed.
- Enforce request/frame size limits, input validation, connection limits, and
  rate limits at the edge. Treat all client and model output as untrusted input.

## ADK and real-time runtime

- Use ADK as the agent runtime; do not replace it with a direct provider
  WebSocket implementation for the cooking assistant.
- Production traffic is served by this service's API application. `adk web` is a
  local development/debugging aid, never the production server.
- Configure provider/model behavior through settings and isolate prompt/tool
  definitions by capability. Prompt changes are production behavior changes and
  require review and evaluation coverage.
- Ensure each live runtime has explicit ownership of its tasks, queues, and
  cleanup path. Cancellation must propagate to child tasks and outbound streams.
- Record only safe operational metadata for traces. Keep product session IDs and
  trace IDs consistent across backend calls, ADK runs, and observability.

## AWS deployment rules

- The service is container-first and stateless outside explicitly documented
  process-local live runtime state. Do not assume a fixed host, local filesystem,
  a single worker, or a sticky deployment instance.
- Keep AWS-specific provisioning and deployment definitions outside domain and
  application code. Do not couple business logic to ECS, EKS, Lambda, ALB, or a
  particular deployment product before that choice is made.
- Expose health and readiness checks. Readiness must fail when required runtime
  configuration or essential dependencies are unavailable.
- Handle `SIGTERM` gracefully: stop accepting new connections, close/drain live
  runtimes within a configured deadline, and release resources.
- Emit JSON logs to stdout/stderr and expose metrics/traces through adapters so
  deployment observability can change without rewriting application logic.

## Python and dependency workflow

- Use `uv` exclusively for Python environments and dependency management.
- Declare direct dependencies in `pyproject.toml`; commit `uv.lock` once it is
  generated. Do not add `requirements.txt`, run bare `pip install`, or hand-edit
  a lock file.
- Use `uv sync` to create/update the environment and `uv run ...` for project
  commands. Upgrade dependencies intentionally, review their release notes, and
  run the full validation suite after an upgrade.
- After the first `uv sync`, run `uv run pre-commit install --install-hooks`.
  The shared `.pre-commit-config.yaml` is the source of truth for local commit
  and push checks; run `uv run pre-commit run --all-files` after changing it.
- Keep runtime dependencies minimal. Add a dependency only when a concrete
  production use case owns it; prefer standard-library functionality when it is
  sufficient and maintainable.

## Quality, testing, and change discipline

- Use Python type hints for application code. Keep async I/O non-blocking and
  make ownership/cancellation of background tasks explicit.
- Write all code comments in Korean. Keep them concise and use plain language so
  a first-time reader can immediately understand what the code does and why it
  exists; do not merely restate obvious syntax.
- Run formatting, linting, type checking, unit tests, integration tests, and
  contract tests appropriate to the change before considering work complete.
- Contract changes require: schema update, compatibility decision, backend/client
  communication, and tests for success and failure paths.
- Agent prompt, tool, or safety-policy changes require evaluation scenarios that
  cover normal behavior, ambiguous requests, unsafe requests, tool failure, and
  client command failure.
- Prefer small vertical slices over broad untested scaffolding. Do not claim a
  dependency, external API, or deployment path works without exercising it.
- Commit convention: one-line messages in the form
  `<type>: <english summary> (<한국어 요약>)` with conventional types
  (feat/fix/docs/test/chore/refactor). Write for readers outside this
  repository's task board — never reference internal task IDs (T-NNN) in a
  commit message; task traceability lives in `docs/progress/`. Commits are
  authored solely under the human contributor's name with no AI co-author
  trailers.
- Do not perform AWS deployments, modify production data, or rotate credentials
  without explicit user approval.

## Documentation expectations

- Keep architecture decisions, public WebSocket protocol, backend internal API
  contracts, and operational runbooks in version-controlled documentation.
- Document why a boundary or trade-off exists, not only what a module currently
  does. Update documentation in the same change as behavior or contract changes.
- When requirements are ambiguous, surface the decision and its consequences
  before encoding a hard-to-reverse implementation choice.

## Task, issue, and change handoff

- `docs/tasks.md` is the single source of truth for work state. Keep material
  repository work mapped to a permanent T-NNN task and keep issue-only work
  represented there as well.
- Before every commit and pull request action, run the repository workflow in
  `.claude/skills/naembii-change-sync/SKILL.md`.
- In the same change, synchronize the affected task state, append-only progress
  evidence, and any changed contract, ADR, runbook, or schema. Do not create
  empty progress entries for trivial changes that affect no tracked task.
- When GitHub writes are authorized, keep linked issue scope and status aligned
  with the repository records. Never close an unresolved issue; require the
  solution on the intended branch and checkable completion evidence.
