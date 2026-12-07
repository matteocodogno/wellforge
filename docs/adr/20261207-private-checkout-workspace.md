# 20261207 — Isolated Workers Use a Private Git Checkout; Their Outputs Are Untrusted Input Until Quarantined and Verified

**Date:** 2026-12-07  
**Status:** Proposed (WF-008 spec approved 2026-12-07; plan in review)  
**Deciders:** WellForge maintainers (WF-008 owner; the spec was approved by the maintainer on 2026-12-07, decisions D1–D8; plan decision P1–P3 is awaiting approval)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/` `workspace.py`, `handoff.py`, `fs.py`; `wellforge-plugin/scripts/forge-worker.py`)

---

## Context

WellForge isolates parallel work at the level of the checkout only. A git worktree gives an agent its own files, but its `.git` entry points back at the shared git common directory, and the WF-007 canonical run-state store lives under that same directory (`specs/20261207-workspace-isolation/spec.md:15-25`). An unattended worker runs model-generated actions, so nothing it can reach may be shared state it was not explicitly given. WF-007 deferred descriptor-based filesystem hardening and stronger worker isolation to this work (`spec.md:31-34`). The workspace must still support normal git operations inside it, and the outputs must come back without the worker's repository being trusted (`spec.md:280-284`, AC-6.1, AC-6.2).

## Decision

We will give each isolated worker attempt its own independent private git checkout, built from the single commit the trusted caller authorized, and we will accept its outputs only through a quarantined, verified handoff. The worker never receives the original git common directory, a linked worktree's `.git` pointer, or the WF-007 store, and the control plane never executes anything the worker wrote.

### Workspace (P1, P2; AC-6.1, AC-6.4)

- The checkout lives in the run-owned `workspace/` directory under the runs root (`plan.md:107-108`). It is the only part of the runs root that is ever mounted into a container.
- Creation (recipe A, `feasibility.md:37-44`): `git init --template=<empty run-owned directory>`, then `git fetch --no-tags --no-write-fetch-head <source> <authorized-sha>` with `GIT_CONFIG_GLOBAL` and `GIT_CONFIG_SYSTEM` set to `/dev/null`. Only the authorized sha is fetched, and a single ref is created at it: no branch name from the source is trusted.
- Sanitized configuration: `core.hooksPath` points to an empty run-owned directory, `core.fsmonitor=false`. The checkout has no remotes, no alternates, no hardlinked objects, no `url.*.insteadOf` rewrites, no `include` directives, no credential helper and no other configuration section (`feasibility.md:47-50`).
- A dirty source worktree is refused (`workspace_dirty`) by default (P2). Dirt is not copied silently. An explicit `snapshot=True` commits the dirty state to a run-owned snapshot ref **inside the private checkout**, never in the source, and records the snapshot sha. The snapshot runs the secret-file and symlink scans of AC-3.4 to AC-3.6 before commit, because it stages everything (`feasibility.md:58-60`).
- The control plane never runs porcelain or config-reading git commands (`git status`, `git log` with textconv or fsmonitor, `git diff`) inside the private checkout or the source. After launch the worker can edit its own `.git/config` and plant hooks (`feasibility.md:69`), so every later inspection is done through plumbing that is pinned to protected configuration, or not at all.

### Handoff (P3; AC-6.2, AC-6.5)

The handoff is an untrusted-input boundary. The control plane validates before it accepts anything:

1. The worker returns a git bundle of its branch, relative to the authorized base (`git bundle create <out> <branch> ^<base>`). The size of the bundle is capped before anything is fetched.
2. `git bundle verify` against the authorized base. Only `refs/heads/wf/*` heads are accepted.
3. Fetch into a per-attempt **bare quarantine repository** (`quarantine.git/` in the runs root, `plan.md:109`) under `refs/wf-quarantine/<run>/<attempt>/…`, with hooks off (`core.hooksPath=/dev/null`), `transfer.fsckObjects=true`, `fetch.fsckObjects=true`, `GIT_CONFIG_GLOBAL` and `GIT_CONFIG_SYSTEM` set to `/dev/null`, and `HOME` pointing nowhere.
4. Checks, all by `diff-tree`, `cat-file` and `merge-base`; nothing is checked out: the base is an ancestor of the tip; commit count and file count are capped; no merge commits; every path is confined to the tree; only modes 100644 and 100755 are accepted; a symlink is refused if its target is absolute or normalises outside the tree; gitlinks (160000) are refused; `.gitmodules`, `.gitattributes` and any filter configuration are refused; blob size is capped.
5. On **any** rejection the attempt's quarantine ref is deleted. A bundle of an unrelated root is stored under the quarantine namespace by the fetch before the ancestry check fails, so the deletion is not optional (`feasibility.md:82`).
6. Accepted refs are recorded in the WF-007 store as facts. Nothing is merged, pushed or applied to the source repository (AC-6.5).

### Reports (AC-6.2, AC-8.1)

Named report files are collected by descriptor-based traversal, and only after the worker container is verified gone (`feasibility.md:99`): the root is opened `O_DIRECTORY|O_NOFOLLOW`; each component is opened by `openat` with `O_DIRECTORY|O_NOFOLLOW`; the final component with `O_NOFOLLOW|O_NONBLOCK`; `fstat` must report a regular file; a size cap applies; `..`, absolute and empty components are refused; the output is created with `O_EXCL` (`feasibility.md:88-98`). The `fstat` check closes the race for type and size, not for a worker that is still writing, which is why collection waits for termination.

### Cleanup (AC-6.3, AC-10.10; plan lifecycle step 8)

Cleanup removes the workspace and the quarantine repository only after every required output has been collected, or has been explicitly declared absent with a recorded reason. If a required output is missing, cleanup refuses and reports why. Cleanup never acts on a path that resolves outside the run's own directories.

## Failure shape

**What class of mistake does this prevent, stated so it is recognisable somewhere we have not been yet:** a boundary between a party that must not be trusted and the operator's own state is treated as a property of where things sit, not of what they point to. A directory the worker controls can contain a link, a pointer, a shared object store, a configuration file or a hook that resolves to something outside it. The control plane then reads, follows, writes or executes that thing with the operator's privileges. Nothing fails at the moment of the mistake: the copy looks like a copy, the checkout looks like a checkout, the report looks like a report. The defect is trusting a path, ref or configuration key because it was found inside a tree whose author is not trusted, or because it was described as an independent copy of something that still shares bytes with it.

The symmetric cases are where this recurs:

- **Outbound and inbound:** shared state reaching *into* the worker (a mount of a shared metadata directory, a `.git` pointer, an alternates file, a hardlink, an inherited credential helper or remote) and worker-authored state reaching *back* into the control plane (a symlink, a filter attribute, a hook, a configuration file, a report path). These are the same boundary crossed in opposite directions, and a rule written for one usually misses the other.
- **Read and write:** a worker denied write access to shared state can still read it through the same link; a control plane that is careful about writing can still read a worker-owned configuration while it lists, diffs or validates. Both reads are the defect.
- **Ingest, egress and cleanup:** a path inside a worker-controlled tree that resolves outside the run is then deleted by cleanup, or opened by collection. Cleanup and report collection are the delete and read forms of the same mistake, and a validation step that only inspects content and never where it resolves is the ingest form.
- **Copy:** anything called a copy, clone, mirror or snapshot that shares storage with its source underneath (hardlinks, alternates, shared or reference clones, pack pointers) lets the worker's writes reach the source. A copy is isolated only when it shares no bytes with the thing it copies.
- **Running tools where the worker can write:** a git command run inside a repository the worker controls reads that repository's configuration, hooks, attributes and fsmonitor settings. Any repository a worker has touched is configuration the control plane does not own.

Recognise it anywhere that a path, link, ref, configuration key or object that the worker can name or write is later followed, executed or trusted by the control plane; anywhere a "copy" has not been shown to share no storage with its source; and anywhere a cleanup or collection step acts on a path without checking where that path resolves.

## Options considered (rejected alternatives)

### Option A — Independent private checkout from one sha, quarantined bundle handoff (chosen)

Built by `git init` plus a fetch of one sha, with sanitized configuration and hooks off; outputs return as a bundle verified in a bare quarantine repository.

**Pros:**
- Normal git operations work inside the checkout (`status`, `add`, `commit`, `branch`, `log`, `diff`) (`feasibility.md:66`, AC-6.1).
- Zero shared inodes with the source object store (inode overlap 0, `feasibility.md:50`).
- Trusts no branch name from the source; one ref exists in the checkout.
- The control plane never interprets worker configuration, and content is validated without checkout.

**Cons:**
- Copies the full history reachable from the authorized commit (see Limitations).
- The snapshot path adds a secret-scan obligation the clean path does not have.

### Option B — Mount the linked worktree (rejected)

**Pros:** no copy; the worker sees the operator's working files as they are.

**Cons:** the linked worktree's `.git` entry is a pointer into the shared common directory, so the worker reaches shared metadata; inside the container the pointer does not resolve, so git breaks (`plan.md:16`).

**Rejected** because it exposes shared metadata and breaks normal git, and the spec's threat model forbids the first (`spec.md:93`, I3).

### Option C — Mount the git common directory (rejected)

**Pros:** full git operation, including the operator's branches and history, with no copy.

**Cons:** exposes refs, hooks, configuration, remotes, credential configuration and the WF-007 store under that directory to the worker.

**Rejected** (D5, `spec.md:436`; AC-5.2, AC-6.1, AC-10.2). The WF-007 store must stay out of reach (`plan.md:60-61`).

### Option D — Exported tree without git metadata (rejected)

**Pros:** no git metadata to protect; trivially small.

**Cons:** the worker cannot use git operations, so commits, branches and diffs are not available inside the workspace; the authorized revision is not verifiable from inside.

**Rejected** because normal git operations must work inside the workspace (AC-6.1, `spec.md:282-284`; `plan.md:16`).

### Option E — `git clone --shared` or `git clone --reference` (rejected)

**Pros:** cheap; shares objects with the source, so no copy cost.

**Cons:** writes an alternates file that makes the checkout read the source object store, and every object the worker writes is visible to the source (the copy shape above).

**Rejected** (`plan.md:16`); the checkout must have no alternates (E1, `feasibility.md:49`).

### Option F — `git clone --no-local --no-hardlinks` (not chosen; feasible)

**Pros:** also shares no objects with the source (`feasibility.md:45`).

**Cons:** leaves an `origin` remote that has to be removed after the clone, and it names a branch from the source; the checkout would then carry more configuration to clean up than recipe A.

**Not chosen** in favour of recipe A, which creates exactly one ref at one sha and writes no remote (`feasibility.md:37`). The two recipes are equivalent for isolation; this is a preference for the smaller configuration surface.

### Option G — Patches applied by the control plane (rejected)

**Pros:** the control plane sees each change as text; no bundle format to verify.

**Cons:** applying a patch still interprets worker-written content in the control plane, and a patch series carries no verified object graph against the base; copying the worker's `.git` directory is the same mistake in another form.

**Rejected** (P3, `plan.md:18`). Bundles are verified in quarantine as objects.

### Option H — Ignore dirty source state silently (rejected)

**Pros:** no refusal path; provisioning never fails on a dirty tree.

**Cons:** the worker runs on a revision the caller did not authorize, and the difference is invisible in the record.

**Rejected** (P2, `plan.md:17`). Dirty state is refused unless the caller records a snapshot.

## Consequences

**Positive:**
- The worker's repository shares no bytes, configuration or refs with the operator's repository, so writes made inside it cannot reach the source (I3, AC-6.1).
- Outputs cannot be applied, merged or pushed by the control plane; each accepted ref is a quarantined object with a recorded base and provenance (AC-6.2, AC-6.5).
- Cleanup cannot destroy an output that has not been collected (AC-6.3).

**Negative / trade-offs:**
- Each isolated attempt copies history. There is no object sharing by design, so provisioning cost grows with history size.
- Handoff is an extra step that a worker must follow exactly: a bundle relative to the base, not a checkout of its branch.
- The control plane cannot use porcelain git on any repository a worker touched, so inspection is more verbose.

**Risks:**
- **Symlink or pointer introduced after validation.** A later step that checks out accepted commits could reintroduce the shape that handoff refused. Mitigation: any checkout of accepted commits must run with hooks off, `core.symlinks=false`, `submodule.recurse=false` and no configured `filter.*` (`feasibility.md:86`).
- **Quarantine leakage.** A rejected or accepted ref left in the quarantine repository is still worker content. Mitigation: rejection deletes the quarantine ref (step 5); the per-attempt quarantine repository is removed by cleanup only after collection.
- **Snapshot captures secrets.** A snapshot stages everything that is not ignored. Mitigation: the secret-file and symlink scans run before the commit; filename checks are not proof of absence (AC-3.5).

## Limitations

- **Full fetch cost, no shared objects.** Provisioning fetches the full history reachable from the authorized commit. `--depth=1` narrows it and writes a `shallow` file (`feasibility.md:53`), but whether WF-008 uses it is not decided here. Cost for a large repository has not been measured.
- **LFS and submodules are unsupported in WF-008.** The sanitized configuration carries no LFS filter, so LFS-tracked files are expected to appear as pointer text and their objects are not fetched; this is an expectation from the configuration, not a tested result. Gitlinks are refused at handoff (160000), so submodule content cannot come back. Neither is claimed to work.
- **Snapshot semantics.** A snapshot is the working tree at one instant. A source that changes while the snapshot is taken is not captured consistently, and the snapshot sha is the record of what was captured, not of the source's HEAD. Ignored files are excluded by the source's ignore rules, so they are neither captured nor scanned.
- **Authorized sha must be reachable.** The fetch by sha depends on the source accepting that sha (protocol v2, `feasibility.md:41`). An unreachable sha must fail explicitly; the handling of that failure is in the plan, not verified here.
- **E9 is not in the evidence.** `plan.md:9` and `plan.md:201-204` cite an E9 Linux dockerd parity experiment, but `feasibility.md` contains no E9 section (E1 to E8 only). The workspace decisions here rest on E1 and E2, which were run on macOS with Docker Desktop and host git 2.56.1 (`feasibility.md:19`). On Linux, the bind-mounted `workspace/` must be owned by the container's uid, and Docker Desktop's ownership mapping hides mismatches (`feasibility.md:71`). That is unverified here.
- **Experiment git version.** E1 and E2 used git 2.56.1. Behaviour of by-sha fetch, `bundle verify`, and `diff-tree` on older git releases is not verified by this ADR.
- **Descriptor-based collection is platform-limited.** `O_NOFOLLOW` and `dir_fd` behaviour is platform-specific; the platform limits are documented with `fs.py` (AC-8.1), not in this ADR.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
