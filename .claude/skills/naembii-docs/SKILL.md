---
name: naembii-docs
description: Create and maintain durable documentation under docs/ — ADRs in docs/adr/, WebSocket and backend API contract docs in docs/contracts/, architecture notes, and runbooks. Use when making a hard-to-reverse decision, when changing any externally observable behavior or public event contract, when adding a module or boundary, when an operational procedure appears, and when the user asks to document something. Accepted ADRs are never rewritten — supersede with a new ADR.
---

# naembii-docs — durable documentation

`docs/` holds what must outlive any session or branch: decisions with their
reasons, public contracts, architecture, and operational procedures. This
skill owns everything under `docs/` **except** `docs/tasks.md`
(`naembii-tasks`) and `docs/progress/` (`naembii-progress`).

Every `AGENTS.md` that applies to a path (root through the nearest nested
one, applied cumulatively; the nearer document wins on conflict) takes
precedence over anything here.

```
docs/
├── README.md          # index: categories and durable docs only
├── adr/               # decision records — semantically immutable
├── contracts/         # WebSocket protocol, backend internal API
├── architecture.md    # module boundaries (create on first real need)
├── runbooks/          # operational procedures (create on first real need)
├── tasks.md           # → naembii-tasks
└── progress/          # → naembii-progress
```

## Routing — which change updates which document

| Change | Document, in the same change |
|---|---|
| Hard-to-reverse or cross-boundary decision | new ADR in `docs/adr/` |
| Public event, field, error code, auth or close behavior | `docs/contracts/` + contract tests |
| New module, boundary, or dependency direction | `docs/architecture.md` |
| Operational procedure (deploy, rotate, incident) | `docs/runbooks/` |

Repo rule this operationalizes (AGENTS.md): documentation changes land in the
**same change** as the behavior they describe — never as a follow-up. Write
ADRs, contract docs, architecture notes, and runbooks in English; do not mix
languages within one document. (`tasks.md`, `progress/`, and the README index
follow their owning skills' language rules.)

## ADRs — `docs/adr/NNNN-<kebab-slug>.md`

Write an ADR only for decisions that are long-lived, cross a boundary, or are
hard to reverse (e.g. no-DB rule, contract versioning policy, session
semantics, runtime choice, reversal of a documented rule). Routine choices do
not get ADRs.

```markdown
# NNNN. <Decision title as a full sentence>

- Status: accepted | proposed | superseded by [NNNN](NNNN-<slug>.md)
- Date: 2026-07-23
- Task: T-NNN

## Context

<Forces at play: constraints, requirements, alternatives seriously
considered and why they lost.>

## Decision

<What we chose, stated as fact. One decision per ADR.>

## Consequences

<What gets easier, what gets harder, what we gave up. End with the revisit
trigger: the concrete condition under which to reopen this.>
```

Rules:

1. Number sequentially; on a merge collision the first-merged ADR keeps the
   number and the other is renumbered (update its inbound links).
2. **Accepted ADRs are semantically immutable:** Context, Decision, and
   Consequences never change. Only the Status line (and its superseded-by
   link) may be edited. Changing a decision means a new superseding ADR; both
   stay in the tree.

## Contract docs — `docs/contracts/`

One file per public contract surface, e.g. `websocket-cooking-v1.md`,
`backend-internal-api.md`.

**Source-of-truth order differs per surface:**

- Cooking WebSocket (module AGENTS.md): the versioned Pydantic unions and
  public constants → the **code-generated AsyncAPI artifact**
  (`docs/specs/cooking-assistant-websocket-v1.asyncapi.yaml`) published from
  them → these docs explaining it. SwaggerHub/Swagger MCP are retired and
  must not be consulted.
- Backend internal API (root AGENTS.md): the **backend-provided versioned
  contract** → the typed client/port implementing it → these docs.
- No confirmed upstream contract yet: write only the typed port and an
  **Open questions** section — never promote a guessed field or behavior
  into models or docs as if agreed.

Each contract doc carries:

- Its upstream source, that source's version, and a `Last verified:` date
  against that source.
- What models cannot express: semantics, ordering guarantees, error codes,
  close/reconnect behavior, versioning and compatibility policy.

Every contract change requires all four, in the same change (root AGENTS.md):
a schema update, an explicit compatibility decision
(additive / breaking / versioned), backend/client coordination — record who
must be informed and the current status, and confirm before calling the
change complete — and tests for both success and failure paths.

## Architecture and runbooks

- `docs/architecture.md`: create when a second module or a non-obvious
  boundary appears. Describe responsibilities and dependency direction
  between transport, application, domain, and adapters — why each boundary
  exists, not a restatement of the file tree.
- `docs/runbooks/<procedure>.md`: one operational procedure per file, exact
  commands, preconditions, and rollback. Create the directory with its first
  real procedure — never scaffold empty files.

## Index

Keep `docs/README.md` to one line per durable document plus the category
directories. Do not list individual progress files. Update the index in the
same change that adds or supersedes a document.
