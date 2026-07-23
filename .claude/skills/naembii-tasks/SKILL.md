---
name: naembii-tasks
description: Maintain docs/tasks.md, the single source of truth for work state (Now/Next/Later/Done) with permanent T-NNN task IDs. Use at session start to orient, when starting, finishing, splitting, or reprioritizing any work item, when the user asks about task status or what to do next, and to create docs/tasks.md if it is missing.
---

# naembii-tasks — work-state single source of truth

`docs/tasks.md` answers exactly one question: **what work exists and what state
is it in.** Everything narrative belongs elsewhere:

- Execution history and evidence → `docs/progress/T-NNN-<slug>.md`
  (`naembii-progress` skill)
- Durable decisions and contracts → `docs/adr/`, `docs/contracts/`
  (`naembii-docs` skill)

Only this skill edits `docs/tasks.md`. Every `AGENTS.md` that applies to a
path (root through the nearest nested one, applied cumulatively; the nearer
document wins on conflict) takes precedence over anything here.

## File format

If `docs/tasks.md` does not exist, create it with this structure:

```markdown
# Tasks

작업 상태의 단일 진실 공급원. 상태 변경은 이 파일에서만 한다.
실행 이력과 증거는 docs/progress/T-NNN-*.md, 결정 기록은 docs/adr/.

## Now

- [ ] T-003 <한 줄 제목> — owner: claude, branch: feat/example

## Next

- [ ] T-004 <한 줄 제목>

## Later

## Done

- [x] T-002 <한 줄 제목> — 2026-07-23
```

Task line: `- [ ] T-NNN <one-line title>` plus comma-separated fields.

- **Now** requires `owner:` (who is executing: `claude`, `wjm`, …) and
  `branch:`. Codex is a reviewer, never an owner, and never holds a Now slot.
- Optional fields: `spec: docs/contracts/...`, `adr: docs/adr/NNNN-...`,
  `blocked-by: T-MMM`.
- Fixed headings and field names stay in English; titles and reasons may be
  Korean (the team's working language) or English.

## ID rules

1. **Allocate the next unused `T-NNN`** by scanning ALL of `docs/` — tasks.md
   including Done, `docs/progress/` filenames, and `Task:` lines in ADRs —
   not just this file. Done entries get pruned, so tasks.md alone is not a
   complete ID record.
2. **Merged IDs are permanent.** Once a task has reached the integration
   branch (`dev`), never reuse or renumber its ID — progress files, ADRs,
   reviews, and commits reference it, and it must survive branch deletion.
3. **Merge collision** (two branches independently allocated the same ID):
   IDs are provisional until first merged. The first-merged task keeps the
   ID; the not-yet-merged side takes the next free ID and renames its
   provisional progress file and links to match. This is the only case in
   which a task ID or progress-file path ever changes.

## State rules

1. **Now stays small:** at most one task per active owner. If something else
   becomes urgent, move the current task back to Next with a note.
2. **Done requires evidence:** moving a task to Done requires a completion
   entry in its `docs/progress/T-NNN-<slug>.md` in the same change
   (invoke `naembii-progress`).
3. **Done stays short:** keep roughly the 10 most recent lines with dates;
   prune older ones freely — history survives in the progress files.
4. **Never delete unfinished work.** Deprioritized → Later with a short
   reason. Abandoned → Done as `- [x] T-NNN <title> — dropped: <reason>, <date>`.
5. Unlike progress files, tasks.md is a living document: editing and
   reordering lines is always allowed.

## Lifecycle

- **Session start:** read `docs/tasks.md`, then the tail of the progress file
  for each Now task, before planning or resuming work.
- **New work is requested:** add to Next (or Now if starting immediately) with
  a fresh ID. One-line title only; details live in the linked spec, contract
  doc, or ADR.
- **Work completes:** check the box, move to Done with the date, and write the
  progress completion entry — same change.
- **Scope changes mid-task:** goal changed → record why in a progress entry;
  task split → new IDs for the split-off parts, linked with `blocked-by:`
  where ordering matters.
