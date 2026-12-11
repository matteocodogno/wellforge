# Decisions: WF-009 headless runner

These are choices the agents made that the spec, plan and tasks did not dictate. If you disagree with one, treat it as drift: amend the spec or plan and re-sync the tasks. Do not quietly edit the code.

## Design review · main-loop · 2026-12-11
- **reinterpretation:** AC-12.1 and AC-12.2 were re-scoped after the design review (R2).
  - WF-008A cannot prove that a host process group has terminated on macOS (quiesce.py `host_group_verdict`, host.py `cancel`).
  - A live Claude Code run through the scheduler on this Mac therefore ends in `needs_human`, and its native verdict is unverified.
  - macOS validation of the scheduler uses the container backend on Docker Desktop instead.
  - Why: the alternative was to amend WF-008A's macOS guarantee, which is a material contract change that was not authorized. It is raised for an operator decision.
  - Where: spec.md AC-12.1 and AC-12.2; plan §17 R2.
- **scope:** four WF-008A amendments, A1–A4 (runner session, `harness_config_dir`, `lease_s`, head+tail output). None of them widens a refusal. A1 was approved as D1. A2–A4 are what D1, D3 and D4 need in order to work at all. Where: plan §9, §17.
- **reinterpretation:** "does not read the Keychain" (AC-12.1) means that **WellForge** never reads it. The Claude CLI's own credential store, which may be the Keychain, is the official mechanism (D6). Where: plan §17 R13.

## T2 · general-purpose (dev) · 2026-12-11
- reinterpretation: "journaled like other launch facts" = `result["harness_config"] = {name, path}` (like `workspace`/`negotiated`), not a new fence-journal event (the journal accepts protocol events only)
- default: a bad config path is refused with the existing `fs_unsafe_path` code + `harness_config_*` reasons (no new error code)
- assumption: the config path must be strictly inside the root (the root itself is refused); containment is checked literally and resolved; the child gets the resolved path
- default: host output reads 64 KiB of extra raw bytes beyond each cut before redacting, so a straddling secret is not kept partially; the marker's N counts raw bytes
- scope: the container OutputPump still streams the first OUTPUT_MAX and cuts to head+marker+tail only at the end; a crashed controller leaves what it streamed

## T3 · general-purpose (dev) · 2026-12-11
- default: declaration `kind: execution` + an optional `execution` block (procedures, resume, usage, cap_kind, note, references); required for that kind, allowed on others; the Codex status lives in a block on codex.prompt.json (there is no Codex runtime declaration)
- default: fake.execution.json values are all `declared` (verified needs live evidence)
- scope: `decode(chunks, *, complete, resume_session=None)`, because resume_failed needs the requested session
- reinterpretation: stricter decode: any unreadable line → `malformed`, even with a terminal event; any event after the terminal → `malformed`; complete=False never yields success/error and a trailing fragment is dropped (consequence: a head+tail capture must be decoded on whole lines)
- default: unreadable lines become adapter-sourced `decode_error` events (line number + reason, never the text)
- scope: `usage_delta(..., resumed=)`; a missing, decreased or mixed-cost figure → null + note, never 0
- default: readiness codes are `harness_unavailable` / `credential_unavailable`; injectable path probe
- scope: README/site deferred to T12 (internal contract change)

## T9 · general-purpose (dev) · 2026-12-11
- reinterpretation: the reviewer runs with `--permission-mode dontAsk` (not acceptEdits), so read-only is enforced by the CLI, not only by the prompt
- default: each procedure gets a default tool allowlist when the request names none; review = read-only tools + git read commands
- scope: harness_config_dir is also set in api-key mode (resume needs a persistent session store; `--bare` keeps OAuth unread)
- default: input validation: resume ids must be UUIDs; model/tools must not start with '-' or contain control characters; budget ≤ 0 refused; prompt ≤ 32 KiB
- default: usage snapshots come per model from modelUsage; fallback is usage + total_cost_usd; cost only → one snapshot with null tokens; nothing → no snapshot
- default: unknown line types → content-free `log` events; a result session_id that differs from init → malformed; a subtype starting with error → error
- default: the truncation marker → a `log` event, kind `truncated`
- assumption: any authMethod other than none counts as logged in; it does not detect whether a login is a paid console login
- default: session ids are uuid5(run, task, attempt), so a retry gets a new session
- open: CONTRACT.md says an execution adapter never spawns a process, but the readiness probe runs `claude auth status`; resolve in T12

## T1 · general-purpose (dev) · 2026-12-11
- default: obligations: reopen_run refuses on blocking ones; requeue refuses on blocking or retired ones, checked across the whole task
- assumption: lost/abandoned attempts with no reconcile record are left to the caller's `eligible` verdict (the scheduler's policy must check the reconcile record, plan §17 R4)
- scope: cancel_queued also cancels a never-started pending task (reason abandoned_unstarted) and refuses a task that has attempts
- default: reopen_run stores reason `reconciled` and also needs a usable stored plan (plan_invalid); requeue stores `retry`
- default: a stale approval is recorded `stale`, then refused; open_approval marks a pending approval that is behind the head as stale; an identical decision under a new request_id → approval_conflict
- scope: two extra codes, approval_mismatch and dependency_cycle
- default: request_sha256 must equal canonical.fingerprint(request); set_attempt_deadline checks holder+token; budget, deadline and delivery settlement are write-once; the head moves only by compare-and-set
- default: node_journal is rebuilt on replay from journal event node.journaled; the v2 client fixture is taken from 2391cc9; API_VERSION 0.2
- scope: also touched replay.py, ci.yml, the Codex package, README and FEATURES
- note: forgerun-obligations-mutants.py already exits 1 at base (18 no-op trigger mutants, 2 invalid); unchanged, pre-existing

## T7 · general-purpose (dev) · 2026-12-11
- scope: import_container also takes `source` (quarantine bare repo or commits.bundle) and the patch as bytes, because `Accepted` carries neither; accepted=None means no commits; accepted.base must equal input_sha
- default: `date` is a required epoch-int keyword argument on snapshot/import_container; overlay_input uses the head commit's committer time (deterministic)
- reinterpretation: delivered trees always keep the input commit's top-level `.forge`; workspace or harness `.forge` changes are never delivered (evidence travels only through collect_evidence and the overlay)
- default: `.git` / `.gitmodules` names or aliases below the top level are refused (not skipped); gitlinks in a result are refused
- default: caps: snapshot 100k entries / 64 MiB per file / 1 GiB total / depth 64 / 4096-byte link targets; evidence 64 files / 1 MiB / 8 MiB; patch 4 MiB, bundle 8 MiB
- default: refs: refs/wf/commits/<sha>, refs/wf/ephemeral/<sha>, refs/wf/base/<sha>; only publish writes refs/heads/wf/<run_id>
- default: wsinit requires an absolute argv[0], refuses a workspace that already has `.git`, and fetches with --update-shallow when no depth is given
- assumption: operations directly on repo.git (fetch into it, publish, read_blob, depth_between) still read its config under the stated same-uid assumption (R7), with -c pins and an alternates check
- scope: forgesched is not yet in the shipped-package list in adapters/deterministic.py (packaging deferred to T11/T12)

## T4–T6 · general-purpose (dev) · 2026-12-11
- default: scope_sha256 = fingerprint of {scope, envelope}; effective risk = max(declared, spec); an unknown spec risk counts as critical
- default: the `ci` gate becomes task `gate:ci`, starting after close's `after` steps; close waits for its completion
- default: full-profile close needs `done` in the adapter caps; native prepare/verify are gates, not adapter procedures
- reinterpretation: the native permission check mirrors native-gate prepare's rule on the spec read at base
- default: an approval counts as granted when none is pending or rejected and the latest one is granted
- assumption: a task's footprint = the request scope (per-task footprints are not declared in plans); glob overlap compares literal prefixes, case-folded; an empty footprint is exclusive
- default: submit writes use sub-request ids and write the head last as the completion marker
- default: an unknown uid is refused before anything else; the gateway serves one connection at a time
- default: macOS peer credentials via getsockopt(SOL_LOCAL, LOCAL_PEERCRED) as struct xucred (cr_version 0), falling back to ctypes getpeereid; Linux SO_PEERCRED
- scope: serve ships with no adapters wired (T8/T11); `--allow-sticky` is a hidden test flag

## T8+T10 · general-purpose (dev) · 2026-12-11
- scope: README/docs/site deferred to T12
- reinterpretation: close eligibility lives in policy.eligible (close waits on completion prerequisites); without it overlapping footprints let close starve gate:ci
- reinterpretation: full profile: the plan's close step is the runner's close task; the `done` procedure is never run by the runner
- default: a verify that asks for remediation completes `succeeded` with the verdict in the completion detail
- default: an adapter `error` on a full-profile gate → harness_transient, which is not a gate retry class, so it gets one attempt (tested)
- default: gate python runs with -I but not -S (needs pyyaml); the controller python comes from the node record (WF-008A refuses a group-writable interpreter)
- default: supervisor request ids are prefixed `sched:`
- scope: tests use stand-ins for prepare/verify; the real record-review runs; a separate real-prepare case returns not-ready (4)
- assumption: effects are recorded after the fact, from the harness stream (documented limitation)
- default: a closed run maps accepted→completed, rejected→escalated, otherwise partial; state_reason goes in a lifecycle fact
- fix: scheduler in-flight tracking bug and accounting tie-order bug, both found and fixed with regression tests

## T11 · general-purpose (dev/QE) · 2026-12-11
- fix: real serve never fetched the request base into repo.git (every socket submit was refused spec_unavailable); submit fetches it first, and an unfetchable base → base_invalid
- fix: an ungranted declared credential came back from WF-008A as `failed` and was retried as worker_failed_verified; it is now a credential_unavailable refusal, never retried
- fix: the verifier settles obligations itself, so recovery's decision was refused as raced and the task went needs_human despite verified termination; the proof is kept in memory and the next tick asks again (a restarted serve asks from scratch)
- scope: serve() takes injected adapters for tests; the CLI never passes them; runner.json still refuses test doubles
- assumption: the container controller in tests uses a generated ctl.py with a fixture data-root reader (WF-008B provisioning does not exist; without it WF-008A refuses container attempts as unverifiable)
- default: native gates run a committed stand-in in scenarios; record-review runs for real
- default: s04 container uses a 90 s lease (a container controller needs 60 s of lease left before each daemon change)
- scope: runner.json has no container-runtime setting, so a CLI serve cannot run container attempts until WF-008B provisioning exists (deployment limitation)
- scope: forgesched is not added to the Codex/adapter packages (no generated prompt calls it)
- fix (follow-up): approvals are now opened at the current head once their start prerequisites succeed (open_reachable_approvals); preauthorized grants are bound to (run, task, request digest, gate, scope digest), with the revision left out by design (the request digest pins the base)
- fix (follow-up): s09 flake root cause: a tick saw a half-written submit (head written last); open runs are skipped until their head row exists
- fix (follow-up): the supervisor never passed uncommitted.patch to import_container (container edits were dropped); the patch is checked against the ledger sha256 and size cap, and a mismatch → policy_violation. Debt: no unit test for a tampered patch

## Security fix round 1 (M1, M2, L3, L4, L5, L8) · backend-dev · 2026-12-11
- default: an empty `harness.tools` is refused at submit (`request_invalid`); `_launch` also refuses a stored request with no tools — why: a falsy list fell back to a default with unrestricted Bash — where: request.py `parse_request`, supervisor.py `_launch`
- default: `native-review` tools are the exact-string intersection with the read-only set; a bare `Bash` narrows to the git-read patterns. The default request gives the reviewer Read, Glob and Grep only — why: literal intersection; reviewer less capable by default — where: adapter.py `_tools_for`
- reinterpretation: an empty intersection raises `ValueError`, mapped to `harness_unavailable` — why: an empty allowlist would break the CLI or widen the reviewer — where: adapter.py
- assumption: `--settings '{"disableAllHooks":true}'` is the right flag and key, and loads alongside `--setting-sources project` — why: `--help` confirms `--settings` but not the key; unverifiable offline — where: adapter.py `HARD_SETTINGS`
- assumption: deny rules `Edit(.claude/**)`, `Write(.claude/**)`, `NotebookEdit(.claude/**)` use the CLI path syntax relative to cwd; the delivery refusal is the backstop — where: adapter.py `DENIED_TOOLS`
- scope: a Bash-capable `native-execute` attempt can still write `.claude/` through the shell; only the delivery refusal stops it. The reviewer's git-read Bash is not a sandbox (`git diff --output`), but the review workspace is never delivered — where: adapter.py, delivery.py
- reinterpretation: evidence is collected only for native gate attempts; full-profile `gate:<producer>` attempts no longer carry evidence — where: supervisor.py `_deliver`
- default: `scan_tree` covers the whole finished tree, not the delta. A base that already holds a secret-named file (this repo does: a `.env.example.jinja` template) is refused at every changed delivery and at publish — where: delivery.py `_finish`, `publish`
- default: reason tokens `claude_dir_changed`, `forge_case`, `secret_file`, `symlink_escape`, `unsafe_path`/`fs_unsafe_path`, class `policy_violation` (never retried) — where: delivery.py
- default: on `caller_unknown` the gateway closes without draining the client's bytes; verified on macOS only — where: gateway.py `handle`
- default: wsinit percent-encodes its `file://` URL with a local helper (`file_url`), equal to `quote(path, safe="/")` — where: wsinit.py
- scope: edited forgesched-mutants.py (8 new mutants; the `decide` request-id mutant replaced by two on `check_command_args`), forgesched_testlaunch.py and the Claude Code declaration JSON — where: scripts/tests, wellforge-plugin/scripts/tests, adapters/contract/declarations
- default: the scenario suite was re-run with Docker Desktop (development profile) for the 86-pass result — where: forgesched-scenarios

## CI fix round 2 (Linux gateway peer, scenarios job) · devops · 2026-12-11
- scope: the gateway treats pid <= 0 or uid == (uid_t)-1 as unreadable on Linux, and refuses uid -1 on the macOS paths — why: a bogus peer must never be accepted — where: forgesched/gateway.py
- assumption: a peer in another PID namespace (pid 0, real uid) is refused too — why: fail-closed; the trust model is same-host same-uid — where: forgesched/gateway.py
- default: a platform-neutral fake-socket test block was added; the real-socket assertion is unchanged — where: scripts/tests/forgesched-gateway.test.py
- reinterpretation: the "interpreter-selection gap" became provisioning a root-owned interpreter copy (/opt/wf-node-python) and /etc/wellforge/product_uuid in CI with sudo on the ephemeral runner — why: the other Linux jobs skip rather than pass the first-stage check, so there was no pattern to copy — where: .github/workflows/ci.yml
- assumption: the runner rejected its interpreters because of a group-writable path chain (reproduced as a 775 work dir); the real cause is unseen. The harness now prints per-candidate reasons and CI runs `namei -m` — where: ci.yml, scripts/tests/forgesched_scenlib.py
- default: product_uuid is copied from DMI when readable, else a random UUID — where: ci.yml
- scope: the test harness, not the product, was changed for the host backend's sticky /tmp (ctl.py, doctor `--allow-sticky`) and s05c's live-output signal — why: production deliberately runs allow_sticky=False, and host output.log is written at exit by design — where: scripts/tests/forgesched_scenlib.py, forgesched-scenarios.test.py
- assumption: the Linux scratch reproduction lowered the SQLite floor to 3.50.0 in a scratch copy only; nothing in the tree changed — where: scratch only
