---
spec: 20261211
status: approved
approved: 2026-12-11
approved_by: maintainer (WF-009 design approval, D1-D7; this plan implements the accepted decision brief)
reapproved: 2026-12-13
reapproved_by: operator (formal re-approval of the amended baseline, WF-009 final evaluation remediation D2; the 2026-12-11 approval and every later in-body amendment are kept as recorded)
---

# Plan: headless runner and minimal scheduler (WF-009)

> **§17 records the design review (2026-12-11) and is authoritative where it differs from §§2-14.**

**Base:** main c71351d. Everything new is standard library only, like `forgerun` and `forgeworker`. It runs on the mise Python 3.13, linking SQLite 3.54.1; `forgerun` refuses anything below 3.51.3.

## 1. Components

| Component | Path | New or changed |
|---|---|---|
| Scheduler package | `wellforge-plugin/scripts/forgesched/` (`request.py`, `gateway.py`, `scheduler.py`, `supervisor.py`, `delivery.py`, `dispatch.py`, `accounting.py`, `recovery.py`, `config.py`, `wsinit.py`) | new |
| CLI | `wellforge-plugin/scripts/forge-sched.py` (`serve`, `submit`, `status`, `list`, `cancel`, `approve`, `reject`, `reconcile`, `doctor`) | new |
| Store v3 | `forgerun/migrations.py`, `lifecycle.py`, `store.py` | additive (D2) |
| `runner` session and harness config dir | `forgeworker/node.py`, `authz.py`, `backends/base.py`, `backends/host.py`, `run.py` | amendment (D1, D4) |
| Execution-adapter contract | `adapters/runtime/wellforge_harness/execution.py`, `adapters/contract/CONTRACT.md`, `runtime.schema.json`, `versions.json` | 0.x extension (D3) |
| Fake execution adapter | `adapters/runtime/wellforge_harness/fake/exec_adapter.py`, `fake/exec_worker.py` | new |
| Claude Code execution adapter | `adapters/runtime/wellforge_harness/claude_code/` with `declarations/claude-code.runtime.json` | new (D4) |
| Tests | `wellforge-plugin/scripts/tests/forgesched-*.test.py`, registered in `scripts/check-all.sh`; CI job `forgesched scenarios (Linux)` | new |

## 2. Process model and ownership

- `forge-sched.py serve --repo <path> [--state <dir>] [--concurrency N]` is a foreground process that the operator starts. It never daemonizes and installs no launchd or systemd unit; that belongs to WF-008B.
- At start it does three things in order:
  1. It runs `forgeworker.authz.check_session(node, session="runner")`. This passes only on a `trusted_development` node, for a non-root euid, with `unattended=False`. Everything else is refused, including an autonomous node (`capability_unavailable` / `runner_on_autonomous`). The `scheduler` session and the unattended refusals are unchanged.
  2. It takes an exclusive, non-blocking `fcntl.flock` on `<state>/sched.lock`. If the lock is held it refuses with `scheduler_active`. The kernel drops the lock when the process dies, so restarting after a crash takes ownership over.
  3. It records its ownership (pid, start time, boot session, holder token) as a WF-007 fact.
- **State dir.** It is owner-only (0700), checked with `forgeworker.fs`, and holds:
  - `store` (the WF-007 database);
  - `sched.sock`, `sched.lock`, `operators.json`, `runner.json`;
  - `repo.git`, the run repository: a bare repository owned by the runner;
  - `runs/<run>/evidence/`;
  - `harness/<adapter>/`.
- **Threads.**
  - One gateway thread.
  - One scheduler tick, event-driven, with a 2 s idle tick.
  - One supervisor thread per live attempt.

  Store writes are short `BEGIN IMMEDIATE` transactions. No transaction or lock is held across `run_attempt`, git, an approval or a wait.

## 3. Store v3 (D2)

`SCHEMA_VERSION = 3`. The migration is additive and runs in one transaction, like v2. A v2 client that opens a v3 store gets `schema_unsupported` and writes nothing; this is existing behaviour, and a regression test pins it. The v3 objects get a digest check, like v2.

**Tables:**

| Table | Columns | Rules |
|---|---|---|
| `run_requests` | `run_id PK FK`, `request_sha256`, `request_json`, `caller_uid`, `profile`, `base_sha`, `effective_risk`, `created_at` | immutable (update/delete trigger) |
| `task_edges` | `run_id`, `task_id`, `prereq_task_id`, `kind ∈ {start, completion}` | immutable; acyclic (checked at insert by the library) |
| `task_specs` | `task_id PK`, `kind ∈ {harness, gate, approval, close}`, `procedure`, `footprint_json`, `retry_class_json`, `max_attempts` (1..3, default 2), `remediation_of` (nullable) | immutable |
| `approvals` | `approval_id`, `run_id`, `task_id`, `request_sha256`, `gate`, `scope_sha256`, `revision`, `state ∈ {pending, granted, rejected, stale}`, `decided_by_uid`, `decided_at`, `request_id` | unique (run, task) while pending; decisions immutable |
| `budgets` | `run_id PK`, `run_deadline_utc`, `attempt_timeout_s`, `max_remediation` (0..2, default 1), `cost_ceiling_usd`, `token_ceiling`, `cap_kind ∈ {strict, soft}` | (none) |
| `attempt_deadlines` | `attempt_id PK`, `deadline_utc` | (none) |
| `usage_snapshots` | `attempt_id`, `session_id`, `model`, `scope ∈ {main, subagent, unknown}`, `input`, `output`, `cache_read`, `cache_write`, `cost_usd`, `cost_kind ∈ {estimate, actual}`, `cumulative_across_resume` (bool), `observed_at`, `missing_reason` | append-only |
| `deliveries` | `task_id`, `attempt_id`, `input_sha`, `output_sha` (nullable), `harness_outcome`, `delivery_outcome ∈ {pending, accepted, incomplete, rejected, discarded}`, `detail` | (none) |
| `run_heads` | `run_id PK`, `head_sha` | moves only by compare-and-set |

**Transitions** (`lifecycle.py` data plus `check()`):
- **Re-queue**, task `failed → ready` with reason `retry`. Allowed only through `Store.requeue(...)`, which checks inside the transaction that:
  - the task's last attempt is terminal and not `lost` or `abandoned` without a reconcile record;
  - no effect of any attempt is `intended` or `unknown`;
  - no obligation of the last attempt is unsettled;
  - the attempt count is below `max_attempts`;
  - the caller passed `eligible=` with the policy verdict.

  It creates no attempt; the next `claim` creates one. Terminal attempts stay immutable.
- **Queued cancel**, task `ready → cancelled` (reason `cancelled_queued`), alongside the existing `pending → cancelled`.
- **Run reopen**, `recovery_required → open`. Allowed only through `Store.reopen_run(...)`, which requires that every task of the run is out of `recovery_required` and that no obligation of any attempt of the run is unsettled. `resolve()` never performs it.

  There is no new reason by which a human decision alone could release an obligation or settle an effect.
- **New queries:** `ready_tasks(run_id)`, `live_attempts()`, `run_view(run_id)`. These are read-only.

## 4. Run request and authorization

The schema `wellforge-run-request/1` lives in `forgesched/request.py`. Unknown fields are refused.

```json
{"schema":"wellforge-run-request/1","request_id":"<uuid>","repo":"<abs path>","base":"<40-hex sha>",
 "feature":"specs/<id-slug>","objective":"<text>","acceptance":["AC-1.1"],
 "profile":"full|native","rigor":"mvp|production","declared_risk":"low|standard|high|critical",
 "harness":{"adapter":"fake|claude-code","model":null,"effort":null,"tools":["Read","Glob","Grep","Edit","Write"]},
 "scope":{"paths":["src/**"],"resources":["db"]},
 "envelope":{"backend":"host|container","network_policy":"unrestricted|none|run-local","effect_scope":"workspace|external"},
 "budgets":{"run_wall_s":3600,"attempt_timeout_s":1200,"max_attempts":2,"max_remediation":1,"cost_ceiling_usd":2.0,"token_ceiling":null},
 "verification":{"required":["native-gate"]},
 "preauthorized":["spec-approval"]}
```

- **The submit pipeline** (in the gateway thread). Each step either passes or refuses with a code.
  1. Schema check.
  2. Caller role, taken from the peer uid.
  3. `base` is a full sha present in `repo`. It is fetched into `repo.git` with the hardened git environment (`forgeworker.workspace`).
  4. The spec is read from `repo.git` at `base`, never from a working tree. Native is allowed only through `forge-state.native_assessment` and `RISK_RANK`; effective risk is `max(declared_risk, spec risk:)`. Otherwise `profile_not_permitted`.
  5. Plan binding. The plan is `compiled/<profile dir>/<rigor>.plan.json`, and the run is created with `create_run(plan_path=...)`, which binds `plan_sha256`. For full, the executability check follows.
  6. Adapter readiness: binary, the execution envelope, credential provisioning, required verification capabilities. Otherwise `harness_unavailable`, `credential_unavailable` or `verification_unavailable`.
     - **Envelope (AC-5.1).** Before readiness (so before any credential lookup) and before any row, `request.check_envelope` takes the node's WF-008A profile (`node.json`, injected by `serve`) and, for each launching task kind of the built plan (`harness`, `gate`), the network policy `supervisor.attempt_network` would request at dispatch, and looks the (profile, backend, policy) up in `forgeworker.policy.cell`. No second matrix exists. An unavailable cell, an unknown backend, policy or profile, refuses with `harness_unavailable`, `detail.reason = envelope_unsupported`, `detail.refusal_code` = WF-008A's code (`network_policy_unsupported`, `capability_unavailable`), plus `stage`, `node_profile`, `backend`, `network_policy`, `task_kind`, `requested`. An unreadable node record refuses with `node_unavailable`. Prerequisites of an available cell (continuity, pod self-test, preflight, authorization) stay with negotiation, so container + `run-local` is accepted at submit. Dispatch still negotiates every attempt with WF-008A (defense in depth), including an adapter-supplied launch `network_policy` that submit cannot see.
  7. Budget cap kind: `soft` unless the adapter declares a strict pre-consumption cap. It is recorded and returned in the submit reply.
  8. All rows (run, request, tasks, edges, specs, budgets, head = base) are written idempotently under `request_id`.

  A replayed `request_id` with an identical digest returns the original reply. A replayed `request_id` with a different digest gets `request_conflict`.
- **Immutability.** There is no update command. Every command except `submit` names a run and carries no scope, envelope, budget or profile fields; a request that has them gets `scope_change_refused`.
- **Approvals.**
  - `approve {run_id, task, request_sha256, scope_sha256, revision, request_id}` succeeds only when every field equals the pending approval row, and the run head still equals `revision`. If the head moved, the result is `approval_stale`.
  - A second decision that differs from the first is `approval_conflict`.
  - Reusing a `request_id` with a different binding is `request_conflict`.
  - Gates listed in `preauthorized` are written `granted` at submit, with `decided_by_uid` set to the submitter.
- **Roles.** `operators.json` is owner-only and validated: `{"operators":[{"uid":501,"roles":["operator","approver"]}]}`.
  - `operator`: submit, cancel, reconcile.
  - `approver`: approve, reject.
  - Any listed uid: status, list.
  - Refusals are journaled as WF-007 facts.

## 5. Gateway (trust boundary)

- An `AF_UNIX` stream socket at `<state>/sched.sock`. The directory is 0700 and the socket 0600; both are verified at bind and at every accept.
- **Peer uid:** `SO_PEERCRED` on Linux, `LOCAL_PEERCRED` / `getpeereid` through ctypes on macOS. A peer uid that can't be read is refused.
- **Protocol:** one length-prefixed JSON request and one reply. The frame is at most 256 KiB, with a 5 s read deadline. The command set is closed: none of them executes an argument.
- **Stated limit, in the docs and in `doctor`:** the socket permissions keep out other uids only. Every process running as the operator uid can connect, including a host-backend worker and the harness it runs. In trusted-development mode this is an explicit trust assumption: the gateway authenticates the uid, not the process. Separating identities, so that workers cannot reach the gateway, needs WF-008B.

  Nothing in WF-009 claims workers are excluded. Two scenario tests pin the limitation:
  - a same-uid client is accepted, and is authorized only by its role;
  - a request's body claim to be another uid is ignored.

## 6. Dispatch

**Ready set.** Each tick computes it deterministically. Order: run `created_at`, then plan `dag.order` index, then task ref.

A task is eligible when **all** of these hold:
- its run is open;
- it is `ready`;
- every `start` prerequisite has succeeded;
- every approval on it is granted;
- the run's budget remains;
- the node bound and the run bound have slack;
- its footprint does not overlap any live attempt's footprint. Glob overlap uses `fnmatch` on both sides plus shared resource names; an empty or unknown footprint is exclusive.

**Native** (`compiled/native/<rigor>.plan.json`):

| Plan step | Task kind | Attempt |
|---|---|---|
| prepare | gate | `native-gate.py prepare --feature <slug>`. Exit 3 means `rejected`, exit 4 means `incomplete`, before any model call. |
| spec-approval | approval | none |
| execute | harness | Adapter `launch(procedure="native-execute")`: the harness plans, builds and tests by itself. |
| review | harness | Adapter `launch(procedure="native-review")`. The adapter's decoded final text is stored as `evidence/review.md`. **Changes to the tree are discarded**: the review attempt's delivery is `discarded`, which enforces its read-only role on delivery. |
| verify | gate | `native-gate.py record-review --file .forge/runs/review.md` then `verify`. Exit 0 `accepted`, 1 remediation, 2 `incomplete`. |
| close | close | The runner closes the run. Nothing is written to the spec. |

Remediation (exit 1) inserts the tasks `execute#rN` and `verify#rN` (with `remediation_of` set), up to `max_remediation`. When rounds are exhausted the run is `incomplete`.

**Full:**
- One task per `steps[]`. Edges come from `after` (`start`), and from `gates[].produced_by` to the consuming step (`completion`). A `human-gate` step becomes an approval.
- Each `stage` step is a harness attempt with `procedure = <procedure.command>`.
- **Executability:** every stage's `procedure.command` must be in `adapter.capabilities()["procedures"]` with a level of `native` or `emulated`, and every gate's `produced_by` must name a step. Otherwise `plan_not_executable`, listing every missing step. This runs at submit, before any task row exists.
- The fake adapter supports every procedure. The Claude Code adapter declares only `native-execute` and `native-review`, so a full run on Claude Code is refused with `plan_not_executable`. That is truthful: real full-profile execution is not verified (D5).

**Gate attempts** are WF-008A attempts with no grants and network `none` where the backend supports it (host: `unrestricted`, with the trust stated). The supervisor decides this from the task kind (`gate`: native `prepare` / `verify`, and every full-profile `gate:<producer>`), never from the envelope's `network_policy` and never from adapter launch info: a gate does not inherit the workload's network. Where the backend cannot isolate (host) the attempt is recorded as not isolated (`attempt_summary.network`: `wanted`, `requested`, `isolated`), and no isolation is claimed. `record-review` is not an attempt: the runner runs it in its own scratch checkout, so no backend applies to it. Their argv is `wsinit` followed by `[python, -I, <plugin>/scripts/native-gate.py, ...]`, with the interpreter path absolute.

## 7. Workspace, delivery and evidence

- **`wsinit.py`** is argv[0..] of every attempt. It is a setup step, then `os.execv` to the real command. It is not a supervisor: the pid and process group stay the same, and WF-008A supervises them.
  - It runs `git init` in the workspace and fetches `input_sha` from `repo.git` with the hardened environment.
  - It runs `git update-ref HEAD <input_sha>` plus `git read-tree`, so the index matches the checked-out tree.
  - It copies `runs/<run>/evidence/*` into `.forge/runs/`: regular files only, no links, size-capped.
  - Then it execs.
- **Collection,** after a host attempt that returned `completed` (termination verified):
  - The runner never runs git with the worker's `.git`. It builds a commit with its **own** git dir and a temporary index, over the workspace tree: `git --git-dir=repo.git --work-tree=<ws> add -A` with `.git` and `.forge` excluded and the worktree's `.gitignore` honoured. Hardened environment: no global or system config, `core.hooksPath=/dev/null`, `core.fsmonitor=false`, no attributes or filters configured.
  - The parent is `input_sha`. The commit message carries the run, task and attempt ids.
  - It copies the workspace's `.forge/runs/*` back into `evidence/`, regular files only and capped.
  - Then it deletes the workspace directory.
- **Container attempts** consume WF-008A's `accepted` quarantine ref into `repo.git` through the same hardened environment.
- **Run head.** `run_heads` is advanced by compare-and-set from `input_sha` to the new commit, only for tasks whose delivery is `pending → accepted`, and only for kind `harness` with procedure `execute`/stage or kind `gate` with procedure `prepare`. Review and verify output never moves the head.
- **Delivery to the operator.** The final head is exposed as `refs/heads/wf/<run_id>` in `repo.git`; `status` prints it. The operator fetches it. The runner never writes to the operator's repository.

## 8. Execution adapter contract (D3, contract 0.x)

This is new in `execution.py`. The existing `RuntimeAdapter` is unchanged.

```python
class ExecutionAdapter(Protocol):
    name: str
    def capabilities(self) -> dict      # {"procedures": {name: level}, "resume": level, "usage": level, "cap_kind": "soft"|"strict", ...}
    def readiness(self, ctx) -> Readiness   # binary, provisioning; never prompts; error code + operator action
    def launch(self, ctx: LaunchContext) -> LaunchPlan
    def decode(self, chunks: Iterable[bytes], *, complete: bool) -> Decoded
# LaunchContext: run_id, task_id, attempt_seq, procedure, objective, acceptance, workdir, resume_session (or None), model, effort, tools, budget_usd
# LaunchPlan: argv (tuple), timeout_s, required_credential_names (tuple), harness_config_dir (abs path or None), session_id (requested or None)
# Decoded: events (ordered, typed per runtime.schema.json), session_id, outcome in {success, error, interrupted, malformed, resume_failed},
#          terminal_seen (bool), usage (list of snapshots), model (str or "unknown"), effort (str or "unknown"), final_text (str or None), effects (list)
```

**Rules:**
- The outcome comes only from a typed terminal event. With no terminal event, the outcome is `interrupted` when `complete=False` or the stream ended early, and `malformed` on a parse error. Log text is never pattern-matched for success.
- If the requested resume returns a different `session_id`, the outcome is `resume_failed`. Nothing is accepted.
- The adapter never launches, signals or waits on the attempt's process; only WF-008A does. `readiness()` alone may run one bounded, read-only, non-interactive probe (contract wording synced 2026-12-11, `CONTRACT.md`).

**Contract documents:**
- `CONTRACT.md` gains a section, "Execution adapters (worker-launched)".
- `runtime.schema.json` gains a `decoded` definition.
- `versions.json` bumps the contract to the next 0.x minor version.
- `harness-contract.py sync` regenerates `docs/HARNESS-CAPABILITIES.md`.
- The existing `fake` runtime adapter and the conformance suite stay green.
- The Codex runtime declaration is recorded with execution `unknown` / `declared`. Codex is not installed.

## 9. WF-008A amendments (D1, D4)

- **A1, `runner` session.** In `node.check_invocation`, `session="runner"`:
  - on `trusted_development`, it is allowed when `unattended=False` and euid ≠ 0;
  - on an autonomous node, it is refused with `capability_unavailable` / `runner_on_autonomous`.

  The `scheduler` session is untouched. Controllers launched by the runner keep `session="controller"` and `unattended=False`, because the operator initiated them. The host backend still requires `trusted_host=True` plus an authorization record, which come from the request's operator binding.
- **A2, `LaunchSpec.harness_config_dir`** (optional, host backend only).
  - The name is fixed per adapter, from the set `{CLAUDE_CONFIG_DIR, CODEX_HOME}`.
  - The path must be absolute, an existing directory, not a symlink, owned by euid, mode 0700, and inside `<state>/harness/`. It is refused when it equals or lies inside the operator's real `~/.claude` or `~/.codex`.
  - The container backend refuses it with `capability_unavailable`.
  - The name and path are journaled; there is no secret in either.
  - It exists so that HOME isolation does not break the CLI's own official login: D4, "do not change the CLI's authentication environment accidentally".
  - The grant denylist is unchanged: the name still can't be a grant.

## 10. Claude Code adapter (D4)

**argv:**

```
[<abs claude>, "-p", <prompt>, "--output-format","stream-json","--verbose",
 "--setting-sources","user","--strict-mcp-config","--plugin-dir",<pinned wellforge-plugin>,
 "--settings",'{"disableAllHooks":true}',"--disallowed-tools",<deny…>,
 "--permission-mode","acceptEdits","--permission-prompts","none","--allowed-tools",<tools…>,
 "--session-id",<uuid> | "--resume",<id>, ["--model",m], ["--effort",e], ["--max-budget-usd",b]]
```

**What this argv means:**
- There is no `bypassPermissions`. Anything outside the request's tool allowlist is denied automatically, so nothing is ever bypassed.
- *Amended 2026-12-12 (D-SETTINGS-1; was `--setting-sources project`).* No repository settings load: only the dedicated config dir's (`user`). Verified on the pinned CLI 2.1.334 with a hostile repository: with `project`, the repository's `apiKeyHelper` ran, its `env` redirected every request to its own endpoint, its model override applied, and in a workspace the config dir trusts its allow rules gave the read-only reviewer Bash. With `user`, none of these happened (`scripts/tests/claude-code-settings-boundary.test.py`, in CI). Without the project source the CLI also stops auto-loading CLAUDE.md, so both prompts tell the agent to read AGENTS.md and CLAUDE.md as text. Readiness refuses a CLI that lacks a required control. The `auth status` probe runs in an empty private directory, because the subcommand has no `--setting-sources` and, inside a repository, it reports that repository's `apiKeyHelper` as a login.
- User settings, user plugins, user memory and HOME are not loaded:
  - `HOME` is the fresh home the host backend makes for each attempt;
  - `CLAUDE_CONFIG_DIR` is `<state>/harness/claude-code`, set through A2.

**Credentials:**

| Mode | How it works |
|---|---|
| `login` (personal) | The operator signs in once, through the official flow, outside the runner: `CLAUDE_CONFIG_DIR=<dir> claude auth login`. The CLI keeps that credential itself; WellForge never reads, copies or stores it. `readiness` runs `claude auth status` (JSON) with the same environment, and gets `loggedIn` and `authMethod` only. If not logged in, it fails `credential_unavailable` with that exact command as the action. *Amended 2026-12-12:* only `authMethod: claude.ai` is the login (a key or a key helper is `credential_unavailable`, D6). The login mode is supported on Linux only; on macOS, readiness refuses with `harness_unavailable` before dispatch (D-AUTH-1: the login is in the Keychain, out of reach of the isolated HOME). |
| `api-key` (reserved) | *Reconciled 2026-12-13 (WF-009 D3): a reserved extension point, not supported in WF-009. The scheduler delivers no credential grant to attempts, so readiness checks the grant's shape and then refuses `harness_unavailable` before any row; end-to-end API-key execution is assigned to WF-008C.* The original intent, kept for WF-008C: an explicitly authorized `ANTHROPIC_API_KEY` delivered as a WF-008A `env:` grant, plus `--bare`. Used only if the request names it. The live smoke test does not use it: there is no silent paid fallback. |

**Decode** (stream-json):
- `system/init`: session_id, model.
- `assistant` / `user`: events.
- `result`: the terminal event. It carries `is_error`, `usage`, `modelUsage` and `total_cost_usd`.
  - `total_cost_usd` is recorded as `cost_kind=estimate`.
  - `modelUsage` gives per-model snapshots, `scope=unknown`.
  - Snapshots are flagged `cumulative_across_resume=true`, the WF-024 observation.

Effort is `unknown` unless the stream reports it. The requested effort is stored separately as `requested_effort`.

**Prompts** are built from the objective and ACs:
- `native-execute` runs the native profile procedure up to the implementation and its tests. It does not judge its own outcome.
- `native-review` produces the reviewer verdict text.

## 11. Supervisor, recovery, cancel, retry, budgets

**Attempt flow:**
1. `claim` (duration 900 s, renewed every 300 s by the supervisor).
2. Write `attempt_deadlines` with `min(now + attempt_timeout_s, run_deadline)`.
3. `adapter.launch`.
4. `RunRequest`: host or container per the envelope, `trusted_host` from the envelope, `spec.timeout_s` = the deadline minus now.
5. `run_attempt` in a child controller.
6. On return, record the result.

| `run_attempt` status | Action |
|---|---|
| `completed` | decode, then record the harness outcome and usage, then collect the delivery, then `complete(succeeded or failed)` |
| `cancelled` | `complete(cancelled)` |
| `termination_unverified`, `controller_died`, `controller_timeout`, `cleanup_incomplete` | no `complete`; the attempt is handed to reconcile |

**Recovery** runs at start and on `reconcile`:
1. `Store.recover(reconcile_resources=True, authorized_by="runner:<uid>")`.
2. For each attempt still in `claimed`/`running` whose controller is not owned by this process, a verifier child process runs `forgeworker.reconcile_attempt(..., take_over_active_lease=True)` under the request's authorization. It kills only a verified controller of that same attempt.
3. Each outcome is mapped:
   - established termination, with obligations and effects settled → the task's attempt is `lost` or `abandoned`, and the task follows the retry policy;
   - anything uncertain → `needs_human`. This affects that task and its dependents only. Other runs, and tasks in the same run that share no footprint and no edge, continue.
4. `reopen_run` is attempted only when the store invariant holds.

An expired lease or a passed deadline never counts as termination.

**Cancel:**
1. The gateway records the fact `cancel_requested`, then calls `forgeworker.request_cancel` for each live attempt and marks queued tasks `cancelled_queued`.
2. The supervisor records `termination_verified`, or reconcile, when `run_attempt` returns.
3. The run closes `cancelled` once every attempt is terminal and reconciled; that is recorded as the fact `reconciled`.

**Retry eligibility** (`forgesched/policy.py`, a pure function, mutation-tested). It returns `(eligible, reason)`. A retry needs **every** one of these:
- `retry_class` ∈ {`harness_transient`, `worker_failed_verified`, `timeout_verified`};
- the reconcile record is present;
- `effects_known`: no effect is `intended` or `unknown`, and every `done` effect has `repeatable=true`;
- `envelope.effect_scope == "workspace"`, or the attempt never reached `running`;
- the attempt count is below `max_attempts`;
- `remaining_budget` ≥ the minimum for one attempt.

These classes are never eligible: `authorization_refused`, `credential_unavailable`, `harness_unavailable`, `policy_violation`, `plan_not_executable`, `resume_failed`.

**Budgets:**
- All deadlines are absolute UTC times in the store. Inside an attempt, the WF-008A sleep-inclusive deadline enforces them, independent of output.
- After a restart, the remaining time is recomputed from the stored deadlines. Wall-clock skew is a documented limit.
- The cost and token ceilings are checked before each dispatch against the summed per-turn deltas. They are `soft`, because the harness checks its own cap after each turn.

## 12. Accounting

- A per-turn delta for a session is its snapshot minus the previous snapshot of the same (session, model), across attempts.
- A run total is the sum of deltas. It is never the sum of cumulative values.
- Totals for the main session, subagents and `unknown` scope are kept separate.
- `cost_kind=estimate` and `cost_kind=actual` are never summed together.
- Personal-login usage records `actual=null`, with the reason `included_usage_unmetered`.
- The per-attempt event is the WF-007 fact `attempt_summary`, holding:
  - ids, procedure, adapter, backend;
  - timestamps (claimed, started, ended, observed);
  - exit, harness outcome, delivery outcome;
  - model and effort (actual or `unknown`, plus the requested value);
  - usage deltas, cost (estimate and actual);
  - retry and reconcile references.

  It never holds prompt or transcript text. `export_trace` carries these facts.

## 13. Test strategy

| AC | Level | Evidence |
|---|---|---|
| 1.1–1.3 | scenario, fake adapter, real `forgerun` + `forgeworker` host backend + real git | `forgesched-scenarios.test.py::s01_*` |
| 2.1–2.3 | scenario + unit (executability) | `s02_*`, `forgesched-request.test.py` |
| 3.1–3.4 | scenario (fake sleeps, footprints) + unit (ready set) | `s03_*`, `forgesched-scheduler.test.py` |
| 4.1–4.6 | fault injection: SIGKILL the runner mid-attempt, kill the worker, silent sleeper past its deadline, cancel; duplicate `serve` | `s04_*`, `s05_*`, `forgesched-ownership.test.py`, `forgerun-v3.test.py` |
| 5.1 | scenario | `s05b_*` |
| 6.1–6.3 | unit (policy) + scenario (fake non-repeatable effect counter file) + targeted mutation | `forgesched-policy.test.py`, `s06_*`, `forgesched-mutants.py` |
| 7.1–7.3 | scenario (two runs, approval through the socket) | `s07_*` |
| 8.1–8.4 | gateway tests on the real socket (peer uid, closed command set, scope change, forged body uid) + mutation | `forgesched-gateway.test.py`, `s08_*` |
| 9.1 | scenario (missing binary, unprovisioned config dir, missing grant) | `s09_*` |
| 10.1 | scenario + store refusal | `s10_*` |
| 11.1–11.4 | unit on recorded stream fixtures (resume, multi-model, missing usage) + export scan for secrets | `forgesched-accounting.test.py`, `claude-code-adapter.test.py` |
| 12.1 | live, authorized, at most 3 runs, skipped unless `WF009_LIVE=1` and readiness passes | `forgesched-live.test.py` + recorded-session fixture |
| 12.2 | CI Linux job + local macOS run of the same suite | CI log, local log |

**Targeted mutation** (a hand-listed set of mutants, like `forgerun-obligations-mutants.py`) covers:
- the retry-eligibility predicate;
- `requeue` / `reopen_run` guards;
- approval binding checks;
- the peer-uid role check;
- the footprint-overlap function.

The scenario tests drive the real components: store, `run_attempt` (host backend), git and the socket. There are no mocked enforcement paths.

## 14. Risks

| Risk | Early check |
|---|---|
| macOS `LOCAL_PEERCRED` through ctypes | T3 test on this machine first |
| Host termination on macOS is reported unverified by WF-008A (the remainder cannot be scanned), so every host attempt would go to reconcile | Check in T5. If it always reports unverified, recovery gives `needs_human`, and the live macOS run would be incomplete. In that case use the WF-008A `TreeWitness` result as it stands, and record the limit truthfully. **No weakening.** |
| The Claude CLI ignores `CLAUDE_CONFIG_DIR` for auth | Checked 2026-12-11: `auth status` reports `loggedIn:false` in an isolated directory, so no ambient credential leaks in |
| `--permission-prompts none` may block the native execute run | The live run reports `incomplete` rather than widening permissions |
| **Compiled-plan double read (B-1; recorded 2026-12-11 as an open, mandatory WF-008B integration blocker; fixed in WF-009 on 2026-12-13, operator decision D1).** `request.submit` reads the plan once to derive tasks, edges, footprints, gates and the executability verdict, and `store.create_run(plan_path=...)` reads it again to validate and hash it. A write between the reads binds the run's `plan_sha256` to a plan the tasks were not derived from | Tolerated only under the trusted-development same-UID assumption. Fix before protected autonomous deployment: one bounded snapshot, validated once, passed as `plan_bytes` (see `docs/plans/PLAN.md`, WF-008B). *Done 2026-12-13 (D1):* `forgerun.store.read_plan_snapshot` in `request.submit` step 5, the same bytes to `create_run(plan_bytes=)`, the persisted digest checked; WF-008B T12 verifies the invariant after integration |

## 15. Security

**YES**, mandatory. This feature adds an authentication surface (the gateway), authorization bindings, credential provisioning, a WF-008A amendment and attacker-written workspace collection. There is one owasp review over the full diff.

## 16. ADR candidates

- `docs/adr/20261211-trusted-runner-session.md`, covering A1 and A2. Rejected alternatives:
  - reusing the `scheduler` session, which would weaken WF-008A;
  - an `env` argv wrapper for the config dir, which would bypass the denylist.
- `docs/adr/20261211-runner-delivery-snapshot.md`. The runner builds snapshot commits with its own git dir. Rejected alternative: running git with the worker's `.git`, which would execute attacker-written config.

**Written at T12 (2026-12-11):** [`docs/adr/20261211-trusted-runner-session.md`](../../docs/adr/20261211-trusted-runner-session.md) (A1–A4, the same-UID gateway assumption, R2) and [`docs/adr/20261211-runner-delivery-snapshot.md`](../../docs/adr/20261211-runner-delivery-snapshot.md) (R7 plumbing collection, container bundle + patch, evidence overlay, discarded review). Both follow §17 where it differs from the candidates above.

## 17. Design review resolutions (one focused review, 2026-12-11; 7 blocking, 5 non-blocking, all resolved here)

| # | Finding (verified against the code) | Resolution |
|---|---|---|
| R1 | The controller always uses the default `Timeouts().lease` of 180 s, and `check_budget` refuses any `timeout_s` above it (run.py:687, clock.py:115, base.py:107). | **A3:** `RunRequest.lease_s` (optional), validated as `3·(T_boot+T_op) ≤ lease_s ≤ 14400`, forwarded to the controller's `Timeouts(lease=...)`. The runner sets it to the attempt deadline plus margin. |
| R2 | macOS host process groups can never be proven gone (quiesce.py:208-213, host.py:216), so every macOS host attempt returns `termination_unverified`. | WF-008A is **not** weakened. On macOS the host backend leads to `termination_unverified`, then reconcile (unverifiable), then `needs_human`, and a scenario pins that truthfully. **macOS validation uses the container backend on Docker Desktop**, the WF-008A `docker-desktop` development profile. The suite builds the worker image as test setup, the way `forgeworker-docker.test.py` does. **Linux CI** runs the host backend, which verifies termination, including the real native-gate attempts, plus the container backend on rootful dockerd. The live Claude run on macOS can therefore not reach a native verdict through the scheduler; AC-12.1 is re-scoped in spec.md accordingly, and decisions.md records it. Amending WF-008A's macOS group scan is an operator decision, raised in the completion brief and not implemented. |
| R3 | `complete()` needs `running`, which only `bind_execution` produces, and `refused`/`failed` are unmapped. | The supervisor calls `bind_execution(execution_id=<attempt_id>)` before `run_attempt`. A `refused` result before launch maps to `complete(failed)` with class `authorization_refused` or `credential_unavailable`, and is never retried. A `failed` result whose obligations are settled maps to `complete(failed)` with class `worker_failed_verified`. |
| R4 | `recover` moves tasks to `ready` without the retry policy, and with no probe every crash becomes `needs_human`. | (a) A `ready` task that has a prior attempt is dispatched only when `policy.retry_eligible` says so; otherwise the runner moves it to `needs_human` or `failed` with the reason. (b) `session_probe` is backed by `reconcile_attempt`: it reports `gone` only when the reconcile report says the controller is verified dead and the obligations are settled, and `unknown` otherwise. |
| R5 | A timeout is reported as `cancelled`. | The supervisor reads the cancel ledger's reason. `controller/timeout` with termination verified gives `complete(failed)` with class `timeout_verified`. An operator cancel gives `complete(cancelled)`. |
| R6 | `ci` gates have `produced_by: ci`, which is not a step, so every full run would be refused. | Every `produced_by` that is not a step becomes a synthetic **gate task** `gate:<producer>`, with a `completion` edge to `close`, executed by adapter procedure `<producer>`. If the adapter lacks the procedure, the run is refused with `plan_not_executable` (no silent skip). The fake adapter supports `ci`; Claude Code does not. |
| R7 | Collection could run worker-planted git config, and the store is writable by the same uid. | Collection uses a **fresh temporary git dir** for each collection, with `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `HOME=<empty tmp>`, and plumbing only: `hash-object -w --no-filters` per regular file, links stored as link blobs, `mktree`, `commit-tree`. No `add` and no attributes are involved. The objects are then fetched into `repo.git` with the hardened flags. **§5 and the docs state the same-uid exposure:** a host worker can write `repo.git` and the store, approvals included. This is the trusted-development assumption; WF-008B removes it. |
| R8 | `record-review` needs `--context` and is a second command; a parse failure exits 1. | The **runner** runs `record-review` itself, as trusted plugin code. It runs in a runner-owned scratch checkout of the verify input commit, with `--context <review session id>`. Any non-zero exit makes the run `incomplete`. The record is overlaid into the verify input (R11). Snapshot commit subjects are Conventional Commits, for example `chore(run): <task> attempt <n> [wf-run <run_id>]`. |
| R9 | `fnmatch` misses real overlaps. | Two globs overlap unless their literal prefixes, up to the first glob metacharacter and compared by path segments, are provably disjoint. This is conservative. |
| R10 | The 8 MiB head cap can drop the terminal event. | **A4:** WF-008A output capture keeps the head and the tail (4 MiB + 4 MiB with a truncation marker line), on both backends. Decoding reads the tail. |
| R11 | The store is placed in `<common-dir>/wellforge/run-state` of `req.repo`, and `record_fact` needs an open run and a closed set of kinds. | `RunRequest.repo` is always `<state>/repo.git`, so the store lives at `repo.git/wellforge/run-state`. T1 adds `node_journal` (append-only, not tied to a run) for submit refusals, ownership and node events, plus the new fact kinds (`attempt_summary`, `cancel_requested`, `termination_verified`, `reconciled`, `delivery`, `approval`, `refusal`). Evidence for gate attempts travels in an **ephemeral input commit** (run head plus `.forge/runs/<records>`, built by plumbing). It is used only as attempt input and never becomes the run head. Harness attempts get no overlay. Remediation findings travel in the prompt. |
| R12 | `preauthorized` bypasses the approver role; `high` risk does not exist; an early cancel can be lost. | A non-empty `preauthorized` requires the `approver` role. `declared_risk` is limited to `low`, `standard` or `critical`. The supervisor re-checks `cancel_requested` right after the controller spawns, and again before `run_attempt` returns control. |
| R13 | `claude auth login` with a config dir stores the credential in the macOS Keychain. | AC-12.1 means **WellForge** never reads the Keychain. The CLI's own credential store, holding an entry the operator provisioned for the runner's config dir through the official flow, is the official mechanism; that is D6. A locked Keychain makes the CLI fail, and readiness reports that as `credential_unavailable`. |
| R14 | Host workers have a fixed `PATH` (`/usr/local/bin:/usr/bin:/bin`), so mise toolchains are invisible. | This is unchanged; `PATH` stays on the denylist. Gate readiness reports the missing tools, as prepare exit 4, giving `incomplete`. The scenario fixtures use checks that are available on that PATH. This is recorded as a deployment limitation; toolchain provisioning belongs to WF-008B. |

**WF-008A amendments, final list:**
- **A1:** the `runner` session.
- **A2:** `harness_config_dir`, host only.
- **A3:** `lease_s`.
- **A4:** head and tail output retention.

None of them widens a refusal, and each comes with tests.

**Policy amendment A5 (operator-approved 2026-12-11, "option A"; not a WF-008A amendment):** `scripts/forgesched/request.py` is the one authorized read-only consumer of a compiled plan under WF-006 US-6 (see the amendment note in `specs/20261205-workflow-as-code/spec.md`). The `workflow-compat.test.py` run-time guard allows exactly that path and re-checks on every run that it never writes a plan or reaches the plan writer; every other consumer stays flagged. Plan validation (schema, `plan_sha256`, immutable plan identity) stays in the store's `create_run`, and the run stays bound to the plan hash and to the authorization digest.
