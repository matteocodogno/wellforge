# 20261211 - Runner Delivery Snapshots: Plumbing in a Fresh Git Dir, Never the Worker's `.git`

**Date:** 2026-12-11  
**Status:** Accepted (implemented for WF-009 T7, T8 and T11; covered by `forgesched-delivery.test.py` and the scenario suite)  
**Deciders:** WellForge maintainer (WF-009 owner; plan `specs/20261211-headless-runner/plan.md` §7, §17 R7, R8, R11, approved 2026-12-11)  
**Project:** wellforge (`wellforge-plugin/scripts/forgesched/delivery.py`, `supervisor.py`, `wsinit.py`)

---

## Context

After an attempt, the runner must turn what the worker left behind into a commit on the run's head.
On the host backend the worker runs as the runner's own uid, so everything in the workspace is
attacker-written: the files, any `.git` it creates (with its `config`, hooks and `fsmonitor`),
`.gitattributes` with filter drivers, symlinks and `.forge/` contents. The first draft of plan §7
built the snapshot with `git --git-dir=repo.git --work-tree=<ws> add -A`. The design review (R7)
found that this still reads `repo.git/config`, which the same uid can write, and that `add`
applies attributes and filters.

Gate attempts also need inputs the harness must not write: the review text and the gate records
that `native-gate.py verify` reads.

The normative text is plan §7 and §17. Where this ADR and the plan differ, the plan wins.

## Decision

- **Plumbing only, in a fresh temporary git dir per collection.** Each snapshot, container import
  and overlay runs `git init --bare --template=` in a private temporary directory, seeds it with the
  input commit's objects (fetched by `file://` from `repo.git`), and builds the commit with
  `hash-object -w --no-filters` per regular file, `mktree` and `commit-tree -p <input_sha>`. No
  `add`, no attributes, no filters. Every git call has an environment built from nothing
  (`GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `HOME=<empty private tmp>`,
  `GIT_TERMINAL_PROMPT=0`, no inherited `GIT_*`), the `-c` pins of
  `forgeworker.workspace.GIT_CONFIG_FLAGS` (`core.hooksPath=/dev/null`, `core.fsmonitor=false`,
  ...) and an explicit `--git-dir`. The finished commit is then fetched into `repo.git`.
- **The workspace is read by descriptor.** `os.scandir` over directory descriptors and `O_NOFOLLOW`
  opens; a symlink becomes a link blob (its target text, never followed). Devices, FIFOs, sockets,
  an entry that changes type mid-walk, a nested `.git` or `.gitmodules` (or an alias of either), a
  gitlink, and anything over the caps (100k entries, 64 MiB per file, 1 GiB total, depth 64) are
  refused, and the whole delivery is `rejected`, never half-delivered. The top-level `.git` and
  `.forge` are excluded; the delivered tree keeps the input commit's `.forge`.
- **Container attempts: bundle plus patch.** WF-008A hands back the accepted tip (the quarantine
  repository or `commits.bundle`, whose sha256 must match the accepted record) and the uncommitted
  changes (`uncommitted.patch`, at most 4 MiB, whose sha256 must match the handoff ledger, or the
  attempt fails `policy_violation`). In a fresh git dir the runner requires the tip to descend from
  the input commit, `read-tree`s it into a private index, applies the patch with `apply --cached`,
  `write-tree`s and commits one squashed commit on the input commit.
- **Evidence travels in an ephemeral input overlay.** `wsinit.py` checks out only the input commit.
  For a gate attempt the input is an **ephemeral commit**: the run head plus `.forge/runs/<record>`
  files the runner collected (capped at 64 files, 1 MiB each, 8 MiB total), anchored at
  `refs/wf/ephemeral/<sha>`, never published and never the run head. The runner itself runs
  `native-gate.py record-review` on a scratch checkout of the head (trusted plugin code, R8), and
  its records go into that overlay. Harness attempts get no overlay; remediation findings travel in
  the prompt.
- **The review's delivery is discarded.** Only `execute` (and full-profile stage) harness tasks and
  the `prepare` gate move the head, by compare-and-set from the attempt's input commit. A
  `native-review` attempt's tree changes are recorded with delivery `discarded`, which enforces the
  reviewer's read-only role on delivery whatever it did in its workspace. Its decoded final text
  is kept as `evidence/review.md`.
- **The operator fetches.** The final head is published as `refs/heads/wf/<run_id>` in `repo.git`.
  The runner never writes to the operator's repository.

## Failure shape

A trusted tool run over an untrusted directory executes whatever configuration that directory
carries. Git reads config, hooks, attributes and filters from the places it is pointed at, so
pointing it at the worker's `.git` or work tree hands the worker code execution in the runner.

## Options considered

### Option A - Plumbing in a fresh git dir, objects only from `repo.git` (chosen)

### Option B - Run git against the worker's `.git` (rejected)

`git -C <ws> add -A && git commit`, then fetch the commit. **Rejected.** It executes
attacker-written configuration: `core.fsmonitor` and hooks run commands, `.gitattributes` filter
drivers run on `add`, and `core.worktree` or `alternates` redirect reads. No flag disables every
such path in a repository the worker owns.

### Option C - `git --git-dir=repo.git --work-tree=<ws> add -A` (the first draft, rejected by R7)

It avoids the worker's `.git`, but still reads `repo.git/config` (writable by the same uid) and
still applies attributes and filters. The plumbing path needs neither.

### Option D - Copy evidence into the harness's workspace (rejected)

The harness could then read and rewrite the gate's inputs before the gate runs. The overlay goes
only to gate attempts, and is built by the runner from what it collected.

## Consequences

**Positive:** a hostile workspace yields a refused delivery, never a command run by the runner;
review and verify output can never move the head.

**Negative and limitations:**
- `.gitignore` is not honoured (plumbing doesn't read it); the caps bound what a worker can make
  the runner store.
- Operations that act on `repo.git` itself (fetch into it, publish, read a blob) still read its
  config, with the `-c` pins and an alternates check. A process running as the operator's uid can
  write `repo.git` and the store; that is the same-UID assumption of
  `docs/adr/20261211-trusted-runner-session.md`, which WF-008B removes.
- Gate records in the overlay are revision-bound local evidence, not attestation
  (`docs/adr/20261210-native-profile-and-risk-v2.md`); protected provenance is WF-010's and
  attestation WF-011's.
- No unit test covers a tampered `uncommitted.patch` yet (recorded debt; the ledger check is in
  the code).

## History

- **2026-12-11.** Written from plan §7 and §17 (R7, R8, R11), `delivery.py` and the T11 fixes
  (container patch delivery), at T12.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
