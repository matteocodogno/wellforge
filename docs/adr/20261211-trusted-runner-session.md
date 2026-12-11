# 20261211 - The Trusted Runner Session: Trusted Automated Execution Is Not Protected Autonomous Operation

**Date:** 2026-12-11  
**Status:** Accepted (implemented for WF-009 T2, T5, T9 and T11; the live Claude Code run is a separate, opt-in step)  
**Deciders:** WellForge maintainer (WF-009 owner; decisions D1, D4 and D6, approved 2026-12-11; plan `specs/20261211-headless-runner/plan.md` §9, §17)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/node.py`, `authz.py`, `backends/host.py`, `run.py`; `wellforge-plugin/scripts/forgesched/gateway.py`)

---

## Context

WF-009 needs a process that runs WF-007 runs through WF-008A attempts with nobody at a terminal.
Before WF-009, WF-008A refused that process everywhere it could exist:
- a `scheduler` session is refused on a `trusted_development` node;
- an `autonomous_isolated` node needs WF-008B (service identity, protected installation, boot), which does not exist.

So WF-009 could not run anywhere as built. Three further gaps blocked a real harness:
- the host backend gives each attempt a fresh, empty `HOME`, so the Claude CLI could not find the operator's official login;
- the controller's lease was fixed at 180 s, so a 20-minute attempt was refused (R1);
- the 8 MiB output cap kept only the head, so the harness's terminal event could be lost (R10).

The normative text is the plan (§9, §17) and the WF-008A amendment notes at the end of
`specs/20261207-workspace-isolation/spec.md` and `plan.md`. Where this ADR and those differ, they win.

## Decision

Four amendments to WF-008A. None of them widens a refusal: every request refused before is still
refused, and with none of the new fields set every check is what it was.

- **A1, the `runner` session.** `authz.check_session(node, session="runner")` passes only on a
  `trusted_development` node, attended (`unattended=False`) and for euid ≠ 0. On an autonomous node it
  is refused (`capability_unavailable`, `runner_on_autonomous`); with `unattended=True` it is refused on
  every profile (`runner_unattended`). `scheduler` and `controller` are unchanged. The operator starts
  `forge-sched.py serve` in the foreground under their own uid; it never daemonizes and installs no
  launchd or systemd unit.
- **A2, `LaunchSpec.harness_config`** (`CLAUDE_CONFIG_DIR` or `CODEX_HOME`, an absolute path), host
  backend only. The directory must exist, not be a symlink, be owned by the euid with mode exactly 0700,
  lie strictly inside the request's owner-only `harness_config_root` (`<state>/harness/`), and be neither
  equal to nor inside the operator's real `~/.claude` or `~/.codex` (home from the password database,
  never `$HOME`). Otherwise `fs_unsafe_path` (`harness_config_*`). The container backend refuses it
  (`capability_unavailable`, `harness_config_host_only`). The name and path are a launch fact; neither is
  a secret. Both names stay on the grant denylist.
- **A3, `RunRequest.lease_s`**, optional, `3·(T_boot+T_op) ≤ lease_s ≤ 14400`, forwarded to the
  controller's `Timeouts(lease=...)`. The runner sets it to the attempt deadline plus a margin.
- **A4, head and tail output retention.** Over the output cap both backends keep the first and the last
  half around one marker line, `[wellforge: output truncated: N bytes omitted]`, redacted on both sides.
  Decoding reads the tail, where the terminal event is.

**Credentials (D6, R13).** In `login` mode the operator signs in once, through the official flow, into
the runner's own config dir: `CLAUDE_CONFIG_DIR=<state>/harness/claude-code claude auth login --claudeai`.
The CLI keeps that credential in its own store, which on macOS may be the Keychain. **WellForge never
reads, copies or stores it**; the launch only names the directory. Readiness runs `claude auth status`
(bounded, read-only, stdin `/dev/null`, a fresh empty `HOME`) and reads `loggedIn` and `authMethod`
only. When the login is missing, readiness fails `credential_unavailable` with that exact login command
as the action. `api-key` mode uses an explicitly granted `ANTHROPIC_API_KEY` (a WF-008A `env:` grant)
plus `--bare`; nothing falls back to it silently.

### Trusted automated execution versus protected autonomous operation

| | Trusted automated execution (WF-009) | Protected autonomous operation |
|---|---|---|
| Node profile | `trusted_development` | `autonomous_isolated` |
| Who starts it | the operator, in the foreground | a service definition at boot |
| Identity | the operator's uid | a service identity separate from the operator |
| What protects the store, `repo.git` and the gateway | the operator's trust in their own processes | uid separation and a protected installation |
| Egress | the envelope's policy; host attempts are `unrestricted` | controlled egress |
| Needs | WF-009 | WF-008B and WF-008C (neither exists) |

The runner needs no interaction during normal execution. It is **not** autonomous, and nothing in
WF-009 claims it is.

### The gateway socket and the same-UID assumption

**Enforced:**
- the caller's identity is the **kernel peer uid** (`SO_PEERCRED` on Linux, `LOCAL_PEERCRED` /
  `getpeereid` on macOS); a uid that can't be read, or isn't in `operators.json`, is refused, and an
  identity claimed inside a request body is ignored;
- the state directory is **0700** and the socket **0600**, both verified at bind and at every accept;
- the command set is **closed** (`submit`, `status`, `list`, `cancel`, `approve`, `reject`,
  `reconcile`, `ping`); no command executes an argument, and each needs its role (`operator` or
  `approver`).

**Not enforced:** the socket permissions keep out other uids only. **Any process running as the
operator uid can reach the socket**, including every host-backend worker and the harness it runs. Such
a process can also write `<state>/repo.git` and the WF-007 store directly, **approvals included**. The
gateway authenticates a uid, not a process. In trusted-development mode this is an explicit trust
assumption, stated by `serve` and `doctor` at every start (`TRUST_STATEMENT`). **WF-008B removes it**
by separating the runner's identity from the workers'.

## Failure shape

A privilege made available by widening the session that was refused, instead of naming a narrower
one. The other half of the same failure is a trust boundary drawn at a socket permission and then read
as if it separated processes, when it separates only uids.

## Options considered

### Option A - A narrow `runner` session, typed config-dir field, explicit same-UID statement (chosen)

### Option B - Reuse the `scheduler` session on `trusted_development` (rejected)

**Rejected.** `scheduler` is WF-008B's session for an unattended service. Allowing it on a trusted
development node would weaken the WF-008A refusal that keeps unattended operation off nodes without a
service identity, and a later WF-008B node could not tell the two apart. A new name keeps
`scheduler` refused exactly as before.

### Option C - Pass the config dir through an `env` argv wrapper (rejected)

`argv = ["/usr/bin/env", "CLAUDE_CONFIG_DIR=...", claude, ...]` would need no WF-008A change.
**Rejected.** It sets a name that the grant denylist reserves, through a path the denylist never sees,
so the denylist would be bypassed. The directory would get none of the checks of A2 (ownership, mode,
the containment root, the refusal of the operator's real `~/.claude`), and the container backend would
not refuse it. A2 makes it typed data that WF-008A validates and journals.

### Option D - Import the operator's HOME, or read the Keychain (rejected)

**Rejected.** It would hand every worker the operator's user settings, plugins, memory and any
credential in HOME, and WellForge would become a reader of a credential store. The dedicated,
officially provisioned config dir gives the CLI its own login and nothing else.

## Consequences

**Positive:**
- WF-009 runs on a development node without WF-008B, and every refusal of WF-008A still holds.
- A missing login is one named error with the exact command that fixes it; nothing prompts or hangs.

**Negative and limitations:**
- **Same-UID exposure.** Workers can reach the gateway and write the store and `repo.git` (see above).
  This is accepted for trusted development only.
- **R2, macOS host termination.** WF-008A cannot prove on macOS that a host process group has
  terminated (`quiesce.host_group_verdict`, `backends/host.py`). Every macOS host attempt returns
  `termination_unverified`; reconcile cannot settle it, and the task goes to `needs_human`. A live
  Claude Code run through the scheduler on macOS therefore cannot reach a native verdict. WF-008A was
  **not** weakened. macOS validation of the scheduler uses the container backend on Docker Desktop
  (development only); Linux CI runs the host backend, where termination is verified. Changing
  WF-008A's macOS group scan is an operator decision, not taken here.
- Host workers keep the fixed `PATH` (`/usr/local/bin:/usr/bin:/bin`), so tools installed elsewhere
  (mise, Homebrew, a Node-based CLI's interpreter) are invisible to them (R14). Toolchain provisioning
  is WF-008B's.
- A runner started from the CLI cannot run container attempts: image and runtime provisioning for
  them is WF-008B's.

## History

- **2026-12-11.** Written from plan §9, §10, §17 (R1, R2, R10, R13, R14) and the T2, T5, T9 and T11
  code, at T12.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
