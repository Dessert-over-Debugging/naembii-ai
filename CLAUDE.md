# Claude Code Guide for Naembii AI

@AGENTS.md

## Current working agreement

- This is a production-bound AWS AI service using Python, `uv`, FastAPI, and
  Google ADK.
- The immediate capability is a WebSocket cooking voice assistant. The core must
  remain transport-agnostic so later HTTP or asynchronous AI capabilities can be
  added cleanly.
- This repository never accesses the product database directly. Backend and
  client integrations are API contracts, not shortcuts around them.
- Claude Skills are intentionally on hold. Do not create `.claude/skills/` unless
  the user explicitly reopens that decision.
- Do not create `.env.example` or commit local secrets.

## Start every implementation task

1. Read the relevant code, contract, and architecture documents before proposing
   a change.
2. Identify the owning boundary: client transport, backend contract, application
   use case, agent behavior, ADK adapter, or deployment adapter.
3. Preserve API compatibility unless a documented versioned change is approved.
4. Implement tests with the change, then run the smallest relevant checks before
   broader validation.

## Required local workflow

```bash
uv sync
uv run pre-commit install --install-hooks  # 최초 1회
uv run pre-commit run --all-files
uv run ruff format --check .
uv run ruff check .
uv run mypy src
uv run pytest
```

Use `uv run` rather than activating or modifying a virtual environment manually.
Do not use bare `pip`, generate `requirements.txt`, or change dependencies without
updating `pyproject.toml` and the resulting `uv.lock`.

## Implementation defaults

- Put mutable operational values in typed settings, not handler bodies, prompt
  strings, or scattered module constants.
- Keep WebSocket handlers thin. Validate and translate frames at the edge, then
  call application use cases.
- Use Pydantic models for inbound and outbound API payloads. Return stable error
  codes with a correlation ID.
- Keep ADK and provider-specific code in adapters. Do not let SDK types leak
  through the application/domain boundary.
- Treat raw audio, transcript text, auth headers, and tokens as sensitive. Never
  print them in test failures or logs.
- For an undefined backend/client contract, add a typed interface and document
  the open question rather than inventing fields or endpoints.

## Before completing a change

- Confirm no database client, secret, hard-coded environment value, or
  unreviewed AWS deployment behavior was introduced.
- Confirm cancellation, timeout, and cleanup behavior for any new external call
  or background task.
- Confirm documentation and contract tests changed with any externally observable
  behavior.
