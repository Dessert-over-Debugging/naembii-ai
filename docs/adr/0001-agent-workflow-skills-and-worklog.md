# 0001. Adopt repo-committed agent workflow skills and an append-only worklog

- Status: accepted
- Date: 2026-07-23
- Task: T-002

## Context

This service is developed primarily with coding agents (Claude Code as
implementer, Codex via MCP as an independent reviewer). Agent sessions lose
context on restart, and decisions made mid-session were not being captured
anywhere durable. CLAUDE.md previously held Claude Skills "on hold"; the user
explicitly reopened that decision on 2026-07-23, scoped to development-workflow
tooling.

We considered external skill packs (superpowers, planning-with-files,
compound-engineering) and chose to write minimal in-repo skills instead:
community FastAPI/WebSocket packs assume databases, Redis, brokers, and sticky
sessions — all forbidden here by AGENTS.md — and plugin installs are
per-developer state, not shared repo state. A single global progress file was
rejected because concurrent branches pile merge conflicts onto one file end,
and any archiving rule contradicts append-only.

## Decision

1. Repo-committed, workflow-only skills live in `.claude/skills/`:
   `naembii-tasks`, `naembii-progress`, `naembii-docs`, `codex-review`.
2. Work state lives in `docs/tasks.md` (living document, single source of
   truth, permanent `T-NNN` IDs allocated by scanning all of `docs/`).
3. Execution history lives in per-task append-only files
   `docs/progress/T-NNN-<slug>.md`: append at end, never edit past entries,
   corrections and merge reconciliations are new entries. Task IDs and
   progress-file paths are provisional until first merged into the
   integration branch and permanent afterward; the pre-merge ID-collision
   renumber is the only rename case, and files are never archived.
4. Durable decisions are sequential ADRs in `docs/adr/` (MADR-lite; accepted
   ADRs immutable except the Status line; superseded, never rewritten).
5. Code review runs through the Codex MCP under an OS-enforced read-only
   sandbox: Codex analyzes and reports; Claude adjudicates
   (accepted/rejected/deferred), applies accepted fixes, and records material
   outcomes in the task's progress file. The review base is resolved per run
   (user > PR base > integration branch merge-base), never hardcoded.

## Consequences

- A fresh session resumes from `docs/tasks.md` plus the tails of the Now
  tasks' progress files, without replaying conversations.
- Append-only discipline (progress logs), semantic immutability (accepted
  ADRs), and single-writer-per-file boundaries are enforced by convention
  (skill instructions), not tooling; a CI or hook check can be added if
  violations appear.
- Skills remain development tooling only. Product/runtime capabilities (agent
  prompts, tools, policies) never live in `.claude/skills/`.
- Revisit triggers: repeated ID or ADR-number merge collisions despite the
  renumbering rule, a second capability module straining the single tasks.md,
  or a dedicated security-review stage becoming necessary (kept intentionally
  light for now).
