# Architecture decision records

This repo's own decisions, one per file, in the MADR format the suite's
[ADR-0001](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0001-record-architecture-decisions.md) sets out.
Suite-wide decisions live in argus-cortex's `docs/adr/`.

Start a new record from [`0000-template.md`](0000-template.md) with the next free number, and add it to this table. An
accepted ADR is never edited: a change of mind is a new ADR that supersedes it, and only the old one's `status` and
`superseded-by` change.

| ADR | Title | Status | Date |
|---|---|---|---|
| [0001](0001-serve-areas-too-big-for-pages-from-r2-through-a-tile-worker.md) | Serve Atlas areas too big for Pages from R2 through a tile Worker | accepted | 2026-12-10 |
| [0002](0002-verify-drand-signatures-in-process-with-py-ecc.md) | Verify each drand round's BLS signature in process, with py_ecc | proposed | 2026-12-16 |

`0000-template.md` is the template, not a decision.
