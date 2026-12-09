# Security review — WF-008 final (production tier)

## Re-check after T17 fix round 2 (6ed9321) — 2026-12-09

**Verdict: PASS WITH NOTES** — 0 critical · 0 high · 0 medium · 2 new low (`verdicts.security: "PASS"`). S-3..S-7, N-1, N-2 stay deferred.

- Host attempts cannot touch Docker or bypass the fence: no runtime or client is opened (`run.py:357-361`, `fence.client = None` at 376-377); the fence keeps node binding, `ops.lock`, seal, journal and controller registration (371-374); a mutating role with no continuity hook raises `unverifiable`/`no_continuity_hook` (`fence.py:952-956`); quiescer `no_runtime` (`quiesce.py:570-572`), inspector marks daemon rows unverifiable (`inspector.py:107-124`); reconcile never calls `require_continuity` for a host attempt (`reconcile.py:146-164, 266-270, 323-341`). Daemon rows on a host-bound attempt are never judged released.
- A container request cannot be treated as host: `RunRequest.from_data` (`run.py:130-136`) refuses runtime/image on host and requires both otherwise; unknown backends refused (553-556); the marker contains `:`, which `runtime._ID` forbids (`runtime.py:94, 164, 236`).
- `inspect` is gated like `reconcile` (`run.py` `_gated` → `node.gate`), read-only, no lock, no seal (`reconcile.py:~331`; CLI `forge-worker.py:436-438`).
- §19.5 does not leak: `preflight_hits`/`preflight_observations` are reached only from `ContainerBackend.preflight` (`container.py:659-661`) via the `("container","unrestricted")` trusted-development cell (`policy.py:60`); autonomous still `capability_unavailable` (`policy.py:61`); `judge`/`FORBIDDEN_TARGETS` unchanged for none/run-local (`container.py:603, 635`); missing probe or unclassified value → `unverifiable` (`container.py:267-271`); only `connected` is a hit (274).
- Codex copies identical to the source (`diff -rq`); CI/check-all only add the preflight suite.
- **L-1 (low, new)** `node reprovision --profile autonomous_isolated` bypasses the CLI's "no autonomous provisioning" refusal (`forge-worker.py:359-362`): on a state dir with no `node.json`, `_gate` refuses only euid 0 (`node.py:582-584`) and `provision(replace=True)` creates an autonomous node from nothing. Dev → autonomous upgrade is a recorded decision; create-from-nothing is not. Run-time autonomous gates (closure, selftest, matrix) still apply and the service identity cannot reprovision. The docstring/decisions claim "the CLI refuses autonomous provisioning" is therefore not fully true. Follow-up: refuse autonomous `reprovision` when `node.json` is absent.
- **L-2 (low, informational)** under §19.5 an RST or timeout to the metadata endpoint or the Docker API ports is a non-hit; `preflight_observed` records it, nothing gates on it. Approved semantics — "no hit" is not "isolated".
- Info: `_bind` does not compare `req.runtime_id` with an existing binding; an attempt-id collision between host and container would leave daemon rows `unverifiable` (fail closed). A host request on an autonomous node binds `host:local` before the matrix refuses it (harmless).

## Re-check after T17 fix round 1 (ed9eed2, fix 9da912e) — 2026-12-09

**Verdict: PASS WITH NOTES** — S-1 and S-2 closed; 0 critical · 0 high · 0 medium · 2 new low (`verdicts.security: "PASS"`, notes below). S-3..S-7 stay deferred.

- **S-1 closed.** `node.gate` (`forgeworker/node.py:577-587`): missing `node.json` → euid-0 refusal only; otherwise `load` → `check_invocation(session="controller")` → `check_binding` when requested. `run.reconcile` gates at `run.py:835`; a missing node then raises in `node_mod.load` (836-837), so reconcile and `--take-over-active-lease` need a provisioned node and pass the invocation check; takeover is used only after the gate (845-846). `run.request_cancel` gates with `binding=False` at `run.py:857` before any filesystem work. CLI `cancel` has a required `--state-dir` (`forge-worker.py:220`, passed at 415); `_gate` (311-316) is a thin wrapper over `node.gate`.
- **S-2 closed.** `node.provision` (`node.py:455-467`), inside `_locked` and before `_write`: on an existing readable `autonomous_isolated` node, `profile != autonomous_isolated` → `capability_unavailable`/`autonomous_profile_downgrade`; changed `service_uid`/`operator_uid` → `identity_mismatch`/`autonomous_identity_change`; nothing written on refusal. CLI `node reprovision` runs `_gate` first (`forge-worker.py:343`).
- Codex copies of `forge-worker.py`, `forgeworker/node.py`, `forgeworker/run.py` are byte-identical to the source.
- **N-1 (low, A01)** `cancel`'s gate depends on the caller-supplied `--state-dir`: a non-service, non-root uid pointing it at an empty directory gets only the euid-0 check. Limited: the ledger write still passes the owner-only checks on `runs_root` (owned by the service uid). Same class as S-3; the fix did not make it worse. Optional: verify that `state_dir` is the node owning `runs_root`.
- **N-2 (low, A04)** The S-2 guard is a policy guard, not a boundary against a malicious service uid: it owns `node.json`, so it can corrupt or delete it and call library `provision`, where the downgrade rule then does not apply. The CLI cannot reach that path (`_gate` refuses an unreadable node). Same class as S-3 (state owned by the identity it constrains).

---

## Original review at 28ee3b4

- Candidate: 28ee3b4 (delta ed0f915..28ee3b4: T3, T8–T16, CLI parity, F-1, T14 product fixes, shipped layer, CI jobs)
- Reviewer: wellforge:owasp-reviewer, read-only static review, 2026-12-09
- Out of scope (maintainer-accepted): deferred checkpoint-1 items, plans/tasks REPLACE limitation, test-only unfenced tombstone path, pre-round-2 dev v2 databases, checkpoint 1

**Verdict: REVIEW REQUIRED** — 0 critical · 0 high · 2 medium · 5 low (`verdicts.security: "FAIL"` until the mediums are fixed)

## Blocking (medium)

### S-1 [A01/A04] `reconcile` and `cancel` skip the §5.1 trusted-invocation gate, including `--take-over-active-lease`
- Where: `wellforge-plugin/scripts/forge-worker.py:419-425` (dispatch), `forgeworker/run.py:828-863` (`reconcile`, `request_cancel`), `forgeworker/reconcile.py:85-147`; the Codex copy is identical.
- Admin commands call `_gate` (`forge-worker.py:310`); `run`/`cleanup` reach `check_session` via `policy.negotiate` (`run.py:456`, `run.py:628`). `reconcile` only loads the node and runs `check_binding` (`run.py:835-836`); `request_cancel` does not load the node. Plan §19.1 allows takeover "only with explicit authorization from a trusted caller (§5.1)"; `node.check_invocation` refuses euid 0 everywhere and requires the service uid on an autonomous node.
- Scenario: `sudo forge-worker.py reconcile … --take-over-active-lease` — euid 0 accepted (owners default {euid, 0}), the active lease is overridden, a live controller's attempt is sealed, root-owned seal/journal files land in the service uid's private attempt directories, the attempt is stuck; the only authorization evidence is the free-text `--authorized-by`.
- Fix: run the admin gate before `reconcile` and `request_cancel` (add `--state-dir` to `cancel` or derive it); refuse `--take-over-active-lease` unless the gate passed against an existing `node.json`; CLI tests that euid 0 and a non-service uid are refused.

### S-2 [A01/A04] `node reprovision` lets the service identity downgrade an autonomous node to `trusted_development`
- Where: `forge-worker.py:297-307` (`--profile` free), `forge-worker.py:346-352`, `node.py:430-465`.
- On an existing autonomous node the gate only requires euid == recorded `service_uid` (the unattended control plane itself); `node.provision(replace=True)` accepts any profile/service_uid/operator_uid/interpreter; `--authorized-by` is unverified. Contradicts ADR 20261209-autonomous-capability-gate ("no flag, environment variable or configuration key disables the gate").
- Scenario: automation holding the service uid runs `node reprovision --profile trusted_development --service-uid <x> --authorized-by anything`, then runs on the host backend / `unrestricted` / unverified grants.
- Fix: refuse any CLI reprovision that, on an existing autonomous node, changes `profile` away from `autonomous_isolated` or changes `service_uid`/`operator_uid` (a WF-008B provisioning action outside the service identity), or require the recorded operator identity with a distinct admin session check.

## Non-blocking debt (low / info) — deferred per the maintainer's directive

- **S-3 [A07/A05, low]** A missing `node.json` downgrades the admin gate to "not euid 0" for `runtime retire`, `runtime cleanup` and `image verify` too (`forge-worker.py:316-318`); a retire then writes `node_binding=""` into the audit row (`runtime.py:927`). Needs write access to the protected state dir. Follow-up: limit the shortcut to `runtime register` and `node reprovision`.
- **S-4 [A08/A06, low]** CI Docker apt key check reads only the first `fpr` line while `signed-by=` trusts every key in the file; fixed `/tmp/docker-apt-key.asc` path checked then installed. Fingerprint 9DC858229FC7DD38854AE2D88D81803C0EBFCD88 matches Docker's published key. Follow-up: `mktemp`, require exactly one `pub:`, install from that file.
- **S-5 [A08, low]** Actions pinned by floating major tag (repo-wide convention); the new jobs use sudo. Follow-up: pin by commit SHA. Worker image base is digest-pinned.
- **S-6 [A03, low]** `images.py:32-35` regexes use `^…$` with `.match` (trailing `\n` accepted), reachable via `image verify` / `--repo-digest`; harmless today (Id URL-quoted, `info["Id"] != image_id` refuses). Follow-up: `fullmatch`.
- **S-7 [A02, low]** `env:` grant source refs are not screened in `run._child_environ` (`run.py:755-764`); `LD_*`/`DYLD_*`/`PYTHON*` are caught by the first stage, `PATH`/`TMPDIR`/`SSL_*` would pass. Trusted caller. Follow-up: apply `credentials.name_problem` to the ref.
- **Info [A08]** Image provenance compares package names, not versions; labels are self-attested; the Dockerfile expands `WF_PACKAGES` unquoted (administrator-supplied). Already stated as not a reproducible-build claim; keep it in WF-008B.
- **Info** F-1 residuals, documented: under systemd socket activation SO_PEERCRED names systemd (pid 1, exe None), so a `UID:/exe` entry for dockerd is refused and a uid-only entry trusts the socket's creator — daemon-ID continuity is the real identity check; the group check sees only what NSS enumerates; CAP_SETGID/CAP_DAC_OVERRIDE holders are root-equivalent TCB.

## Checked and found sound
- F-1 trusted-group rule: each §19.2 condition has its own refusal; other-writable always refuses; Linux-only, uid 0, gid-equal, exactly 0660, no ACL (unreadable ACL xattrs refuse); members via `gr_mem` + primary gid, any gap refuses; peer uid 0 from the kernel on the connected socket before any byte is sent; `trusted_group` persisted, validated and compared at continuity and registration resume; nothing chmods. TOCTOU bounded by root-owned non-writable ancestors, before/after (dev, ino) and kernel peer credentials.
- `AttachSession.close()`: shutdown before close is correct.
- Tar/handoff: strict ustar reader (links, devices, FIFOs, GNU long names, sparse refused; PAX whitelisted and bounded; charset, `..`, absolute and non-ASCII names refused; owner pinned; setuid/sticky refused; duplicates, depth, counts, totals, trailing data bounded); `openat` + `O_NOFOLLOW|O_EXCL` extraction with rollback; git env built from nothing, hooks/fsmonitor/attributes off, `protocol.allow=never` except file; quarantine via `bundle verify` and a fetch limited to `refs/wf/tip`.
- Credentials: names only in argv; stdin delivery with `PR_SET_DUMPABLE=0`, `RLIMIT_CORE=0`, size bound, deadline, TTY refusal; bootstrap rebuilds env from an allowlist with `fullmatch`; request files 0600 in 0700 dirs with no values; `fd:` refused for the controller.
- Shipped copy: only `*.py` of forgerun/forgeworker plus `forge-worker.py`; `diff -rq` clean; no tests, fixtures, `.bin`, fakedocker or `__pycache__` in the Codex tree.
- CLI input validation: `_peer`, `_group`, `_platform` validate; argparse exits 2, no prompt, no stdin; `--confirm-runtime` guards retire; `trusted_group` re-validated.
- CI: `permissions: contents: read`, no secrets in the new jobs, no pipe to shell, mandatory `WF_REQUIRE_DOCKER=1`/`WF_REQUIRE_STORE=1`; socket chmod is in the CI step, not the library.
