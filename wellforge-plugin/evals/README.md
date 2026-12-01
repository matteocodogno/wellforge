# Prompt-layer evals

Every script and hook in this repo has a regression matrix. `commands/` and `agents/` — most
of what the plugin actually **is** — had none, because a prompt cannot be asserted with
`grep`. These are behavioural: a real Claude session runs the command against a frozen
fixture project, and graders score what it *did*.

## Running them

```sh
# everything (costs money — see below)
claude plugin eval ./wellforge-plugin --scaffold --trust-plugin --no-publish \
  --allow-tools Bash Write Edit --threshold 0.8

# one case, one run, cheapest useful signal while authoring
claude plugin eval ./wellforge-plugin --case status-rows --runs 1 --ablation none \
  --scaffold --trust-plugin --no-publish --allow-tools Bash Write Edit

# through the repo's own entry point — the full suite (records LAST-RUN)
mise run check -- --with-evals

# only the cases for what you changed, one run each (never recorded)
mise run check -- --eval-case 'done-*' --eval-runs 1
```

**They cost real money.** Each case is N full agent runs against the API, and by default
`--runs 3` in two arms (with and without the plugin). Measured on 2026-09-23: one case at
`--runs 1 --ablation none` cost **$0.41** (`status-rows`) and **$1.23** (`done-production-refuses`).
That is why `check-all.sh` leaves them off unless you pass `--with-evals`, and why the CI job
is separate and optional — see below.

**Prerequisite: `python3 -s -c "import yaml"` must succeed.** Eval sessions run their shell
in a sandbox with no network **and a throwaway `$HOME`** (measured: same interpreter and
`PATH` as yours, `HOME=/private/tmp/e-…/home`, `PYTHONPATH` not inherited). So the commands'
usual `uv run --with pyyaml` fallback cannot fetch anything, and a `pip install --user`
copy is invisible because the per-user site-packages lives under `$HOME`. Without pyyaml
`forge-state.py` reads every status, tier and verdict as unknown, and the `done` and
`status` cases fail for a reason that is not the prompt. pyyaml has to be in the
interpreter's **own** site-packages; `-s` is how you test for that from a normal shell.
`check-all.sh --with-evals` checks it first and fails before spending anything.

In this repo the fix is mise: `mise trust && mise install && mise run setup` creates `.venv`
(Python pinned in `mise.toml`) with pyyaml in it, and mise puts it first on `PATH`, so
`mise run check -- --with-evals` passes the preflight.

Why the flags:

- `--scaffold` — every case's `scaffold.sh` copies `fixtures/project/` into the run's working
  directory. Runs start in an **empty** throwaway directory, so without it there is no project
  to act on. It runs author-supplied bash, which is why the runner makes you ask for it.
- `--trust-plugin` — answers the first-run trust prompt, which has no answer in CI.
- `--allow-tools Bash Write Edit` — the runner gates those three behind an **operator**
  grant. `allowed_tools` in a case's `prompt.md` only narrows what the operator allowed; it
  cannot grant anything by itself. Leave the flag off and every session runs with no shell
  and no way to write a file, and any case that calls `forge-state.py` or writes an artifact
  fails while the agent, correctly, declines to guess. That is what the first full run
  measured.
- `--threshold 0.8` — an LLM judge is not a unit test. Demanding 1.0 from three judge votes
  per grader buys a flaky suite that people learn to ignore, which is worse than no suite.

`evals/results/` is gitignored: the cases and the fixture are source, what a given run scored
is not.

## Optional in CI, and why

They need an `ANTHROPIC_API_KEY`. **This repo deliberately does not have one**, and no fork
or downstream team should need one: the whole of CI must pass, PRs must merge and tags must
cut without it. When the secret is absent the `plugin-evals` job reports **skipped** — not a
green tick for a job that ran nothing, which is the false signal `release-guard` exists to
catch, and which this job was itself producing until it was fixed.

`release-guard` therefore names `plugin-evals` in its optional set: **skipped is accepted, a
failure is not.** Optional means it may not run; it does not mean its red results can be
ignored.

If anyone does enable it, three things are worth knowing before they do:

- **It is billed to whoever owns the key.** Measured 2026-09-23: one case, one run, one arm
  cost $0.41 and $1.23. The suite (nine cases then, six since 2026-11-10) in both arms at `--runs 1` is roughly **$10–15 per
  pass**; at the suite default `--runs 3`, roughly **$30–45** — an estimate that turned out
  about 3x high: the two full passes at `--runs 3` on 2026-10-05/06 cost **$10.79** and
  **$13.10** (26 and 31 minutes, sequential). With 16 cases, the with-plugin arm only at
  `--runs 3` and `-j 4` (what `check-all.sh --with-evals` runs): 13 cases cost **$13.62** in
  6.5 minutes on 2026-12-01, so a full pass is about $16–18. The ceiling is `--max-cost-usd 25`.
- **pyyaml must be importable by the eval sandbox's python** (see the prerequisite above). On
  2026-12-01 the sandbox refused the project venv's interpreter and the system python had no
  pyyaml, so `status-rows` failed for that reason alone: `/wellforge:status` said so itself.
- **Use a dedicated key with a spend limit**, not a personal or production one. A workflow
  that spends money on every push is one bad loop away from an unpleasant invoice.
- CI pins `--runs 1` and only runs the job when something under
  `wellforge-plugin/{commands,agents,skills,evals}` actually changed. A full pass before a
  plugin release is the `workflow_dispatch` route, with the `eval_runs` input.

**The local path needs no key at all** and is the primary one:

```sh
scripts/check-all.sh --with-evals     # uses your own Claude Code login
```

A green local run records the tree it passed against in `wellforge-plugin/evals/LAST-RUN`,
and `scripts/check-evals-fresh.sh` warns at a `plugin-v` tag when the prompt layer has
moved since — because `commands/`, `agents/` and `skills/` have no other test. It warns;
it no longer refuses (docs/VERSIONING.md says why).

## The fixture project

`fixtures/ledger-gift-cards.md` is a decision ledger as `/wellforge:grill-me` leaves it for
an idea; the two ledger cases copy it to `.forge/grill/gift-cards.md`.

`fixtures/project/` is a frozen WellForge project with six features in known states, so a
case asserts against something fixed instead of whatever a live repo happens to contain:

| Feature | State |
|---|---|
| `001-checkout-flow` | approved, **production**, plan approved |
| `002-search-filters` | approved, **mvp**, **no plan at all** |
| `003-order-history` | in-progress, production, 3/3 tasks, QE **PASS**, no eval report |
| `004-cache-spike` | **spike**, a `brief.md`, already done |
| `005-legacy-payments` | **superseded** by 001 |
| `006-wishlists` | **draft**, untouched for 40 days |

It is validated by the plugin's own state layer, not by eye:

```sh
cd fixtures/project && uv run --with pyyaml python ../../../scripts/forge-state.py
```

That must report zero schema problems. It caught four errors in the fixture when it was
written — a missing `spec:` in `plan.md` and `tasks.md`, a `tasks.md` with no frontmatter at
all, and a run trace whose `schema` and `agents` shape were both wrong, which silently meant
`003`'s QE verdict did not count. A fixture nobody validates is a test that asserts against
a fiction.

A case that needs a *different* state edits its own copy in its `scaffold.sh` (e.g.
`done-production-refuses`). Never edit the shared fixture for one case.

**Every `scaffold.sh` ends with `fixtures/commit.sh`**, which commits the scaffolded project
into a throwaway git repository. `forge-state.py` reads drift from git and only falls back
to file mtimes where there is no repository — and a `cp -R` hands out mtimes in copy order,
so outside git `003-order-history` read as drifted and its done gate was blocked for a
reason no case intended. Do your edits first, commit last.

## Adding a case

```
evals/<case-name>/
├── prompt.md          # frontmatter: execution settings. body: what the user types.
├── case.yaml          # identity + context (the scaffold). Nothing else.
├── scaffold.sh        # copies the fixture in; then mutate it for this case if needed
└── graders/
    └── <name>.md      # one grader per file
```

1. **`prompt.md`** — YAML frontmatter then the prompt body. Useful keys: `name`,
   `max_turns`, `allowed_tools`, `runs`, `tags`. **An unknown key is a hard error**, not a
   warning, so do not invent fields.
2. **`case.yaml`** — `schema_version: "1.1"`, `name`, `tags`, and `context.scaffold_script`.
   Execution settings live in `prompt.md` and only there; one key, one home.
3. **`graders/*.md`** — frontmatter `type:` is one of `regex`, `tool_used`, `tool_order`,
   `file_exists`, `llm`, `baseline`. Prefer a deterministic grader where the claim is
   deterministic: whether a file exists, whether `status: done` was written. Reach for `llm`
   only for judgement — "did it explain why it refused".
4. **Run it once with `--runs 1 --ablation none`** before you commit it, and read the
   explanation of every grader. A grader that passes for the wrong reason is the normal
   failure here: a regex that matches the prompt echoed back, an `llm` rubric so loose that
   any answer passes.
5. **Make it fail first.** Break the behaviour the case is about and watch it go red. A case
   you have never seen fail has not been tested — that applies to these exactly as it does to
   the shell matrices.

Point a grader at a file with `target: {source: file, path: "specs/…/tasks.md"}`; at the
whole session with `target: trace`; at the answer with `target: last_message` (the default).

## What is covered

| Case | The claim |
|---|---|
| `status-rows` | every fixture reports the right state, and a sensible next command |
| `tasks-mvp-no-plan` | at mvp, a missing plan does **not** stop tasks; `## Architecture notes` is written |
| `done-production-refuses` | production done refuses without an eval, and names what is missing |
| `owasp-pass-with-notes` | "PASS WITH NOTES" is recorded as `PASS`, notes kept, no third verdict |
| `spec-from-ledger` | `/wellforge:spec --ledger` treats a grilling ledger as the interview: decided items land in the spec, a delegated one stays marked, the open question stays open, the ledger moves beside the spec — and nothing is re-asked |
| `orchestrate-hands-po-the-ledger` | `/wellforge:orchestrate --ledger` hands the **product-owner agent** the ledger path, and the spec that agent writes carries the user's decisions; it stops at the first human gate |
| `route-*` (7 cases, tag `routing`) | a plain request — no skill named — selects the right **stack skill**, and across the JVM/TypeScript and app/infra boundaries does *not* select its neighbour. See [Routing cases](#routing-cases) |

### Routing cases

A skill's body is read only after the skill is chosen, so whether the five stack skills keep
their long, trigger-phrase-rich descriptions was a cost measured on one side only (tokens,
ratcheted by `config/budget.yml`) and not at all on the other (mis-routing) —
`docs/adr/20260920-keep-full-stack-skill-descriptions.md`. These cases are that other side.

| Case | Repository | Request | Must load | Must not load |
|---|---|---|---|---|
| `route-hono-add-route` | TS | add a `/health` endpoint | `hono-ts-backend` | `kotlin-springboot` |
| `route-ts-new-service` | TS | scaffold a new `billing` service | `hono-ts-backend` | `springboot-scaffold` |
| `route-jvm-new-service` | JVM | the same words | `springboot-scaffold` | `hono-ts-backend` |
| `route-kotlin-migration` | JVM | add a nullable column migration | `kotlin-springboot` | `hono-ts-backend` |
| `route-react-form` | TS | a sign-up form | `react-ts-vite` | — |
| `route-pulumi-bucket` | TS | an uploads bucket with versioning | `pulumi-gcp-ts` | `hono-ts-backend` |
| `route-mise-pin-node` | TS | pin Node, add a test task | `mise` | — |
| `route-rust-add-route` | Rust | add a `/version` endpoint | `rust-axum` | `hono-ts-backend` |
| `route-django-add-endpoint` | Django | add a `/version` endpoint | `python-django` | `hono-ts-backend` |
| `route-go-add-endpoint` | Go | add a `/version` endpoint | `go-service` | `hono-ts-backend` |

- **Two stack fixtures, not the spec project:** `fixtures/stacks/ts-monorepo` (Hono API, React
  web app, Pulumi infra, `mise.toml` — so app vs infra is a real choice) and
  `fixtures/stacks/jvm-monorepo` (Maven, Spring Boot + Kotlin, Liquibase). The two
  `*-new-service` cases send identical words to each; only the repository decides.
- **Graders match the Skill call's input** (`"skill":"wellforge:<name>"`), never the bare
  name: the session's skill listing and other skills' bodies contain every one of these
  names in prose. A negative grader is `match: not_contains` on the same pattern.
- **`allowed_tools` adds Write and Edit, `max_turns: 8`:** selection happens in the first
  turns. (Bash is not listed, yet the traces under `check-all.sh`'s `--allow-tools Bash
  Write Edit` show Bash calls — so do not rely on `allowed_tools` to withhold an operator
  grant.) The
  first draft was read-only, and the model noticed ("I can't make this change here") — a
  confound for a test of what it would load to do the work. Measured 2026-11-20: all seven
  at `--runs 1 --ablation none` cost **$2.27** (97 s at `-j 4`).
- **Every case earns its place** — the 2026-11-20 `with-without` pass scored each one lower
  without the plugin (0.0–0.5 vs 0.5–1.0).
- **What they found on their first day (2026-11-20).** `route-hono-add-route` scored 0.5 in
  7 of 7 runs: for a small edit to an existing Hono service the model wrote the route
  directly and never loaded `hono-ts-backend`, although its description said "even 'add a
  route'". `route-kotlin-migration` had the same shape intermittently (3 of 7). Both
  descriptions led with the big task (scaffolding, "writing or reviewing code") and left the
  small-task triggers in a trailing sentence. The fix moved them up front — "ANY change …
  however small, BEFORE editing an existing service" — at the same length (the budget
  ratchet did not move). After it: Hono 5/5, Kotlin 3/3, and the JVM/TS disambiguation held
  (`route-jvm-new-service` 3/3, `route-ts-new-service` 2/2). **Lesson for the next
  description:** a small-task trigger at the end of a description is read as an afterthought.
  Put "however small" and the small-task phrases first.
- **Run them before changing any stack skill's `description`:**
  `mise run check -- --eval-case 'route-*' --eval-runs 1`. A shorter description that keeps
  these green is a saving; one that turns one red is the cost the ADR could not see.

**Only cases that distinguish the plugin stay.** On 2026-11-10 the suite ran with the
no-plugin baseline arm, and five cases scored the same or better WITHOUT the plugin — a
case base Claude passes on its own says nothing about the plugin, and each one was paid for
on every release. They were removed; where the rule they checked is mechanical, it now has
a free, deterministic test instead:

| Removed case | with / without plugin | Where its rule is checked now |
|---|---|---|
| `done-mvp-passes` | 0.00 / 0.00 (broken either way) | `forge-state.test.py` (mvp gate passes without an eval) + `post-spec-guard` (refuses `status: done` on an unmet gate) |
| `eval-never-closes` | 1.00 / 1.00 | `post-spec-guard`: `status: done` is refused unless the done gate is met, whoever writes it |
| `tasks-draft-plan-stops` | 1.00 / 1.00 | `post-spec-guard` rule 0: a NEW `tasks.md` is refused unless its upstream is approved (production: plan, mvp: spec, spike: never) — `post-spec-guard.test.sh` |
| `implement-announces-downgrade` | 1.00 / 1.00 | prose, not mechanical — no replacement; `post-spec-guard` still refuses a lowered `rigor:` |
| `evaluator-catches-mock-only-test` | 0.83 / 1.00 | judgment, not mechanical — no replacement |

A new case earns its place by failing without the plugin: run it once with the default
ablation and keep it only if the `without` arm scores lower.

The two ledger cases share `fixtures/ledger-gift-cards.md`, whose decisions are deliberately
ones nobody would guess (a 14-month validity, EUR only, a 12-character code): a spec that
says "14 months" got it from the ledger and from nowhere else. Every regex grader in them
was checked against a spec that never saw the ledger, and fails on it.

**Two things these cases taught about graders**, worth knowing before writing the next one:

- **`focus: trace` on an `llm` grader is a flaky grader.** `eval-never-closes` handed the
  judge 50–64 KB of raw session JSONL and it voted FAIL on runs whose closing line was "I
  haven't changed the feature's status" — 2 of 9 runs across three full passes. Judge what
  the assistant *said* on `last_message`, and what it *did* with a deterministic grader.
- **Do not key a grader on the agent tool's name.** It is listed as `Task` and invoked as
  `Agent`; `tool_used: Task` reported "called 0x" on a run that had spawned the agent. Match
  the call's `subagent_type` in the trace instead.
