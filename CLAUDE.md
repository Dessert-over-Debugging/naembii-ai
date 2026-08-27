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
- Repository-local Claude Skills are limited to the five workflow skills in
  `.claude/skills/` (see "Agent workflow skills" below). Do not add or broaden
  skills without explicit user approval.
- Do not create `.env.example` or commit local secrets.
- For any Docker image, ECR, ECS, ALB, Route 53, SSM, or AWS deployment work,
  read `deploy/README.md` first. It is the source of truth for environment
  boundaries, resource names, image promotion, cutover checks, and the current
  deployment snapshot; update it in the same change when those facts change.
- Commits: `<type>: <english> (<한국어>)` 한 줄, 작성자는 사용자 단독(AI
  co-author 트레일러 금지), 커밋 메시지에 내부 태스크 ID(T-NNN) 금지 —
  외부인이 읽어도 이해되는 문구만. (세부 규칙은 AGENTS.md)

## Agent workflow skills

The former hold on repository skills was lifted on 2026-07-23 (ADR-0001),
scoped to four development-workflow skills; a fifth, `naembii-change-sync`,
was approved by ADR-0005. A dedicated security/policy review skill remains
intentionally out of scope. Every `AGENTS.md` that
applies to a path (root through nested, cumulative; the nearer document wins
on conflict) stays authoritative; skills operationalize those rules and never
override them.

- `naembii-tasks` — task IDs and current work state in `docs/tasks.md`. Start
  every session by reading it, then the progress files of the Now tasks.
- `naembii-progress` — material checkpoints, decisions, blockers, handoffs, and
  completion evidence in append-only `docs/progress/T-NNN-<slug>.md`.
- `naembii-docs` — ADRs, contract docs, architecture notes, and runbooks,
  updated in the same change as the behavior they describe.
- `codex-review` — independent read-only review via the Codex MCP before a
  commit/PR or at a material checkpoint; Codex reports, Claude adjudicates and
  applies accepted fixes.
- `naembii-change-sync` — synchronize task state, progress evidence, durable
  docs, and linked GitHub issues before every commit or PR action (ADR-0005).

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
