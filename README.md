<div align="center">

<img src="docs/assets/naembii-app-icon.png" width="112" alt="Naembii app icon" />

# Naembii AI

**Real-time voice assistant server for Naembii, a hands-free cooking app**

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-WebSocket-009688?style=flat-square&logo=fastapi&logoColor=white)](src/naembii_ai/api/app.py)
[![Google ADK](https://img.shields.io/badge/Google_ADK-Gemini_Live-4285F4?style=flat-square&logo=google&logoColor=white)](src/naembii_ai/modules/cooking_assistant)
[![AWS](https://img.shields.io/badge/AWS-ECS_Fargate-FF9900?style=flat-square&logo=amazonwebservices&logoColor=white)](deploy)
[![Google Play](https://img.shields.io/badge/Google_Play-1K%2B_downloads-34A853?style=flat-square&logo=googleplay&logoColor=white)](#release)

[Features](#features) · [How it works](#how-it-works) · [Getting started](#getting-started) · [Project structure](#project-structure)

</div>

<table align="center">
  <tr>
    <td align="center"><img src="docs/assets/demo-voice-timer.gif" width="240" alt="Calling the assistant and setting a timer by voice" /></td>
    <td align="center"><img src="docs/assets/cooking-mode.jpg" width="240" alt="Cooking mode waiting for the wake word" /></td>
    <td align="center"><img src="docs/assets/voice-commands.jpg" width="240" alt="Voice command guide" /></td>
  </tr>
  <tr>
    <td align="center"><sub>Wake word, then a timer by voice</sub></td>
    <td align="center"><sub>Cooking mode, waiting for the wake word</sub></td>
    <td align="center"><sub>What users can ask</sub></td>
  </tr>
</table>

## About

Naembii turns cooking videos into step-by-step recipes, with each step linked to its segment of the
original video. Hands are wet or busy while cooking, so the app has a voice assistant: say the wake word
**"Ppogeul-a"** (뽀글아) and ask it to go to the next step, replay part of the video, set a timer, or
answer a question about the dish.

This repository is the server behind that assistant. It streams audio between the app and a
speech-to-speech model, grounds each answer in the recipe and the step the user is on, and turns the
model's function calls into commands that the app executes.

## Release

Naembii is available on the App Store and Google Play. The Android app has passed 1,000 downloads.

<p align="center">
  <img src="docs/assets/google-play.png" width="420" alt="Naembii on Google Play with 1,000+ downloads" />
</p>

## Features

- **Speech-to-speech conversation.** Gemini Live hears the user and answers with audio and function
  calls directly, through Google ADK bidirectional streaming. There is no separate STT, LLM and TTS chain.
- **Answers grounded in the current step.** The server loads the cooking session and recipe from the
  backend, and the app sends its screen state (current step, video position, timers) with each utterance.
- **App control by voice.** The model can move between steps, play, pause or seek the video, and start,
  pause, resume or cancel timers. The app runs each command and reports the result, so the assistant
  answers from what actually happened.
- **Barge-in.** Speaking while the assistant is talking stops its answer and starts a new turn.
- **Standby without ending the session.** "알았어, 종료" ("OK, that's all") sends the assistant back to
  wake-word standby. The cooking session, timers and video keep running.
- **Private by default.** The wake word is detected on the device. Audio before it never reaches the server.
- **Concurrent sessions.** Each connection has its own queues, tasks and cancellation state.
- **Typed realtime contract.** Client and server events are Pydantic models, and the
  [AsyncAPI 3.1 spec](docs/specs/cooking-assistant-websocket-v1.asyncapi.yaml) is generated from them.
- **Production deployment.** Runs on AWS ECS Fargate with autoscaling. Tasks that hold live
  conversations are protected from scale-in.

## How it works

<p align="center">
  <img src="docs/assets/voice-pipeline.jpg" width="880" alt="Voice pipeline: offline wake-word training, on-device voice pipeline, ADK and the speech-to-speech model" />
</p>

1. **On the device.** The app removes echo (VPIO) and detects speech with Silero VAD. A wake-word model
   trained in-house on synthetic and recorded audio runs on the device, and audio leaves the phone only
   after the wake word is confirmed.
2. **Connection.** The app opens a WebSocket with its access token. The server verifies the token locally
   (HS256) and loads the cooking session and recipe through the backend's internal API. It never reads
   the product database directly.
3. **Conversation.** User audio (16 kHz PCM) and the latest screen state go to Gemini Live through ADK.
   Response audio (24 kHz PCM) and transcripts stream back to the app.
4. **Tool calls.** When the model calls a tool, the server validates it and sends it to the app as a
   command. The app executes it and returns the result, which updates the agent's context for the next
   answer.

| Command | Effect in the app |
| :--- | :--- |
| `cooking.step.go_to` | Move to a recipe step |
| `player.play` · `player.pause` · `player.seek` | Control the recipe video |
| `timer.start` · `timer.pause` · `timer.resume` · `timer.cancel` | Manage cooking timers |
| `assistant.standby` | End the conversation and wait for the wake word |

## Tech stack

| Area | Tools |
| :--- | :--- |
| Server | Python 3.11+, FastAPI, Uvicorn, Pydantic |
| Voice agent | Google ADK, Gemini 3.1 Flash Live Preview |
| Auth | PyJWT (HS256, verified locally) |
| Observability | structlog (JSON logs), Langfuse |
| Infrastructure | Docker, AWS ECS Fargate, ECR, SSM Parameter Store |
| Tooling | uv, Ruff, mypy, pytest, pre-commit |

## Getting started

The local test harness issues development tokens and stands in for the backend, so the full voice loop
runs without the real backend.

### Prerequisites

- [uv](https://docs.astral.sh/uv/)
- A Google AI Studio API key, or Vertex AI credentials
- A browser with microphone access

### Install

```bash
git clone https://github.com/Dessert-over-Debugging/naembii-ai.git
cd naembii-ai
uv sync
uv run pre-commit install --install-hooks
```

### Configure

Create `config.local.yaml` in the repository root. It overrides the shared defaults in `config.yaml`.

```yaml
environment: local

auth:
  jwt_secret: local-harness-jwt-secret-for-dev-only

backend:
  base_url: http://127.0.0.1:8800
  service_credential: local-dev-credential

agent:
  model: gemini-3.1-flash-live-preview

server:
  host: 127.0.0.1
  port: 8000

observability:
  log_level: DEBUG
```

Put your API key in `.env`:

```dotenv
GOOGLE_API_KEY=your-google-api-key
```

Both files are ignored by Git.

### Run

```bash
# Terminal 1: local backend and web test harness
./tests/manual/harness_server.py
```

```bash
# Terminal 2: AI server
uv run --env-file .env naembii-ai
```

Open [http://127.0.0.1:8800](http://127.0.0.1:8800) to issue a token, talk through the microphone, and
see the voice responses and app commands.

```bash
curl http://127.0.0.1:8000/healthz   # {"status":"ok"}
curl http://127.0.0.1:8000/readyz    # {"status":"ready"}
```

### Configuration

Values are read in this order, earlier ones winning:

```text
environment variables  >  deployment secret files  >  config.local.yaml  >  config.yaml
```

| Setting | Environment variable | Purpose |
| :--- | :--- | :--- |
| `environment` | `NAEMBII_AI_ENVIRONMENT` | `local`, `development`, `staging` or `production` |
| `auth.jwt_secret` | `NAEMBII_AI_AUTH__JWT_SECRET` | Verifies user access tokens issued by the backend |
| `backend.base_url` | `NAEMBII_AI_BACKEND__BASE_URL` | Backend address |
| `backend.service_credential` | `NAEMBII_AI_BACKEND__SERVICE_CREDENTIAL` | Authenticates this server to the backend's internal API |
| `agent.model` | `NAEMBII_AI_AGENT__MODEL` | Gemini Live model |
| `agent.voice_name` | `NAEMBII_AI_AGENT__VOICE_NAME` | Assistant voice (default `Sulafat`) |
| `observability.log_level` | `NAEMBII_AI_OBSERVABILITY__LOG_LEVEL` | Log level |

Settings are validated at startup, and the server refuses to start if a required value is missing.

## Project structure

```text
naembii-ai/
├── src/naembii_ai/
│   ├── api/                       # FastAPI app
│   ├── core/                      # Logging, tracing, ECS scaling
│   ├── modules/cooking_assistant/
│   │   ├── api/                   # WebSocket transport and v1 protocol
│   │   ├── application/           # Connection lifecycle and session runtime
│   │   ├── domain/                # Trusted session context, transcript rules
│   │   ├── agent/                 # Prompt and tool descriptions
│   │   └── adapters/              # ADK, backend, JWT and Langfuse
│   ├── config.py                  # Typed settings
│   └── main.py                    # Entry point
├── tests/                         # Unit, contract and manual tests, local harness
├── docs/specs/                    # Generated AsyncAPI spec
├── scripts/                       # AsyncAPI generator
├── deploy/                        # Dockerfile, image build, ECS task and autoscaling
├── config.yaml                    # Shared defaults
└── pyproject.toml
```

## Development

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy src
./test                             # pytest
```
