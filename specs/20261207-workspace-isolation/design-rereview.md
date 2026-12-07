# Second independent review of F1–F5 (2026-12-07, after plan revision 2)

Fresh reviewer, read-only, one harmless /tmp experiment (deleted), no Docker/Lima objects.
Verdicts: F1 PARTIAL, F2 PARTIAL, F3 PARTIAL, F4 PARTIAL, F5 PARTIAL (largely fixed).

## Key counterexamples
- F1 (PROVEN) `/usr/local/bin/docker` is a root-owned symlink into operator-owned
  `Docker.app` — an lstat chain on the named path passes while the real binary is writable.
- F1 (PROVEN) `docker --config <empty> -H unix:///nonexistent info` executed a planted CLI
  plugin: every Docker CLI call (incl. the daemon-ID check) runs plugin directories.
- F1 (PROVEN, permissions) Lima's `limactl` lives in operator-writable `/opt/homebrew/bin` but
  the boot LaunchDaemon runs it as the service user; Lima's guest agent (`share/lima`) is
  installed into the VM as root on every start.
- F1 (PLAUSIBLE) an admin operator account running untrusted code can capture sudo and become
  the service user; the operator→service request channel (who submits runs, grants,
  `unrestricted`) is undesigned; the service's repository clone and WF-007 store are not in the
  protected set; the quarantine fetch/fsck parses worker data as the service uid.
- F2 (PROVEN, text) container ADR still calls the `unrestricted_unsafe_host` refusal "open"
  while plan AC-4.5 states it; ADR still says "lease re-checked before each start" (superseded).
  (PLAUSIBLE) Lima maps 192.168.5.2 to the Mac's loopback services; metadata probe list is a
  denylist; I1 text still unqualified for `unrestricted`.
- F3 (PLAUSIBLE) stdin grant delivery + output attach vs a lock held for the worker's lifetime
  (blocks cancel/recovery) or released (attach runs outside the fence); (PROVEN by construction)
  the `sent` journal line is unimplementable with the docker CLI; lock-file identity can be
  replaced (flock binds an inode); `docker cp`/`exec`/quarantine import not fenced; WF-007's
  `_guarded` abandons a verifier at 30 s while it may later seal/remove; multi-host not enforced
  (the maintainer runs a Mac Studio and a Mac mini); no session probe specified → every expiry
  ends in `needs_human`.
- F4 (PROVEN, code) WF-008 flips `done` to mean "verified removed", but a human `resolve(ready)`
  accepts `done`/`not_done` for any effect — truthfully answering "did the create happen?" with
  `done` reassigns while the container lives; `needs_human` is a dead end (`_scan` never
  revisits it), after an administrative end `close_run` succeeds with unresolved effects and
  nothing can remove the live, credential-holding container; accepted-ref "consumption" effects
  can deadlock `complete`; recovery now acts (kills/removes) — a semantic change to WF-007.
- F5 (SPECULATIVE) the daemon ID is a copyable file (`limactl clone`, restored disk); (PLAUSIBLE)
  a container created but never started shows no change across a VM restart and could be started
  afterwards; an unavailable daemon becomes a permanent `needs_human`.

## New issues introduced by revision 2
needs_human dead end + reversed `done` (most serious); session probe unspecified; stdin/attach vs
lock; Docker CLI plugins and symlinked binaries; Lima in an operator-owned prefix executed as the
service; install ownership (R1 service-owned vs B6 root-owned); stale ADR text; accepted-ref
effects vs `complete`; timeout ordering between `_guarded` and the lock.
