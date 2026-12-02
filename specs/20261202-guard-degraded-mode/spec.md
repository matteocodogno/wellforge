---
id: 20261202
slug: guard-degraded-mode
status: draft
rigor: production
created: 2026-12-02
---

# Guard prerequisites and degraded mode (WF-002)

## Problem

The plugin's security guards fail **open** when they cannot read their input. Measured at
`8b1d806` with the real hooks:

| Case | `pre-bash-guard` on a recursive delete of `~/` | `pre-file-guard` on a read of `.env` |
|---|---|---|
| `jq` present, valid payload | exit 2 (blocked) | exit 2 (blocked) |
| `jq` missing | **exit 0 (allowed)** | **exit 0 (allowed)** |
| `jq` present, malformed payload | **exit 0 (allowed)** | **exit 0 (allowed)** |

Both guards start with `jq -r '.tool_input…'` (`pre-bash-guard.sh:2-4`,
`pre-file-guard.sh:27-30`); an empty result is read as "nothing to check" and exits 0. Since
plugin 2.73.0 (B-03), `session-start.sh:16-27` prints a warning and `/wellforge:doctor` reports
FAIL, so an **interactive** user is told, but the protected actions are still allowed
silently, one by one. The same holds without pyyaml/uv for the done gate (`post-spec-guard.sh`
lets `status: done` through as "not verified"), and the lifecycle, silencer and decisions guards
exit 0 without `jq` (`post-spec-guard.sh:25-27`, `post-test-silencer-guard.sh:29`,
`subagent-decisions-guard.sh:21`).

An **unattended** run (headless `claude -p`, CI, a scheduled agent) has nobody to read a
warning. There, a guard that cannot check is a guard that is off, and a session that runs
anyway is the one case the guards exist for.

## User stories

### US-1: Interactive degraded mode is visible at the action, not only at the start
As a developer in an interactive session on a machine without `jq`, I want each protected action
the guards cannot check to stop and ask me, so that a missing tool never silently lets a
destructive command or a secret-file read through.

**Acceptance criteria:**
- AC-1.1: Given an interactive session and no `jq` on `PATH`, when the model calls Bash or a file
  tool (Read, Write, Edit, MultiEdit, NotebookEdit, Grep), then `pre-bash-guard` /
  `pre-file-guard` do not exit 0 silently: they return a PreToolUse decision of **ask**, whose
  reason names the missing prerequisite and the fix, so the user approves or refuses that call.
- AC-1.2: Given an interactive session with `jq` present and a payload that is not valid JSON
  (or lacks the field the guard reads, for a tool the guard covers), then the guard returns
  **ask** with a reason saying the payload could not be read; it never treats an unreadable
  payload as "nothing to check".
- AC-1.3: Given `jq` missing, the guards still parse the payload with `python3` when it is
  available and apply their normal rules (a recursive delete of `~/` is still blocked with exit
  2, a read of `.env` still blocked). "Ask" is the answer only when no parser can read it.
- AC-1.4: The session-start warning (B-03) stays, and now also says that guarded actions will ask
  for approval, and how to recover.

### US-2: Unattended runs refuse degraded security
As an operator launching WellForge unattended, I want a run whose guards cannot check to refuse
protected actions and say why, so that no unattended session ever runs with its guards off.

**Acceptance criteria:**
- AC-2.1: A session is **unattended** when `WELLFORGE_UNATTENDED=1`, or `CI=true`, or the hook
  payload's `permission_mode` is one that does not ask a human (`bypassPermissions`, `dontAsk`).
  The rule lives in one helper the guards share and is documented.
- AC-2.2: Given an unattended session and a guard that cannot read its input (no `jq` and no
  usable `python3`, or a malformed payload), the guard **denies** the call (exit 2, or decision
  deny) with a message naming the prerequisite and the recovery. It never asks (nobody answers)
  and never allows.
- AC-2.3: Given an unattended session in a WellForge project with no pyyaml and no `uv`,
  `post-spec-guard` refuses a write that sets `status: done` (exit 2) instead of letting it
  through as "not verified".
- AC-2.4: A launch preflight refuses an unattended start with degraded security:
  `wellforge-plugin/scripts/guard-preflight.sh` (also run by the SessionStart hook) exits non-zero
  and prints every missing prerequisite when unattended, so a launcher or CI step can stop before
  the agent starts. In an interactive session it only reports.
- AC-2.5: In an unattended session with everything present, behaviour is unchanged: the same
  commands are blocked and allowed as today (the existing test matrices pass unchanged).

### US-3: A documented recovery path
As a developer whose guards are degraded, I want one place that tells me what is missing and how
to get back to normal, so that degraded mode is a state I leave, not one I live in.

**Acceptance criteria:**
- AC-3.1: Every degraded-mode message (ask reason, deny message, session-start warning,
  preflight output) names the missing prerequisite, the install command, and "restart the
  session".
- AC-3.2: `/wellforge:doctor` reports the unattended verdict alongside the existing jq/pyyaml
  FAILs: whether an unattended launch on this machine would be refused, and why.
- AC-3.3: An explicit, logged override exists for an operator who accepts the risk:
  `WELLFORGE_ALLOW_DEGRADED=1` turns an unattended deny back into today's behaviour, prints that
  it did so on every guarded call, and is documented in SECURITY.md as unsafe.
- AC-3.4: SECURITY.md, FEATURES.md and the doctor command describe fail-closed unattended,
  ask-interactive, the detection rule, the recovery steps and the override; PLUGIN-MIGRATIONS
  records the behaviour change.

### US-4: Tests for every path
As a maintainer, I want the degraded paths in the hooks' regression suites, so that a guard can't
quietly go back to failing open.

**Acceptance criteria:**
- AC-4.1: The guard test suites cover, for `pre-bash-guard` and `pre-file-guard`:
  - normal invocation (existing matrix, unchanged);
  - missing `jq` with `python3` (rules still applied);
  - missing `jq` and `python3`, interactive (ask) and unattended (deny);
  - malformed payload, interactive (ask) and unattended (deny);
  - recovery (the same call with `jq` restored is decided by the normal rules);
  - the override.
- AC-4.2: Tests cover the unattended detection rule (each signal on and off), the preflight
  (unattended refusal, interactive report, clean machine exit 0), and `post-spec-guard`'s
  unattended refusal without pyyaml/uv.
- AC-4.3: `mise run check -- --quick` passes; the Copilot/OpenCode/Codex adapters that carry the
  guards are regenerated and their smoke tests pass.

## Non-goals

- Making the non-security hooks fail closed (`post-lint`, `notify`, `trace-subagent`,
  `pre-compact-backup`, `stop-verify`): they inform or record; blocking on a missing formatter
  would only stop work.
- Vendoring `jq` or writing a full JSON parser in shell: `python3` is the fallback parser.
- Changing which commands or files the guards protect, or any gate threshold.
- Enforcing anything outside the hooks (Claude Code's own permission system stays as is).

## Open questions

- [ ] Is `permission_mode` in the PreToolUse payload a reliable unattended signal, and which
  values mean "no human will be asked"? To verify against the Claude Code hook reference in the
  plan; if it is not reliable, AC-2.1 keeps only the two environment signals. — owner: architect
- [ ] Interactive `jq`-less behaviour changes from "allow, warned at start" to "ask per call".
  That is a user-visible change on machines without `jq`. Accept as the default? — owner: user
- [ ] Should the decisions/silencer guards (quality, not security) also deny unattended without
  `jq`, or stay advisory? Proposed: stay advisory, listed in the preflight. — owner: user
