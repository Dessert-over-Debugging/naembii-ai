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
  # The backend's user JWT_SECRET for the target environment. To verify real
  # backend dev tokens, use that server's value; for the local harness, use
  # the harness default below ("Browser voice harness").
  jwt_secret: local-harness-jwt-secret-for-dev-only

backend:
  base_url: https://backend.example.test
  service_credential: local-dev-credential

agent:
  model: gemini-3.1-flash-live-preview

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

- Token verification is local (HS256 shared secret, no network), but accepting
  a real token requires `auth.jwt_secret` to equal the backend's user
  `JWT_SECRET` for that environment.
- `session.attach`: the backend bootstrap API
  (`POST /internal/v1/ai-sessions/bootstrap`) must respond at
  `backend.base_url`.
- Gemini Live connection: `GOOGLE_API_KEY` (AI Studio) or
  `GOOGLE_GENAI_USE_VERTEXAI=true` + `GOOGLE_CLOUD_PROJECT` +
  `GOOGLE_CLOUD_LOCATION` (Vertex) in the process environment. Google
  credentials are read by google-genai directly and are intentionally not
  part of the `NAEMBII_AI_*` settings.

## Browser voice harness (manual end-to-end test)

`tests/manual/` contains an `adk web`-style harness: a local stub server
(backend-shaped HS256 token minting + mock recipe/home APIs backed by
`tests/manual/mock_recipes.json` + recipe-aware backend bootstrap + WebSocket
proxy that adds the `Authorization` header browsers cannot set) plus a browser
page with a recipe picker, push-to-talk microphone capture (16 kHz PCM), 24 kHz
playback, live transcript panes, an event log, and an app-screen row that moves
the mock player state (step, playback, video position, timer) the way a user
tapping the app would.

The page also carries the barge-in reference behaviour handed to the client
team: pressing the microphone stops playback, drops the scheduled buffers, and
discards arriving assistant audio until a *new* `interaction_id` starts its
audio — the event log shows the discarded frame count.

Client developers connecting a real app (iOS) to this harness should follow
`tests/README.md`, which covers the mock recipe endpoints, the cooking-session
ID flow, and the audio format in client terms.

1. Point the AI server at the harness. Either edit `config.local.yaml`:

   ```yaml
   auth:
     # Must equal the harness HARNESS_JWT_SECRET (this is its default).
     jwt_secret: local-harness-jwt-secret-for-dev-only
   backend:
     base_url: http://127.0.0.1:8800
   ```

   or export the equivalent `NAEMBII_AI_AUTH__*` / `NAEMBII_AI_BACKEND__*`
   environment variables (environment overrides YAML).

2. Ensure Gemini credentials reach the AI server process
   (`GOOGLE_API_KEY`, or the Vertex variable set) — required to reach
   `assistant.ready`. Either export them in the shell, or keep them in a
   gitignored local `.env` at the repository root and pass
   `--env-file .env` when launching. Never commit the `.env` file.

3. Start both processes in separate terminals:

   ```bash
   ./tests/manual/harness_server.py               # http://127.0.0.1:8800
   uv run --env-file .env naembii-ai              # ws://127.0.0.1:8000
   ```

   Repository executable scripts carry the `#!/usr/bin/env -S uv run
   --locked --script` shebang (same convention as `./test`); `naembii-ai`
   is an installed console entry point, so it is launched through
   `uv run`.

4. Open `http://127.0.0.1:8800`, click 연결, wait for `assistant.ready` in
   the log, then hold 누르는 동안 말하기 and speak. Expect the ordered
   event flow (`response.started` → `response.audio.started` → binary
   audio + transcripts → `response.audio.ended` → `response.completed`)
   and audible playback. 정상 종료 sends `assistant.close`.

5. To check that the assistant follows screen changes it was never told
   about, use the app-screen row. Those buttons mutate the mock player
   only — they send nothing to the server, so the model can learn the new
   state only from the `client_context` attached to the next
   `input_audio.started`.

   ```
   ask "지금 몇 단계야?"        → the assistant answers 1단계
   press 다음 단계 ▶ twice      → the row reads 3단계; the log shows
                                 "화면 조작 … (서버에 알리지 않음)"
   ask "지금 몇 단계야?"        → the assistant must answer 3단계
   ```

   A stale answer (still 1단계) means the utterance-time context update did
   not reach the model. Voice commands such as "3단계로 가줘" do **not**
   test this path: the resulting `tool.result` already carries
   `client_state` back to the model, so the answer would be right either
   way.

The harness signs tokens with `HARNESS_JWT_SECRET` (HS256, same shape as the
backend's access tokens). Its default is a local-development-only value; a
deployment injects the real environment secret into both the harness and the
AI server. The harness is a manual development aid only — it is not part of
pytest and must never run against production endpoints.

## Stop / rollback

Stop with Ctrl+C — uvicorn drains live connections within
`realtime.shutdown_grace_seconds`. Nothing persistent is created; deleting
`config.local.yaml` returns the checkout to a clean state.
