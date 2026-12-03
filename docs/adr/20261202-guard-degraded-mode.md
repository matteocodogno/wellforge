# 20261202 — Guards Ask or Deny When They Cannot Read Their Input

**Date:** 2026-12-02  
**Status:** Accepted (plan approved 2026-12-02; the ask path verified live on Claude Code 2.1.334, 2026-12-02)  
**Deciders:** WellForge plugin maintainers; the defaults (ask per call interactively, no silent `jq`-less allow) were accepted by the owner on 2026-12-02  
**Project:** wellforge-plugin (pre-bash-guard, pre-file-guard, post-spec-guard, session-start, guard-preflight), adapters/codex

---

## Context

The plugin's security guards read their input with `jq`. When `jq` is missing, or the payload is malformed, the empty result is read as "nothing to check" and the hook exits 0. Measured at `8b1d806`, a recursive delete of `~/` and a read of `.env` were both allowed in that state (spec Problem; `pre-bash-guard.sh:2-4`, `pre-file-guard.sh:27-30`). Since plugin 2.73.0 (B-03) an interactive user gets a session-start warning, but each protected call is still allowed silently; the done gate in `post-spec-guard.sh:25-27` fails open the same way. Unattended runs (`claude -p`, CI, scheduled agents) have nobody to read a warning. This ADR extends the B-03 decision recorded in `SECURITY.md` (fail-open section, lines 55-74) and `session-start.sh:6-27`, and supersedes neither.

## Decision

We will stop letting a guard that cannot read its input decide "allow". The guards parse the payload with `jq`, falling back to `python3 -I`; only when neither can read it is the call **degraded**. A degraded call is answered with PreToolUse `permissionDecision: "ask"`, whose reason names the missing prerequisite, the fix and "restart the session", when the session is interactive. It is denied (exit 2) when the session is unattended (`WELLFORGE_UNATTENDED=1`, `CI=true`, or `permission_mode` `dontAsk`/`bypassPermissions`), and on the Codex host in both modes, because the Codex ask contract is not verified. `WELLFORGE_ALLOW_DEGRADED=1` is an explicit override that is announced on every guarded call. Because a SessionStart hook cannot block a session, an unattended launch is refused before Claude starts by `wellforge-plugin/scripts/guard-preflight.sh`, which the launcher runs.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a check that could not look at its input reports the same result as a check that looked and found nothing. The unreadable case is then allowed, and the allow is indistinguishable in the logs from a correct allow. The fault sits upstream of the check: a missing parser, a broken payload, a missing verifier or a missing tool gets folded into the "no finding" value. The fix is to keep "could not read" a distinct outcome from "nothing to check", and to decide that outcome by the mode the session runs in, never by whatever default the code path happens to return.

This shape is symmetric. It appears on the **write** side as well as the read side: a guard that cannot read what a write is about to put into a file and lets the write through. It appears on the **outbound** side in wrappers: a runner that skips every guard when its own tool is missing, before any guard is called, is the same fold one layer up. It appears in **lifecycle gates**: a "verified" check whose verifier is absent is recorded as "not verified (advisory)" and passes. It appears in **create and delete** alike: a guard that cannot parse a recursive delete and one that cannot parse a file creation both fail open for the same reason. Recognise it by asking, of any guard, gate or wrapper: when this lookup comes back empty, is that "there is nothing here" or "I could not look"? If the code cannot tell the two apart, it has this shape.

## Options considered

### Option A — Ask interactively, deny unattended, python3 fallback, explicit override (chosen)
The parser chain is `jq`, then `python3 -I`; degraded calls ask or deny by session mode; the override is explicit and announced.

**Pros:**
- The user stays in control of each call and sees why it was stopped.
- An unattended session never allows a call it cannot check.
- No new binary in the plugin; `python3` is already a hard dependency of the plugin's scripts.
- The override exists for an operator who accepts the risk, and it cannot be set by the model through the payload.

**Cons:**
- Three guards and the Codex runner gain a shared library and a new environment contract (four variables).
- Relies on an ask contract that has been verified from the hook reference but not yet in a live session (see Risks).
- `python3` adds latency to every Bash and file call on machines without `jq`.

### Option B — Block every guarded call when degraded, interactively too
**Rejected.** A missing `jq` would make the plugin unusable until fixed, and people turn off hooks that stop all work. Asking keeps the decision with the user for each call.

### Option C — Keep allowing interactively, warn at session start only (the B-03 state, plugin 2.73.0)
**Rejected.** This is the silent allow this decision removes: each call proceeds unchecked, and nobody reads the start-of-session notice at the moment the call is made.

### Option D — Vendor `jq`, or parse JSON in shell
**Rejected.** Vendoring means a binary per platform in the plugin. A shell parser would itself be a new fail-open point.

### Option E — Refuse the unattended launch from SessionStart
**Rejected.** A SessionStart hook cannot stop a session: exit 2 is shown and the session proceeds. The refusal therefore has to happen before Claude starts, in a preflight the launcher runs.

### Option F — Treat `permission_mode: auto` as unattended
**Rejected.** `auto` sessions are watched by a person, so an "ask" there reaches that person. Treating `auto` as unattended would deny calls a human could have approved.

## Consequences

**Positive:**
- No guarded call on a degraded machine is allowed silently in an interactive session; each one is asked about with its reason and recovery.
- An unattended session with no parser, or with a malformed payload, refuses protected actions and says why.
- The Codex runner no longer skips every guard when `jq` is missing; it passes the payload on, or denies.

**Negative / trade-offs:**
- More hook code to maintain, and a shared `lib/` that ships with the scripts and is regenerated into the Codex package, never hand-edited.
- An unattended `post-spec-guard` refusal can block a legitimate `status: done` edit when pyyaml and `uv` are both missing. This is intended, and the recovery message names the fix.

**Risks:**
- **The ask decision is not honoured by a Claude Code version.** The plan checks it in a live interactive session before the rest is built. If it is not honoured, the fallback is exit 2 interactively too, which is a spec amendment, not a silent change. *Checked 2026-12-02 (task T2): Claude Code 2.1.334 shows the permission prompt with the reason; a later version that stops honouring it would need the same amendment.*
- **`permission_mode` unreadable and no environment signal.** Without a parser the mode cannot be read, so the session is treated as interactive and gets an ask. In a `-p` run nobody can answer the ask, and Claude denies it and reads the reason; the protection there is Claude's handling, not this hook's. This is the residual case, and it is stated, not hidden.
- **`CI=true` on a developer machine** makes degraded calls deny. This is the safe side, documented, and the override exists.
- **Codex has no verified ask contract**, so it denies in both modes; the Codex README table states this.
- **The shared library is a single point of failure.** A guard that cannot source it treats that as degraded (ask interactively, deny unattended), and this is tested.
- **Field paths reaching a parser as code.** Field paths are a fixed allow-list in the library; payload text is only ever data on stdin.

## Compliance notes

- GDPR / data-protection impact: none. Hooks run locally; no payload leaves the machine.
- Data residency: not applicable; no data is stored or transferred.
- Audit trail: not required by regulation. The override announces itself on stderr on every guarded call it affects.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
