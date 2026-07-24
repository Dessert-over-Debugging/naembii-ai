---
name: naembii-progress
description: Append checkpoint entries to per-task, append-only progress logs in docs/progress/T-NNN-<slug>.md — completion evidence, decisions with reasons, blockers, handoff state. Use when a task reaches a material checkpoint, completes, changes direction, or is handed off unfinished, and when a codex-review round produces a material outcome. Never edit past entries.
---

# naembii-progress — append-only per-task execution logs

`docs/progress/T-NNN-<slug>.md` is the permanent record of what actually
happened on one task: work finished with evidence, decisions with reasons,
dead ends, blockers, and next actions. A fresh session must be able to resume
from `docs/tasks.md` plus the tail of the Now tasks' progress files alone.

Only this skill writes under `docs/progress/`. Every `AGENTS.md` that applies
to a path (root through the nearest nested one, applied cumulatively; the
nearer document wins on conflict) takes precedence over anything here.

## Files

- One file per task: `docs/progress/T-NNN-<kebab-slug>.md`. Create it at the
  task's first material checkpoint. Once the task has merged to the
  integration branch, never rename, merge, split, or archive its progress
  file; the only pre-merge exception is the ID-collision renumber defined in
  `naembii-tasks`.
- File header:

```markdown
# T-014 <one-line task title>

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.
```

## The append-only contract

1. **Append at the end of the file only.** Never modify, reorder, or delete an
   existing entry — including typos.
2. **Corrections are new entries** starting with
   `(corrects 2026-07-23T15:10+09:00)` and stating what was wrong.
3. **Merge conflicts:** keep both sides' entries in full, ordered by
   timestamp, then append a short reconciliation entry naming the merged
   branches. Never resolve with ours/theirs — no entry may be dropped.
4. **Never log sensitive data:** no tokens, auth headers, raw audio or
   transcript content, prompts, PII, or secrets. Reference artifacts by path
   or ID instead of pasting contents.

## Entry format

```markdown
## 2026-07-23T15:10+09:00 <one-line checkpoint title>

- Done: <what was verified> (`uv run pytest tests/unit/...` → 27 passed;
  changed: src/naembii_ai/modules/.../websocket.py)
- Decided: <decision> — <why>. <durable? → adr: docs/adr/NNNN-...>
- Blocked: <what and by whom/what, or omit>
- Next: <1–3 concrete actions, or omit>
```

- Timestamps are ISO 8601 with seconds and UTC offset
  (`date "+%Y-%m-%dT%H:%M:%S%z"`; `+0900` and `+09:00` are both acceptable),
  which makes merge ordering mechanical. If two entries still tie, keep both,
  order by branch name, and say so in the reconciliation entry.
- **Evidence means something checkable now:** the exact command with its
  result summary, plus the changed file paths. Cite a commit SHA only for
  commits that already exist — the commit containing this entry cannot know
  its own SHA.
- Keep entries under ~15 lines. Point to files, ADRs, and contract docs
  rather than restating their contents.
- Fixed field names (`Done/Decided/Blocked/Next`) stay in English; the text
  may be Korean (the team's working language) or English.

## When to write — material checkpoints only

- The task moves to Done in `docs/tasks.md` (same change — required by
  `naembii-tasks`).
- The session ends with the task unfinished **and** unrecorded state exists:
  record honestly what is verified, what is untested, and exact next actions.
- Direction changes: an approach was abandoned, scope split, or a requirement
  was reinterpreted — record why, so the dead end is not retried.
- A `codex-review` round produced a material outcome: finding counts,
  verdicts, and what was applied (details in that skill).

Do **not** log routine activity: no per-edit or per-command entries, no
empty "session ended" entries when nothing material happened.

## Relationship to durable records

`Decided:` lines are context. A decision that constrains future work — a
boundary, a contract, an invariant, a reversal of a documented rule — also
needs an ADR via `naembii-docs`; link it instead of duplicating the
reasoning.
