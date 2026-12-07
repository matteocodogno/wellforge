# 20261207 — Credentials Reach a Worker Only by Named Grant, Delivered on Stdin; v1 Resolves `env` and `fd` Only

**Date:** 2026-12-07  
**Status:** Proposed (WF-008 plan revision 3 in review)  
**Deciders:** WellForge maintainer (WF-008 owner; the spec was approved by the maintainer on 2026-12-07, `specs/20261207-workspace-isolation/spec.md:4-6`; the decomposition and decisions D1–D9 are at `spec.md:460-549`)  
**Project:** wellforge (`specs/20261207-workspace-isolation/`; citations below without a path refer to that directory. Planned files: `wellforge-plugin/scripts/forgeworker/credentials.py` and `adapters/worker-image/bootstrap.py`)

---

## Context

Routine execution is unattended: no TTY, no active GUI session, possibly a locked login keychain. A credential source that needs interaction is unavailable by definition. A hang, a fallback to another source or to the host environment, or a value leaking into an error message are all violations (`spec.md:74-82`; I9 at `spec.md:177-181`). Today a worker inherits the user's environment, `HOME`, SSH agent and credential helpers, and `StartRequest` has no env or network field through which a bounded set of credentials could be delivered (`spec.md:15-29`; `adapters/runtime/wellforge_harness/interface.py:98-107`). The `.worktreeinclude` copy of `.env*` files is acceptable for an interactive session the user watches, and not for an unattended worker that runs model-generated actions (`spec.md:21-25`; D3 at `spec.md:580`). Isolated credential delivery applies only in the autonomous isolated profile; the `host` backend exists only in the trusted-development profile (`spec.md:88-102`). Plan revision 3 binds the grant decision to a trusted invocation boundary: only a process running as the control-plane identity may grant, and an authorization record it writes is evidence, not proof (D4, `spec.md:504-510`; Q5, `plan.md:678-686`).

## Decision

We will give an unattended worker zero credentials by default, and only the credentials a trusted caller grants by name for that run, each with one explicit source. A grant is valid only if its name is one the adapter declared in the run's `LaunchSpec.required_credential_names`, and the reserved-name denylist applies on top of that as defence in depth. v1 resolves two sources, `env` and `fd`; every other source is refused, and delivery into a container is a trusted stdin bootstrap at `/opt/wellforge/bootstrap.py` in the reference image.

1. **Grants come from the trusted caller only, and must be declared.** Grants are accepted from API or CLI arguments (`--grant NAME=env:VAR`, `--grant NAME=fd:N`; `plan.md:209`), never from workflow, task or agent-generated content (AC-3.2, `spec.md:238-241`). Each grant names exactly one source. The adapter's `required_credential_names` is a request for what the run may need, not a grant: a grant whose name is outside that declared set is refused before any source is read (allowlist; F15, `plan.md:303`). The closed error set does not yet name a code for this refusal (`plan.md:202-203`); the plan must add one. A grant whose name is reserved is refused with `grant_reserved` before any source is read (`plan.md:202-203`).
   - The trusted caller is a process running as the control-plane identity on the node. WF-008's CLI and library refuse to run as root and, in the autonomous profile, refuse unless the effective uid is the configured service identity (Q5, `plan.md:680-682`).
   - A grant, and an `unrestricted` network policy, require a caller-side authorization record (who authorized, when, and the scope). WF-008 records that record but does not treat it as proof of authority: a caller-supplied flag is not authentication (Q5, `plan.md:683-685`; D4, `spec.md:504-510`). Authenticating remote requests and authorizing callers is WF-009; policy and approval are WF-010 (`spec.md:471-473`). Until those exist, the autonomous production profile is unavailable.

2. **Reserved names: a denylist as defence in depth.** The denylist is checked for every grant, including names that pass the allowlist. It covers `PATH`; `LD_*` and `DYLD_*`; `PYTHON*`; proxy variables (`HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`, `ALL_PROXY`, in any case); `DOCKER_*`; `GIT_*`; `SSH_*`; `HOME`; `TMPDIR`; `*_BASE_URL` (for example `ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL`); `CLAUDE_CONFIG_DIR`; `CODEX_HOME`; `NODE_OPTIONS`; `BASH_ENV`; `ENV`; and the reviewer's additions (F15, `design-review.md:24`): CA bundle variables, `OTEL_*`, package-index URLs, `JAVA_TOOL_OPTIONS`, `PERL5OPT`, `RUBYOPT`, `ANTHROPIC_CUSTOM_HEADERS` and `ZDOTDIR` (`plan.md:40-46`). The runner sets `HOME`, `CLAUDE_CONFIG_DIR` and `CODEX_HOME` itself, to run-owned tmpfs locations with mode 0700 (`plan.md:44-47`). The bootstrap applies the same denylist. The denylist is not the control: a denylist that is the only check fails silently for every name it does not list.

3. **Sources.**
   - `env` reads the named variable from a mapping the trusted caller passes to the resolver. It does not read the worker's process environment, the control plane's process environment or `HOME` (`feasibility.md:228`, E8b prototype; `plan.md:190`).
   - `fd` reads a JSON object `{name: value}` from an inherited file descriptor or stdin hand-off provided by the trusted caller. The read is bounded in size, runs under a deadline, and is refused if the descriptor is a terminal (`feasibility.md:228`).
   - Keychain and command resolvers return `credential_source_unsupported` in WF-008, and so does any unrecognised source type (`plan.md:20`, P5; Options B and C below).

4. **Resolution is all-or-nothing, bounded and prompt-free.** Each grant is resolved under a timeout; the bound is an implementation constant that the sources do not fix. A failure on any grant aborts the whole resolution: there is no partial environment and nothing is launched (lifecycle step 2, `plan.md:121-122`; I9 at `spec.md:177-181`). Resolved values are held in memory only, and their `repr` is redacted (`plan.md:190`). Errors use the closed set (`plan.md:202-203`) and always name the grant and the source (`env:VAR`, `fd:N`), never a value:

   | Code | Raised when | Notes |
   |---|---|---|
   | `credential_unavailable` | the source has no usable value: variable unset or empty, `fd` name absent, descriptor not open, payload malformed | `detail.reason` distinguishes the causes; a malformed payload is not echoed (E8b cases, `feasibility.md:227-246`) |
   | `credential_timeout` | the source did not answer within its bound (for example an `fd` writer that never closes) | an interaction that never arrives is a timeout, never a prompt (`feasibility.md:221`, E8 A3) |
   | `credential_source_unsupported` | keychain, command, or an unknown source type | the source is refused, not attempted |
   | `credential_locked` | no v1 source can return it | kept in the closed set so that a later interactive store reports locking distinctly rather than as "unavailable"; tested only through an injected resolver (AC-12.3, `plan.md:503`) |

5. **No fallback, and no waiting on a human.** No source falls back to another source, to the host environment beyond the named variable, to an interactive method, to the `host` backend or to a weaker policy (I1 at `spec.md:139-143`; I9 at `spec.md:177-181`; AC-12.2 at `spec.md:436-442`). Negative tests for unavailable, locked, expired and interactive-only sources run through injected resolver behaviour (AC-12.3, `plan.md:503`), because the v1 sources cannot naturally reach those states. Tests assert no fallback, no launch and no value in any output.

6. **Delivery into a container is one bounded hold under the attempt lock.** The reference image ships the bootstrap at `/opt/wellforge/bootstrap.py` (P4, `plan.md:19`; P9, `plan.md:24`). The control plane runs it as `/usr/local/bin/python3 -I -S /opt/wellforge/bootstrap.py`, always from the image and never from the workspace; nothing in the workspace can replace it (`plan.md:304`; F16, `design-review.md:25`). The `-I` flag prevents a planted module in the current directory from being imported. Before writing the payload, the control plane sets `RLIMIT_CORE=0` and, on Linux when available, `PR_SET_DUMPABLE=0`, so a core dump cannot hold a grant (`plan.md:304`). The control plane writes one JSON object to the bootstrap's stdin and closes the pipe itself. The bootstrap reads under a deadline and a size bound; it refuses an empty, unterminated or malformed payload with a distinct exit status and no echo; it validates each name against `^[A-Z][A-Z0-9_]{0,63}$`; it refuses reserved names; it closes its own stdin; it builds the child environment from the AC-3.1 allowlist (`PATH` from trusted executable locations, `LANG`, `TZ`, a run-owned `HOME`, a run temp directory; `spec.md:235-237`) plus the grants; and it `exec`s the child (`feasibility.md:103`).
   - The write happens inside one bounded credential-bootstrap hold under the attempt operation lock, after the seal check and the `boot_id` check: attach (stdin, stdout and stderr) → start → write the grants JSON → close stdin, all bounded by T_boot. The lock is then released (Q3, `plan.md:639`; `plan.md:645-646`).
   - No credential byte is sent after the hold is released. A controller that has lost authority, because recovery has sealed the attempt or because it resumed from a pause, cannot send a credential or any other mutating request (`plan.md:647-651`).

7. **No value is written to a place a grant does not reach.** Values do not appear in argv, `docker run -e`, `--env-file`, container labels or configuration, `docker inspect`, logs, the WF-007 store (which records grant names and sources only), exports, diagnostics, the workspace or any tmpfs file (I2 at `spec.md:144-152`; AC-3.7 at `spec.md:251-258`). E3 measured zero occurrences in `docker inspect`, container logs and the container filesystem (`feasibility.md:105-116`). The `host` backend builds the child environment explicitly from the same allowlist and grants. That is environment construction only: it makes no isolation claim, the worker can read every file and socket the operator's uid can (`spec.md:121-131`, matrix), and it is available only in the trusted-development profile (AC-1.3, `plan.md:486`; `spec.md:90-92`).

8. **Worker output is handled as secret-bearing.** Worker output and artifacts are stored only in run-owned, owner-only locations and are never echoed into control-plane logs or traces. Granted values are redacted from them on a best-effort basis; that is explicitly not a guarantee, because encoded, split or transformed values evade it (I2 at `spec.md:144-152`).

9. **Supported harness credentials.** Unattended workers may use only credentials that are delivered by environment and need neither interaction nor a write-back to a file (AC-12.4, `spec.md:446-452`; `auth-research.md:8-13`, `21-26`):
   - Claude Code: `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`.
   - Codex CLI: `CODEX_API_KEY`.

   `CLAUDE_CODE_OAUTH_TOKEN` is valid for one year and cannot be refreshed (`auth-research.md:13`, `32`). Its expiry is an explicit, actionable worker failure, and rotation is manual. Credentials that refresh themselves into a file are refused for isolated workers: the Codex ChatGPT-plan `auth.json` and the Claude `/login` file credentials (AC-12.4; `auth-research.md:30-31`). A harness-run `apiKeyHelper` is not permitted for an unattended worker (`feasibility.md:129`). The worker's `HOME` is run-owned and empty, and the user's `HOME` and configuration are never imported (AC-3.3, `spec.md:242-244`; AC-3.9, `spec.md:259-261`).

10. **Verification is by stand-in; real authentication is a WF-008B prerequisite.** WF-008 proves the bootstrap and environment-only delivery with a stand-in harness (AC-3.9 at WF-008, `plan.md:704`). Real unattended authentication and execution of Claude Code and Codex inside a project worker image is a blocking prerequisite before WF-009 rollout and a release-gate item of WF-008B (`plan.md:704`; `spec.md:474-477`). This ADR claims compatibility of delivery. It does not claim a successful authenticated run, because nothing was run against an API (`feasibility.md:128`).

11. **Machine credentials for the autonomous profile are provisioned in WF-008B, not here.** How a service reads a value with no human present (a keychain item readable non-interactively by the service identity, a service-owned file with mode 0600, a secret manager reached with a machine identity, or per-run delivery by an operator) is decided in WF-008B (`spec.md:464-467`; `plan.md:697-721`). This ADR does not choose one, and it does not persist plaintext in WellForge's own state. Until WF-008B passes, the only sources are the v1 sources of item 3, given by a trusted caller.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a secret's route from the party that chose it to the process that uses it is decided by convenience rather than by a recorded grant. Authority nobody named reaches a process (an ambient variable, a home-directory file, an inherited descriptor, a value copied from something the worker can read), or a named value reaches a party other than its recipient (an argument list, a metadata record, a log line, an error message, a stored row). When the intended source cannot answer, a different source quietly supplies a value, or the run waits until someone at a keyboard does. Nothing reports the wider exposure, because the run continues and looks successful.

This shape is symmetric, and it recurs in the mirror-image positions:

- **Inbound and outbound.** A grant that arrives from content the worker can influence (a task, a prompt, a repository file naming a variable to forward) is the same fault as a value that leaves through a channel the recipient does not control (a log, an error message, a diagnostic that echoes it). Both move a value across a boundary without the recorded grant deciding. A declaration written by a component the worker can influence (a required-credential list produced by an adapter) is a request, and treating it as a grant is the same fault in a different place.
- **Authority asserted by the party it is granted to.** An authorization that a request makes about itself (a flag such as "trusted", a field such as "authorized_by", a record the caller writes about its own act) is the same fault as a self-report: the party the control is meant to constrain produces the evidence that the control reads. Recognise it wherever an authorization record is read as proof rather than as evidence, and wherever a request's own description is what grants the request.
- **Timing: the authority ended, the delivery did not.** A grant that was valid when it was checked, followed by a delivery that runs later (after a seal, after the lock is released, or from a controller that paused and resumed) is the same exposure as an ungranted value. The check and the delivery must be in one bounded step, or the delivery must re-check authority. Recognise it wherever a check and a send are separated by a pause, a lock release, a retry or a recovery step.
- **Read and write.** A worker that reads its own environment, its home directory or an inherited descriptor is the same exposure as the control plane writing a value into a file, a container configuration or a daemon-visible field. The mechanism differs; the party that can now see the value does not.
- **Remove and retain.** Closing a pipe or unlinking a file does not remove the value from every place it was: an environment block, a daemon attach stream, swap, an earlier log line. Recognise it wherever "we deleted it" is read as "nobody can see it now".
- **Resolve and fall back.** A lookup that fails, followed by any other source, a default, an ambient variable, a prompt or a retry with a wider policy, is the read-side form of the same substitution: a credential from a place nobody chose. Recognise it in every lookup chain, every "if unset, try" branch, and every wait for a human.
- **Grant and runner configuration; allowlist and denylist.** A grant that names the runner's own configuration (search path, loader, proxy, daemon client, interpreter) gives the worker a hand in the process that delivers the credential. Recognise it wherever caller-supplied names become the environment of a trusted process. The same shape appears when an allowlist is replaced by a denylist: the denylist enumerates what is known to be bad, and every name it does not list passes silently.
- **Diagnostic and success.** The error path is an output channel too. Recognise the shape wherever a failure message includes a value, a value-derived string, or the reason a value was rejected in a way that reveals it.

Recognise it wherever a credential is passed by name and the path from that name to its recipient is not recorded, wherever a missing credential leads to anything other than a named, prompt-free stop, and wherever an authority claim is taken from the party that benefits from it.

## Options considered

### Option A — Declared explicit grant, `env` and `fd` sources, stdin bootstrap, distinct errors, no fallback (chosen)

The control plane resolves each grant from a named source under a timeout, all-or-nothing. Grant names must be in the adapter's declared set. Values reach a container by a bootstrap on stdin, inside one bounded hold under the attempt lock.

**Pros:**
- The recipient of every value is named by the trusted caller, checked against the adapter's declaration, and recorded by name and source.
- No value appears in argv, inspect output, configuration or logs (measured in E3); the store holds names and sources only (AC-3.7).
- Every failure is a distinct, prompt error that names the grant and source; nothing waits.
- Harness credentials that are env-deliverable and non-refreshing work without importing the user's `HOME`.

**Cons:**
- Environment credentials are readable by the worker's own uid (`/proc/1/environ` of the exec'd child), and by the same-uid processes of a host run. There is no clean file path that avoids this (E3 caveat 1, `feasibility.md:120`; AC-3.8).
- File-refreshing credentials are unavailable to isolated workers (AC-12.4).
- Keychain users must place the value in the caller's environment themselves; the resolver cannot see how the value got there.
- Every adapter must declare the credential names it needs. A declared-name list is one more contract to keep in step with the adapter.
- The closed error set has no code for an undeclared grant yet (`plan.md:202-203`).
- Authorization records are evidence, not authentication, until WF-009 and WF-010 exist (Q5, `plan.md:683-685`).

### Option B — Keychain resolved now (rejected)

**Pros:** the platform credential store is where macOS users already keep secrets.

**Cons:** querying a locked login keychain in a logged-in session can raise the system unlock dialog on the user's screen, and killing `security` on timeout does not guarantee the dialog is dismissed (`feasibility.md:246`). `security create-keychain` adds the new keychain to the user's search list, a persistent change outside any sandbox (`feasibility.md:246`). A missing keychain file and a missing item both return exit 44, so the two cannot be told apart by code (`feasibility.md:246`). The non-interactive API (Security.framework with interaction disallowed) is unverified (`feasibility.md:246`). The E8b mock tests prove the resolver's mapping only, not macOS behaviour.

**Rejected** for WF-008 (P5 at `plan.md:20`; AC-12.2 at `spec.md:436-442`). An operator who resolves a keychain value before launch and places it in the caller's environment is covered by `env`; this is not a keychain resolver. A system-keychain or service-keychain path for the autonomous profile is deferred to WF-008B (item 11 below; `spec.md:464-467`).

### Option C — Command-based resolver configured by the trusted operator (not in v1)

**Pros:** supports rotating or vault-held values without a platform store; AC-12.2 names it as a possible source.

**Cons:** the resolver runs a program whose prompts, output and hangs it cannot control. The only bound is the timeout, and a child that ignores signals can outlive it (E8 A3 shows the same hazard for an unclosed pipe, `feasibility.md:221`).

**Rejected for v1**; returns `credential_source_unsupported`. The reason is the hazard above; the caller decision lists it with keychain, and the hazard is what this ADR records.

### Option D — Inherit the host environment with a denylist (rejected as the control)

**Pros:** no grant list to maintain; tools work without listing their variables.

**Cons:** every new credential-bearing variable is exposed until someone remembers to deny it, and the failure is silent. The denylist is the wrong shape as a primary control: it enumerates what is known to be bad instead of what is granted (AC-3.1, `spec.md:235-237`; D3 at `spec.md:580`).

**Rejected as the control.** The denylist in Decision 2 is kept as defence in depth behind the declared allowlist. It is not a substitute for it.

### Option E — `docker run -e` or `--env-file` (rejected)

**Pros:** simple; no bootstrap in the image.

**Cons:** the values land in `docker inspect` and the container configuration, which is the exposure I2 forbids (`plan.md:19`; I2 at `spec.md:144-152`).

**Rejected** (P4).

### Option F — Secret files in the workspace (rejected)

**Pros:** works for tools that need a file rather than a variable.

**Cons:** the worker can read the file, and the file persists on disk with the workspace and is exposed to artifact collection (reason inferred from the threat model; the caller decision records the rejection without a reason). `.worktreeinclude` already demonstrates the copy-and-forget failure (`spec.md:21-25`).

**Rejected** for unattended workers (AC-3.4, `spec.md:244-245`).

### Option G — tmpfs secret file (rejected as the delivery path)

**Pros:** the value never touches the disk and can be removed by the bootstrap after reading.

**Cons:** no clean way to write the file exists on a read-only root filesystem; `docker cp` is refused there, so the only writer is the bootstrap itself, which then adds a copy with no benefit (`feasibility.md:126`). The file is readable by the uid and visible through `/proc/<pid>/root` until unlinked, and tmpfs pages can be swapped unless memory and swap are capped (`feasibility.md:126`).

**Rejected** as the delivery path (P4). Reconsidered only for a harness that needs a credential file (`feasibility.md:126`).

## Consequences

**Positive:**
- An unattended run has zero credentials unless a trusted caller named them and the adapter declared them. No ambient variable, `HOME` file, SSH socket or helper is read.
- A new credential-bearing variable is refused by default, because it is not on the declared list. Option D's silent exposure is removed.
- Every failure is a distinct code that names the grant and source, returns promptly, and leaves nothing launched.
- Values are kept out of argv, container configuration, inspect output, logs and the store, and this is tested by grep over every artifact (I2).
- Delivery and the authority check share one bounded hold, and no credential is sent after release (Q3, `plan.md:639`).

**Negative / trade-offs:**
- The bootstrap is a second trusted program in the image. It must be shipped, versioned and checked by the runner before use (P9, `plan.md:24`).
- The bootstrap `exec`s the child, so the child is PID 1: it does not reap zombies and ignores signals it has no handler for. The container profile runs an init process before the bootstrap when the child spawns processes (E3 caveat 2, `feasibility.md:121`; P7, `plan.md:22`).
- The image's own environment defaults appear in `Config.Env`. The container backend compares them with the image's declared environment and refuses extras (E3 caveat 5, `feasibility.md:124`).
- Keychain users have no in-tool path in v1.
- File-refreshing credentials are not usable for isolated workers until a trusted resolver owns the refresh (follow-up).
- The reserved-name list is a denylist and must be maintained alongside the runner's own environment; a new runner variable that is not listed is a gap, which is why it is never the only check.
- **Autonomous-profile provisioning of machine credentials is open and belongs to WF-008B (`spec.md:464-467`; `plan.md:697-721`).** A value that a service must use with no human present is stored somewhere the service can read. The options are evaluated in WF-008B. This ADR neither weakens OS protections nor persists plaintext in WellForge's own state to resolve the tension.
- **Authorization is recorded, not proven, in WF-008.** Grants and `unrestricted` carry an authorization record that a trusted caller writes; remote authentication, caller authorization and policy are WF-009 and WF-010 (Q5, `plan.md:683-685`; `spec.md:471-473`).

**Risks:**
- **Worker disclosure.** A worker can print, transmit or store any value it was granted, and a prompt-injected harness can do so on request. This is the documented limit of the feature, not a defect (AC-3.8, `spec.md:262-264`; out of scope at `spec.md:83-86`).
- **Redaction is best-effort.** Encoded, split or transformed values evade it (I2). Mitigation: owner-only storage and no echo into control-plane logs; redaction is not relied on.
- **Host-side readers.** Same-uid host processes can read a host worker's environment, and the `host` backend isolates nothing (`spec.md:121-131`; AC-3.8).
- **Trusted-administrator visibility.** The secret transits the Docker Engine API request and the daemon's attach stream. Host and Docker administrators can see it (E3 caveat 4, `feasibility.md:123`). They are in the trusted computing base (`spec.md:69-72`).
- **Hang on an unclosed pipe.** A writer that never closes stdin blocks the bootstrap. The bootstrap's own deadline ends the read. A container that hangs anyway is cancelled by its recorded id with a Docker Engine `kill` request and removed by a `DELETE` with `v=1&force=1`, never by signalling a client process (E8 A3, `feasibility.md:221`; E6, `feasibility.md:195`; Q1, `plan.md:566-571`).
- **Stale holder delivery.** A controller that pauses inside the bootstrap hold keeps the lock; recovery waits, then may terminate the recorded holder and proceed. No credential is sent by a controller that has been sealed out (`plan.md:647-651`). Mitigation: the seal check and the `boot_id` check precede the write, and the credential-bootstrap races are negative tests (D9, `plan.md:733-734`).
- **Network egress.** A granted credential can be sent to any endpoint the network policy allows. For a cloud-connected harness the model API is itself egress. `unrestricted` is not an approved production profile for untrusted autonomous cloud-connected workers, and controlled egress is a WF-008C prerequisite (`spec.md:114-117`, `spec.md:468-470`; AC-4.5, `plan.md:707`).
- **Base URL redirection (closed).** `*_BASE_URL` is now in the reserved list (`plan.md:44`), so a grant cannot redirect a harness's API traffic. Whether each harness honours the run-owned relocation variables is still unverified (`plan.md:46-47`; `auth-research.md:17`).
- **Harness configuration directories (open).** Whether `CLAUDE_CONFIG_DIR` or `CODEX_HOME` must be set for a headless run is unverified and is left to the adapter spike (T6; `plan.md:46-47`; `feasibility.md:130`).
- **Authentication unverified.** The compatibility of the harness credentials was analysed from documentation only. No API call was made. The claim is compatibility of delivery, not a successful authenticated run, and real unattended authentication is a WF-008B release-gate item (AC-3.9; `plan.md:704`; `feasibility.md:128`).

---

## History

- **2026-12-07 — rewritten for WF-008 plan revision 2 (status: plan revision 2 in review).** The body now reflects the design review response and the plan revision (`plan.md:281-511`; `design-review.md`):
  - Grants are an allowlist against the adapter's `LaunchSpec.required_credential_names`; the reserved-name denylist stays as defence in depth and gains the reviewer's additions (F15, `plan.md:303`; `design-review.md:24`).
  - The bootstrap is pinned to `/usr/local/bin/python3 -I -S /opt/wellforge/bootstrap.py` from the image, and the control plane sets `RLIMIT_CORE=0` and `PR_SET_DUMPABLE=0` (F16, `plan.md:304`).
  - `*_BASE_URL` is reserved, closing the open base-URL item from the previous body (`plan.md:44`).
  - `host` execution is limited to the trusted-development profile and is environment construction only (R1; AC-1.3, `plan.md:486`).
  - Autonomous-profile credential provisioning is deferred to WF-009 and recorded as a tension, not decided (R6, `plan.md:453-461`).
  - Negative tests for unavailable, locked, expired and interactive-only sources run through injected resolvers (AC-12.3, `plan.md:503`). Real unattended harness authentication is a WF-009 prerequisite (AC-3.9, `plan.md:490`).
  - Citations were corrected to the current line numbers. Several previous citations pointed at the wrong lines, for example I9 and I2.
- **2026-12-07 — revised for WF-008 plan revision 3 (status: Proposed (WF-008 plan revision 3 in review)).** Sources: `spec.md:460-549` (D1–D9), `plan.md:554-744` (Q1–Q6, AC → deliverable, D9 tests), `design-rereview.md:7-17`.
  - Trusted invocation boundary (Q5, `plan.md:678-686`; D4, `spec.md:504-510`): the trusted caller is a process running as the control-plane identity; grants and `unrestricted` require a caller-side authorization record that is recorded, not proof; remote authorization is WF-009 and WF-010. Decision item 1 and Options A were updated (`spec.md:471-473`).
  - One bounded credential-bootstrap hold under the attempt lock, after the seal check and the `boot_id` check: attach → start → grants → close stdin, with no credential bytes after release (Q3, `plan.md:639`; `plan.md:645-651`). Decision item 6 was updated; the stale-holder race is a negative test (D9, `plan.md:733-734`).
  - Machine-credential provisioning for the autonomous profile moved from WF-009 to WF-008B (`spec.md:464-467`; `plan.md:697-721`). Decision item 11 is new; Option B, the Consequences and the Risks were updated. Real unattended harness authentication is a WF-008B release-gate item (`plan.md:704`; `spec.md:474-477`), replacing the WF-009 wording of revision 2.
  - Controlled egress is a WF-008C prerequisite (`spec.md:468-470`; `plan.md:707`), not a WF-009 one.
  - The Failure shape gained two symmetric cases from the trust-boundary review: an authority claim asserted by the party it is granted to, and a check whose authority ends before the delivery (`design-rereview.md:7-17`, F1, and the stale-holder race of `plan.md:647-651`).
  - The Hang risk now names the Docker Engine `kill` and `DELETE` requests rather than the CLI (Q1, `plan.md:566-571`).

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
