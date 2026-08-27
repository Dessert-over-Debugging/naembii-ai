# 0005. Synchronize task and progress records before commits and pull requests

- Status: accepted
- Date: 2026-08-27
- Task: T-044

## Context

The repository already separates current work state (`docs/tasks.md`),
append-only execution evidence (`docs/progress/`), and durable contracts and
decisions. GitHub issues are also used for externally visible work. These
records can drift when a change is committed or merged without a final
handoff, leaving completed work open, planned work untracked, or issue scope
different from the repository roadmap.

## Decision

1. Add the repo-committed `naembii-change-sync` workflow skill under
   `.claude/skills/`.
2. Require the skill's synchronization gate before every commit and pull
   request action through the root `AGENTS.md`.
3. A material change must update its task state, append checkable progress
   evidence, and update affected contracts, ADRs, runbooks, and schemas in the
   same change.
4. GitHub issues and repository tasks are linked in both directions when an
   issue exists. An issue is closed only after the solution is on the intended
   branch and completion evidence exists.
5. Trivial changes that do not affect a tracked task may omit task/progress
   edits, but the pull request must state the concrete reason rather than add
   empty history.

## Consequences

- Commits and pull requests carry a small documentation cost, but the roadmap,
  evidence, contracts, and GitHub status remain mutually checkable.
- The workflow remains convention-based and does not grant an agent permission
  to write to GitHub; external mutation still requires user authorization.
- Commit messages remain readable outside the task board because T-NNN IDs
  stay in progress records and pull request metadata, not commit subjects.
