# AC-12.1 live acceptance on a disposable Linux VM (procedure, NOT yet executed)

Status: **executed 2026-12-12 (second window, candidate a10d5fb); outcome in §10.** Original preamble, kept for the record: Creating the VM, the operator login and the live run each wait for:
- explicit operator approval;
- an execution window agreed with WF-008B and WF-008C.

Why this exists: D-AUTH-1 (decisions.md). On macOS the official login lives in the user's Keychain, which WellForge's isolation (empty private HOME) cannot and must not reach. On Linux the CLI keeps the login inside `CLAUDE_CONFIG_DIR`, so the approved D4/D6 design applies unchanged. Nothing in this procedure changes D4/D6, exposes the macOS HOME, reads the Keychain, or adds a token grant.

Placeholders used below:
- `<ws>`: the operator's workspace directory on the Mac;
- `<sha>`: the pinned candidate commit;
- `<cfg>`: the runner's Claude config dir inside the VM.

No local path, username or identifier from the Mac is copied into the VM or into the evidence.

## 1. What it proves, and what it does not

| Proves (Linux host backend, real components) | Does not prove |
|---|---|
| A real **native-profile scheduler-to-model run**:<br>• `forge-sched.py serve` with `submit` through the gateway socket;<br>• prepare gate (real `native-gate.py`);<br>• spec-approval (preauthorized);<br>• **execute** (Claude Code);<br>• **review** (Claude Code);<br>• verify gate;<br>• close.<br>It covers durable WF-007 state, WF-008A host workers, Linux process-group termination verification and reconciliation. | Anything about macOS. There, host attempts still end `needs_human` (plan R2). This run must never be described as a macOS end-to-end result. |
| The AC-12.1 items:<br>• credential readiness under the adapter's exact environment;<br>• launch;<br>• stream decode;<br>• session identity;<br>• usage snapshots;<br>• model and effort as reported;<br>• the deadline;<br>• no secret in argv, SQLite, logs or git. | Real full-profile execution, Codex, protected autonomous deployment (WF-008B), controlled or bounded egress (WF-008C). The envelope is host + `unrestricted`. |

## 2. Resource budget

| Item | Budget |
|---|---|
| VM | Lima 2.3.0, `vmType: vz`, Ubuntu 24.04 arm64. 4 vCPU, 8 GiB RAM, 30 GiB disk. Default vz NAT only (no socket_vmnet, no sudo on the Mac). |
| Wall clock | About 30 min for setup and rehearsal, 15–30 min for the live run, 5 min for cleanup. The VM is deleted the same day. |
| Live Claude attempts | **At most 3.** One native run is exactly **2** attempts (execute and review). The request sets `max_attempts: 1` and `max_remediation: 0`, so the run itself can never exceed 2. The third attempt is the only reserve. It may be used only for a second run, and only if the first run's attempts were refused **before launch** with no ownership uncertainty. |
| Spend | **$0 incremental.** The operator's personal subscription is used through the official login. There is no API key, no paid fallback, and the operator has confirmed that extra usage is off (stop condition S3). `--max-budget-usd` stays in argv as a soft guard. It is post-turn, so it is not a cap. |
| Network (VM egress) | Ubuntu mirrors, github.com (clone of the public candidate), the uv and Python downloads the staging script uses, and the Claude Code installer and Anthropic endpoints. No host services. |

## 3. Isolation, from the WF-008C constraints and the operator's rules

- Own Lima home, `LIMA_HOME=<lima-home>`, and a unique instance name, `<vm>`. Do not touch the default `~/.lima`, the WF-008B or WF-008C instances, or Docker Desktop.
- `mounts: []`. No host HOME, no workspace mount, no forwarded sockets. `ssh.forwardAgent: false`, `containerd: {system: false, user: false}`, and every guest port forward ignored.
- No change to the Mac's firewall, routing, DNS or VPN.
- The envelope has no `controlled-egress` or `egress_profile`. No authz or egress verifier is registered. No WF-008B pin changes.
- Identities inside the VM:
  - `<admin-user>`, the Lima admin user with sudo. It is used **only** for package install and the root-owned staging.
  - `<runner-user>`, a dedicated runner user with no sudo, uid ≠ 0. It owns the state dir, the config dir and the serve process.

## 4. Steps

### 4.1 Create the VM (needs approval A1)
```bash
export LIMA_HOME=<lima-home>; mkdir -m 700 -p "$LIMA_HOME"
cat > "$LIMA_HOME/<vm>.yaml" <<'EOF'
vmType: vz
images: [{location: "https://cloud-images.ubuntu.com/releases/24.04/release/ubuntu-24.04-server-cloudimg-arm64.img", arch: aarch64}]
cpus: 4
memory: 8GiB
disk: 30GiB
mounts: []
containerd: {system: false, user: false}
ssh: {forwardAgent: false}
portForwards: [{guestPortRange: [1, 65535], ignore: true}]
user: {name: <admin-user>}
EOF
limactl create --name <vm> "$LIMA_HOME/<vm>.yaml" && limactl start <vm>
limactl shell <vm> -- sh -c 'mount | grep -Ei "virtiofs|9p|sshfs" || echo NO-HOST-MOUNTS'   # must print NO-HOST-MOUNTS
```
Before creating the VM, check the `user:` key against `limactl create --help` / the Lima 2.3 template docs. If it is unsupported, keep the default Lima user as the admin user. The runner identity is `<runner-user>` either way.

### 4.2 Provision, as `<admin-user>` inside the VM
- Install packages: `sudo apt-get update && sudo apt-get install -y git acl curl ca-certificates`.
- Create the runner user: `sudo useradd -m -s /bin/bash <runner-user>`. Do not add it to sudo or docker.
- Get the candidate: `git clone https://github.com/matteocodogno/wellforge /opt/src/wellforge && git -C /opt/src/wellforge checkout --detach <sha>`. Verify `git rev-parse HEAD` equals `<sha>`.
- Install uv from its official installer, at a pinned version.
- Stage the protected runtime: run `WF_ALLOW_PRIVILEGED_STAGING=1 scripts/stage-wellforge-runtime.sh` from the clone. This gives `/usr/lib/wellforge`, `/usr/lib/wf-node-python` and `/etc/wellforge/product_uuid`, all root-owned. The script refuses root, so `<admin-user>` runs it with its own sudo inside.
- Verify the closure: `scripts/check-interpreter-closure.py` on the staged tree, with `--forbid /opt/src` and `--readiness`. It must print `closure verified` and `forge-worker.py check` must return `ok: true`.
- Install Claude Code for `<runner-user>`, using the official installer at the pinned version the candidate's adapter was built against (2.1.334). Record `claude --version` and `sha256sum` of the resolved binary.
  - The binary is never modified or wrapped.
  - It must sit on the worker's fixed PATH (`/usr/local/bin:/usr/bin:/bin`). If the installer puts it in `~/.local/bin`, `<admin-user>` adds a root-owned symlink `/usr/local/bin/claude` pointing to it, and the realpath is recorded.

### 4.3 Runner state, as `<runner-user>`
```bash
S=$HOME/.wellforge-runner; mkdir -m 700 -p "$S/harness/claude-code" "$S/node"   # <cfg> = $S/harness/claude-code
/usr/lib/wf-node-python/bin/python3.13 -I /usr/lib/wellforge/wellforge-plugin/scripts/forge-worker.py node provision \
  --state-dir "$S/node" --profile trusted_development --service-uid "$(id -u)" --interpreter /usr/lib/wf-node-python/bin/python3.13
# operators.json (600): {"operators": [{"uid": <<runner-user> uid>, "roles": ["operator", "approver"]}]}
# runner.json   (600): schema wellforge-runner/1, node.backends ["host"], verification ["native-gate"],
#                       adapters.claude-code from /usr/lib/wellforge/adapters/runtime, settings.claude = /usr/local/bin/claude,
#                       settings.plugin_dir = /usr/lib/wellforge/wellforge-plugin, settings.config_dir = <cfg>
```

### 4.4 Official login (operator, interactive; needs approval A2)
The operator runs this in a `limactl shell <vm>` session as `<runner-user>`:
```bash
CLAUDE_CONFIG_DIR=$HOME/.wellforge-runner/harness/claude-code claude auth login --claudeai
```
- The operator completes the browser and code step themselves.
- WellForge and the assistant never read, list, copy or print the config dir's contents.
- The only thing the assistant checks is that `<cfg>` and its parent are mode 0700 and owned by `<runner-user>`, using `stat` on the directories only.

### 4.5 Readiness under the adapter's exact environment (no model call)
```bash
F=/usr/lib/wellforge/wellforge-plugin/scripts/forge-sched.py; PY=/usr/lib/wf-node-python/bin/python3.13
$PY -I $F doctor --state "$S"   # adapter readiness = `claude auth status --json` with only PATH, an empty private HOME and <cfg>
```
Doctor must report all of the following:
- `claude-code` ready;
- `authMethod` = `claude.ai` (a subscription login, not an API key);
- the node is `trusted_development`;
- `runner_session` is allowed;
- the interpreter passes;
- SQLite is 3.51.3 or later.

Also confirm that `env` for `<runner-user>` contains no `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN`.

### 4.6 Rehearsal with the fake adapter (no model call, no spend)
- **Target repository.** A fresh `<runner-user>`-owned repo is built from the scenario fixture's `SPEC`: one approved low-risk native feature `specs/0001-demo`, plus `src/.keep` and `docs/.keep`. It deliberately has **no gate stand-in**, so the **real** `native-gate.py` runs prepare and verify.
- **Run.** The same request shape is submitted with `harness.adapter = "fake"` and must close `accepted`.
- **What it checks.** It validates the real native-gate on that repo, the approvals, delivery, Linux termination and reconcile, all before any Claude attempt is spent.
- **If it fails,** stop and report. No product change is authorized here.

### 4.7 The live run (needs approval A3)
```bash
$PY -I $F serve --state "$S" &                 # foreground process of <runner-user>, its own session; logged to a file in $S
$PY -I $F submit --state "$S" request.json      # adapter claude-code, profile native, rigor production, declared_risk low,
#   envelope {backend: host, network_policy: unrestricted}, preauthorized [spec-approval],
#   budgets {max_attempts: 1, max_remediation: 0, attempt_timeout_s: 900, run_wall_s: 3600, cost_ceiling_usd: 1}
#   objective: "Create src/hello.txt containing exactly hi. Change nothing else."
$PY -I $F status --state "$S" <run>             # poll until the run is terminal or needs_human
```
- No retry while ownership is uncertain. The store enforces this: a `termination_unverified`, lost or `needs_human` attempt is never requeued.
- If the run ends `needs_human`, the assistant reports it. It does not resolve or reopen it (AC-4.6).

### 4.8 Evidence, recorded in the run trace and the QE report, never in the transcript
- Run, task and attempt ids and their final states.
- The termination facts: cancel requested, termination verified, reconciled, harness outcome and delivery outcome.
- The session id the launch asked for, compared with the one decoded.
- Usage snapshots per (session, model), and the model and effort as reported, or `unknown`.
- Actual spend, which should be $0, kept separate from the list-price estimate.
- The deadline values.
- `claude --version` and the binary's sha256.
- The secret scan of argv, SQLite and logs.
- Exports go through `forge-sched.py status/list` and the accounting export. No transcript or final text leaves the VM. The verify gate's verdict and the `refs/heads/wf/<run>` sha are recorded.

### 4.9 Cleanup, always, including after a failure
1. `<runner-user>` stops serve with SIGINT and confirms the gateway socket is gone.
2. **Logout:** `<runner-user>` runs `CLAUDE_CONFIG_DIR=<cfg> claude auth logout`. If the operator wants, they also revoke the session from their account settings.
3. On the Mac: `limactl stop <vm> && limactl delete <vm>`, then `rm -rf "$LIMA_HOME"` after listing it.
4. Tell WF-008C that the VM is deleted, so its host-safety refresh sees a clean host.
5. Nothing from the VM is copied to the Mac except the evidence JSON, which has no secrets, no transcript and no local identifiers.

## 5. Stop conditions (stop before the next step, report, never work around)

| # | Condition |
|---|---|
| S1 | A host mount, a forwarded socket or an agent forward is visible in the VM. |
| S2 | The closure check, `forge-worker.py check` or the SQLite floor fails. |
| S3 | Readiness is not `claude.ai`, an API-key variable is present, or the operator cannot confirm that extra usage is disabled on the account. |
| S4 | The rehearsal does not close `accepted`. |
| S5 | Any attempt is `termination_unverified`, lost, or has unknown effects. No further attempt is made. |
| S6 | The live attempt count would exceed 3. |
| S7 | A secret shape is found in argv, the DB, the logs or the evidence. |

## 6. Approvals needed

- **A1**, create the VM. Needs a window agreed with WF-008B and WF-008C.
- **A2**, the operator's interactive login.
- **A3**, the live run.

The operator may give A1–A3 together.

## 7. Window coordination (2026-12-12)

- **WF-008B.** Its provisioning window is active. The next operator-run step starts its own protected Lima instance, followed by batch 2. This run must **not overlap** WF-008B's continuation or batch 2, so that each window's evidence (unified-log queries, process and uid inventories) can be attributed to the right window. The maintainer schedules both windows.
- **Host-side names to avoid.** These are WF-008B's protected install identities:
  - the macOS service accounts and groups and their uids/gids;
  - the `/Library/...WellForge` paths;
  - the `dev.wellforge.*` LaunchDaemon labels;
  - the System Keychain proof item;
  - the `wellforge-node` instance name.
- **How this procedure complies.** It runs `limactl` as the operator, never as root, loads nothing into the launchd system domain, and deletes only `<vm>` by name (never `prune` or `delete --all`).
- **LIMA_HOME choice.** The procedure keeps its own operator-owned `LIMA_HOME` under the workspace, not `~/.lima`. This satisfies both peers: WF-008B asked for an operator-owned home outside its protected one, and WF-008C asked that the default `~/.lima` stay untouched.
- **WF-008C.** No conflict. Its window opens only after WF-008B's has closed, with its own operator's approval, and it waits for the VM-deletion notice.
- **Resulting order (the operators' decision).** WF-008B's window closes, then this run, then WF-008C. Or WF-008C first, then this run. Never concurrently with either.

## 8. Outcome (2026-12-12): live pass not executed, window released

- **Revision.** Product revision 7ca1a88, CI green. It was staged unchanged, and the VM's runtime tree matched it (tests excluded).
- **Readiness.** The operator ran under umask 0002 (Ubuntu's default). The D-UMASK-1 fix worked in the VM:
  - doctor passed on every fresh state dir;
  - prepare attempts launched through WF-008A;
  - no runner-owned entry was ever group- or other-writable;
  - doctor refused the preserved pre-fix rehearsal state with `state_unsafe` (36 paths) and changed nothing.
- **Rehearsals.** All ran with the fake adapter, the real `serve`/gateway/scheduler/supervisor and the real `native-gate.py`. None reached `execute`.

  | # | Result | Cause | Owner |
  |---|---|---|---|
  | 1 | partial | pre-fix `fs_unsafe_path` (D-UMASK-1) | fixed in 7ca1a88 |
  | 2 | serve refused `state_unsafe` | the rehearsal driver wrote its log into the state dir under umask 0002 | driver; correct refusal |
  | 3 | escalated | prepare refused "work predates the prepared base" | fixture, then D-SHALLOW-1 |
  | 4 (dry run) | not-ready | the stack-less fixture could not run the production-tier mandatory checks | acceptance procedure |
  | 5 | submit refused `base_invalid`, no run | the source repo was built under umask 0002 (group-writable dirs) | fixture; see TD-SRC-PERM |
  | 6 | partial, not launched | WF-008A `workspace_secret_file`: a committed `.npmrc` | fixture; see TD-WS-PREFLIGHT |
  | 7 | escalated | prepare refused "work predates the prepared base" on a correct fixture | **D-SHALLOW-1 (product)** |

- **Last fixture and preflight (run 7).**
  - The fixture was a minimal node-pnpm project:
    - a baseline commit with dependencies vendored through pnpm `nodeLinker: hoisted` in `pnpm-workspace.yaml`;
    - a spec-only commit after it;
    - a clean tree and an owner-only source.
  - Every mandatory check was executed for real from a fresh clone, under the worker PATH with an empty HOME:
    - lint, typecheck and build;
    - tests (3 passed) and coverage (100% lines and branches);
    - `pnpm audit`, with no vulnerabilities;
    - Semgrep with the gate rules plus the registry pack: 26 rules, 0 findings;
    - betterleaks over the history: no leaks.
  - WF-008A's own `acquire_source` accepted the exact commit.
  - The real prepare returned `ready` on a full clone.
  - Tools were pinned and checksum- or registry-verified, installed in the disposable VM only: Node 22.21.1, pnpm 10.34.9, Semgrep 1.173.0, betterleaks 1.9.0.
- **Not executed.** No interactive login and no live attempt took place. All 3 live attempts remain unused, and there were no paid calls. Every run was reconciled (closed, attempts terminal, obligations released or never opened), and no runner process remained. The VM and its workspace-local Lima home were then deleted, and WF-008B and WF-008C were notified.
- **AC-12.1 (Linux live)** stays **unverified**. This VM was never evidence of protected autonomous deployment.
- **Raw evidence.** Run stores, journals, gate evidence, preflight logs and fixture commit listings are kept outside the repository by the maintainer. Only this sanitized summary is committed.

## 9. Reproducible fixture and environment requirements (after D-SHALLOW-1, 2026-12-12)

§8 stays as recorded. This section states what the next window needs, now that the real gates run in CI first (forgesched-scenarios s15).

- **Gate before any window.** Do not request a new infrastructure window until s15 (the real prepare and verify gates, fake harness, no model) passes in the mandatory Linux CI job. Coordinate the window with WF-008B and WF-008C.
- **Fixture.** It is the v8 fixture, committed reproducibly in `scripts/tests/fixtures/wf009-realgate`:
  - files: `package.json`, the pnpm 10.34.9 lockfile, `pnpm-workspace.yaml` with `nodeLinker: hoisted`, `tsconfig.json`, `tsconfig.build.json`, `biome.json`, `src/greeting.ts` and `src/greeting.test.ts`, and the root-anchored ignore file (`/dist/`, `/coverage/`, `/node_modules/.vite/`: vitest's cache, rewritten by every test run, would otherwise be a changed input of every check and stale all the evidence, since `node_modules` is tracked here);
  - build:
    - copy it into an owner-only directory (umask 077; see TD-SRC-PERM);
    - run `pnpm install --frozen-lockfile` with `PATH=/usr/local/bin:/usr/bin:/bin`. The registry is the only network;
    - commit everything, the installed `node_modules` included, as the baseline. The gate runs every check offline in a fresh checkout, so the dependencies must be in the commit. They are committed into the temporary target only, never into this repository;
    - commit the spec on its own, `profile: native` and `rigor: production` with footprint `src/**` and `docs/**`;
    - keep the tree clean, and keep no secret-named file anywhere in it (TD-WS-PREFLIGHT: WF-008A refuses, for example, a committed `.npmrc`).
  - `forgesched_scenlib.make_node_template` / `node_case` is the executable form of these steps.
- **Source history.** The operator's repository must hold the authorized revision and its complete history. A shallow clone is now refused at submit (`history_incomplete`), even when the run repository already holds that history from an earlier run. The runner fetches the base's whole ancestry and nothing else.
- **Environment.** The worker's PATH is `/usr/local/bin:/usr/bin:/bin` with a private HOME. The pinned tools go into `/usr/local` as `scripts/tests/ci-realgate-tools.sh` installs them:
  - Node.js 22.21.1, checked against SHASUMS256;
  - pnpm 10.34.9, from the npm registry;
  - Semgrep 1.173.0 (the quality-node.yml pin), in a root-owned virtualenv;
  - betterleaks 1.9.0 (the security-floor.yml pin), checked against its sha256 or checksums.txt.

  The network must reach the npm registry (`pnpm audit`) and semgrep.dev (the `p/typescript` pack). Otherwise those checks are blocked and the run is incomplete, by design.
- **Runtime.** It is staged root-owned as in CI (`scripts/stage-wellforge-runtime.sh`), and the runner runs as an unprivileged user under any umask (D-UMASK-1). It is the product revision that passed CI, unchanged.
- **Still owed, unchanged:**
  - AC-12.1 (Linux live), which this window would verify;
  - TD-SRC-PERM and TD-WS-PREFLIGHT;
  - B-1, which stays with WF-008B T12 (as decided then; on 2026-12-13 the operator transferred B-1 to WF-009, decision D1, see §12);
  - the three live attempts, which stay unused until the new window.

## 10. Outcome of the second window (2026-12-12, candidate a10d5fb)

Authorized by the operator after CI run 48995616093. WF-008B and WF-008C had no active or planned privileged operation and were told when the window opened and closed. The VM was created, used and deleted in about 20 minutes, the same layout as §3 (own Lima home, no mounts, no agent forward, every port forward ignored). Host resources and isolation were re-checked first: no other Lima or VZ guest besides Docker Desktop's.

- **Runtime.** Exactly a10d5fb, staged root-owned; the staged tree is byte-identical to the commit (tests excluded); nothing group- or other-writable. `check-interpreter-closure.py` with CI's flags: `closure verified`; WF-008A `forge-worker.py check`: `ok: true`; CPython 3.13.18, SQLite 3.55.0.
  - A first staging used an old uv (0.9.9, the operator's tooling choice, not the product's): it fetched CPython 3.13.9 with SQLite 3.50.4, and the closure check refused it (SQLite floor, an unresolved Tk library). Restaged with a current uv, as CI does. Recorded; no product change.
- **Toolchain.** `scripts/tests/ci-realgate-tools.sh`, the CI script, unchanged: Node 22.21.1, pnpm 10.34.9, Semgrep 1.173.0, betterleaks 1.9.0, checksum- or registry-verified. Claude Code 2.1.334 from the official npm package, unmodified, reached through `/usr/local/bin`; the binary's sha256 is kept with the raw evidence.
- **Fixture.** No new fixture: the target was built by `forgesched_scenlib.make_node_template` / `node_case` from `scripts/tests/fixtures/wf009-realgate` (frozen lockfile), plus one spec-only commit whose goal is the live objective (`src/hello.txt` containing `hi`). Owner-only, clean tree.
- **Rehearsal (fake harness, real gates, no model call): closed `accepted`.** Every task succeeded; verify ran all 10 mandatory checks for real, none reused, all `pass`: lint, typecheck, tests, coverage, cve-audit (`pnpm audit`), sast and sast-high (Semgrep, gate rules plus `p/typescript`), secret-scan (`betterleaks git .`), linear-history, commit-lint. Doctor passed every check under umask 0002.
- **Login and billing.** The operator logged in through `claude auth login --claudeai` into the runner's config dir and confirmed that paid extra usage is disabled. Readiness under the adapter's exact environment (PATH, an empty private HOME, the config dir only): `loggedIn: true`, `authMethod: claude.ai`, first-party, subscription. No API-key variable in the runner's environment. Nothing in the config dir was read.
- **Live run (one run, 2 harness attempts of the 3 allowed): closed `incomplete`, by the native gate, correctly.**

  | Task | Result | Evidence |
  |---|---|---|
  | prepare | succeeded (gate exit 0) | the real `native-gate.py`; prepared base = the authorized revision |
  | spec-approval | succeeded (preauthorized) | |
  | execute (Claude Code) | succeeded, ~20 s | wrote `src/hello.txt` = `hi\n` and nothing else in `src/`; delivered |
  | review (Claude Code) | succeeded, ~16 s | verdict **FAIL**: "AC-1 has no proof: no test or check in the repo asserts that src/hello.txt exists and contains exactly `hi\n`" |
  | verify | gate exit 1 (`remediation-required`) | all 10 mandatory checks ran for real and passed; the only failing line is the review verdict |
  | close | cancelled | `max_remediation: 0`, so remediation exhausted → `incomplete` (`remediation_rounds_exhausted`) |

  The run branch holds the execute commit on the prepare commit on the authorized base, with its whole ancestry (the run repository is not shallow). The review's FAIL is the model applying the spec's own production bar (an AC needs a proof in the repository); the runner and the gate did what the contract says. No second run: the third attempt was reserved for a run whose attempts were refused before launch, which did not happen.
- **AC-12.1 items, observed in that run.**

  | Item | Observed |
  |---|---|
  | credential readiness | doctor `claude-code` ready; `authMethod: claude.ai` under the adapter's exact environment |
  | launch | both harness attempts launched through WF-008A `run_attempt`, host backend, trusted envelope; exit 0 |
  | stream decode | `system.init`, usage, final review text decoded; the review verdict was parsed and enforced by verify |
  | session identity | the session decoded from `system.init` equals the one the launch asked for (`--session-id`), for both attempts |
  | usage | one snapshot per attempt: execute 12 in / 1,334 out / 162,852 cache-read / 17,789 cache-write; review 6 / 1,259 / 71,310 / 17,988 |
  | model | `claude-opus-5-5`, as reported by the stream (none requested) |
  | effort | **unverified**: the CLI's `system.init` carries no effort field; recorded `unknown` |
  | deadline | each attempt carried `attempt_timeout_s` 900 (deadline = claim + 900 s) under a 3600 s run deadline; every attempt ended well inside it |
  | termination (Linux) | every attempt's host process-group obligation was observed created, then removed, and released; 4 of 4 released, nothing reconciled or reopened |
  | spend | actual incremental **$0** (subscription; the CLI reports no actual cost); list-price estimate $0.20 + $0.18, kept separate; the soft `--max-budget-usd` guard never tripped |
  | secrets | none in argv, SQLite, serve logs, run state or the exported evidence (shape scan; the harness config dir excluded and never read); `credential_exposures` empty |

- **Cleanup.** serve stopped with SIGINT, the gateway socket gone, both stores reconciled (each run closed, every attempt terminal, every obligation released, no runner process left), `claude auth logout` (`loggedIn: false` after), evidence exported (gate traces, doctor and submit records; no transcript), VM deleted, its Lima home removed. WF-008B and WF-008C notified.
- **What this is not.** Not protected autonomous deployment (WF-008B), not controlled egress (WF-008C), not macOS, not the container backend, not Codex.


## 11. Outcome of the third window (2026-12-12, candidate 7cafce1)

Authorized by the operator after the final remediation round (D-SETTINGS-1, D-NATCONT-1, D-AUTH-1). CI run 49017733331 at 7cafce1 went green on its one authorized rerun. The first attempt's only failure, the PIT mutation job, was Maven Central answering HTTP 429; it stays in the run history. WF-008B and WF-008C had nothing active or planned and were told when the window opened and closed. The VM was open from 21:08:58Z to 21:20:18Z, with the same layout as §3 and §10: its own Lima home, no mounts, no agent forward, every port forward ignored.

**Why a third window.** The remediation changed the adapter's launch configuration (`--setting-sources user`, the `--help` controls probe, the `claude.ai` login check). Window 2's execution evidence was produced by a different invocation and was not carried over. Only its readiness probe, whose invocation did not change, remained valid, and it was repeated anyway.

**Fixture: the AC fix from window 2.** Window 2's review failed AC-1 because nothing in the repository proved it. The new fixture's AC states its verification procedure before dispatch. The spec commit is `d68b557`, the spec sha256 starts `bce2a35f`, and it was not edited after dispatch:

  > AC-1: `src/hello.ts` exports a function `hello()` with return type `string` that returns exactly `"hi"`. Verification (independently observable, required in the delivered revision): `src/hello.test.ts` imports `hello` from `./hello` and asserts `expect(hello()).toBe("hi")` with vitest. The repository's own checks run it: `pnpm test` (the gate's tests check) must pass with that test included, and `pnpm lint` and `pnpm typecheck` must pass. A reviewer confirms AC-1 by reading both files at the delivered revision; the gate confirms it by running the tests check. A delivery without that test does not meet AC-1.

The reviewer prompt, its tool set and the gate are unchanged. The baseline is the same `wf009-realgate` fixture with its frozen lockfile.

- **Runtime.** Exactly 7cafce1, staged root-owned and byte-identical to the commit (tests excluded).
  - `check-interpreter-closure.py` with CI's flags: `closure verified`. WF-008A `check`: `ok: true`.
  - CPython 3.13.18, SQLite 3.55.0, uv 0.13.15.
  - One run of the closure check without `--skip-import provision`, which is not CI's invocation, refused on the provision helper's import exit. It was rerun with CI's flags. Recorded; no product change.
- **Toolchain.** `scripts/tests/ci-realgate-tools.sh`, unchanged: Node 22.21.1, pnpm 10.34.9, Semgrep 1.173.0, betterleaks 1.9.0.
- **Claude Code.** Version 2.1.334 from the official npm package, unmodified. The package's binary has sha256 `a15c00ae43f61525d9820ba3b7c723093228dcb5ed26c1285ca9760f7c95adf9`. The adapter's own controls probe found every required control (`missing []`).
- **Rehearsal (fake harness, real gates, no model call): closed `accepted`.** All 10 mandatory checks ran for real, none reused, all `pass`. Doctor passed every check under umask 0002.
- **Login and billing.** The operator logged in with `claude auth login --claudeai` into the runner's dedicated config dir and confirmed that paid extra usage is disabled. Subscription authentication only, with no API-key fallback.
- **Readiness under the new adapter (no model call).**
  - Doctor reported `claude-code` ready.
  - `ClaudeCodeExecutionAdapter.readiness()` returned ready: controls probe, then `auth status` with an empty private HOME, cwd = that HOME, the config dir only.
  - `loggedIn: true`, `authMethod: claude.ai`.
  - No API-key-like variable was in the runner's environment.
  - Before login, readiness was `credential_unavailable` with the official login as the action.
- **Live run (one run, 2 harness attempts of the 3 allowed, reserve unused): closed `accepted`.**

  | Task | Result | Evidence |
  |---|---|---|
  | prepare | succeeded (gate exit 0) | the real `native-gate.py`; prepared base = the authorized spec commit |
  | spec-approval | succeeded (preauthorized) | |
  | execute (Claude Code) | succeeded, 20 s | delivered `src/hello.ts` (`return "hi"`) and `src/hello.test.ts` (`expect(hello()).toBe("hi")`), nothing else under `src/` |
  | review (Claude Code) | succeeded, 19 s | verdict **PASS**. AC-1 cited `src/hello.test.ts:6` against `src/hello.ts:2` and the signature at line 1; no blocking findings. Its notes say it could not run pnpm (Bash is denied to the reviewer) and judged the code by reading it, leaving the checks to the gate. It also noted the prepare commit's `base:` frontmatter line as run bookkeeping, outside the feature commit. |
  | verify | gate exit 0, outcome `accepted` | all 10 mandatory checks ran for real at the delivered revision, none reused: lint, typecheck, tests (which ran the new test), coverage, cve-audit, sast, sast-high, secret-scan, linear-history, commit-lint |
  | close | succeeded | run `closed` |

  **Adapter success and task acceptance are distinct results.** Both harness attempts exiting 0 is adapter success. Acceptance came from the independent review's PASS plus the gate's verify verdict.
- **AC-12.1 items, observed in this run.**

  | Item | Observed |
  |---|---|
  | credential readiness | adapter readiness ready; `authMethod: claude.ai` under the adapter's probe environment |
  | effective launch configuration | sampled from `/proc` while each attempt ran; flag names, a fixed list of non-sensitive values, and hashes otherwise (the prompt and session ids were never kept). Both attempts: `--setting-sources user`, `--strict-mcp-config`, `--settings {"disableAllHooks":true}`, `--permission-prompts none`, `--output-format stream-json`. Execute: `--permission-mode acceptEdits`, allowed `Read Glob Grep Edit Write`, denied `Edit/Write/NotebookEdit(.claude/**)`. Review: `--permission-mode dontAsk`, allowed `Read Glob Grep`, denied `Edit Write NotebookEdit`. Process environment names only: `CLAUDE_CONFIG_DIR HOME LANG PATH TMPDIR TZ` |
  | launch | both harness attempts went through WF-008A `run_attempt` on the host backend with the trusted envelope; exit 0 |
  | stream decode and session identity | the decoded session id equals the one the launch requested (`--session-id`, uuid5 of run/task/seq) for both attempts; the review verdict was parsed and enforced by verify |
  | model | `claude-opus-5-5`, as reported by the stream (none requested) |
  | effort | **unknown**: the CLI reports no effort field |
  | usage | execute 12 in / 1,601 out / 180,782 cache-read / 22,645 cache-write; review 10 / 1,517 / 143,358 / 21,521 |
  | cost | actual incremental **$0** (subscription; the CLI reports no actual cost, recorded `actual: null`). The list-price estimate, $0.25 + $0.23, is kept separate. The soft `--max-budget-usd` guard (1, then the remainder, 0.75) never tripped |
  | deadline | configured: `attempt_timeout_s` 900 (each attempt's deadline = claim + 900 s, recorded in `attempt_deadlines`) under a 3600 s run deadline. Both attempts ended about 880 s inside it. Enforcement was **not exercised live** (nothing ran long). The timeout path is verified by the fake-harness scenarios (s05) in Linux CI, not by this run |
  | termination (Linux) | every attempt's host process-group obligation was observed created, then released; 4 of 4 released, nothing reconciled or reopened; no runner process left after serve stopped |
  | gate | verify `accepted` with 10 real checks |
  | secrets | none in the live argv or environ (credential-shape counts 0 for both processes), SQLite (0), run state, serve logs or the exported evidence. The harness config dir was excluded and never read. `credential_exposures` empty |

- **Cleanup.**
  - serve stopped with SIGINT and the gateway socket is gone.
  - Both stores reconciled: each run closed, all 6 attempts succeeded, every obligation released. `final.sh`'s count reported 1 leftover process, as in window 2; that count includes its own pipeline. A direct `ps -u <runner-user>` taken just before the VM was deleted listed no runner-user process.
  - `claude auth logout`, then `loggedIn: false`.
  - Evidence exported (gate traces, doctor, request and submit records, the argv sample; no transcript), then scanned for secret shapes: no hits.
  - VM deleted and its Lima home removed. WF-008B and WF-008C notified.
  - One procedural slip, recorded: stopping the argv sampler used a pattern `pkill` inside the VM. It matched only the sampler and the shell running it, after the run had closed and before cleanup.
- **What this is not.**
  - Not protected autonomous deployment (WF-008B), not controlled egress (WF-008C), not macOS (D-AUTH-1), not the container backend, not Codex.
  - The fixture is trusted development. Claude Code's configuration flags do not protect against a malicious same-uid worker that rewrites its own authentication or settings directory (decisions.md, F1).
  - Neither harness attempt had Bash, so neither could run pnpm itself. The checks were the gate's.

## 12. Validity of the window 3 evidence after the final remediation (2026-12-13)

The final evaluation remediation (decisions.md, "Final evaluation remediation and scope reconciliation") changed production code for the first time since the accepted candidate 7cafce1. `git diff 7cafce1` over production code touches exactly three files:

- `forgesched/request.py`, submit steps 5 and 9 (B-1): the compiled plan is read once as a bounded snapshot, validated, and those bytes are persisted (`create_run(plan_bytes=)`) instead of being read a second time from the file.
- `forgerun/store.py`: `read_plan_snapshot`; `_read_plan_file` bounded on the read; `create_run` gains `plan_source` for the provenance record.
- `claude_code/adapter.py`: in `api-key` mode only, readiness refuses `harness_unavailable` where it answered `ready` (D3), plus docstring text.

Assessment, property by property:

- **Still valid, unchanged code:** the native adapter invocation (argv, `--setting-sources user`, the permission modes, `--plugin-dir`, the env names passed: CLAUDE_CONFIG_DIR, HOME, LANG, PATH, TMPDIR, TZ), the subscription-login authentication contract (login-mode readiness, both probes, the `claude.ai` method check, the Linux platform rule), stream decoding, usage and cost accounting (estimate; actual incremental cost $0), model execution, the supervisor, WF-008A attempt handling, deadlines, obligation release, the review procedure and the native gate. None of these lines changed.
- **Valid by construction, path changed:** the plan a submitted run is bound to. Window 3's submit used the old two reads of an unchanged file, so its tasks and its stored plan came from the same bytes. The new path reads once and binds the same bytes; for an unchanged file the run, its tasks and its `plan_sha256` are identical. The new path is exercised end to end by every fake-harness scenario on Linux in CI (each submits through the socket) and by the B-1 regression.
- **Not affected:** the api-key change. Window 3 ran in login mode; api-key mode was never used live.
- **Preserved as recorded:** window 2 `incomplete`, window 3 `accepted`; effort unknown; deadline enforcement not exercised live; cost as an estimate with actual incremental cost $0; the pkill incident.

No property the live acceptance established depends on the changed lines, so no fresh live evidence is required for this round, and none was taken: no VM, no paid usage, no model run.
