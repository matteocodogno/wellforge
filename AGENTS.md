# WellForge

Reproducible, upgradeable AI-assisted project setup: a Claude Code plugin
(`wellforge-plugin/`), a Copier monorepo template (`copier.yml` + `templates/`) and reusable
CI quality gates (`.github/workflows/` + `gates/`). What it does and why:
`docs/FEATURES.md`; roadmap and per-phase history: `docs/plans/PLAN.md`.

## Commands

- **Verify everything:** `mise run check` (`scripts/check-all.sh`) — every self-test, one exit
  code. `mise run check -- --quick` skips scaffold work. Red means no tag, in any series.
- **One suite:** `bash wellforge-plugin/hooks/scripts/tests/<hook>.test.sh`,
  `python3 wellforge-plugin/scripts/tests/<name>.test.py`, `python3 scripts/tests/<name>.test.py`.
- **Durable run state (WF-007):** `python3 wellforge-plugin/scripts/forge-run.py <verb>` (`doctor`,
  `info`, `run`, `task`, `event`, `effect`, `fact`, `recover`, `resolve`, `export`, `import`,
  `replay`; `--help` per verb) over the `forgerun` package. Suites:
  `wellforge-plugin/scripts/tests/forgerun-*.test.py` plus `scripts/tests/forgerun-install.test.py`
  (generated layout) and `scripts/tests/forgerun-adr.test.py` (the four ADRs pinned to their topics
  and to `errors.py`). They need a Python whose linked SQLite is >= 3.51.3 (the mise-pinned
  `.venv` linked 3.54.1 when measured; `check-all.sh` falls back to a uv-managed 3.13).
- **Worker isolation (WF-008):** `python3 wellforge-plugin/scripts/forge-worker.py <cmd>` (`check`, `doctor`, `run`, `cleanup`,
  `cancel`, `reconcile`, `inspect`, `runtime register|retire|cleanup`, `image verify`, `node provision|reprovision`; `--help` per command) over the `forgeworker` package, standard library only (any Python >= 3.9; the
  store it talks to needs the SQLite rule above). Suites: `wellforge-plugin/scripts/tests/forgeworker-*.test.py`
  (fake Engine API server, real git, real processes), `scripts/tests/forgeworker-adr.test.py` (the WF-008 ADRs and the docs'
  limitation statements pinned), and the real-daemon suite `forgeworker-docker.test.py`, which `check-all.sh` runs only with
  `WF_DOCKER_SOCKET` set (otherwise reported SKIPPED, never a pass; CI runs it on Linux rootful (Docker 28.0.4) and rootless (Docker 29.10.1), both 193/0 in run 48285329759; macOS per
  release: `docs/WORKER-ISOLATION-MACOS-CHECKLIST.md`). Docker Desktop is development-only; Docker-in-Docker runs are stand-ins, not CI.
- **Prompt evals (paid):** `mise run check -- --with-evals` (full, records `LAST-RUN`), or only
  what changed: `mise run check -- --eval-case '<glob>' --eval-runs 1`.
- **Scaffold from the working tree:** `uvx copier copy --defaults --trust --vcs-ref HEAD .
  <dir> --data preset=<spring-kotlin-react|hono-react|rust-axum|python-django|go-service|pulumi-gcp-ts>` (always the ROOT
  `copier.yml`, never `templates/<preset>/`).
- **After any change under `wellforge-plugin/`:** regenerate the Codex package —
  `uv run --with pyyaml python adapters/codex/generate.py --package wellforge-codex-plugin
  --marketplace .agents/plugins/marketplace.json`. CI diffs it against a fresh run.
- **After editing a harness capability declaration** (`adapters/contract/declarations/`), or a
  README line one quotes: `python3 scripts/harness-contract.py sync` (relocates references,
  re-renders `docs/HARNESS-CAPABILITIES.md` and the README capability blocks); `matrix --check`
  and `validate` are the CI forms.
- **After editing a workflow definition, the catalogue, `GATE_CONDITIONS`, or
  `adapters/runtime/wellforge_harness/schema.py`:** `python3 scripts/workflow-sync.py sync`
  (regenerates `schema_subset.py`, the compiled plans, goldens and prose blocks); `check` is the CI form.
- **Release:** `mise run release:<plugin|template|cli> -- <patch|minor|major>` or
  `mise run release:gates` (the next N) — plan; add `--execute`, then `--push`. Never by hand.
  `main` is protected (PR only): `--prepare` on `release/<tag>` → PR → `--publish --sha <merged>`
  (tag only) — `docs/RELEASING.md`, "Protected main".
- **Once per clone:** `mise trust && mise install && mise run setup` (pinned Python + pyyaml in
  `.venv`), then `./scripts/setup-git-policy.sh`.

## Versions

- Latest tags: `v1.1.2` (template series, PEP440 — what copier resolves), `gates-v23` (gate
  workflow pin series), `plugin-v2.84.1` (plugin series) and `cli-v1.5.2` (the `wellforge`
  CLI + its Homebrew formula) — four series, the last three invisible to copier by design;
  plugin `2.84.1`, CLI `1.5.2`. This is the one line that states current versions:
  `check-docs.py` asserts it against `plugin.json`, `scripts/wellforge` and the Formula, and
  `release-cli.sh` rewrites it. Every other version in the docs is history.
- The four series move independently and never share a commit's tag. Read
  `docs/VERSIONING.md` before any release. The plugin version lives in `plugin.json`,
  `marketplace.json` (`version` and `source.ref`) and the line above; `check-docs.py` fails CI
  if they disagree. A tag whose CI is red is deleted and re-cut, never left.
- Template releases: repo-wide `vX.Y.Z`, presets in lockstep, `template_version` default bumped
  in the release commit; project-side notes in `docs/TEMPLATE-MIGRATIONS.md` (plugin:
  `wellforge-plugin/PLUGIN-MIGRATIONS.md`), written in the same commit as the change.
- A `vX.Y.Z` release does not bump `gates_ref` in existing projects (recorded answer +
  `--skip-answered`); `/wellforge:upgrade` does that as an explicit, raise-only step.

## Gotchas

- Reusable gate workflows must stay in `.github/workflows/`: GitHub resolves `workflow_call`
  from nowhere else.
- `wellforge-codex-plugin/` is generated — never edit it by hand.
- `forge-run.py` / `forgerun` refuse (`sqlite_unsupported`, exit 3) a Python whose **linked** SQLite
  (`sqlite3.sqlite_version`, not the `sqlite3` executable) is older than 3.51.3 — the WAL-reset
  corruption fix. The macOS system Python (3.51.0), Homebrew's here (3.51.1) and distro Pythons
  (Debian `python:*-slim` 3.46.1) are refused; mise/uv-managed 3.12–3.14 link 3.54.1. WAL and
  `synchronous=FULL` are never relaxed to fit; run the suites on the `.venv` or `uv run --managed-python`.
  Only `forge-run`/`forgerun` have this prerequisite; every other script is unaffected. The store lives
  at `<git-common-dir>/wellforge/run-state/runstate.sqlite3`, is never committed, and is not tamper-proof.
- `wellforge-plugin/scripts/schema_subset.py` and `wellforge-plugin/config/workflows/compiled/` are
  generated — never edit them by hand (`python3 scripts/workflow-sync.py sync`).
- No copy-time-injected answers (dates, ports) in templates: copier does not persist
  `when: false` answers, so every later `copier update` would conflict.
- Quality thresholds live in the gate workflows' `env` blocks and change only by PR to
  `gates/` / `.github/workflows/`; templates call the gates pinned to `gates-v*`.
- Gates are referenced, never copied — except the eval rubric: the plugin ships a
  byte-identical mirror (`wellforge-plugin/config/eval-rubric.yml`) because a scaffold has no
  `gates/`. Change `gates/configs/eval-rubric.yml`, then `cp` it across in the same commit;
  CI's `rubric-sync` job fails otherwise.
- This repo does **not** version `.forge/runs/` — a deliberate deviation from the default the
  templates ship (there the traces are the audit trail). Don't "fix" it.
- The plugin's `pre-bash-guard` matches command TEXT: a command, commit message or script whose
  text names a secret file (the dotenv family, keys, `secrets.yml`) is blocked even when it only
  greps for the name. Put such text in a file and pass the path (`git commit -F`, `python3 x.py`).
- `CI is green` is a claim to check, not assume: the advisory `formula` job and the `cli` job
  do not block a branch push, and once stayed red for four pushes unnoticed. `gh run list`.
- This repo has no `CLAUDE.md`: Claude Code (≥ 2.1.277) and Codex read this file. Generated
  projects still ship a one-line `CLAUDE.md` importing `AGENTS.md` (template contract).
- English only. MIT licensed (`LICENSE`); "internal" only ever described the audience.

## Where the rules live

The plugin's process rules each have ONE authority — a skill. Commands and agents delegate to
it; change the rule there, never restate it elsewhere:

| Rule | Authority |
|---|---|
| spec → plan → tasks, status lifecycle, drift | `spec-driven` skill |
| tiers, convergence caps, security floor | `rigor-tiers` skill |
| parallel batches, shared-state preflight, env carry-in | `worktree-isolation` skill |
| one self-review pass before handover | `self-critique` skill |
| test-first in `frontend-dev` / `backend-dev` | `tdd` skill |
| deep interview, decision ledger | `grilling` skill |
| what agents decided for the user (`DECISIONS:` → `decisions.md`) | `spec-driven` skill — enforced by `subagent-decisions-guard.sh` |
| project glossary (main loop writes it) | `domain-modeling` skill |
| linear history + Conventional Commits | `git-policy` skill — enforced by hooks, CI and branch protection |
| gate catalogue and thresholds | `quality-gates` skill |
| template contract | `templates/_shared/CONTRACT.md` |
| done gate conditions | `forge-state.py --explain-gate` |
| tier pipelines | `wellforge-plugin/config/workflows/` (`workflow/0.1`); execution-ready form `compiled/<tier>.plan.json` (`workflow-plan/0.1`) |

Mechanical rules belong in a hook or a check, not in prose: if a line here keeps being missed,
move it into `post-spec-guard.sh`, `stop-verify.sh` or `scripts/check-all.sh`.

## Open work

- Codex adapter live-session pass (`adapters/codex/SMOKE-TEST.md`).
- WF-005B: Claude Code runtime adapter (`adapters/runtime/`), tested by recorded-session replay against the runtime conformance suite, plus an optional, budget-limited live smoke test. WF-005C: Codex runtime adapter. Both must pass the same suite and reach `complete: true` (not only `ok`: every supported capability needs a passing behaviour case); the harness contract stays `0.x` and is declared `1.0` only after both do (`adapters/contract/CONTRACT.md`, `docs/plans/PLAN.md` Phase 53). Named, not built: the policy engine (`adapters/runtime/README.md`, Boundaries); persistence and recovery were built by WF-007 (`docs/plans/PLAN.md` Phase 55) and the scheduler that drives them by WF-009 (Phase 58). WF-005C also owns the Codex execution adapter (contract 0.2 records Codex execution as `unknown`).
- WF-009: built (`specs/20261211-headless-runner`; `docs/plans/PLAN.md` Phase 58): `forge-sched.py` runner and minimal scheduler, trusted automated execution on a `trusted_development` node only. Left to others: WF-008B (service identity, boot, image/runtime provisioning for container attempts from the CLI, credential renewal), WF-008C (egress), WF-010 (policy engine, protected evidence provenance), WF-011 (attestation), WF-005C (Codex execution adapter). Moving `implement`, `orchestrate`, `eval` or `spike` onto the store still needs its own migration.
- WF-008B: autonomous deployment for WF-008's checks to pass on a real node — service identity, the protected installation and standalone Python, Lima/rootless runtime install and boot autostart, node provisioning (`node.json`, DMI copy), worker-image build/pull with a provenance record, persistent non-interactive Docker socket provisioning for rootless and Lima, boot recovery, real unattended harness authentication; and the mandatory integration blocker B-1 from WF-009, the compiled-plan double read in `forgesched/request.py`, fixed by one validated plan snapshot (`docs/plans/PLAN.md`, WF-008B). WF-008C: controlled egress; until it lands a cloud-connected harness cannot be run isolated (`docs/plans/PLAN.md` Phase 56). Both are prerequisites for protected autonomous cloud execution; the WF-009 runner is not that.
- WF-010: stricter security enforcement and the unmodelled check modes — gaps G1–G7 (spike runs no SAST/coverage/mutation; build at mvp; SAST of all severities at mvp; no test-pass check; no smoke-test check; spike→mvp promote has no security step; build at production), the spike→mvp promote security gap, a recorded security FAIL blocking the mvp done gate (K7 option B), and any relaxation of a workflow security check such as the CVE audit (`docs/plans/PLAN.md` Phase 54). Requirement from WF-024: protected evidence provenance, so gate-owned verification records cannot be written by the implementing worker (`docs/adr/20261210-native-profile-and-risk-v2.md`, trust boundary). Mandatory follow-up from 2.84.1: the Codex preflight cannot see a session's launch flags (`--disable hooks|plugins`, `--ignore-user-config`, `-c` overrides) or other effective runtime configuration, so its unattended ALLOW is limited to the verified launch configuration (`adapters/codex/README.md`, "Supported unattended launch"); WF-010 defines the launcher contract (the launch flags handed to the preflight, which `codex app-server` honours) before any broader unattended claim.
- WF-011: diagnostic evaluations that run before every task is checked and never feed the done gate; evidence invalidation when the code revision changes (the schema can express it, no engine exists). Requirement from WF-024: independent attestation of verification results by a verifier the worker does not control, before untrusted autonomous runs may rely on them.
- WF-024 accepted debt (deferred; `docs/adr/20261210-native-profile-and-risk-v2.md`, "Accepted debt"): native token overhead, risk false positives, full-profile close-commit reporting, telemetry/cost accounting, pre-consumption budget enforcement.
- WF-003 follow-ups, not yet filed: template findings F1–F2 and F4–F5, plugin finding F3, gate findings F6–F7 (`docs/pilot/EVIDENCE.md`, "Findings and follow-ups").

## Architecture decisions

- [20260920] Keep full, trigger-phrase-rich descriptions on the five stack skills — shrinking a description to a one-liner deletes exactly the text routing depends on, because the body isn't read until after selection; mis-routing is now measured by the `route-*` prompt evals (run them before shortening one): hono-ts-backend, kotlin-springboot, react-ts-vite, pulumi-gcp-ts, mise keep their full trigger phrases + disambiguation clauses, ratcheted by `wellforge-plugin/config/budget.yml` (see docs/adr/20260920-keep-full-stack-skill-descriptions.md)
- [20260920] Per-worktree database isolation, derived from checkout path — two actors deriving the same name for what each believes is a private resource (a shared convention, not a unique identity) collide silently until the resource itself disagrees with one of them: every preset with a database (spring-kotlin-react, hono-react, rust-axum, python-django, go-service) derives `WF_DB_NAME`/port/compose project from `sha256(checkout path)`, never a basename or timestamp, primary tree exempted, backed by a `mise run db:guard` task (see docs/adr/20260920-per-worktree-databases.md)
- [20261202] Guard that cannot read its input must not report "nothing to check" — "could not read" and "nothing to check" are distinct outcomes, decided by session mode: interactive → ask, unattended or Codex → deny, never a silent allow; the same fold recurs on write-side reads, wrappers that skip before the guard runs, and done gates whose verifier is absent: parser chain jq → python3 -I, override only via WELLFORGE_ALLOW_DEGRADED=1 (see docs/adr/20261202-guard-degraded-mode.md)
- [20261203] Evidence a claim relies on must survive its source — a record that outlives its source is either a whole copy (personal data, paths and all) or a pointer to something that expires; copy only the allowlisted fields into docs/pilot/, keep raw logs in audit-logs/ and never commit them (see docs/adr/20261203-pilot-evidence-in-repo.md)
- [20261203] A reference that a document cannot resolve is a fault waiting for release day — any path, command, flag, job or anchor named in a checklist or skill must be resolved by a check, not by a reader; `scripts/tests/releasing-doc.test.py` pins docs/RELEASING.md to the code (see docs/adr/20261203-release-checklist-pinned-by-test.md)
- [20261203] A running total is not an increment — a cumulative field (`total_cost_usd` on `--resume`) is read as the session's final value and never summed across invocations; per-invocation fields (`duration_ms`, `num_turns`) are summed (see docs/adr/20261203-headless-session-cost-accounting.md)
- [20261203] A "cannot happen" claim needs the enforcement in the repo it describes — a red check that no required-status rule reads blocks nothing, so the pilot's `main` carries the connections-skill branch policy and its required check names must equal produced job names (see docs/adr/20261203-pilot-branch-policy.md)
- [20261203] A check that reads a status a setting has already rewritten sees the rewritten value — `continue-on-error` made a failed `formula` job reach `release-guard` as `success` (run 47167993493), so the guard now reads the job's own `completed` output (see docs/adr/20261203-guard-reads-formula-completion-output.md)
- [20261204] A contract's first implementation must not become its definition — the harness contract is JSON Schema + JSON declarations + CONTRACT.md with Python as one binding, versioned 0.x until two real runtime adapters pass the suite; never type the contract in one language's classes or declare 1.0 early (see docs/adr/20261204-harness-capability-contract.md)
- [20261204] A capability claim with no pointer to its basis looks the same as an unchecked one — every level carries a quote-checked file reference, `verified` needs dated evidence, host docs back only `declared`, `unknown` names what would settle it; never a bare boolean `supported` (see docs/adr/20261204-capability-claims-need-evidence.md)
- [20261204] One boolean asked to answer two questions — a record produced by something that ran reports process outcome only; work correctness is an evaluation outcome; no `success`, `passed` or `verdict` field on the runtime `Result` (`additionalProperties: false`) (see docs/adr/20261204-runtime-reports-process-not-task-success.md)
- [20261204] An observer reports only what it observed, once — ends are adapter-sourced `session_ended` with a structured reason, never a fabricated harness event or a success; the first terminal wins and anything read after it is one `protocol_violation` placed before it (see docs/adr/20261204-adapter-observed-terminal-events.md)
- [20261204] A checker that skips a keyword it does not know reports "valid" for what it did not check — the contract's in-house schema validator pins its keyword set with a test; a new schema keyword means a `SUPPORTED_KEYWORDS` entry with positive and negative cases (see docs/adr/20261204-contract-schema-subset-validator.md)
- [20261204] An operation that returns a handle must not return before the state it names exists — the 0.x runtime is synchronous: `start()`/`resume()` return after session creation, one event iterator per execution, cancel between iterations; no asyncio or callbacks in 0.x (see docs/adr/20261204-runtime-interface-synchronous-iterator.md)
- [20261204] A flag that names a remedy is read as an instruction — `retryable` means the same call may succeed after a state transition, adapters never retry, and runtime `cancel()` acts only on an existing execution while queued-task cancellation belongs to a scheduler (see docs/adr/20261204-retryable-means-after-a-state-transition.md)
- [20261204] A summary with only good and bad forces the unchecked into one of them — conformance has a third outcome, `not_exercised`, never counted or printed as a pass; `ok` means no case failed and is never "verified", which only a human edit carrying evidence changes (see docs/adr/20261204-conformance-not-exercised-outcome.md)
- [20261205] A rule kept where its meaning lives only in a reader's head goes unchecked — pipeline tiers are closed JSON under `config/workflows/`, every value is referenced from its canonical source never restated, and `workflow.py validate` must pass before anything is trusted: no YAML implicit typing, no unknown keys (see docs/adr/20261205-workflow-definitions-as-data.md)
- [20261205] A derived artifact that looks authoritative gets trusted for a check it never ran — a scheduler consumes only `compiled/<tier>.plan.json`, compiled from fully validated definitions (exit 3 refuses, never a partial plan), never the definition, Markdown rendering or prose; WF-006 adds no run-time reader (see docs/adr/20261205-compiled-execution-plan.md)
- [20261205] Two copies of one rule drift with no record of where they came from — the plugin's `schema_subset.py` is generated from the runtime validator with its source hash; edit the source and run `python3 scripts/workflow-sync.py sync`, never the copy, never a second checker (see docs/adr/20261205-generated-schema-subset-copy.md)
- [20261205] One field answering "what happened" and "may it stop the pipeline" merges absent with passed — a verification records `pass|fail|blocked|absent` and a per-tier policy (`blocking|advisory|ignored|unmodelled`); absence from a blocking list is `unmodelled` with a gap id, never advisory (see docs/adr/20261205-verification-outcome-vs-policy.md)
- [20261205] A verdict about code is trusted for code it did not judge — every consumed verdict names its revision, parallel QE and security verdicts share one `REV`, and invalidation is declared in the schema but not executed (see docs/adr/20261205-evidence-names-its-revision.md)
- [20261205] A safety control whose scope lives in prose gets demoted by a wording edit — the secret scan is the only floor; the CVE audit is a workflow check recorded in `catalogue.json` with `blocking_from`, and `mode-below-rule` refuses any relaxation; a relaxation is a WF-010 decision, and the validator's trusted invariant (`secret-scan` floor, `cve-audit` blocking from spike) rejects removing either even when catalogue and definitions are edited together (amended 2026-12-05, round 5; see docs/adr/20261205-check-catalogue-floor-vs-workflow-checks.md)
- [20261205] An official eval must not wait on the task that only its own PASS can complete — the official eval requires every engineering task checked, excluding the single canonical closing task (identified structurally by forge-state; a missing, duplicate or ambiguous one exempts nothing), while the done gate still requires every task; diagnostic evals are not implemented in WF-006 and must not reuse the official file; the closing task's canonical format (`refs: all ACs`, `touch:` only `specs/<id>-<slug>/*`) is stated in `/wellforge:tasks` and anything else exempts nothing (amended 2026-12-05, round 5; see docs/adr/20261205-official-eval-precondition.md)
- [20261205] A privilege named in one runtime's vocabulary is read as true in every runtime — stage privileges are abstract `read|search|write|execute|web` derived from agent frontmatter through one mapping table, and the validator rejects any tool, harness or provider name in definitions (see docs/adr/20261205-workflow-capability-vocabulary.md)
- [20261206] State located by the caller's position, or silently replaced when unreachable, splits one history into two — run state is one stdlib SQLite store in a private `run-state/` directory (0700) under the canonical git common directory (`<git-common-dir>/wellforge/run-state/`, amended 2026-12-06: `wellforge/` is shared with the stop hook), shared by worktrees, never committed; inaccessible, corrupted, newer-schema or SQLite < 3.51.3 (WAL-reset fix) fail explicitly with no fallback, and git-versioned files are derived exports (see docs/adr/20261206-run-state-store-sqlite.md)
- [20261206] An expired lease is a question, not a permission — leases are renewable and fenced (holder, token and expiry checked in the mutation's own transaction; expired leases never renewed); expiry moves the task to recovery_required and only reconciliation makes it ready (`recover`, or a person's explicit resolve from needs_human naming the open attempt and every effect; from recovery_required a person can only end it, administratively, leaving attempts and effects unresolved and recorded; a task is made ready only while its run is open, and a waiting run is closed administratively only over terminal, never-started (abandoned) or ready tasks, never as completed); fencing protects store operations only (see docs/adr/20261206-leases-with-fencing-tokens.md)
- [20261206] One hashed key asked to deduplicate events, requests and effects merges distinct things — runtime events keep (execution_id, seq), requests carry request_id + payload fingerprint (same id, different payload = conflict), external effects carry an effect_id with intent persisted before the effect; unverifiable → needs_human, no exactly-once claim (see docs/adr/20261206-three-idempotency-mechanisms.md)
- [20261206] A record that gains a fact its source never held is a forgery, however well meant — historical v1–v3 traces are imported read-only with provenance and original bytes, nothing missing is reconstructed, exports are derived and regenerable, and an open run is never exported as finished (see docs/adr/20261206-history-imported-not-reconstructed.md)
- [20261207] A component that performs an effect also describes it, and the next gate trusts the description — the backend, not the adapter, owns launch: an adapter yields a `LaunchSpec` (validated data, never a Docker option, credential or mount), a handle the library did not issue is `ownership_mismatch`, the controller runs one attempt per dedicated process, and the "adapter never launches" test is a tripwire, not prevention (see docs/adr/20261207-execution-backend-abstraction.md)
- [20261207] Isolation claimed by the party it constrains is decorative — two backends and node profiles from `node.json`, never from a request: `container` fails closed (no fallback to `host`), a U cell in the guarantee matrix is refused before any daemon request, the worker profile is verified from inside the container, images are verified and never built, Docker Desktop is development-only (see docs/adr/20261207-container-backend-profile.md)
- [20261207] An absent report is read as an absent effect — every mutating Docker request is journaled `may_execute` before its first byte under a per-attempt `ops.lock` and refused after the seal; the worker's `reconcile_attempt` is the only sealer for attempts with obligations, leases are re-read, an active lease is taken over only explicitly, and no timeout is a conclusive negative (see docs/adr/20261207-external-operation-fencing.md)
- [20261207] A cleanup that is "probably done" leaks a credential-holding resource — managed resources are obligations, not effects: a state machine with `unused`, `quarantined`, `retired`, released only on verified state, never by a person or a timer; development-only v2 databases from before round 2 are refused, never silently upgraded (see docs/adr/20261207-managed-resource-obligations.md)
- [20261207] A checkout the worker can write to is a path into the host — isolated workers get a private run-owned volume provisioned from one authorized commit, output returns by a bytes-only helper through the client tar policy and a quarantine seeded from the source, and an accepted ref is checked out only with a hardened git environment (see docs/adr/20261207-private-checkout-workspace.md)
- [20261207] A credential in an ambient place reaches code that was never meant to see it — grants are named by the trusted caller, resolved from `env`/`fd` only, recorded as exposures before delivery and written once to the image bootstrap's stdin inside the fence's hold; WF-008 revokes nothing and redaction is best effort (see docs/adr/20261207-credential-delivery-and-resolver.md)
- [20261207] A deployment claim without a verifying check is a hope — WF-008 checks and fails closed while WF-008B provisions: the protected installation, node identity, runtime and worker images; macOS is first-class through Lima, rootful Linux is accepted only on a dedicated host, and unverified items are named, not assumed (see docs/adr/20261207-reference-deployment.md)
- [20261209] A safety rule enforced in the code path its author wrote is bypassed by every other writer — obligation gates and lifecycle are SQLite triggers with per-transaction schema revalidation, holding against the released v1 client, REPLACE and UPSERT; the store is not tamper-proof against its own administrator (see docs/adr/20261209-obligation-gates-in-sqlite.md)
- [20261209] Evidence supplied by whoever benefits from it is forgeable — obligation state changes only through a registered in-process inspector whose findings the store maps to states and revalidates at commit; no API takes a caller-supplied outcome (see docs/adr/20261209-inspector-callback-verification.md)
- [20261209] A wait window read as proof that an in-flight request cannot happen — uncertainty about a create ends by nonce adoption, a same-name tombstone, removal by id or a barrier (a reboot, or a dead controller plus the epoch canary seen exiting 255), never by elapsed time or graceful-stop exit codes (see docs/adr/20261209-tombstone-quiescence-and-barriers.md)
- [20261209] Unavailability read as decommissioning — a lost runtime is retired only on classified, audited evidence; `attested_loss` is refused while the daemon answers with the same identity, and retirement discharges the release obligation without authorizing a new attempt or declaring anything removed (see docs/adr/20261209-runtime-retirement.md)
- [20261209] An identity that can be copied with the thing it names authorizes the copy — a node is bound by layers (state file, host, OS, VM, daemon, sentinel), the boot session is a barrier input (`kern.bootsessionuuid` only), reprovisioning never transfers attempts, and block-level clones are stated as undetected (see docs/adr/20261209-node-identity-layers.md)
- [20261209] A privilege granted because the asker says it is allowed — on autonomous nodes the profile comes from `node.json`, a registered verifier is necessary not sufficient, grants are accepted only under enforced `none`/`run-local`, `unrestricted` is refused, and so a cloud-connected harness is unavailable until WF-008C (see docs/adr/20261209-autonomous-capability-gate.md)
- [20261209] Self-verification presented as proof — the protected standalone interpreter launched by its service definition is the root of trust; the stdlib first stage and the static, never-executing closure checks are misconfiguration detection only, rooted in a WF-008B install that does not exist yet (see docs/adr/20261209-protected-standalone-python.md)
- [20261209] A trust decision about a path instead of the connection — the Docker endpoint is verified on the connection used (socket chain, identity across connect, kernel peer credentials against a recorded allowlist); a rootful `root:docker` 0660 socket is accepted only for a recorded trusted group whose every member is in the recorded TCB (Docker group membership is root-equivalent), and persistent socket provisioning for rootless and Lima is WF-008B's (see docs/adr/20261209-docker-endpoint-verification.md)
- [20261211] A proxy variable or a firewall rule in the worker's reach presented as an egress boundary — controlled-egress gives the worker a loopback-only pod; a trusted forwarder hands bytes over a private Unix socket to a per-run CONNECT relay (exact FQDN, 443, SNI bound, resolve once, global addresses only) on a separate verified enforcement image with a hard lifetime; `allowlist` stays refused; domain fronting and data sent to an allowed host are residuals (see docs/adr/20261211-controlled-egress-relay.md)
- [20261210] A verdict trusted because nothing important seemed to change — evidence is reused only when the sha resolves, policy and environment match and every path changed since is a declared non-input of that kind; only full-scope evidence closes a feature and a newer FAIL always wins (see docs/adr/20261210-revision-bound-evidence.md)
- [20261210] Standardize the guarantees, not the way coding agents work — a cheaper profile is safe only when the gate, not the agent, decides: native work is refused at critical risk before code, risk is recomputed from the actual diff's paths and changed lines, one independent review binds to the delivered revision, and every mandatory check is run or reused by the gate itself (an agent-written PASS satisfies nothing; blocked is never a pass) (see docs/adr/20261210-native-profile-and-risk-v2.md)
- [20261211] A privilege made available by widening the session that was refused — the headless runner is a new `runner` session, allowed only attended on a `trusted_development` node under the operator's uid (`scheduler` stays refused); the harness config dir is typed, checked `LaunchSpec.harness_config` (host only), never an `env` argv wrapper that bypasses the denylist; the gateway authenticates the kernel peer uid with 0700/0600 modes and a closed command set, but any process of that uid, host workers included, can reach it and write the store and `repo.git` (WF-008B removes this); on macOS host termination is unverifiable, so host attempts end in `needs_human`. Trusted automated execution, not protected autonomous operation (see docs/adr/20261211-trusted-runner-session.md)
- [20261211] A trusted tool run over an untrusted directory executes the configuration it carries — the runner never runs git with the worker's `.git` or work tree: each delivery is built by plumbing (`hash-object --no-filters`, `mktree`, `commit-tree`) in a fresh temporary git dir with an environment built from nothing; container results arrive as bundle plus ledger-checked patch; gate evidence travels in an ephemeral, never-published input overlay; a review's delivery is discarded (see docs/adr/20261211-runner-delivery-snapshot.md)
- [20261211] A deployment that trusts what it is deploying — a node is installed from a deterministic bundle whose digest must equal CI's for the same commit, verified with system binaries before its own interpreter runs; the macOS System Keychain bootstrap (one hand-off, no root broker, no plaintext fallback) is the reference only after the real-host D2 proof, else a root-only file keychain; Linux uses systemd encrypted credentials; refusals exit 0 and transients 75 so nothing restart-storms; the same-uid runtime is a stated TCB residual, and restart-when-idle/upgrade wait for WF-009's drain; amended 2026-12-12: Linux is the autonomous target, native macOS autonomous deployment deferred (its identity acceptance failed), Linux runtime identity verified from kernel credentials (see docs/adr/20261211-node-deployment-and-credential-bootstrap.md)
- [20270101] A normative file takes its reach from where it sits and who reads it first, so a contract placed in a shipped folder or a sibling's folder, or one a runtime can import, is decided by its location — the trust-boundary contract is language-neutral JSON plus CONTRACT.md under `adapters/trust/`, separate from its Python binding and from the harness contract, and outside `wellforge-plugin/` and `adapters/contract/declarations/` in S0 (see docs/adr/20270101-trust-boundary-contract.md)
- [20270101] A rule read from a place its governed party can write is that party's own rule, and a missing or mismatched rule must not mean allow — one trusted policy file in the installed plugin root with a sha256 manifest beside it; repository policy, authorizations and profiles are reported, never read; operator vs project config is decided by location and ownership; the manifest detects corruption and accidental edits only, not a writer of the install (see docs/adr/20270101-trust-policy-source-and-integrity.md)
- [20270101] A trust class read from a label, path, producer string or wrapper is the party's own claim about itself — classes come only from the origin of the bytes through the closed vocabulary, derived artifacts take the minimum of their inputs (a trusted template filled with untrusted text is untrusted), and the classifier has no label, path or producer input; gate records stay `claim` until WF-010/WF-011 evidence (see docs/adr/20270101-trust-lattice-no-promotion.md)

<!-- groma:start -->
## Groma

This project uses Groma. Before you scan, inspect, or curate architecture, or change files for a Backlog task, run `groma agent-instructions` and read the guide it names for that job. When it reports a first scan, ask the user whether they want you to curate the architecture. Do not edit Groma-owned architecture files directly.
<!-- groma:end -->
