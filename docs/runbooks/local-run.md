# Local run — cooking assistant AI service

Start the service on a developer machine and smoke-test the HTTP endpoints
and the WebSocket connection flow.

## Configuration layering

Settings resolve in priority order (highest first):

1. Environment variables — `NAEMBII_AI_*`, nested keys joined with `__`
   (e.g. `NAEMBII_AI_AGENT__MODEL`).
2. YAML files, deep-merged: `config.local.yaml` overrides `config.yaml`.
   - `config.yaml` — committed, shared, non-secret operational defaults.
   - `config.local.yaml` — gitignored, per-developer values. Optional; a
     missing file is silently skipped.

Values absent from the shared `config.yaml` (`environment`, `auth.*`,
`backend.base_url`, `backend.service_credential`, `agent.model`) must come
from `config.local.yaml` or environment variables. Startup fails closed if
any required value is missing.

## Preconditions

- `uv sync` has been run at the repository root.
- `config.local.yaml` exists at the repository root. Template:

```yaml
environment: local

auth:
  # Replace with the backend dev auth server values to verify real tokens.
  issuer: https://auth.example.test
  audience: naembii-ai
  jwks_url: https://auth.example.test/.well-known/jwks.json

backend:
  base_url: https://backend.example.test
  service_credential: local-dev-credential

agent:
  model: gemini-live-2.5-flash-native-audio

server:
  host: 127.0.0.1
  port: 8000

observability:
  log_level: DEBUG
```

- Never commit `config.local.yaml` and never put production credentials or
  URLs in it. Do not create an `.env.example` (project decision).

## Start

```bash
uv run naembii-ai
```

or choose host/port on the command line:

```bash
uv run uvicorn naembii_ai.main:create_production_app --factory \
  --host 127.0.0.1 --port 8000
```

## Verify

```bash
curl http://127.0.0.1:8000/healthz   # {"status":"ok"}
curl http://127.0.0.1:8000/readyz    # {"status":"ready"}
```

A WebSocket connection to `/v1/ai/realtime` without a valid access token is
rejected during the handshake with HTTP 403 (authentication runs before the
socket is accepted, so no WebSocket close code is observable in this case).

## Scope of a local smoke test

Works with placeholder values and no external dependencies:

- Fail-closed configuration validation at startup.
- `/healthz`, `/readyz`.
- WebSocket authentication rejection and frame-size limits.

Requires real dependencies:

- Token verification: reachable JWKS (`auth.*`) issued by the backend auth.
- `session.attach`: the backend bootstrap API
  (`POST /internal/v1/ai-sessions/bootstrap`) must respond at
  `backend.base_url`.
- Gemini Live connection: `GOOGLE_API_KEY` (AI Studio) or
  `GOOGLE_GENAI_USE_VERTEXAI=true` + `GOOGLE_CLOUD_PROJECT` +
  `GOOGLE_CLOUD_LOCATION` (Vertex) in the process environment. Google
  credentials are read by google-genai directly and are intentionally not
  part of the `NAEMBII_AI_*` settings.

Until T-008 lands, the assistant does not stream audio back; the reachable
flow ends at `assistant.ready`.

## Stop / rollback

Stop with Ctrl+C — uvicorn drains live connections within
`realtime.shutdown_grace_seconds`. Nothing persistent is created; deleting
`config.local.yaml` returns the checkout to a clean state.
