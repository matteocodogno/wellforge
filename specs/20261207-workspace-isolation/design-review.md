# Independent adversarial design review — WF-008 (2026-12-07)

Reviewer: a fresh agent with no access to the authors' conclusions beyond the documents under
review (spec, plan, four ADRs, feasibility E1–E10, auth research). Read-only; three harmless
checks under /tmp (deleted), no Docker objects. Labels: PROVEN (reproduced or confirmed from
permissions), PLAUSIBLE (concrete sequence), SPECULATIVE. Reviewer agreement is not evidence.

| id | sev | finding (short) | label |
|---|---|---|---|
| F1 | high | Any process with the operator's uid (every `host` run) defeats the container backend: `~/.docker/run/docker.sock` and `/opt/homebrew/bin` are operator-writable; the SSH agent socket is world-rw and globbable; Linux `docker` group = root. A host run can proxy the socket (sees bootstrap stdin, rewrites creates, forges inspect). `host` I1 "yes" is wrong (absolute-path reads of `~/.config/gh`, `~/.docker/config.json`, the unlocked keychain). | PROVEN (permissions) |
| F2 | high | `unrestricted` reaches the daemon API if exposed on TCP, host services on 0.0.0.0, `host.docker.internal`, cloud metadata (169.254.169.254 = ambient credentials). Real harness workloads need egress, so they land in the weakest column. | PROVEN (E9/E10 controls) |
| F3 | high | Stale holder can `create`+`start` after recovery declared the create `not_done` (lease expired, nonce query found nothing) → two workers for one task; client-side create timeout yields an untracked object later. | PLAUSIBLE |
| F4 | high | WF-007 has no "held resource": a confirmed create is `done` (resolved), so a live container never blocks reassignment. | PLAUSIBLE |
| F5 | high | Daemon identity not recorded; `--config <empty>` makes the CLI use `default → /var/run/docker.sock`, not the checked `desktop-linux` context; a re-pointed socket turns "not found" into false "gone". | PROVEN (`context ls`) |
| F6 | med-high | Dirty-source check (`git status`, even `diff-index`) runs the source repo's `core.fsmonitor`; snapshot recipe writes into the source object store. Fetch-by-sha already ignores uncommitted changes. | PROVEN |
| F7 | med-high | Runs root inside `<git-common-dir>`: worker-written `workspace/.git/config` (`core.fsmonitor`) executes in the operator's prompt/IDE; unbounded bind mount on the same FS as the WF-007 store → a worker can fill the disk and stop lease renewal. | PLAUSIBLE |
| F8 | med | AC-6.3 uncollectable without running git in the worker's repo; quarantine base source unspecified (alternates risk); bundle file needs O_NOFOLLOW/O_NONBLOCK (FIFO hang, symlink read); quarantine refs deleted with the attempt dir. | PLAUSIBLE |
| F9 | med | Host termination verification fails open: `ps eww` shows no environment on this Mac (exit 0) → "no survivors"; markers forgeable; PID reuse. | PROVEN |
| F10 | med | Service profile undefined: `postgres` declares `VOLUME` and needs root/CHOWN/SETUID; service passwords via env land in `docker inspect`; services from repository files = untrusted image choice. | PLAUSIBLE |
| F11 | med | Default json-file logs: unbounded, persist secret-bearing stdout under /var/lib/docker; implicit pulls on create. | PLAUSIBLE |
| F12 | med | Image identity contradictory (local build has empty RepoDigests); non-reproducible build → "verified" = trust on first build. | PROVEN (plan text) |
| F13 | med | Nothing serializes cancel/handoff/cleanup on one attempt (same holder+token). | PLAUSIBLE |
| F14 | med | Cancellation facts via `record_fact` are unfenced; `FACT_KINDS` closed; no fenced-out cancel path after lease expiry. | PROVEN (code) |
| F15 | low-med | Reserved-name denylist incomplete (CA bundle vars, OTEL, package index URLs, JAVA_TOOL_OPTIONS, PERL5OPT, RUBYOPT, ANTHROPIC_CUSTOM_HEADERS, ZDOTDIR…) → use an allowlist. | PROVEN (list) |
| F16 | low | Core dumps hold grants; bootstrap must run `python3 -I` from an absolute path (planted `json.py`). | SPECULATIVE/PLAUSIBLE |
| F17 | low | ADRs stale (E9 "absent", `--internal` in the container ADR body); P11 drops AC-2.4 without amendment. | PROVEN |
| F18 | low | Git argument hygiene: scp-style parsing of relative paths with `:`, leading `-`, sha format, `GIT_TERMINAL_PROMPT=0`, `GIT_ASKPASS`. | PLAUSIBLE |

Unverifiable as written: AC-12.3 (locked store — no v1 source can be locked), AC-3.9 (no harness
in the image), AC-5.3 (local non-reproducible build), AC-6.3 (uncommitted changes), AC-4.2
(kernel tunnel devices exist), AC-1.2/AC-5.4 (socket path ≠ local daemon), AC-7.2/AC-10.7 on
macOS, AC-12.5 macOS rows, AC-9.3 (tripwire, fake adapter only), I2 "logs" (log driver),
AC-2.4 (contradicted by P11).

Unresolved risks: kernel behaviour seen only on the Docker Desktop LinuxKit kernel; rootless,
userns-remap, IPv6, Podman untested; the maintainer's host is macOS + Docker Desktop and its
unattended behaviour (no GUI, sleep/wake, Desktop updates, Resource Saver) has no CI coverage;
real harness workloads need `unrestricted`; durability shares a disk the worker can fill;
same-uid compromise follows from the design.
