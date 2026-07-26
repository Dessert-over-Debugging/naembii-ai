# 0002. Run internal iOS testing on one ECS task holding the service and a promoted test harness

- Status: accepted
- Date: 2026-07-26
- Task: T-021

## Context

The iOS client needs to exercise the cooking assistant against a deployed AI
service. No backend and no auth server exist yet, and production security
review is explicitly out of scope for this deployment.

Speed is the stated priority: a domain is planned but not yet purchased, and
the user chose (2026-07-26) not to block this test on DNS and certificate
setup. That choice removes transport encryption from the public path, so the
protections that would otherwise be secondary — network-level access control
and short credential lifetimes — become the only ones present.

Three dependencies must be satisfied for a single voice session to work, and
all three are currently absent in any deployed environment:

1. **A token issuer.** The WebSocket handshake is rejected before HTTP 101
   unless `Authorization: Bearer` carries a token that verifies against
   `auth.jwks_url` (`api/v1/websocket.py`, `adapters/jwt_token_verifier.py`).
2. **A JWKS endpoint.** Signature verification resolves the key lazily on the
   first handshake, so the endpoint must be reachable from the service.
3. **A backend bootstrap endpoint.** `session.attach` calls
   `POST /internal/v1/ai-sessions/bootstrap`; its response *is* the recipe,
   steps, and ingredients in the system prompt, and its step-index set is what
   `cooking.step.go_to` validates against. Without it every session fails
   closed with `SESSION_BOOTSTRAP_FAILED` and close 1011. The service has no
   other path to recipe context — a client-side fixture cannot substitute,
   because the model is never given the client's copy.

`tests/manual/harness_server.py` already stands in for all three locally, but
only as a single-developer aid: it binds `127.0.0.1`, exposes no token
endpoint (minting happens only inside the browser proxy), mints one fixed
`sub`, generates its RSA key in process memory under a constant `kid`, and has
no health endpoint.

Alternatives considered:

- **Two images, two services.** A cleaner boundary between service and test
  scaffolding, rejected because it doubles build and deploy surface for a
  short-lived internal test, and the harness must be co-resident with the
  service anyway for the loopback contract below to hold.
- **Harness as an ordered/init container.** Rejected: the service calls the
  harness on *every* connection (JWKS, bootstrap), not once at startup.
- **Point the service at a real dev backend.** No such backend exists.
- **Ship the harness inside the production image.** Rejected: it would put a
  token-minting issuer in the artifact intended for production.

## Decision

### 1. Topology

One internal-test image, one ECS task, two containers running the *same image
digest* under different commands, both `essential`:

| Container | Command | Port |
| --- | --- | --- |
| `ai-server` | `/app/.venv/bin/naembii-ai` | 8000 |
| `harness` | `/app/.venv/bin/python -u /app/tests/manual/harness_server.py` | 8800 |

Neither container's start is ordered relative to the other. `awsvpc` gives
both containers one network namespace, so the service reaches the harness over
loopback: `auth.jwks_url = http://127.0.0.1:8800/jwks.json` and
`backend.base_url = http://127.0.0.1:8800`. `auth.issuer` is a string
comparison against the token claim and is set to the public hostname, not the
loopback URL.

The image is tagged and treated as **internal-test only**. It is never
promoted to a production environment; the production image target, when it
exists, excludes `tests/`.

### 2. Harness surface

The harness is promoted from a local aid to a deployed internal-test issuer
and backend stand-in. Its public surface is bounded to exactly two paths at
the load balancer; everything else stays task-local.

| Path | Reachable from | Status |
| --- | --- | --- |
| `POST /internal-test/v1/access-tokens` | Internet, gated | **new** |
| `GET /healthz` | Load balancer health check | **new** |
| `GET /jwks.json` | Task loopback only | exists |
| `POST /internal/v1/ai-sessions/bootstrap` | Task loopback only | exists |
| `GET /mock/v1/*` | Task loopback only | exists, unused by iOS |
| `WS /proxy`, `GET /` | Task loopback only | exists, browser-only |

Changes the promotion requires:

- **Token endpoint.** Request carries a caller-stable installation
  identifier; the harness derives a pseudonymous `sub` from it. A per-request
  random `sub` is rejected as a design: it would let one device bypass
  `max_connections_per_principal` by re-requesting. The response carries the
  token, its type, and its lifetime, with `Cache-Control: no-store`. Neither
  the token nor the gate header is ever logged.
- **Gate.** The endpoint requires a deployment-injected shared test key
  header. A shared key extractable from an app binary is not authentication;
  it is a floor that stops opportunistic scanning, and it is paired with a
  source-IP allowlist on the load balancer where the testers' egress IP is
  stable.
- **`kid` is derived from the public key's fingerprint, not a constant.**
  `PyJWKClient(cache_keys=True)` memoizes the resolved key per `kid` in an
  `lru_cache` with no expiry, so a regenerated key under a reused `kid` would
  leave the service verifying new tokens against a dead one — silently, and
  until the service process itself restarts. A fingerprint `kid` turns that into
  a cache miss, which makes the client refetch the JWKS and recover on its own.
- **The signing key itself stays in task memory.** That is safe only because one
  task exists at a time: stop-before-start replacement keeps two tasks from
  overlapping, and marking both containers `essential` means ECS replaces the
  whole task rather than restarting the harness beside a running service. Task
  replacement invalidates outstanding tokens, and clients recover by requesting
  a new one. Running more than one task requires injecting a shared key first.
- **The token subject is self-asserted and is not a trust boundary.** The
  harness derives `sub` from a caller-supplied installation identifier, so
  anyone holding the shared key can present themselves as a different principal.
  The per-principal connection limit is therefore a courtesy between testers,
  not a control; the real bound on concurrent model sessions is the process-wide
  `max_connections`. Issuance is rate-limited so a looping client cannot stall
  the harness's other routes; it does not bound model spend, because an issued
  token stays usable — `max_connections` is what caps concurrent sessions.
- **Fixture invariants at startup.** The harness validates the raw catalog
  before deriving any lookup table from it — at least one recipe, unique recipe
  ids, at least one step per recipe, at least one ingredient — and fails to
  start otherwise. Validating the derived table instead would be too late: it is
  keyed by recipe id, so duplicates would already have silently overwritten each
  other. Invariants the code produces rather than reads (step indices come from
  `enumerate`, session ids from `uuid5`) are not re-checked; the one hand-written
  session id is.

### 3. Recipe fixture agreement

The harness fixture is the AI service's only source of recipe truth, so the
iOS fixture and the harness fixture must agree on a named projection:
`recipeId`, `cookingSessionId`, recipe name and summary, ingredient names and
quantities, and the step set (count, zero-based `stepIndex`, order, and
instruction text). Fields the model never sees — home layout, channel,
difficulty — may differ.

Disagreement is silent and total: the assistant narrates a different dish than
the screen shows, the client's `current_step_index` means a different step to
the model than to the user, and a model-issued `cooking.step.go_to` moves the
app to the wrong place. iOS obtains valid `cookingSessionId` values from the
harness fixture; it does not invent them.

The two fixtures are already derived from the same source data (confirmed
2026-07-26), so the harness copy is canonical and iOS conforms to it. What
remains is a check of the projection above before the first test, not a
migration.

### 4. Edge and lifecycle

- The client connects over plaintext `ws://` and `http://` to the load
  balancer's own DNS name. A managed public certificate cannot be issued for
  that name, so TLS would require the domain this test deliberately skips.
  Tokens, the gate key, raw audio, and transcripts therefore cross the public
  internet unencrypted, and the iOS development build carries an App Transport
  Security exception scoped to `elb.amazonaws.com` — never
  `NSAllowsArbitraryLoads`, and never in a distribution build.
  Three controls compensate and are not optional under this choice:
  a load-balancer security group restricted to the testers' egress addresses,
  a token lifetime short enough that a captured token expires within the test
  window, and a process connection limit sized to the tester count rather than
  left at its shared default. When the domain lands, this reverses to TLS at
  the load balancer with no change to the containers.
- Listener rules expose `/v1/ai/realtime` to the service target group and the
  token path to the harness target group; everything else returns a fixed 404.
  Health checks bypass listener rules, so `/readyz` (service) and `/healthz`
  (harness) remain usable per target group.
- Load balancer idle timeout is raised above its default. uvicorn's WebSocket
  keepalive ping (20s by default in the locked version) refreshes the idle
  timer during silence, but the deployment does not rely on a library default
  it does not pin.
- `ws_max_size` is pinned to the public frame limit. uvicorn's default 16 MiB
  lets a frame be assembled in memory before the application's 64 KiB check
  rejects it — acceptable on a laptop, an amplification surface on the public
  internet.
- Deployment interrupts live sessions. uvicorn closes existing WebSockets with
  1012 *before* the application's lifespan shutdown runs, so
  `realtime.shutdown_grace_seconds` drains internal runtime state rather than
  gracefully finishing user sessions. `stopTimeout` is therefore set well
  above that grace value, and testers are told that a deploy ends the session.
- Desired count is 1 with stop-before-start replacement. Scaling to zero is
  the kill switch when testing is not in progress; the deployment is not left
  running idle against live model quota.

### 5. Build inputs

The image installs from the lock file (`uv sync --locked --no-dev`) and copies
only what runs: the package source, `pyproject.toml`, `uv.lock`, `config.yaml`,
and the three harness files (`harness_server.py`, `mock_recipes.json`,
`harness.html`). `config.yaml` sits at the working directory because settings
resolve YAML by relative path; every value absent from it arrives as an
environment variable, and secrets arrive from the deployment secret store, never
from the image or the repository.

A `.dockerignore` allowlist is a precondition of the first build, not a
follow-up. `docker build` does not honour `.gitignore`, and a working tree
routinely holds an untracked `.env` (model credentials) and `config.local.yaml`
(local endpoints) that would otherwise be copied into a published layer.

Deployment inputs live together under `deploy/` — `deploy/Dockerfile` and
`deploy/ecs/task-definition.json` — and every build runs from the repository
root with `-f deploy/Dockerfile`, because the context is the root. The
`.dockerignore` stays at the root and does not move with the Dockerfile: the
exclusion list belongs to the build context, not to the Dockerfile, and the
`<name>.dockerignore` file that would let it sit beside the Dockerfile is read
only by BuildKit. Measured on Docker 28.5.1: with `DOCKER_BUILDKIT=0` that file
is ignored and a context-root `.env` lands in the image, with no warning. A
silent secret leak is not an acceptable price for tidier file placement.

## Consequences

- The harness stops being purely a local aid. `tests/README.md` and
  `docs/runbooks/local-run.md` say it must never run against a non-local
  endpoint; that statement narrows to "never against production or staging",
  and the internal-test deployment becomes a documented exception with its own
  runbook.
- Test-directory code becomes a deployed artifact. This is accepted only under
  the internal-test tag; keeping the harness under `tests/manual/` (rather than
  moving it into `src/`) preserves the signal that it is not product code, at
  the cost of a packaging boundary that must be re-cut when a production image
  target appears.
- Readiness stays a weak signal. `/readyz` reports adapter wiring, not model
  reachability: a task with an invalid model credential still reports ready and
  fails every session at `assistant.ready`. Deployment success is judged by an
  end-to-end check (mint a token, connect, attach, reach ready, exchange one
  utterance, close), not by a green health check.
- Remote failure diagnosis is limited until T-011 lands. Application logs
  attach `error_code` and `correlation_id` via logging `extra`, which the
  current default formatter drops; handshake-time rejections (bad token,
  connection limit) never reach the client as a close code at all, so without
  structured output a tester's "it will not connect" is hard to resolve.
- Session length is bounded by memory, not by policy. ADK 2.5.0 accumulates
  input audio for the life of an ADK session (T-016). Accumulation tracks time
  spent streaming, not wall-clock session length, so the agreed scale below is
  expected to fit; a task memory alarm carries that expectation instead of
  T-016 blocking the deployment, and the first long session is measured rather
  than assumed.
- Revisit triggers: a real backend or auth server becoming available (the
  harness's reason to exist disappears), a second concurrent task becoming
  necessary (the loopback contract and the single-task key assumption both
  break), the planned domain landing (plaintext reverses to TLS), or this
  deployment outliving the internal test window (the gate, which is a floor and
  not authentication, stops being adequate).

## Agreed parameters

Confirmed by the user on 2026-07-26:

| Parameter | Value |
| --- | --- |
| Public endpoint | Load balancer DNS name, plaintext — no domain or certificate |
| Model credential | AI Studio API key, injected from Secrets Manager into `ai-server` only |
| Recipe fixture | Harness copy is canonical; iOS already shares the same source data |
| Scale | Sessions up to ~30 minutes, one connection per tester; process limit 30 (raised from 5 on 2026-07-27) |

The scale figure sets the process connection limit and the task memory alarm;
it is a sizing input, not an invariant. The limit was raised to 30 to stop the
tester count from being the thing that blocks a test. It is now well above the
expected load rather than matched to it, so the task memory alarm — not the
connection limit — is what will surface an overload first, and the alarm
threshold assumes far fewer than 30 concurrent sessions on a 2 GiB task while
T-016 is open.
