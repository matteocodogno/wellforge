# 20261207 — Credentials Reach a Worker Only by Named Grant, Delivered on Stdin; v1 Resolves `env` and `fd` Only

**Date:** 2026-12-07  
**Status:** Proposed (WF-008 spec approved 2026-12-07; plan in review)  
**Deciders:** WellForge maintainer (WF-008 owner; the spec was approved by the maintainer on 2026-12-07, `specs/20261207-workspace-isolation/spec.md:4-6`)  
**Project:** wellforge (`specs/20261207-workspace-isolation/`; planned `wellforge-plugin/scripts/forgeworker/credentials.py` and `adapters/worker-image/bootstrap.py`)

---

## Context

Routine execution is unattended: no TTY, no active GUI session, possibly a locked login keychain. A credential source that needs interaction is unavailable by definition, and a hang, a fallback to another source or to the host environment, or a value leaking into an error message are all treated as violations (`spec.md:74-81`, I9 at `spec.md:136-141`). Today a worker inherits the user's environment, `HOME`, SSH agent and credential helpers, and `StartRequest` has no env or network field through which a bounded set of credentials could be delivered (`spec.md:15-29`; `adapters/runtime/wellforge_harness/interface.py:98-107`). The `.worktreeinclude` copy of `.env*` files is acceptable for an interactive session the user watches, and not for an unattended worker that runs model-generated actions (`spec.md:21-25`, D3 at `spec.md:434`).

## Decision

We will give an unattended worker zero credentials by default, and only the named credentials a trusted caller grants for that run, each with an explicit source. v1 resolves two sources, `env` and `fd`; every other source is refused, and delivery into a container is a trusted stdin bootstrap in the reference image.

1. **Grants come from the trusted caller only.** Grants are accepted from API or CLI arguments (`--grant NAME=env:VAR`, `--grant NAME=fd:N`), never from workflow, task or agent-generated content (AC-3.2, `spec.md:197-199`; CLI at `plan.md:158-160`). Each grant names exactly one source. A grant whose name is reserved (`PATH`, `LD_*`, `DYLD_*`, proxy variables, `DOCKER_*`, `GIT_*`, `PYTHON*`, or any runner configuration) is refused with `grant_reserved` before any source is read (`spec.md:199-200`; `plan.md:153`).

2. **Sources.**
   - `env` reads the named variable from the environment the trusted caller supplies. The resolver reads a mapping passed by the caller, not the process environment of the worker or the user's `HOME` (`feasibility.md:227-229`, E8b prototype).
   - `fd` reads a JSON object `{name: value}` from an inherited file descriptor or stdin hand-off provided by the trusted caller. The read is bounded in size, runs under a deadline, and is refused if the descriptor is a terminal (`feasibility.md:227-229`).
   - Keychain and command resolvers return `credential_source_unsupported` in WF-008. Any unrecognised source type also returns it.

3. **Resolution is all-or-nothing and bounded.** Each grant is resolved under a timeout. A failure on any grant aborts the whole resolution: there is no partial environment and nothing is launched (lifecycle step 2, `plan.md:71-72`; `feasibility.md:244`). Resolved values are held in memory only, and their `repr` is redacted (`plan.md:140`). Errors use the closed set (`plan.md:150-156`) and always name the grant and the source (`env:VAR`, `fd:N`), never a value:

   | Code | Raised when | Notes |
   |---|---|---|
   | `credential_unavailable` | the source has no usable value: variable unset or empty, `fd` name absent, descriptor not open, payload malformed | `detail.reason` distinguishes the causes; a malformed payload is not echoed (prototype cases, `feasibility.md:117`, `230-237`) |
   | `credential_timeout` | the source did not answer within its bound (for example an `fd` writer that never closes) | the bound is an implementation constant; the sources do not fix its value |
   | `credential_source_unsupported` | keychain, command, or an unknown source type | the source is refused, not attempted |
   | `credential_locked` | — | no v1 source can return it; it stays in the closed set so that a later interactive store reports locking distinctly rather than as "unavailable" (inference) |

4. **No fallback, and no waiting on a human.** No source falls back to another source, to the host environment beyond the named variable, to an interactive method, to the `host` backend or to a weaker policy (`spec.md:136-141`; AC-12.2 at `spec.md:399-401`). An interaction that never arrives is `credential_timeout`, never a prompt.

5. **Delivery into a container is a trusted stdin bootstrap.** The reference image ships a bootstrap at `/opt/wellforge/bootstrap` (`plan.md:54-55`; P4 at `plan.md:19`). The control plane writes one JSON object to the bootstrap's stdin and closes the pipe itself. The bootstrap reads under a read deadline and a size bound, refuses an empty, unterminated or malformed payload with a distinct exit status and no echo, validates each name (`^[A-Z][A-Z0-9_]{0,63}$`), refuses reserved names, closes its own stdin, builds the child environment from the AC-3.1 allowlist (`PATH` from trusted executable locations, `LANG`, `TZ`, a run-owned `HOME`, a run temp dir) plus the grants, and `exec`s the child (`spec.md:194-196`; `feasibility.md:103`). The bootstrap is trusted code in a read-only image; nothing in the workspace can replace it.

6. **No value is ever written to a place a grant does not reach.** Values do not appear in argv, `docker run -e`, `--env-file`, container labels or configuration, `docker inspect`, logs, the WF-007 store (which records grant names and sources only), exports, diagnostics, the workspace or any tmpfs file (I2 at `spec.md:110-118`; AC-3.7 at `spec.md:210-217`; measured zero occurrences in `docker inspect`, logs and the container filesystem, `feasibility.md:105-116`). The `host` backend builds the child environment explicitly from the same allowlist and grants; that is environment construction only, and it makes no isolation claim (`spec.md:92`, AC-1.3).

7. **Worker output is handled as secret-bearing.** Worker output and artifacts are stored only in run-owned, owner-only locations and are never echoed into control-plane logs or traces. Granted values are redacted from them on a best-effort basis; this is explicitly not a guarantee (encoded, split or transformed values evade it, I2 at `spec.md:114-118`).

8. **Supported harness credentials.** Unattended workers may use only credentials that are delivered by environment and need neither interaction nor a write-back to a file (AC-12.4, `spec.md:405-411`; `auth-research.md:8-13`, `21-26`):
   - Claude Code: `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`.
   - Codex CLI: `CODEX_API_KEY`.

   `CLAUDE_CODE_OAUTH_TOKEN` is valid for one year and cannot be refreshed; its expiry is an explicit, actionable worker failure, and rotation is manual (`auth-research.md:13`, `32`). Credentials that refresh themselves into a file are refused for isolated workers: the Codex ChatGPT-plan `auth.json` and Claude `/login` file credentials (`spec.md:408-411`; `auth-research.md:30-31`). A harness-run `apiKeyHelper` is not permitted for an unattended worker (`feasibility.md:129`). The worker's HOME is run-owned and empty; the user's HOME and configuration are never imported (AC-3.9, `spec.md:218-220`).

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a secret's route from the party that chose it to the process that uses it is decided by convenience rather than by a recorded grant. Authority nobody named reaches a process (an ambient variable, a home-directory file, an inherited descriptor, a value copied from something the worker can read), or a named value reaches a party other than its recipient (an argument list, a metadata record, a log line, an error message, a stored row). When the intended source cannot answer, a different source quietly supplies a value, or the run waits until someone at a keyboard does. Nothing reports the wider exposure, because the run continues and looks successful.

This shape is symmetric, and it recurs in the mirror-image positions:

- **Inbound and outbound.** A grant that arrives from content the worker can influence (a task, a prompt, a repository file naming a variable to forward) is the same fault as a value that leaves through a channel the recipient does not control (a log, an error message, a diagnostic that echoes it). Both move a value across a boundary without the recorded grant deciding.
- **Read and write.** A worker that reads its own environment, its home directory or an inherited descriptor is the same exposure as the control plane writing a value into a file, a container configuration or a daemon-visible field. The mechanism differs; the party that can now see the value does not.
- **Remove and retain.** Closing a pipe or unlinking a file does not remove the value from every place it was: an environment block, a daemon attach stream, swap, an earlier log line. Recognise it wherever "we deleted it" is read as "nobody can see it now".
- **Resolve and fall back.** A lookup that fails, followed by any other source, a default, an ambient variable, a prompt or a retry with a wider policy, is the read-side form of the same substitution: a credential from a place nobody chose. Recognise it in every lookup chain, "if unset, try" branch, and wait for a human.
- **Grant and runner configuration.** A grant that names the runner's own configuration (search path, loader, proxy, daemon client, interpreter) gives the worker a hand in the process that delivers the credential. Recognise it wherever caller-supplied names become the environment of a trusted process.
- **Diagnostic and success.** The error path is an output channel too. Recognise the shape wherever a failure message includes a value, a value-derived string, or the reason a value was rejected in a way that reveals it.

Recognise it wherever a credential is passed by name and the path from that name to its recipient is not recorded, and wherever a missing credential leads to anything other than a named, prompt-free stop.

## Options considered

### Option A — Explicit grant, `env` and `fd` sources, stdin bootstrap, distinct errors, no fallback (chosen)

The control plane resolves each grant from a named source under a timeout, all-or-nothing, and delivers values to a container by a bootstrap on stdin.

**Pros:**
- The recipient of every value is named by the trusted caller and recorded by name and source.
- No value appears in argv, inspect output or logs (measured in E3); the store is designed to hold names and sources only (AC-3.7).
- Every failure is a distinct, prompt error that names the grant and source; nothing waits.
- Harness credentials that are env-deliverable and non-refreshing work without importing the user's HOME.

**Cons:**
- Environment credentials are readable by the worker's own uid (`/proc/1/environ` of the exec'd child), and by the same-uid processes of a host worker; there is no clean file path that avoids this (E3 caveat 1, `feasibility.md:120`; AC-3.8).
- File-refreshing credentials are unavailable to isolated workers (`spec.md:408-411`).
- Keychain users must place the value in the caller's environment themselves; the resolver cannot see how the value got there.

### Option B — Keychain resolved now (rejected)

**Pros:** the platform credential store is where macOS users already keep secrets.

**Cons:** querying a locked login keychain in a logged-in session can raise the system unlock dialog on the user's screen, and killing `security` on timeout does not guarantee the dialog is dismissed (`feasibility.md:246`). `security create-keychain` adds the new keychain to the user's search list, a persistent change outside any sandbox (`feasibility.md:246`). A missing keychain file and a missing item both return exit 44, so the two cannot be told apart by code (`feasibility.md:246`). The non-interactive API (Security.framework with interaction disallowed) is unverified (`feasibility.md:246`). The E8b mock tests prove the resolver's mapping only, not macOS behaviour.

**Rejected** for WF-008 (P5 at `plan.md:20`; AC-12.2 at `spec.md:397-401`). An operator who resolves a keychain value before launch and places it in the caller's environment is covered by `env`; this is not a keychain resolver.

### Option C — Command-based resolver configured by the trusted operator (not in v1)

**Pros:** supports rotating or vault-held values without a platform store; AC-12.2 names it as a possible source.

**Cons:** the resolver runs a program whose prompts, output and hangs it cannot control; the only bound is the timeout, and a child that ignores signals can outlive it (E8 A3 shows the same hazard for an unclosed pipe, `feasibility.md:221`). The caller decision lists it with keychain without a separate reason; the reason given here is inferred from the same hazard.

**Rejected for v1**, returns `credential_source_unsupported`.

### Option D — Inherit the host environment with a denylist (rejected)

**Pros:** no grant list to maintain; tools work without listing their variables.

**Cons:** every new credential-bearing variable is exposed until someone remembers to deny it, and the failure is silent. The denylist is the wrong shape: it enumerates what is known to be bad instead of what is granted (`spec.md:194-196`; D3 at `spec.md:434`).

**Rejected.** The reserved-name refusal in Decision 1 is a separate, small denylist that protects runner configuration from grants. It is not a substitute for the allowlist.

### Option E — `docker run -e` or `--env-file` (rejected)

**Pros:** simple; no bootstrap in the image.

**Cons:** the values land in `docker inspect` and the container configuration, which is the exact exposure I2 forbids (`plan.md:19`; `spec.md:110-118`).

**Rejected** (P4).

### Option F — Secret files in the workspace (rejected)

**Pros:** works for tools that need a file rather than a variable.

**Cons:** the worker can read the file, and the file persists on disk with the workspace and is exposed to artifact collection (reason inferred from the threat model; the caller decision records the rejection without a reason). `.worktreeinclude` already demonstrates the copy-and-forget failure (`spec.md:21-25`).

**Rejected** for unattended workers (AC-3.4, `spec.md:203-204`).

### Option G — tmpfs secret file (rejected as the delivery path)

**Pros:** the value never touches the disk and can be removed by the bootstrap after reading.

**Cons:** no clean way to write the file exists on a read-only root filesystem; `docker cp` is refused there, so the only writer is the bootstrap itself, which then adds a copy with no benefit (`feasibility.md:126`). The file is readable by the uid and visible through `/proc/<pid>/root` until unlinked, and tmpfs pages can be swapped unless memory and swap are capped (`feasibility.md:126`).

**Rejected** as the delivery path (P4). Reconsidered only for a harness that needs a credential file (`feasibility.md:280`).

## Consequences

**Positive:**
- An unattended run has zero credentials unless a trusted caller named them; no ambient variable, HOME file, SSH socket or helper is read.
- Every failure is a distinct code that names the grant and source, returns promptly, and leaves nothing launched.
- Values are kept out of argv, container configuration, inspect output, logs and the store, and this is tested by grep over every artifact (I2).

**Negative / trade-offs:**
- The bootstrap is a second trusted program in the image. It must be shipped, versioned and checked by the runner before use (`plan.md:24`, P9).
- The bootstrap `exec`s the child, so the child is PID 1: it does not reap zombies and ignores signals it has no handler for. The container profile should run an init process before the bootstrap when the child spawns processes (E3 caveat 2, `feasibility.md:121`; P7).
- The image's own environment defaults appear in `Config.Env`. The container backend compares them with the image's declared environment and refuses extras (E3 caveat 5, `feasibility.md:124`).
- Keychain users have no in-tool path in v1.
- File-refreshing credentials are not usable for isolated workers until a trusted resolver owns the refresh (follow-up).
- The reserved-name list is a denylist and must be maintained alongside the runner's own environment; a new runner variable that is not listed is a gap.

**Risks:**
- **Worker disclosure.** A worker can print, transmit or store any value it was granted, and a prompt-injected harness can do so on request. This is the documented limit of the feature, not a defect (AC-3.8; out of scope at `spec.md:83-86`).
- **Redaction is best-effort.** Encoded, split or transformed values evade it (I2). Mitigation: owner-only storage and no echo into control-plane logs; redaction is not relied on.
- **Host-side readers.** Same-uid host processes can read a host worker's environment, and the host backend isolates nothing (`spec.md:94`; AC-3.8).
- **Trusted-admin visibility.** The secret transits the `docker` client and the daemon's attach stream. Host and Docker administrators can see it (E3 caveat 4, `feasibility.md:123`). They are in the trusted computing base (`spec.md:69-72`).
- **Hang on an unclosed pipe.** A writer that never closes stdin blocks the bootstrap. The bootstrap's own deadline ends the read, and a container that hangs anyway is cancelled by its id with `docker kill` and removed with `-v`, never by signalling the CLI (E8 A3, `feasibility.md:221`, `282`).
- **Network egress.** A granted credential can be sent to any endpoint the network policy allows. For a cloud-connected harness the model API is itself egress (AC-4.8, `feasibility.md:131`).
- **Base URL redirection (open).** `ANTHROPIC_BASE_URL` is not in the reserved list in the sources. E3 recommends treating it like a proxy variable, caller-set only (`feasibility.md:129`). This ADR does not decide it; the plan must add it to the reserved list or justify its exclusion.
- **Harness configuration directories (open).** Whether `CLAUDE_CONFIG_DIR` or `CODEX_HOME` must be set for a headless run is unverified and is left to the adapter spike (`auth-research.md:17`; `feasibility.md:130`).
- **Authentication unverified.** The compatibility of the harness credentials was analysed from documentation only. No API call was made; the claim is compatibility of delivery, not a successful authenticated run (`feasibility.md:128`).

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
