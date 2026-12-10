---
name: systematic-debugging
description: >
  WellForge debugging discipline — find the root cause before proposing a fix, and know when
  to stop fixing. Use the moment anything goes red: a failing test, a failing quality gate, a
  build or CI failure, a flaky test, unexpected runtime behavior, or a bug report — in the
  main loop, in a spike, or inside a dev agent whose own task tests fail. Load it BEFORE
  proposing or attempting a fix, not after the first one misses. Authoritative for the
  root-cause-first rule, the fix-attempt counter and the architecture stop, the
  never-make-the-symptom-disappear rule, and how a root cause is recorded and routed.
---

# Systematic debugging — root cause first, and a counter that stops you

Two failures are common enough to design against. **Symptom fixing**: the error goes away,
the cause doesn't, and it returns as a harder bug later. **Thrashing**: four plausible fixes
in a row, each one revealing a new problem somewhere else, because the design is wrong and
nobody said so out loud. This skill exists to stop both, cheaply.

**The iron law: no fix without a stated root cause.** State it — "X is the root cause because
Y" — before you edit. If you cannot state it, you are guessing, and a guess that happens to
work is still a guess you will pay for.

## When this applies

The bugfix pipeline in `/wellforge:orchestrate` is not the only place debugging happens; it
is the rarest. This skill applies wherever something goes red:

| Situation | Who is debugging |
|---|---|
| A quality gate goes red locally or in CI | main loop, or the agent that touched the code |
| A dev agent's own `done when:` check or tests fail | that dev agent, mid-task |
| QE hands back a defect (the bounded fix loop) | the owning dev agent |
| `/wellforge:orchestrate --pipeline bugfix` | QE reproduces, a dev agent fixes |
| A spike doesn't behave as expected | the main loop |

The iron law holds in **all** of them, including `spike`. What the rigor tier tunes is how
much you *instrument and document* — never whether you find the cause.

One red is **not** on this list: the test a dev agent just wrote first and predicted would
fail ([`tdd`](../tdd/SKILL.md)). That is the loop working. This skill starts when that test fails for a
reason the agent cannot explain, or when green will not come — and every attempt at green
on the same test counts toward the attempt counter below.

## Phase 1 — investigate before touching code

- **Read the error completely.** The whole stack trace, the whole gate output, the failing
  assertion's actual-vs-expected. Not the first line. Errors frequently contain the answer.
- **Reproduce it.** Exact command, exact conditions, every time. If it isn't reproducible,
  that is your first finding and gathering data is the task — not fixing.
- **Check what changed.** WellForge commits one task per commit
  (`feat(<scope>): <title> (T<n>, specs/NNN)`), so `git log --oneline` and a diff of the last
  green commit usually name the culprit in seconds. Do this before theorising.
- **Instrument the boundaries, once.** Our stacks are multi-component by construction
  (React → API → Drizzle/jOOQ → Postgres; mise task → CI gate → tool). When the failure could
  live in any of several layers, log what enters and what leaves **each** boundary, run once,
  and read the evidence to find *which* layer breaks. Then investigate that layer. One
  evidence run beats three speculative fixes.
- **Trace backwards to the source.** A bad value deep in a call stack is not where the bug
  is. Follow it up until you reach where it was created — fix there.
- **Check *where* you are running, not only what changed.** A worktree, a container, a CI
  runner and your main tree are four different environments; a failure that only happens in
  one of them is about the environment until proven otherwise. See **Environment faults**
  below — that check comes before any verdict about the code.

## Phase 2 — find the thing that works

WellForge codebases are templated, so a working sibling almost always exists: another route,
another repository, another module, another spec's implementation of the same pattern.

- Locate the closest working example and **diff it against the broken one**. List every
  difference, including the ones that "can't matter" — that's where it usually is.
- The stack skills are the reference implementation ([`kotlin-springboot`](../kotlin-springboot/SKILL.md),
  [`hono-ts-backend`](../hono-ts-backend/SKILL.md), [`react-ts-vite`](../react-ts-vite/SKILL.md), [`pulumi-gcp-ts`](../pulumi-gcp-ts/SKILL.md)). If the bug is in a pattern they
  cover, read the relevant reference **completely** before adapting it. Partial understanding
  of a pattern is how the bug got there.

## Environment faults — when the code isn't the thing that's broken

Some failures are not defects in the code under test; they are the *environment* the code is
running in being different from the one it was green in. They matter out of proportion to how
often they happen, because they don't merely waste a cycle — they produce a **confident wrong
diagnosis**, and the next step after "this is pre-existing code breakage" is somebody editing
working code.

**The verdict "pre-existing breakage" requires an environment check first.** Two questions,
both cheap, both before you write anything down:

1. **Does it reproduce outside this environment?** Run the same command on the integrated
   branch / the main working tree. Green there and red here is not a code defect — it is a
   difference between the two environments, and *that difference* is the bug.
2. **Did the config the code needs actually resolve?** Print the variables the failing path
   reads, in the environment it failed in. Env resolves to *nothing* far more often than it
   errors: a missing secret becomes `undefined`, and the failure surfaces several layers deep
   as a bad URL, a null client, a timeout — all of which look exactly like broken code.

The common case in WellForge is a **git worktree**: it contains the tracked tree at HEAD and
nothing else, so every gitignored env file (`.env*`, `.mise.local.toml`, credentials) is
absent, and secret-backed variables silently resolve to empty. [`worktree-isolation`](../worktree-isolation/SKILL.md) owns the
prevention (carry-in + verification) and carries a symptom→cause table for the rest of the
class — shared test databases, ports, containers, migration counters. Read that table before
concluding anything about code that fails only inside a worktree.

When it is an environment fault:

- **Report it as one and stop.** A dev agent ends its report with `ENV-FAULT: <what didn't
  resolve / what was shared> — <what you checked>`, and does **not** attempt a fix in the code
  (the one allowed follow-up, a committed test env, is below and never replaces this). It is not
  a defect, so it doesn't belong to a dev, doesn't consume a QE fix round, and doesn't count
  against the attempt counter below.
- **Never adapt the code to the broken environment.** Adding a default for a variable that
  should have resolved, or a guard for a client that should have existed, is the
  make-the-symptom-disappear rule below — it hides the fault *and* ships a wrong default.
- **Say what you could not verify.** "Four frontend tests fail; `VITE_API_BASE_URL` is empty
  in this worktree and set in the main tree — environment fault, not assessed further" is a
  complete, useful report. "Pre-existing breakage" is not.

**A committed test env is a fix — declared, never silent** (owner decision, 2026-11-30). When
the tests fail only because a gitignored local file is missing, making them independent of
the machine with a committed, test-only env file (`config/test.env`, a `.env.test` the test
runner loads) is often the right change: a suite that needs one developer's untracked file
was never hermetic. It is not the same as adapting the code to a broken environment, and it
is allowed — on all of these conditions:

1. **`ENV-FAULT` first, always.** Report what did not resolve and what you checked, exactly as
   above. The committed file is a second, separate step; it never replaces the report.
2. **Non-secret, test-only values.** Placeholders, `localhost`, fixed test ports, a dummy key
   the code only checks for presence. Never a real credential, never a copy of the gitignored
   file — if any value would be a secret, stop at the `ENV-FAULT`.
3. **Read by the tests only.** The file is loaded by the test runner or the test task, not by
   the application. A default in application code is still the adapt-the-code case above,
   forbidden.
4. **Its own commit, in `DECISIONS:`.** A commit that does only this, and a line such as
   `- default: committed config/test.env with placeholder values — why: the suite read the
   gitignored config/local.env, missing in every fresh checkout — where: config/test.env`.
   Silent is the failure this rule exists to stop: a green run nobody can tell was bought.
5. **Not when the value must differ per environment for the code to be right** (a real
   endpoint, a feature flag the test asserts on). Then the missing file is the finding: report
   it and stop.
6. **Leave the original alone.** Never move, rename, edit or delete the developer's
   gitignored file to reproduce or to "simulate CI"; work in a scratch copy if you must.

**Generated output drifts before environments do.** When the failing check compares
generated files (an adapter package, a mirrored config, a rendered table), regenerate them
and re-run before calling anything an environment fault. If the diff disappears, the
output was stale — commit the regeneration; if it remains, it is a real failure.

Environment is a *conclusion you checked*, exactly like a root cause — not a shrug, and not a
first guess either. The section at the end of this skill (**When there really is no root
cause**) is about genuinely external causes; this one is about a difference you can find in
two commands, and you are expected to find it.

## Phase 3 — one hypothesis, one change

- **State a single hypothesis** and put it in writing — the dev agent's return message, or
  your reply in the main loop. A hypothesis nobody can read isn't auditable, and this is the
  line the next person needs when your fix turns out to be wrong.
- **Test it with the smallest possible change.** One variable. Changing three things and
  getting green teaches you nothing about which one mattered.
- **If it's wrong, form a NEW hypothesis.** Do not layer a second fix on top of the first —
  revert it. Stacked speculative fixes are how a one-line bug becomes an afternoon.
- **"I don't understand X" is a valid, useful answer.** Say it and investigate rather than
  producing a confident fix you can't defend.

## Phase 4 — fix the cause, test first

The failing test comes before the fix, always. Don't restate the mechanics here — the
`quality-engineer` agent owns bug reproduction (smallest failing test, committed alone) and
is the right route whenever an agent pipeline is running. In the main loop or a spike you
write that test yourself, to the same standard: smallest reproduction, red before green.

Then: **one change, addressing the cause.** No "while I'm here" refactoring bundled in — it
contaminates the evidence about what actually fixed it. Verify the target test goes green
*and* the surrounding suite didn't break.

## The attempt counter — the part that stops thrashing

**Count your fix attempts on a given symptom, out loud.**

- **Attempt 1–2 fails** → return to Phase 1 with what you just learned. The new evidence is
  the point; don't re-run the same hypothesis harder.
- **Attempt 2 fails, and an advisor tool is available** → consult it **before** attempt 3.
  This is the "same error twice" moment: the last attempt before the stop, and the one most
  likely to be a guess. Ask it something specific: *what do both failures have in common, is
  my hypothesis wrong, or is the design?* Don't ask it for a fix to try. If it says the
  design is wrong, that is the architecture stop arriving early: take it now instead of
  spending attempt 3. The advice does **not** reset the counter. Attempt 3 is still the
  last, and the stop below still applies.
- **3 attempts failed → STOP. Do not attempt a fourth.** Three failures is not bad luck, it's
  a signal: the architecture is wrong, not the hypothesis. The tell is that each fix reveals a
  new problem *somewhere else*, or that the "real" fix would need a large refactor.

What to do at the stop, per context:

- **In a spec'd feature** — this is **drift on `plan.md`**, and it routes exactly like any
  other drift ([`spec-driven`](../spec-driven/SKILL.md)): stop, report it to the caller, and let the architect amend
  the plan. A fourth patch is a dev agent quietly overruling the architecture.
- **In a spike** — this *is* the deliverable. A spike that discovers the design doesn't hold
  has answered its question; record it under `## Findings` and stop. Don't burn the spike's
  budget proving it three more times.
- **In the main loop** — say it to the user plainly, with the three attempts and what each
  revealed, before proposing anything structural.

**This composes with the bounded QE loop, it doesn't replace it.** `/wellforge:implement`
caps the QE↔dev fix cycle at 2 rounds; this counter caps attempts on a single symptom at 3.
Both apply; whichever trips first, stops the work.

## Never make the symptom disappear

The dev agents already forbid weakening lint/test/coverage config to go green. Debugging is
where that rule gets tested, so it extends:

- Don't raise a timeout to settle a flaky test — **wait on the condition**, not on a
  duration. An arbitrary sleep that passes today is a race that fails in CI.
- Don't add a retry around a failure you haven't explained. Retry is a legitimate design for a
  *known* transient; it is a silencer for everything else.
- Don't catch-and-log an exception to stop it propagating, don't `@Disabled` / `.skip` a red
  test, don't lower a gate threshold, don't add a null guard where the null shouldn't exist.

Every one of these destroys the evidence as well as hiding the bug. If a test itself is
genuinely wrong, that's a spec or plan question — route it, don't delete it.

The skip/disable/focus part is **mechanical**: `post-test-silencer-guard.sh` refuses an edit
that adds one to a test file and asks for the revert. The rest — a raised timeout, a retry,
a swallowed exception — no regex can judge, and stays yours.

## Red flags — you have stopped debugging and started guessing

"Quick fix now, investigate later" · "let me just try changing X" · "it's probably X" ·
"I don't fully understand this but it might work" · listing fixes before tracing the data ·
"one more attempt" after two failures · each fix breaking something new · reaching for a
timeout, a retry, or a skip.

Also treat these from the user as a hard stop: *"stop guessing"*, *"is that actually
happening?"*, *"will that even show us anything?"*, *"are we stuck?"* — each one means an
assumption went unverified. Return to Phase 1.

## Recording it

- A dev agent's return message states the **root cause**, not just the fix. "Fixed the failing
  test" is not a report.
- The QE verdict's `Defects:` list already carries repro steps and failing test paths; the
  root cause belongs there too, so the [`observability`](../observability/SKILL.md) run trace and the evaluator's
  trajectory evidence show *why* it broke, not only that it went green.
- A root cause that turned out to be an architectural problem gets recorded where the
  architecture lives — an amended `plan.md`, or an ADR candidate if it constrains future work.

## When there really is no root cause

Occasionally investigation shows the cause is genuinely external, environmental, or
timing-dependent. Then: document what you ruled out, implement deliberate handling (a scoped
retry, a real timeout, an error message that helps the next person), and add the logging that
would catch it next time. That is a legitimate outcome of the process — but it is a
*conclusion*, not a starting assumption, and most of the time it means the investigation
stopped early.
