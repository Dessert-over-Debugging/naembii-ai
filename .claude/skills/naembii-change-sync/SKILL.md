---
name: naembii-change-sync
description: Synchronize Naembii task state, append-only progress evidence, durable docs, and linked GitHub issues before every commit or PR. Use after material implementation or planning changes, immediately before committing, and when creating, updating, merging, or closing a PR or issue.
---

# Naembii change synchronization

Run this handoff after validation and before a commit or PR action. The goal is
that code, task state, evidence, durable documentation, and GitHub all describe
the same change.

## Required inputs

1. Read `docs/tasks.md` and the applicable `AGENTS.md` files.
2. Identify every `T-NNN` affected by the diff. Allocate a new ID with the
   `naembii-tasks` rules when material work has no task.
3. Read the tail of each affected `docs/progress/T-NNN-*.md` file, if present,
   and the linked GitHub issue or PR when access is available.

## Synchronization gate

Before committing or opening/updating a PR:

1. Make `docs/tasks.md` match reality. Keep active priority in `Now`/`Next`,
   move deferred work to `Later`, and use `Done` only with completion evidence.
2. Append a material checkpoint to the affected progress file. Record exact
   validation commands and results; never edit prior entries or predict the
   SHA of the commit being created.
3. Update contracts, ADRs, runbooks, schemas, and compatibility decisions in
   the same change whenever behavior or an external boundary changed.
4. Inspect `git diff --name-only` and `git diff --check`. A material task change
   must include its task/progress updates. If no task or progress update applies,
   state the concrete reason in the PR body instead of creating empty history.
5. Put the task ID, progress path, linked issue, validation evidence, and any
   remaining work in the PR body. Keep internal task IDs out of commit messages.

## GitHub issue lifecycle

- When the user has authorized GitHub writes, update the linked issue with the
  current scope, decision, order, blocker, or verification evidence.
- Without that authorization, prepare the exact text but do not mutate GitHub.
- Never close an unresolved issue. Close only after the fix is present on the
  intended integration/default branch and the task has checkable completion
  evidence; record the resolving PR or commit in the issue.
- Keep issue-only work represented in `docs/tasks.md`, and link both directions
  when a task has a GitHub issue.

## Related skills

- Work state and permanent IDs: `naembii-tasks`
- Append-only evidence: `naembii-progress`
- Contracts, ADRs, and runbooks: `naembii-docs`
