# 20261209 - The Protected Standalone Interpreter Is the Root of Trust; Closure Checks Are Detection

**Date:** 2026-12-09  
**Status:** Accepted (implemented 2026-12-09 for WF-008; real-runtime CI verification of T14 is pending and is not claimed here)  
**Deciders:** WellForge maintainer (WF-008 owner; plan `specs/20261207-workspace-isolation/plan.md`, approved 2026-12-07, amended 2026-12-08 and 2026-12-09)  
**Project:** wellforge (`wellforge-plugin/scripts/forge-worker.py`, `forgeworker/closure.py`, `doctor.py`)

---

## Context

The control plane runs with privilege over Docker. A process cannot prove the integrity of an interpreter and libraries it has already loaded; a check performed by the code under suspicion is self-verification.

## Decision

- **Root of trust:** a protected installation (root- or service-owned, not modifiable by untrusted principals), launched by its service definition with an absolute interpreter path, `-I -S` and an empty constructed environment. WF-008B provides it; WF-008 verifies and fails closed.
- **First stage** (`forge-worker.py`, before any forgeworker or forgerun import, using only `sys` and `posix`; under `-S` neither `os` nor `stat` is imported): isolated and no-site flags, no `PYTHON*`, `DYLD_*` or `LD_*`, and `sys.executable`, every `sys.path` entry, the script and the package directory pass the path rule up to `/` (root- or euid-owned, not group/other-writable, symlinks followed and judged, a Linux ACL refused). Failure is exit 3, `closure_unverified`, nothing else imported.
- **Second stage** (`closure.py`, `doctor`, every autonomous negotiation; read-only; **never executes an inspected binary**): the same path rule on the trusted paths, the interpreter against `node.json`, `sys.prefix`, stdlib and loaded modules, no `pyvenv.cfg` redirection and no `.pth`, **native libraries by static load-command parsing** (own stdlib Mach-O and ELF readers over `pread`, with their search orders), git and its exec-path tree at the recorded path, loader and runtime configuration, the Lima instance configuration (`mounts: []`, socket-only forwards), the Docker socket path, the runs root, node state, image provenance and the repository `.git`.
- These are **misconfiguration detection, not proof**: no `dlopen` tracing, no code-signature check; a macOS ACL needs libc and is the second stage's.

## Failure shape

Self-verification presented as proof: the code being checked is the code that checks, and a hostile loader library changes both. Recognise it wherever a "verified install" is established by a process that already loaded the install.

## Options considered

### Option A - Protected installation as root of trust plus detection (chosen)

### Option B - Self-verification presented as proof (rejected)

**Rejected.** An integrity check by the interpreter it checks proves nothing against a planted library.

### Option C - Homebrew Python in an operator-writable prefix (rejected)

**Rejected.** An operator-writable prefix lets the untrusted principal replace the interpreter or a library (DR3 F1, proven).

### Option D - Running `otool` or `ldd` on unverified binaries (rejected)

**Rejected.** Those tools load or execute the binary under inspection, defeating the purpose; the static parser reads bytes only.

## Consequences

**Positive:** a careless or hostile writable path in the loader chain is found before any run; the check needs no execution of untrusted code.

**Negative / limitations:** until WF-008B provisions the protected installation, no production node passes the autonomous gate; the check is detection rooted in an install that does not exist yet; the first-stage module set was observed on CPython 3.9.6 and 3.13.18 only.

## History

- **2026-12-09.** Written from plan.md section 5.3, 15 (2) and the final code (T15). WF-008B installs the protected tree and the service definition; WF-008 only checks.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
