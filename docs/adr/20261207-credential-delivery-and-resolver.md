# 20261207 — Credentials Reach a Worker Only by Named Grant, Delivered on Stdin; v1 Resolves `env` and `fd` Only

**Date:** 2026-12-07  
**Status:** Accepted (implemented 2026-12-09 for WF-008, T1-T13a; real-runtime CI verification of T14 is pending and is not claimed here)  
**Deciders:** WellForge maintainer (WF-008 owner; the maintainer set decisions M1–M9 on 2026-12-07, see History)  
**Project:** wellforge (`specs/20261207-workspace-isolation/`). Planned files: `wellforge-plugin/scripts/forgeworker/credentials.py` and `adapters/worker-image/bootstrap.py`

---

## Context

Citations of the form `plan.md §N` refer to `specs/20261207-workspace-isolation/plan.md`, section N. Line numbers are not cited. `M1`–`M9` are the maintainer's binding decisions (defined in the plan's header). Routine execution is unattended: no TTY, no GUI, possibly a locked keychain. A hang, a fallback to another source, or a value in an error message is a violation of I9 (`plan.md §2`, `plan.md §10.7`). Credentials for an unattended worker that runs model-generated actions must not come from the user's environment, `HOME`, SSH agent or credential helpers, and must not be copied from `.worktreeinclude` (`plan.md §12`, AC 3.1, 3.3, 3.4). Grants apply on both profiles: on trusted-development nodes with the caller's recorded authorization (`plan.md §3`); on autonomous nodes only under the grant gate of `plan.md §10.4`. Grants are made only by a trusted caller, and an authorization record is evidence, not proof (`plan.md §5.1`, `plan.md §10.1`).

## Decision

We will give an unattended worker zero credentials by default. A worker receives only the credentials that a trusted caller grants by name for that run, each with exactly one explicit source. A grant is valid only if its name matches `^[A-Z][A-Z0-9_]{0,63}$` and is in the run's `LaunchSpec.required_credential_names`, and the reserved-name denylist applies on top as defence in depth (`plan.md §10.1`). v1 resolves two sources, `env` and `fd`. Every other source is refused (`plan.md §10.2`). Delivery into a container is a trusted stdin bootstrap from the image, inside one bounded hold under the attempt lock (`plan.md §10.3`, `plan.md §8.3`).

### 1. Grants (`plan.md §10.1`)

1. Grants come only from the trusted caller's API or CLI, in the form `--grant NAME=env:VAR` or `--grant NAME=fd:N`. Each grant names exactly one source. A grant never comes from workflow, task or agent-generated content (AC 3.2).
2. A grant name must match `^[A-Z][A-Z0-9_]{0,63}$` and be in `LaunchSpec.required_credential_names`. Otherwise it is refused with `grant_not_declared` before any source is read. The declared list is a request for what the run may need, produced by the adapter, and is not itself a grant (`plan.md §10.1`).
3. The reserved-name denylist is checked for every grant, including names that pass the allowlist. It refuses with `grant_reserved` and covers `PATH`; `LD_*` and `DYLD_*`; `PYTHON*`; proxy variables in any case; `DOCKER_*`; `GIT_*`; `SSH_*`; `HOME`; `TMPDIR`; `*_BASE_URL`; `CLAUDE_CONFIG_DIR`; `CODEX_HOME`; `NODE_OPTIONS`; `BASH_ENV`; `ENV`; CA-bundle variables; `OTEL_*`; package-index URLs; `JAVA_TOOL_OPTIONS`; `PERL5OPT`; `RUBYOPT`; `ANTHROPIC_CUSTOM_HEADERS`; and `ZDOTDIR` (`plan.md §10.1`).
4. The denylist is defence in depth, not the control. The declared allowlist (item 2) is the control.
5. Trusted-development nodes record the caller's authorization record (who authorized, when, scope) and deliver the grant. The record is recorded, not proven (`plan.md §3`, `plan.md §5.1`). On `host` (trusted development only), delivery is explicit environment construction; no bootstrap is used (`plan.md §10.3`).

### 2. Resolver (`plan.md §10.2`, `plan.md §5.4`)

- `env` reads the named variable from a mapping that the trusted caller passes to the resolver. It never reads `os.environ`, the control plane's process environment, or `HOME`.
- `fd` reads from an inherited file descriptor or stdin hand-off from the trusted caller. The read is bounded in size, runs under a deadline, and refuses a TTY.
- Resolution is all-or-nothing. If any grant fails, nothing is launched and no partial environment exists.
- Errors use the closed set `credential_unavailable`, `credential_timeout`, `credential_locked`, `credential_expired`, `credential_interactive_only` and `credential_source_unsupported` (`plan.md §5.4`, `plan.md §10.2`). Each error names the grant and the source (`env:VAR`, `fd:N`), never a value.
- `credential_expired` covers a source expiry and a caller-declared expiry. `credential_interactive_only` covers a source that would require a human at a keyboard.
- Keychain and command sources return `credential_source_unsupported`. So does any unrecognised source type (`plan.md §10.2`, `plan.md §15`).
- **Injected failure modes for tests.** `credential_locked`, `credential_expired`, `credential_interactive_only`, and the unavailable and hanging cases, are reachable only through an injected resolver in the test process (`plan.md §10.2`, AC 12.3).
- **No fallback.** No source falls back to another source, to the host environment beyond the named variable, to an interactive method, to the `host` backend or to a weaker policy (`plan.md §10.2`, AC 12.2).

### 3. Bootstrap and the delivery hold (`plan.md §10.3`, `plan.md §8.3`)

1. The bootstrap is run as `/usr/local/bin/python3 -I -S /opt/wellforge/bootstrap.py` from the reference image (`plan.md §10.3`).
2. Before reading anything, the bootstrap sets `PR_SET_DUMPABLE=0` (Linux) and `RLIMIT_CORE=0`. It reads one JSON object from stdin under a deadline and a size bound, and re-validates each name against `^[A-Z][A-Z0-9_]{0,63}$` and the denylist. It closes stdin, builds the child environment from the AC 3.1 allowlist (a run-owned tmpfs `HOME`, `CLAUDE_CONFIG_DIR` and `CODEX_HOME`, mode 0700) plus the grants, and then `exec`s the child (`plan.md §10.3`, AC 3.1).
3. The control plane sets `RLIMIT_CORE=0` and, on Linux, `PR_SET_DUMPABLE=0` (via `prctl`, through ctypes) before any credential is resolved (`plan.md §5.1`). macOS has no equivalent of `PR_SET_DUMPABLE`; this is stated, not claimed.
4. Delivery happens only inside the hold of `plan.md §8.3`. The hold is one bounded step of at most T_boot under `ops.lock`, with these steps in order:
   1. the `plan.md §8.2` checks, plus: the container's `creation_daemon_epoch` equals the current `daemon_epoch`, and the lease margin is at least T_boot + T_op;
   2. the `credential_exposures` rows are written **before** the hold, as a short holder-checked transaction, with names only (item 5 below);
   3. `may_execute(attach)` is journaled, then the stdin, stdout and stderr attach is opened;
   4. `may_execute(start)` is journaled, then the container starts;
   5. one JSON object of at most 64 KiB is written, then `shutdown(SHUT_WR)`;
   6. `grants_written {names}` is journaled, and the lock is released.
5. Output streaming continues on the read side, outside the lock (`plan.md §8.3`).
6. No credential byte is sent after the hold. A failure inside the hold kills the container by id, if time remains within the hold, or under a new hold. The obligation stays `held` for cleanup (`plan.md §8.3`).
7. The check and the delivery share one bounded step. A controller whose authority has ended cannot send a credential, and that includes a controller that resumed after a pause (`plan.md §8.2`, `plan.md §8.3`).

### 4. Autonomous capability gate in code (M7, `plan.md §10.4`)

On an autonomous node, a grant is accepted only if **all** of the following hold:

- **(a)** An authorization verifier is registered in-process by `authz.register` (once per process, by WF-009 or WF-010), and that verifier approves this grant for this run and this attempt.
- **(b)** The deployment prerequisites are verified now: closure checks, node identity, runtime continuity and the runtime self-test (`plan.md §3`, `plan.md §4`).
- **(c)** The run's network policy is `none` or `run-local`, and that policy's enforcement self-test has passed (`plan.md §10.4`, `plan.md §11`).

A registered verifier is **necessary, not sufficient**. `unrestricted` is refused regardless of authorization (`plan.md §3`, AC 4.5). **There is no bypass**: no flag, environment variable or configuration key disables the gate. Synthetic-credential integration tests register a test verifier through the same API, inside the test process, and use synthetic values only (`plan.md §10.4`, AC 16.2). On trusted-development nodes the caller's authorization record is recorded and the grant proceeds (`plan.md §3`).

**Consequence for cloud-connected harnesses.** A harness that needs model-API egress and its API credential cannot receive that credential on an autonomous node in WF-008. Its run is refused with `network_policy_unsupported` (`allowlist`) or `capability_unavailable` (`unrestricted`). The gate allows grants only under `none` and `run-local`, and both give no model egress. This changes only when WF-008C adds an enforced controlled-egress policy value, verified, and extends condition (c) to include it (`plan.md §1`, `plan.md §10.4`).

The production gate for grants is in `plan.md §1`, which states the profiles and their gates.

### 5. Exposure records and the contracts that follow from them (M8, `plan.md §10.5`)

- For each delivered grant, WF-008 writes a `credential_exposures` row **before** delivery. The row records names only: the source kind, the caller-declared lifetime class (`static` or `expiring`), the declared revocation path, the caller-declared `scope_note` (free text, at most 256 characters, no value) and the node `profile`; never a value (`plan.md §10.5`, `plan.md §7.1`). The `credential.exposed` journal event is written with it, and `grants_written` follows delivery (`plan.md §7.1`, `plan.md §8.3`).
- Exposure records are **insert-only**, discoverable, and non-blocking. They describe delivery, not an uncertain outcome (`plan.md §10.5`).
- Container termination does **not** revoke a credential and does not reverse any external operation the worker performed (`plan.md §10.5`, `plan.md §15`).
- WF-008 performs no renewal and no revocation. Those belong to WF-008B and WF-009, and governance to WF-010 (`plan.md §10.5`, `plan.md §1`).
- Cancellation, cleanup, retirement and reassignment never resolve, erase or reassign an exposure record (`plan.md §10.5`, `plan.md §7.7`).
- Unresolved ordinary effects keep blocking `claim`, as in WF-007 (`plan.md §10.5`).
- Short-lived, scoped credentials are recommended where the provider supports them (`plan.md §10.5`).
- Self-refreshing file credentials are refused for an autonomous worker (AC 12.4).

### 6. Supported harness credentials (`plan.md §10.6`, AC 12.4)

- Claude Code: `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`. `CLAUDE_CODE_OAUTH_TOKEN` is valid for one year. Its expiry is an explicit failure (`credential_expired`).
- Codex: `CODEX_API_KEY`.
- A harness-run `apiKeyHelper` is not permitted.

### 7. Unattended semantics (I9, `plan.md §10.7`, AC 12.1–12.3)

Every resolution and every Docker, git or `limactl` call has a bounded timeout, runs with stdin `/dev/null` (except the bootstrap pipe), and runs with no TTY. A value in an error message, a fallback, or a wait for a human is a violation. WellForge persists no plaintext credential (`plan.md §10.7`).

### 8. Worker output and redaction (I2, `plan.md §10.8`)

Worker output is stored only in owner-only run-owned files, and never echoed into WellForge logs or traces. WellForge applies **best-effort redaction** of exact granted values in what it displays or exports. This is **not a guarantee**: encoded, split or transformed values evade it (`plan.md §10.8`, AC 3.7). A worker that is granted a value can print, transmit or store it (see Risks).

### 9. Machine credentials for the autonomous profile (WF-008B)

How an autonomous service reads a value with no human present is not decided in WF-008. It belongs to WF-008B (`plan.md §1`, `plan.md §4`, `plan.md §15`). Until WF-008B passes, the only sources are the v1 sources of item 2, given by a trusted caller.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a secret's route from the party that chose it to the process that uses it is decided by convenience rather than by a recorded grant. Authority nobody named reaches a process (an ambient variable, a home-directory file, an inherited descriptor, a value copied from something the worker can read), or a named value reaches a party other than its recipient (an argument list, a metadata record, a log line, an error message, a stored row). When the intended source cannot answer, a different source quietly supplies a value, or the run waits until someone at a keyboard does. Nothing reports the wider exposure, because the run continues and looks successful.

This shape is symmetric, and it recurs in the mirror-image positions:

- **Inbound and outbound.** A grant that arrives from content the worker can influence (a task, a prompt, a repository file naming a variable to forward) is the same fault as a value that leaves through a channel the recipient does not control (a log, an error message, a diagnostic). Both move a value across a boundary without the recorded grant deciding. A declaration written by a component the worker can influence (a required-credential list produced by an adapter) is a request, and treating it as a grant is the same fault in a different place.
- **Authority asserted by the party it is granted to.** An authorization that a request makes about itself (a flag such as "trusted", a field such as "authorized_by", a record the caller writes about its own act) is a self-report. Recognise it wherever an authorization record is read as proof rather than as evidence, and wherever a request's own description is what grants the request.
- **Timing: the authority ended, the delivery did not.** A check that was valid when it ran, followed by a delivery that runs later (after a seal, after the lock is released, or from a controller that paused and resumed), is the same exposure as an ungranted value. The check and the delivery must be one bounded step, or the delivery must re-check authority. Recognise it wherever a check and a send are separated by a pause, a lock release, a retry or a recovery step.
- **Read and write.** A worker that reads its own environment, its home directory or an inherited descriptor is the same exposure as the control plane writing a value into a file, a container configuration or a daemon-visible field. The mechanism differs; the party that can now see the value does not.
- **Remove and retain.** Closing a pipe or unlinking a file does not remove the value from every place it was: an environment block, a daemon attach stream, swap, an earlier log line. Recognise it wherever "we deleted it" is read as "nobody can see it now".
- **Resolve and fall back.** A lookup that fails, followed by any other source, a default, an ambient variable, a prompt or a retry with a wider policy, is the read-side form of the same substitution. Recognise it in every lookup chain, every "if unset, try" branch, and every wait for a human.
- **Grant and runner configuration; allowlist and denylist.** A grant that names the runner's own configuration (search path, loader, proxy, daemon client, interpreter) gives the worker a hand in the process that delivers the credential. The same shape appears when an allowlist is replaced by a denylist: the denylist enumerates what is known to be bad, and every name it does not list passes silently.
- **Diagnostic and success.** The error path is an output channel too. Recognise the shape wherever a failure message includes a value, a value-derived string, or the reason a value was rejected in a way that reveals it.

Recognise it wherever a credential is passed by name and the path from that name to its recipient is not recorded, wherever a missing credential leads to anything other than a named, prompt-free stop, and wherever an authority claim is taken from the party that benefits from it.

## Options considered

### Option A — Declared explicit grant, `env` and `fd` sources, stdin bootstrap, distinct errors, no fallback (chosen)

The control plane resolves each grant from a named source under a timeout, all-or-nothing. Grant names must be in the adapter's declared set. Values reach a container by a bootstrap on stdin, inside one bounded hold under the attempt lock (`plan.md §10`, `plan.md §8.3`).

**Pros:**
- The recipient of every value is named by the trusted caller, checked against the adapter's declaration, and recorded by name and source.
- No value appears in argv, container configuration, daemon metadata, logs, the store, files or diagnostics (AC 3.7).
- Every failure is a distinct, prompt error naming the grant and the source. Nothing waits and nothing launches.
- Harness credentials that are env-deliverable and non-refreshing work without importing the user's `HOME`.

**Cons:**
- Environment credentials are readable by the worker's own uid, and by same-uid host processes for a host run. There is no file path that avoids this (AC 3.8).
- File-refreshing credentials are unavailable to isolated workers (AC 12.4).
- Keychain users must place the value in the caller's environment themselves. The resolver cannot see how the value got there.
- Every adapter must declare the credential names it needs.
- Authorization records are evidence, not proof, until WF-009 and WF-010 exist (`plan.md §5.1`).

### Option B — Keychain resolved now (rejected)

**Pros:** the platform credential store is where macOS users already keep secrets.

**Cons:** querying a locked login keychain in a logged-in session can raise the unlock dialog on the user's screen, and killing `security` on timeout does not dismiss it. `security create-keychain` changes the user's search list. A missing keychain file and a missing item return the same exit code. The non-interactive API has not been verified (`feasibility.md` E8b; `plan.md §15`).

**Rejected** for WF-008. A system-keychain or service-keychain path for the autonomous profile is WF-008B (`plan.md §15`). An operator who resolves a keychain value before launch and places it in the caller's environment is covered by `env`.

### Option C — Command-based resolver (not in v1)

**Pros:** supports rotating or vault-held values without a platform store.

**Cons:** the resolver runs a program whose prompts, output and hangs cannot be controlled. The only bound is the timeout, and a child that ignores signals can outlive it.

**Rejected for v1.** It returns `credential_source_unsupported` (`plan.md §10.2`).

### Option D — Inherit the host environment with a denylist (rejected as the control)

**Pros:** no grant list to maintain, and tools work without listing their variables.

**Cons:** every new credential-bearing variable is exposed until someone denies it, and the failure is silent. The denylist enumerates what is known to be bad, not what is granted.

**Rejected as the control.** The denylist is kept as defence in depth behind the declared allowlist (`plan.md §10.1`).

### Option E — `docker run -e` or `--env-file` (rejected)

**Pros:** simple, and needs no bootstrap in the image.

**Cons:** the values land in `docker inspect` and in the container configuration, which I2 forbids (AC 3.7).

**Rejected.** `plan.md §10.3` requires the bootstrap delivery.

### Option F — Secret files in the workspace (rejected)

**Pros:** works for tools that need a file rather than a variable.

**Cons:** the worker can read the file, the file persists with the workspace, and artifact collection can pick it up. `.worktreeinclude` already shows the copy-and-forget failure (AC 3.4).

**Rejected** for unattended workers (AC 3.4).

### Option G — tmpfs secret file as the delivery path (rejected)

**Pros:** the value never touches the disk, and the bootstrap can remove it after reading.

**Cons:** there is no clean way to write the file on a read-only root filesystem, so the only writer is the bootstrap, which then adds a copy without benefit. The file is readable by the uid, is visible through `/proc/<pid>/root` until unlinked, and tmpfs pages can be swapped unless memory and swap are capped (`plan-history.md` P4; `feasibility.md`, E3).

**Rejected** as the delivery path. Reconsidered only for a harness that needs a credential file.

## Consequences

**Positive:**
- An unattended run has zero credentials unless a trusted caller named them and the adapter declared them. No ambient variable, `HOME` file, SSH socket or helper is read (`plan.md §10.1`, AC 3.3).
- A new credential-bearing variable is refused by default, because it is not on the declared list.
- Every failure is a distinct code that names the grant and the source, returns promptly, and leaves nothing launched (`plan.md §10.2`).
- Delivery and the authority check share one bounded hold, and no credential is sent after release (`plan.md §8.3`).
- Exposure records exist before delivery and survive cancellation, cleanup, retirement and reassignment (`plan.md §10.5`, AC 17.1).
- `RLIMIT_CORE=0` and, on Linux, `PR_SET_DUMPABLE=0` reduce the core-dump and ptrace exposure of the delivering process and the bootstrap before any value is read (`plan.md §5.1`, `plan.md §10.3`).

**Negative / trade-offs:**
- The bootstrap is a second trusted program in the image. It must be shipped, versioned and checked by the runner before use (`plan.md §5`, `plan.md §10.3`).
- The bootstrap `exec`s the child, so in the container the child is the first process (PID 1) and handles signals as PID 1 does. The plan does not state how the worker reaps children or forwards signals; this is open (see Limitations).
- The reserved-name denylist must be kept in step with the runner's own environment. A new runner variable that is not listed is a gap, which is why the denylist is never the only check.
- Keychain users have no in-tool path in v1.
- File-refreshing credentials are not usable for isolated workers until a trusted resolver owns the refresh (`plan.md §15`).
- Machine-credential provisioning for the autonomous profile belongs to WF-008B (`plan.md §1`, `plan.md §4`).
- Authorization is recorded, not proven, in WF-008 (`plan.md §5.1`, `plan.md §10.4`).

**Risks:**
- **Worker disclosure.** A worker can print, transmit or store any value it was granted, and a prompt-injected harness can do so on request. This is a documented limit of the feature (AC 3.8, `plan.md §2`).
- **Host-side readers.** Same-uid host processes can read a host worker's environment. The `host` backend isolates nothing (AC 3.8, `plan.md §3`).
- **Trusted-administrator visibility.** The secret transits the Docker Engine API request and the daemon's attach stream. The host administrator and the daemon are in the trusted computing base (`plan.md §2`).
- **Hang on an unclosed pipe.** A writer that never closes stdin blocks the bootstrap. The bootstrap deadline ends the read. A container that still hangs is cancelled by its recorded id with `kill`, then removed with `DELETE ?force=1&v=1`, never by signalling a client process (`plan.md §6`, `plan.md §8.4`).
- **Stale holder delivery.** A controller that pauses inside the hold keeps the lock. Recovery waits and then may terminate the recorded holder under `plan.md §5.2`. No credential is sent after a seal (`plan.md §8.2`, `plan.md §8.3`, AC 14.6).
- **Network egress.** A granted credential can be sent to any endpoint that the network policy allows. Exfiltration over an allowed network is out of scope (`plan.md §2`). For a cloud-connected harness the model API is itself egress, so such a harness cannot receive its credential until WF-008C (`plan.md §1`, `plan.md §10.4`, `plan.md §11`).
- **Base URL redirection.** `*_BASE_URL` is reserved, so a grant cannot redirect a harness's API traffic (`plan.md §10.1`).
- **Best-effort redaction.** Redaction of worker output is not a guarantee (`plan.md §10.8`, AC 3.7, `plan.md §15`).
- **Authentication unverified.** The delivery is verified with a stand-in harness. Real unattended authentication of Claude Code and Codex is a WF-008B release-gate item and a prerequisite for WF-009 rollout (AC 3.9, `plan.md §1`).

## Limitations and open points

- **Harness relocation variables.** Whether each harness honours the run-owned `CLAUDE_CONFIG_DIR` and `CODEX_HOME` is not stated in the plan (`plan.md §10.3`).
- **Worker process reaping and signal forwarding.** The bootstrap `exec`s the child as PID 1. The plan does not say how the worker reaps children or forwards signals (`plan.md §10.3`).
- **Machine-credential storage** is decided in WF-008B, not here.

## Compliance notes

None. No regulatory or data-residency constraint is stated for this decision.

## Amended 2026-12-09 (final implementation)

- **Pipeline** (`credentials.py`): `prepare` (the grant gate runs before any value is read; resolution is all-or-nothing) then `record_exposures` then `deliver`, which refuses unless every grant has an exposure receipt. A `Prepared` holds values in process memory only, refuses `repr`, pickling and dict conversion, and persists nothing. Python cannot wipe a `str`, so memory clearing is best effort.
- **Names and sources.** Grant names match `^[A-Z][A-Z0-9_]{0,63}$`; the denylist is exact names (`PATH`, `HOME`, `NODE_OPTIONS`, `BASH_ENV`, CA-bundle variables, and so on), prefixes (`LD_`, `DYLD_`, `PYTHON`, `DOCKER_`, `GIT_`, `SSH_`, `OTEL_`, `PIP_`, `UV_`, `NPM_CONFIG_`) and suffixes (`_BASE_URL`, `_PROXY`, `_INDEX_URL`, `_REGISTRY`, `_CA_BUNDLE`), compared case-folded; `adapters/worker-image/bootstrap.py` carries the same lists and the suite pins them equal. Sources are `env` (read from the caller-supplied mapping, never `os.environ`) and `fd` (bounded, deadline, refuses a TTY); keychain and command sources are `credential_source_unsupported`. A payload is at most 64 KiB and a value at most 16 KiB.
- **Hardening before resolution.** `RLIMIT_CORE=0` and, on Linux, `PR_SET_DUMPABLE=0` are applied in the controller process before any credential is resolved (and again by the image bootstrap before it reads stdin). macOS has no equivalent of `PR_SET_DUMPABLE`; this is stated.
- **Across the process boundary.** `run` and `cleanup` take `--request FILE` in an owner-only scratch directory, deleted afterwards. It carries no credential values: `env` grants are named and read by the controller from its own environment, `fd` grants are refused across the boundary.
- **The autonomous gate** is `authz.check_grants`: a registered authorization verifier (necessary, not sufficient), prerequisites verified now, and a policy of `none` or `run-local` whose enforcement was verified. There is no bypass. The consequence is that **a cloud-connected harness cannot receive its API credential in WF-008** (no model egress under `none`/`run-local`, `unrestricted` never qualifies); it is refused with `network_policy_unsupported` or `capability_unavailable` until WF-008C. See `docs/adr/20261209-autonomous-capability-gate.md`.
- **Exposure records** are written before delivery, names only (source kind, declared lifetime class, declared revocation path, scope note) and screened for secret shapes. WF-008 revokes no credential and reverses no external operation; container termination is not revocation (WF-008B/WF-009, governance WF-010).
- **Redaction** of exact granted values in what WellForge displays or exports is best effort and not a guarantee: encoded, split or transformed values evade it. Host-backend output is copied from the scratch log to `<attempt>/output.log`, capped at 8 MiB and redacted.

## History

- **2026-12-09 - rewritten to the final code (T15).** Rewritten to the final `credentials` and `authz` modules, the request-file boundary and the hardening order.
- **2026-12-07 — aligned to the fourth-review amendments.** `profile` and `scope_note` recorded in each `credential_exposures` row (`plan.md §7.1`); the scope-note open point is closed by that column and removed from Limitations.
- **2026-12-07 — aligned to the consistency-pass plan.** `RLIMIT_CORE=0` and Linux `PR_SET_DUMPABLE=0` restored (control plane and bootstrap); best-effort redaction restored as a non-guarantee (`plan.md §10.8`); name pattern `^[A-Z][A-Z0-9_]{0,63}$` added; the resolver error set completed with `credential_expired` and `credential_interactive_only`; `creation_daemon_epoch` and `daemon_epoch` terms used; the cloud-harness consequence stated (grants only under `none`/`run-local` until WF-008C); the claim that harness API credentials need "rotation is manual" was removed because the plan does not state it; the open points closed by the plan were removed; line citations removed.
- **2026-12-07 — consolidated into `specs/20261207-workspace-isolation/plan.md` (normative; status Proposed, consolidated WF-008 plan in review).** The body now states the design of `plan.md §10` and `plan.md §8.3`. Superseded text was removed:
  - The `PR_SET_DUMPABLE=0` step was removed. `plan.md §10.3` states only `RLIMIT_CORE=0`. The step survives only in `plan-history.md` (F16).
  - The best-effort redaction of worker output was removed. `plan.md` does not state it (see Limitations).
  - The bootstrap name pattern and the `boot_id` check were replaced by the epoch and seal checks of `plan.md §8.2` and `plan.md §8.3`. The name pattern is not fixed in `plan.md`.
  - The harness-gate citations were updated to AC-3.9 `plan.md` and to `plan.md §10.6`.
  - Machine-credential provisioning is recorded as WF-008B, as in `plan.md §1` and `plan.md §4`.
  - The policy condition for grants is stated in full (`plan.md §10.4`).
- **Earlier revisions (historical evidence, not normative):**
  - Plan revision 3 (status "Proposed (WF-008 plan revision 3 in review)"): trusted invocation boundary (Q5, D4), one bounded credential hold (Q3), the gate and provisioning move to WF-008B. Sources: `spec.md:460-549`, `plan.md` of that revision, `design-rereview.md:7-17` (DR2 F1).
  - Plan revision 2 (`plan-history.md`): the allowlist against `LaunchSpec.required_credential_names`, the denylist additions (F15, `design-review.md:24`), the pinned bootstrap path (F16), and the `*_BASE_URL` reservation. Source: `design-review.md` (DR1).
  - The third review (`design-review-3.md`, DR3 F2) recorded that the "autonomous production profile unavailable" rule was a statement, not code. This led to the code-level gate in §4.
  - Authentication evidence: `auth-research.md`. Delivery evidence: `feasibility.md` E3 (no value in `docker inspect`, logs or container filesystem) and E8b (`env`/`fd` resolver cases).
  - Full superseded text and revision responses: `specs/20261207-workspace-isolation/plan-history.md`.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
