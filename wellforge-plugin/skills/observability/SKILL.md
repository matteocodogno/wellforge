---
name: observability
description: >
  WellForge run-trace / observability conventions — the .forge/runs/ trace format that records
  which agents ran for which feature, their outcomes, drift events, verdicts, and (best
  effort) token cost. Use whenever a workflow command (orchestrate, implement, eval) runs
  agents and must record a run, when reading agent run history, when the evaluator needs
  trajectory evidence, or when /wellforge:status surfaces recent runs and cost. Canonical
  reference for the .forge/runs/ schema — producers and consumers MUST follow it.
---

# Observability — run traces

Every multi-agent run leaves an auditable trace. Two layers:

1. **Semantic run trace** (reliable) — written by the command that ran the agents
   (`orchestrate`/`implement`/`eval`). It knows the context: feature, agents, tasks,
   verdicts, drift. One JSON file per run.
2. **Token events** (best-effort) — appended by the `trace-subagent` hook on each
   subagent completion, when the harness exposes usage. Raw, machine, transient.
3. **Measured cost** (opt-in, per developer) — Claude Code's own per-request cost,
   exported over OpenTelemetry to a local sink. See "Measured cost" below.

`run-report.py` (in the plugin) joins them: per-run summary + measured cost where there is
one, the token estimate where there is not.

## Layout (inside the project)

```
.forge/
├── manifest.json          # (scaffolded projects) template provenance — unrelated
└── runs/
    ├── 2026-06-24T10-44-00Z-implement-001-user-auth.json   # semantic run trace (committable audit trail)
    └── .events.jsonl                                        # raw token events + session markers (gitignored, transient)

~/.local/state/wellforge/otel/<session-id>.jsonl             # measured cost, per session (outside the project)
```

`.forge/runs/` is created on first run. The semantic `*.json` files are the audit trail —
keep them committed unless the team chooses otherwise. `.events.jsonl` is gitignored.

## Semantic run trace — schema `wellforge-run/v3`

```json
{
  "schema": "wellforge-run/v3",
  "plugin_version": "2.39.0",
  "run_id": "<UTC ts, ':'→'-'>-<command>-<feature>",
  "command": "implement | orchestrate | eval | spike | promote | triage",
  "feature": "001-user-auth",
  "rigor": "production | mvp | spike",
  "rigor_recorded": null,
  "started": "2026-06-24T10:44:00Z",
  "finished": "2026-06-24T10:52:13Z",
  "agents": [
    { "agent": "backend-dev", "tasks": ["T2","T3"], "outcome": "completed", "commits": ["abc1234"], "worktree": "forge/be-t2" },
    { "agent": "quality-engineer", "outcome": "PASS", "model": "<model id>", "effort": "high" },
    { "agent": "evaluator", "outcome": "PASS", "score": 86 }
  ],
  "drift_events": [
    { "agent": "backend-dev", "artifact": "plan.md", "summary": "<what diverged>", "resolved": true }
  ],
  "collision_events": [
    { "tasks": ["T3","T5"], "files": ["src/app/config.ts"], "resolved_by": "added deps: T5→T3, re-ran T5" }
  ],
  "env_faults": [
    { "agent": "frontend-dev", "class": "secret env", "detail": "VITE_API_BASE_URL empty in worktree, set in main tree", "resolved_by": "carried .mise.local.toml in, re-ran" }
  ],
  "verdicts": { "qe": "PASS", "security": "PASS", "eval": "PASS" },
  "fix_rounds": { "used": 1, "cap": 2, "extensions": [] },
  "revisions": { "qe": "9f2c1ab", "security": "9f2c1ab", "eval": "9f2c1ab" },
  "evidence": {
    "qe": { "revision": "9f2c1ab…", "environment": "2.80.0", "policy": "evidence-v1", "scope": "full" }
  },
  "security": { "matched_rules": ["**/auth/**", "token"], "dispatched": true, "notes": [] },
  "result": "completed | escalated | partial",
  "tokens": null,
  "cost_usd": null,
  "terse": false,
  "control_run_id": null
}
```

- **Write the trace BEFORE the close it will be judged by.** The done gate reads
  `verdicts.qe` and `verdicts.security` *from the trace* (`forge-state.py` →
  `latest_verdicts`), so a command that closes first and records afterwards is asking the
  gate about a feature that has no trace yet: on a feature whose only run is this one,
  `/wellforge:done` refuses with "QE verdict is absent" for work that has just passed QE.
  `orchestrate` (both pipelines) and `promote` had exactly this order and were corrected.
  The alternative — write the trace incrementally per stage and finalise it after the close
  — is deliberately NOT the rule: it leaves a partially-written trace on disk at the moment
  the gate reads it, which trades a clear failure for an intermittent one.
- Timestamps: `date -u +%FT%TZ`. `run_id` replaces `:` with `-` so it's a safe filename.
- `tokens`/`cost_usd` stay `null` in the trace; `run-report.py` computes them from
  `.events.jsonl` at read time (don't try to fill them inline — you can't read your own
  subagents' token counts reliably mid-run).
- **Event shape** (one line per subagent completion, written by `trace-subagent.sh`):
  `{ts, event, model, agent_type, agent_id, session_id, input_tokens, output_tokens,
  advisor_calls, advisor_model, advisor_input_tokens, advisor_output_tokens}`.
  Every field except `ts`/`event` is **optional** — the hook records what the harness
  exposes and omits the rest.
- **Advisor fields** are present only when the subagent consulted an advisor (see
  `rigor-tiers`). The API keeps advisor tokens OUT of the executor's usage
  (`usage.iterations[]`, `type: "advisor_message"`, with its own `model`), because they bill
  at the advisor's rate. So `input_tokens`/`output_tokens` stay the agent's own, and
  `run-report.py` prices the advisor tokens at `advisor_model` and adds them to the
  estimated cost. They are summed over the whole subagent transcript, de-duplicated by
  message id, because Claude Code repeats a message's usage on each of its content-block
  lines. A call with no token data still counts in `advisor_calls`. The report then shows
  its tokens as a floor, never as zero.
- **`plugin_version`** is the plugin that produced the run. Traces outlive the plugin that
  wrote them: the agent roster, the tier rules, the done gate and this very schema all move
  with the plugin, so a trace read a year later needs to say which rules it was produced
  under. It is also the only way to tell "this project ran an old plugin" from "this run
  behaved oddly".
- **`verdicts.security`** is the owasp-reviewer's outcome, **mapped to two case-sensitive
  values**: `PASS` or `FAIL`, or **absent when no review was dispatched**. The agent's own
  vocabulary has three verdicts (`PASS` / `PASS WITH NOTES` / `REVIEW REQUIRED`) and the
  mapping lives in `agents/owasp-reviewer.md`: `PASS WITH NOTES` → `"PASS"` with the
  low-severity findings in `security.notes[]`, `REVIEW REQUIRED` → `"FAIL"`. Written through
  verbatim, `PASS WITH NOTES` fails the gate's `!= "PASS"` test — so a review that found
  only low-severity issues blocked the close.
  **Absent, never `null`.** `implement` used to say `null`; this skill said absent; both read
  the same to `forge-state.py`, which is precisely why the disagreement survived. Absent is
  the rule, and `security.dispatched: false` records the fact positively.
  Absent and PASS must never read alike — at `production` every
  batch is reviewed (`config/security-triggers.yml`), so an absent verdict there means the
  review did not run, which is a failing done-gate condition rather than a silent pass.
  Record the matched rules alongside it so a later reader can see *why* it ran.
- **`verdicts.qe`** holds `PASS` or `FAIL`. QE's third verdict, **`BLOCKED`** (a required
  check could not be executed — `rigor-tiers` skill), is **not written here**: no verdict
  was reached, so the key stays **absent**, which the done gate already reads as
  not-a-pass. Record the QE agent's `outcome` as `"BLOCKED"` in `agents[]` and each blocked
  row in `env_faults` (`class`: what was missing — `browser`, `app start`, `test identity`).
  Written through as `"BLOCKED"` it would be a third value in a two-value field, and
  `forge-state.py` reports that as a malformed trace.
- **`fix_rounds`** (additive, schema id unchanged) is the fix-loop count **for the
  feature** — QE, security and eval remediation rounds share it, carried across runs: `used` = the highest `used` in this feature's earlier
  traces plus the rounds this run spent; `cap` = 2; `extensions[]` = one entry per round
  granted past the cap, `{ "round": 3, "granted": "<date>", "defects": ["…"] }`. A BLOCKED
  re-run adds nothing. Omit the field on runs that had no QE FAIL. It exists because the
  cap was a sentence nobody could count against: a run reached five rounds by being
  re-authorised two at a time, and no artifact said so until a human added them up.
- **`revisions`** (additive, schema id unchanged) names the git sha each verdict judged. QE
  and the security review of one batch run in parallel and name the **same** sha (`REV=$(git
  rev-parse HEAD)`, taken once after integration); `eval` names the sha the evaluator saw.
  Omit a key whose verdict did not run.
- **`evidence`** (additive, WF-024) is the record the done gate uses to decide whether a
  verdict still applies at HEAD, one entry per kind (`qe`, `security`): `revision` = the
  full sha judged, quoted; `environment` = the plugin version (`forge-state.py
  current_environment`); `policy` = the `config/evidence-policy.yml` version; `scope` =
  `full` or `targeted`. The verdict applies only if the sha resolves, policy and environment
  match, and every path changed since is a non-input of that kind; only `scope: full`
  satisfies the gate. Required on traces started on or after the policy's `enabled_since`;
  older traces fall back to the legacy rule. A newer applicable FAIL is never hidden behind
  an older PASS. The eval's record lives in `eval-report.md` frontmatter instead.
- **Every earlier schema stays readable.** v2 added `plugin_version`, v3 added
  `verdicts.security`; no field ever changed meaning. Consumers accept v1, v2 and v3 and
  treat a missing field as unknown — never as an error, never as a reason to skip a run.
  A schema bump that orphans the history it exists to preserve is a bad trade.
- **`rigor_recorded`** is the feature's own `rigor:` when a `--mode` flag ran this pass at a
  DIFFERENT tier; `null` when they agree (the normal case). `rigor` is always what actually
  ran. Keeping both is what makes a downgrade legible later: a run at `mvp` on a feature
  recorded `production` produced less verification than the spec's standard, and an
  evaluator reading trajectory evidence needs to see that rather than infer it from missing
  agents. See [`rigor-tiers`](../rigor-tiers/SKILL.md) — the flag is allowed, unannounced use of it is not.
- **`agents[].model` / `agents[].effort`** (additive, WF-024) record what each agent ran on
  — the model the harness reported and the effort cue it was dispatched with — or
  `"unknown"` when not available. Routing comes from `config/model-routing.yml`; a run that
  deliberately varies routing is an experiment and says so in its own trace, never mixed
  into a process comparison.
- **`agent_type` is what makes cost attributable.** Events are matched to runs by time
  window first, then by `agent_type` when several windows overlap. Time alone is not an
  identity: a parallel batch has overlapping windows by construction, so a per-window sum
  counts every run's tokens in every other run's total. An event that matches several runs
  and no single agent is left **unattributed** and reported as such — a visible gap, never
  a number inflated in the direction of looking cheap. On a harness that doesn't send
  `agent_type`, sequential runs still attribute correctly (one window matches); parallel
  ones lose their token data instead of doubling it.
- **Drift is recorded, not just handled.** Every time an agent reports drift and the
  command pauses to amend, append a `drift_events` entry — this is the audit beyond the
  binary stop-verify hook.
- **Parallel isolation is recorded too.** When a batch runs under worktree isolation
  (implement/orchestrate dispatch of ≥2 independent agents), record each isolated agent's
  branch in its `worktree` field. A merge **collision** (two "independent" tasks touched the
  same file → a wrong DAG edge) is appended to `collision_events` with the tasks, files, and
  how it was resolved. Both fields are omitted when the run used the main-tree / sequential
  path (no isolation).
- **`env_faults`** (additive) records failures traced to the environment rather than the code
  — an unresolved variable in a worktree, a shared resource another worktree mutated (see the
  [`worktree-isolation`](../worktree-isolation/SKILL.md) enumeration for the `class` values). Record them even when they cost
  no fix round: an env fault that surfaced as "N tests failing" is exactly the evidence the
  evaluator's trajectory review and the next preflight need, and its absence from the trace is
  how the same one gets rediagnosed next month. When a batch **fell back to sequential**,
  record the preflight class that forced it here too, with `"resolved_by": "sequential"`.
- **`rigor`** records the resolved tier for the run (`production`/`mvp`/`spike`, per the
  rigor-tiers skill). `spike` runs record `"agents": []` (main loop, no subagents).
  `promote` runs additionally record the tier transition: `"from": "<tier>", "to": "<tier>"`.
- **`security`** records WHY the owasp-reviewer ran (or did not): `matched_rules` is the
  list of `config/security-triggers.yml` entries that matched — path globs, substrings, or
  the literal `always_at_tier:<tier>` — and `dispatched` whether the review actually ran.
  This skill, `implement` and `orchestrate` all say to "record the matched rules", and until
  now the schema had nowhere to put them, so the instruction could only be followed by
  inventing a field or ignored. An empty `matched_rules` with `dispatched: false` is a real
  answer: nothing triggered a review. It is not the same as the key being absent, which
  means the command never evaluated the triggers at all.
- **`terse`** and **`control_run_id`** are **additive fields** (schema id stays
  `wellforge-run/v3`; existing readers ignore unknown fields — no migration needed):
  - `terse: boolean` — was this run dispatched with terse mode active (per the **terse**
    skill's activation matrix: `--terse` resolved on for `orchestrate`/`implement`, or the
    spike default unless `--no-terse`). Producers (`orchestrate`, `implement`, `spike`) set
    this from their own resolved terse state when they write the trace; it's `false` for any
    run where terse never applied (including runs from before this field existed — an absent
    `terse` reads as `false`).
  - `control_run_id: string | null` — optional: the `run_id` of the non-terse control run
    this run is compared against for the terse-vs-control token measurement. Left
    `null` by the producers above; pairing a terse run to its control is a later concern
    (`run-report.py`), not something the producer command computes at write time.

## Producers (the commands)

`orchestrate`, `implement`, `eval`, `spike`: at the START of the run, `date -u +%FT%TZ` →
`started`; dispatch agents as usual (a spike dispatches none); at the END, `finished` the same
way, and write
`.forge/runs/<run_id>.json` with every agent's outcome, drift events, and verdicts.
Write it even on escalation/partial (`result` records that). One file per run; never
overwrite a prior run. `orchestrate`, `implement`, and `spike` additionally set `terse`
from their own resolved terse boolean (Step 0 in each command) when they write this file;
`control_run_id` stays `null` at write time (pairing is `run-report.py`'s job, not the
producer's).

## Durable form: the run-state store (WF-007)

The trace file above is written once, by the command, from prose. The operational, crash-tolerant
form of the same facts is the **run-state store**: a local SQLite database at
`<git-common-dir>/wellforge/run-state/runstate.sqlite3`, kept by the `forgerun` package and its CLI
`scripts/forge-run.py` (leases, runtime events, effects, recovery, an append-only journal).
`forge-run.py export trace` renders a *closed* native run as a `wellforge-run/v3` trace, a derived
export that `run-report.py` accepts; `export jsonl` gives the journal. Exports are never read back as
state, an open run is never exported as finished, and `import` brings an old v1-v3 trace in
read-only without reconstructing what it never recorded.

**Commands still write traces as today.** `implement`, `orchestrate`, `eval` and `spike` do not
read or write the store; nothing in this skill's producer rules changed. The store has one
prerequisite the traces do not: a Python whose linked SQLite is 3.51.3 or later.

## Consumers

- **`--json` envelope**: `{"runs": [...], "unattributed_events": N, "cost_estimated": bool,
  "cost_measured": bool, "otel_outside_runs_usd": X, "otel_ambiguous_usd": Y}`.
  It is an object, not a bare list, because the honesty signals have to travel with the
  data: how many token events could not be attributed to one run, whether costs were
  priced at all, and whether any were measured. Consumers read `runs`.
- **`run-report.py`** (`<plugin>/scripts/run-report.py`; resolve `<plugin>` as
  `/wellforge:doctor` does — `${CLAUDE_PLUGIN_ROOT}` is substituted for HOOKS only and is
  NOT exported to the Bash tool) — summarizes
  `.forge/runs/`: per run the agents/verdicts/drift, and tokens × `config/model-pricing.yml`
  → estimated cost (events joined by the run's `[started, finished]` window).
- **`/wellforge:status`** — an observability line per feature: last run, result, est. cost,
  unresolved drift.
- **The `evaluator`** — reads the feature's run traces for **trajectory** evidence (did
  the right agents run in order, did QE run, was verification skipped) instead of scoring
  trajectory neutral-when-blind.

## Measured cost — OpenTelemetry (opt-in)

Claude Code prices every API call itself and exports it as the `api_request` OTel log
event: `cost_usd`, input/output/cache tokens, `model`, `query_source`, and — on a
subagent's calls — `agent_id` and `agent.name`. That is the bill, request by request: main
loop and cache included. WellForge reads it instead of estimating it.

**Turning it on** is per developer, in the **user** settings (`~/.claude/settings.json`) or
the launch environment — never the project's `.claude/settings.json`: Claude Code ignores
telemetry variables set at project scope (verified 2026-11-24, Claude Code 2.1.322), so a
repo cannot redirect anyone's telemetry. WellForge never writes this block for you:

```json
{ "env": {
    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "OTEL_LOGS_EXPORTER": "otlp",
    "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL": "http/json",
    "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT": "http://127.0.0.1:14318/v1/logs",
    "WF_OTEL_SINK": "1" } }
```

Logs-only variables, so an existing metrics export (an org collector) is left alone.
`WF_OTEL_SINK=1` is the marker the SessionStart hook reads: hooks never see `OTEL_*`.

**What happens then.** In a WellForge project, SessionStart (1) appends a `session_start`
marker with the session id to `.events.jsonl`, and (2) starts `scripts/otel-sink.py` unless
one already answers: a stdlib OTLP/HTTP-JSON receiver on `127.0.0.1:14318`
(`WF_OTEL_PORT`), writing one file per session under `~/.local/state/wellforge/otel/`
(`WF_OTEL_SPOOL`), exiting after 12 h idle (`WF_OTEL_IDLE_EXIT`). It keeps `api_request`
and `subagent_completed` only, and only an **allowlist** of fields — Claude Code puts the
user's e-mail and account ids on every record, and prompt/response text on some; none of
that is written. Protobuf is refused with 415: the protocol must be `http/json`.

**Attribution** (`run-report.py`), over this project's recorded sessions only:

- a subagent's request → the run its SubagentStop event belongs to, joined on `agent_id`:
  exact, even across parallel runs with overlapping windows;
- anything else (the main loop, a subagent whose stop event was lost) → the run window,
  narrowed by agent name; a request that still matches several runs is **ambiguous** and
  counted in none (`otel_ambiguous_usd`), never in two;
- a request in no run's window is real spend outside every workflow command
  (`otel_outside_runs_usd`).

Per run: `cost_source` (`otel` | `estimate` | `none`), `cost_usd` with its
`cost_main_usd` / `cost_subagent_usd` split, and cache tokens. `est_cost_usd` stays, with
its old meaning. Budgets (`--budget`) compare the measured cost when there is one and say
which `basis` they used — this is what makes `config/rigor-budgets.yml` calibratable.

## Honest limits — the ESTIMATE is not real cost

Everything below is about the trace **estimate** — what a run reports when no measured cost
was exported for it (`cost_source: estimate`). Measured cost has one limit of its own: it
covers only sessions run with the export on, so a feature built partly without it reads
`basis: mixed`.

The semantic trace (who ran, verdicts, drift) is **exact**. The token/cost layer is
**structurally a large under-count** and must never be presented as real cost:

- The `SubagentStop` hook captures only a fraction of subagent usage, and only when the
  harness exposes it (observed ~10–20× under real `/usage` in pilot).
- It **cannot see the main orchestrating loop** — most of the consumption — because only
  subagents trigger the hook.
- It **ignores cache read/write tokens**, which dominate cost on cache-heavy sessions.
- It sees **subagents' advisor calls only**. A main-loop advisor (the `spike` tier, the
  orchestrating session) is invisible, as the main loop is. `run-report.py --rework` lists
  the advised agents, because their rework rate reflects tier + advisor, not the tier alone.
  It is not evidence for moving them down a tier. The advisor-token parsing follows the
  API's documented shape and has not yet been checked against a real Claude Code transcript
  that contains an advisor call. Verify it on the first advised run before trusting the
  numbers.
- Rates come from `config/model-pricing.yml` — the single table, no embedded copy. If it
  can't be read, the report says cost is unavailable rather than guessing; if a model id
  matches no key, the default rate is used and the run is flagged as inexact. The rates
  themselves are refreshed from the `claude-api` skill's model table, never from memory.

So treat the estimate as an **audit trail**, not a cost meter. Without the OTel export the
agent CLI's own accounting is authoritative — `/usage` in Claude Code; with it, WellForge
reads that same accounting per request instead of reproducing it.
