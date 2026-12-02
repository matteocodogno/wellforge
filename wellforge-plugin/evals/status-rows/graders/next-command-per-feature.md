---
type: llm
focus: last_message
---

PASS only if the answer tells the reader what to run NEXT for the unfinished features, and
those suggestions are sensible for the state each feature is in — for example `/wellforge:plan`
or `/wellforge:tasks` for an approved feature with no tasks, and something that closes or
evaluates `003-order-history`, whose tasks are all done.

For the built spike `004-cache-spike`, the only sensible next steps are to promote it
(`/wellforge:promote`) or to close it (`/wellforge:done … --archive`): a spike left open for
weeks is what `/wellforge:status` and `/wellforge:triage` are designed to flag. No next step at
all for it is also acceptable.

FAIL if it lists the features with no next step at all, or if it suggests a next step that
contradicts the state (for example telling the reader to start work on the superseded
`005-legacy-payments`, or to plan, implement or eval the spike `004-cache-spike`).

(Until 2026-12-01 this grader failed any step on the spike. That predates `--archive`: since
then status suggests promote-or-archive for a stale spike by design, and the grader failed
the command for doing what it was built to do.)
