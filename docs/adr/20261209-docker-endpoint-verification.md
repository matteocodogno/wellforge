# 20261209 - The Docker Endpoint Is Verified on the Connection Used, With a Recorded Peer Allowlist and a Recorded Trusted Group for Rootful Linux

**Date:** 2026-12-09  
**Status:** Accepted (implemented 2026-12-09 for WF-008; T14 real-Docker CI green, run 48285329759)  
**Deciders:** WellForge maintainer (WF-008 owner; plan `specs/20261207-workspace-isolation/plan.md`, approved 2026-12-07, amended 2026-12-08 and 2026-12-09)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/dockerapi.py`, `fs.py`, `runtime.py`)

---

## Context

The daemon socket is the control plane's most privileged resource. A path that names an attacker's socket, a socket swapped between check and connect, or a proxy that is not the daemon would turn every request into a request to someone else. The earliest design accepted a socket owned by "root or the daemon".

## Decision

Endpoint and peer verification are mandatory in the trusted connection path (`DockerClient` requires an `EndpointPolicy`; none is `unverifiable`, reason `no_endpoint_policy`):

1. The socket path is resolved once at registration with `realpath` and recorded as `unix://<real path>`; later connects never follow links. The chain, owner and permissions are checked (`fs.check_socket_path`) at construction and **again at every connect**, and the socket's identity is compared across the `connect`.
2. Right after connect, **before any byte is sent**, the kernel's peer credentials on that very connection (macOS `LOCAL_PEERCRED` and `LOCAL_PEERPID`, Linux `SO_PEERCRED`) must match one entry of the policy's **explicit, recorded allowlist** (`{uid, exe?}`). The kernel uid is authoritative, pid and executable are best effort; a uid-only entry trusts any process of that uid. Trusted local proxies (Docker Desktop's backend, Lima's host agent) are such recorded entries, never an implicit "root or the daemon". A refusal is `backend_unavailable`, reason `endpoint_refused`.
3. The record (`runtime.json`: `peers`, `observed_peer`, `requested_socket`, `trusted_group`) is compared at registration and at every continuity check; a changed allowlist is `endpoint_changed`. A record without valid `peers` is `bad_record` and must be re-registered.
4. Unverifiable or inconsistent endpoints are refused and a required continuity check is never silently skipped.

**Rootful Linux, trusted group (F-1, plan 19.2).** A rootful `dockerd` creates its socket `root:docker` 0660, which the owner-only rule refuses; the owner-only rule stays the default. The **Linux rootful profile only** accepts a group-writable socket when all of these hold, each refusal being `fs_unsafe_path` with its own reason: the socket is owned by uid 0 and its mode is exactly 0660 on Linux (`group_owner`, `group_mode`, `group_unsupported` on macOS, where ACLs are not inspected); its gid equals the **trusted group recorded in the protected node endpoint policy** (`trusted_group = {gid, uids}`, none configured means 0600-only; `group_mismatch`); it has no POSIX ACL (`acl`, unreadable xattrs refuse); **every principal with effective access belongs to the trusted computing base**: the group's member set from the group database (supplementary members plus accounts whose primary gid is the gid) is a subset of the recorded `uids` (`group_member`; an unreadable or inconsistent database is `group_db`); and the connected peer read from the kernel is uid 0 (`peer_uid_not_root`) on top of the allowlist.

- **Docker group membership is root-equivalent.** The recorded trusted group and its member uids are the accepted trust boundary of the rootful profile, which is accepted only on a dedicated host. `getpwall` sees what NSS enumerates; a directory service that hides accounts is outside the check.
- Nothing chmods a socket and the control plane never runs as root.
- **Persistent, non-interactive socket provisioning for rootless Linux and Lima is WF-008B's responsibility.** Those profiles must present an owner-only socket; the CI rootless job and the macOS checklist set mode 0600 explicitly as a stand-in for what the deployment must do.

## Failure shape

A trust decision made about a path rather than about the connection, or about a name rather than the kernel's account of the peer. Check the thing you are actually talking to, at the moment you talk to it.

## Options considered

### Option A - Per-connection verification, recorded allowlist, recorded trusted group (chosen)

### Option B - Accept a socket owned by "root or the daemon" (rejected)

**Rejected** (A1). It names a class of principals instead of recorded identities, trusts any root-owned proxy and cannot say which proxy was approved.

### Option C - Relax the owner-only rule for any 0660 socket (rejected)

**Rejected** (F-1). A group-writable socket is root access for every member; accepting it without recording the group and its membership accepts an unbounded set of principals.

### Option D - chmod the socket from the control plane (rejected)

**Rejected.** The service identity is not root and a control plane that rewrites its own trust anchor defeats the check.

## Consequences

**Positive:** a swapped, redirected or foreign socket is refused before the first byte; the rootful profile has an explicit, minimal, tested exception.

**Socket activation (observed in CI run 48285329759).** On the rootful runner systemd creates and owns the listening socket, so `SO_PEERCRED` on the connection names the creator of the listening socket (systemd, uid 0, pid 1), not the process that serves it. The peer check therefore authenticates who created the socket, not which process serves it; root is already in the trusted computing base, so this adds no principal, but it must not be read as proof of the serving process.

**Negative / limitations:** the connect-by-path race is closed by kernel peer credentials plus before/after socket identity, not by the path; a uid-only allowlist entry trusts any process of that uid; on macOS the trusted-group path is simply unavailable; rootful membership checks depend on what NSS enumerates; the only real peer verified read-only before T14 is Docker Desktop (uid 501, `com.docker.backend`); the Lima and rootful peers are exercised by the T14 suite, whose CI result is pending.

## History

- **2026-12-09.** Written from plan.md section 6, 19 A1, 19.2 (F-1) and the final code (T15). Folds in the F-1 amendment found by the T14 rootful run.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
