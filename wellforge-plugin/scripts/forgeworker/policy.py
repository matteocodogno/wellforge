"""Capability and guarantee matrix, and negotiation (WF-008 T8; plan §3, §4, §5.1, §5.4, §6, §11, §19 B2; ACs 1.1-1.3,
4.1, 4.4-4.6, 16.2).

`MATRIX` is plan §3's table as data: for each (backend, network policy) and each node profile a `Cell` that is `enforced`,
`available` or `unavailable` (U: refused with its code before any side effect, nothing launched), plus what it needs.
`GUARANTEES` is the guarantee table; `ENFORCED` is what each backend declares (`host` declares none).

The profile is a property of the node (`node.json`), never of the request: `Request` has no such field and `negotiate`
reads `node.profile`.

`negotiate` order, every step failing closed and no step mutating before the last: the cell (pure, no I/O: a U cell sends
nothing, not even a read), the invocation boundary (§5.1), the store schema (`doctor.check_store_schema`: a development v2
store from before round 2 is `schema_unsupported`, never upgraded or touched), the profile's capability checks
(closure, continuity, runtime and pod self-tests; a check that is missing or crashes is `unverifiable`), the daemon's API
version, the unrestricted/grant gates of `authz`, and last the **mandatory** duplicate-network-name 409 probe (§19 B2).

The probe mutates the daemon (it creates, and removes, two networks), so it runs only on an executor that declares or has a
fence (`before_send`): tracked temporary resources, a by-name sweep and a verified cleanup. The attempt-bound fenced executor
is created by T12/T13, which pass it as `probe_executor` (or as `client`); here it is injected and tested against the fake
daemon. Nothing in this module reads the environment or a file.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import NamedTuple

from . import authz
from . import node as _node
from .dockerapi import DockerApiError, DockerTransportError
from .errors import WorkerError

PROFILES = _node.PROFILES
BACKENDS = ("host", "container")
POLICIES = ("none", "run-local", "allowlist", "unrestricted", "controlled-egress")
EGRESS = "controlled-egress"
ENFORCED_STATUS, AVAILABLE, UNAVAILABLE = "enforced", "available", "unavailable"


class Cell(NamedTuple):
    status: str
    code: str | None        # the refusal of an unavailable cell
    needs: tuple            # what negotiation must establish (see `_NEEDS`)


def _u(code):
    return Cell(UNAVAILABLE, code, ())


_TD, _AUTO = "trusted_development", "autonomous_isolated"
_NPU = _u("network_policy_unsupported")
MATRIX = {
    ("host", "unrestricted"): {_TD: Cell(AVAILABLE, None, ("trusted_host", "authorization")), _AUTO: _u("capability_unavailable")},
    ("host", "none"): {_TD: _NPU, _AUTO: _NPU},
    ("host", "run-local"): {_TD: _NPU, _AUTO: _NPU},
    ("host", "allowlist"): {_TD: _NPU, _AUTO: _NPU},
    ("host", "controlled-egress"): {_TD: _NPU, _AUTO: _NPU},
    ("container", "none"): {_TD: Cell(AVAILABLE, None, ("continuity",)),
                            _AUTO: Cell(ENFORCED_STATUS, None, ("closure", "continuity", "selftest"))},
    ("container", "run-local"): {_TD: Cell(AVAILABLE, None, ("continuity", "pod_selftest")),
                                 _AUTO: Cell(ENFORCED_STATUS, None, ("closure", "continuity", "selftest", "pod_selftest"))},
    ("container", "unrestricted"): {_TD: Cell(AVAILABLE, None, ("continuity", "authorization", "preflight")),
                                    _AUTO: _u("capability_unavailable")},
    ("container", "allowlist"): {_TD: _NPU, _AUTO: _NPU},           # the historical placeholder: refused, never reinterpreted (WF-008C D3)
    # WF-008C plan §5: the pod, then the egress policy authorized by a trusted component, then the enforcement plane observed from inside
    ("container", "controlled-egress"): {
        _TD: Cell(AVAILABLE, None, ("continuity", "pod_selftest", "egress_authorization", "egress_selftest")),
        _AUTO: Cell(ENFORCED_STATUS, None, ("closure", "continuity", "selftest", "pod_selftest", "egress_authorization", "egress_selftest"))},
}

_H, _N, _R, _X, _G = "host", "container:none", "container:run-local", "container:unrestricted", "container:controlled-egress"
GUARANTEES = {
    "explicit_env": {_H: "env vars only; the worker reads every file and socket of the operator uid (N)", _N: "E", _R: "E",
                     _X: "env only; ambient network credentials (metadata, host services) N", _G: "E"},
    "fs_isolation": {_H: "N", _N: "E", _R: "E", _X: "E", _G: "E"},
    "process_isolation": {_H: "N", _N: "E", _R: "E", _X: "E", _G: "E"},
    "no_other_run_services": {_H: "N", _N: "E", _R: "E (own pod only)", _X: "N", _G: "E (own pod only)"},
    "no_outbound_network": {_H: "N", _N: "E: no network path; artifact channel N for granted values", _R: "E (no external route); artifact channel N as for none",
                            _X: "N", _G: "P (partial: NOT no-outbound; enforced for the connection target only): TLS on 443 to the profile's exact hosts through the run's relay; "
                                         "data sent to them, domain fronting and credential misuse N"},
    "resource_limits": {_H: "N", _N: "E", _R: "E", _X: "E", _G: "E"},
    "disk": {_H: "N", _N: "E/monitored", _R: "E/monitored", _X: "E/monitored", _G: "E/monitored"},
    "verified_termination": {_H: "process group; macOS remainder unverified, blocks release", _N: "E", _R: "E", _X: "E", _G: "E"},
}
ENFORCED = {"host": frozenset(), "container": frozenset(GUARANTEES)}

# what a missing / false check means, per need (a missing check is always `unverifiable`: it fails closed)
_FALSE_CODE = {"closure": "closure_unverified", "continuity": "continuity_lost", "selftest": "backend_unavailable",
               "pod_selftest": "network_policy_unsupported"}


@dataclass(frozen=True)
class Request:
    """What a caller asks for. No profile: it is the node's (M7)."""
    backend: str
    network_policy: str
    trusted_host: bool = False
    authorization: dict | None = None
    grants: tuple = ()
    egress_profile: str | None = None    # WF-008C: a profile NAME of the node catalogue; never destinations


@dataclass(frozen=True)
class Negotiated:
    profile: str
    label: str                  # the profile, recorded in every record (AC-1.3)
    backend: str
    network_policy: str
    status: str                 # enforced | available
    guarantees: dict
    enforced: frozenset
    daemon: dict | None
    probe: dict | None
    authorization: dict | None
    grants: tuple
    checks: tuple = field(default=())
    egress: object = None      # WF-008C: the bound, authorized, self-tested `egress.Snapshot`


def egress_verified(neg):
    """True only for a controlled-egress negotiation that authorized AND self-tested its snapshot (plan §5; the grant gate's input)."""
    return (isinstance(neg, Negotiated) and neg.network_policy == EGRESS and neg.egress is not None
            and "egress_authorization" in neg.checks and "egress_selftest" in neg.checks)


def cell(profile, backend, network_policy):
    """The matrix cell; an unknown backend or policy is refused with its code, an unknown profile is a programming error."""
    if profile not in PROFILES:
        raise ValueError("unknown profile %r" % (profile,))
    if backend not in BACKENDS:
        raise WorkerError("capability_unavailable", "unknown backend %r" % (backend,), {"reason": "unknown_backend"})
    if network_policy not in POLICIES:
        raise WorkerError("network_policy_unsupported", "unknown network policy %r" % (network_policy,), {"policy": network_policy})
    return MATRIX[(backend, network_policy)][profile]


def guarantees_for(backend, network_policy):
    column = "host" if backend == "host" else "container:" + network_policy
    return {prop: row[column] for prop, row in GUARANTEES.items() if column in row}


def _refuse_cell(profile, backend, network_policy, c):
    raise WorkerError(c.code, "%s with network policy %s is unavailable on a %s node" % (backend, network_policy, profile),
                      {"profile": profile, "backend": backend, "policy": network_policy})


def _run_check(name, fn):
    """A capability check: it must raise (its own `WorkerError`) on failure or return anything but `False`; missing or
    crashing is `unverifiable`."""
    if fn is None:
        raise WorkerError("unverifiable", "the %s check was not supplied" % name, {"check": name})
    try:
        res = fn()
    except WorkerError:
        raise
    except Exception as e:  # noqa: BLE001
        raise WorkerError("unverifiable", "the %s check failed to run: %s" % (name, type(e).__name__), {"check": name}) from None
    if res is False:
        raise WorkerError(_FALSE_CODE[name], "the %s check failed" % name, {"check": name})


def _store_schema(store):
    if store is None:
        raise WorkerError("unverifiable", "the store schema was not checked: no store connection", {"check": "store_schema"})
    from forgerun.errors import StoreError
    from . import doctor
    try:
        doctor.check_store_schema(store)
    except doctor.Finding as f:
        raise StoreError("schema_unsupported", f.message, {"reason": f.code}) from None


# ── the duplicate-network-name probe (§6, §19 B2) ────────────────────────────────────────────────────────────

def is_fenced(executor):
    """True for an executor that journals before it sends: it declares `fenced`, or it is a `DockerClient` built with a
    `before_send` hook (the fence)."""
    return getattr(executor, "fenced", None) is True or getattr(executor, "_before_send", None) is not None


def probe_duplicate_network_name(executor, *, nonce=None, track=None, deadline=None):
    """The mandatory start-up probe: a second network of the same name must answer 409. `executor` is a fenced Docker
    executor (`network_create/_remove/_list`); every temporary network is tracked (`track(event, kind, id, name)` with
    event in intend|created|refused|removed|leaked) and, whatever happens, swept by exact name and verified gone.
    Returns `{"supported": True, "name", "resources"}`; `backend_unavailable` when the daemon allows duplicates or answers
    anything but 409, `cleanup_incomplete` when a probe network cannot be proven removed, `unverifiable` when `executor`
    is not fenced."""
    if not is_fenced(executor):
        raise WorkerError("unverifiable", "the duplicate-network-name probe mutates the daemon and needs a fenced executor",
                          {"reason": "probe_unfenced", "check": "network_probe"})
    name = "wf-probe-%s" % (nonce or secrets.token_hex(8))
    resources = {}
    emit = track or (lambda *a: None)

    def note(event, ident=None):
        emit(event, "network", ident, name)

    spec = {"Name": name, "Internal": True, "Labels": {"wf.probe": "network-name"}}
    failure, unsent = None, False
    try:
        for attempt in (1, 2):
            note("intend")
            try:
                made = executor.network_create(dict(spec), deadline=deadline)
            except DockerApiError as e:
                if attempt == 2 and e.status == 409:
                    note("refused")
                    break
                failure = WorkerError("backend_unavailable", "duplicate network probe: create answered %s" % e.status,
                                      {"reason": "probe_failed", "status": e.status})
                break
            except DockerTransportError as e:
                failure = WorkerError("backend_unavailable", "duplicate network probe: %s" % e,
                                      {"reason": "probe_failed", "cause": getattr(e, "reason", None)})
                if attempt == 1 and getattr(e, "sent", True) is False:
                    unsent = True            # nothing reached the daemon: there is nothing to sweep
                break
            resources[made["Id"]] = {"id": made["Id"], "name": name, "state": "created"}
            note("created", made["Id"])
            if attempt == 2:
                failure = WorkerError("backend_unavailable", "the daemon allows duplicate network names (no 409)",
                                      {"reason": "duplicate_network_names_allowed"})
    finally:
        leaked = set() if unsent else _sweep(executor, name, resources, note, deadline)
    if leaked:
        raise WorkerError("cleanup_incomplete", "probe network(s) %s could not be proven removed" % ", ".join(sorted(leaked)),
                          {"name": name, "leaked": sorted(leaked), "reason": "unverifiable_cleanup" if leaked == {"?"} else "removal_failed"}) from failure
    if failure:
        raise failure
    return {"supported": True, "name": name, "resources": list(resources.values())}


def _sweep(executor, name, resources, note, deadline):
    """Remove every network of exactly this name (found by listing: a create whose answer was lost is still ours), then
    verify by listing again. Returns the ids that could not be proven gone (`{"?"}` when the listing itself failed)."""
    def listing():
        found = executor.network_list(filters={"name": [name]}, deadline=deadline)
        return [n["Id"] for n in found if n.get("Name") == name]
    try:
        ids = listing()
    except (DockerApiError, DockerTransportError, WorkerError):
        return {"?"}
    for nid in ids:
        resources.setdefault(nid, {"id": nid, "name": name, "state": "found"})
        try:
            executor.network_remove(nid, deadline=deadline)
        except DockerApiError as e:
            if e.status != 404:
                continue
        except (DockerTransportError, WorkerError):
            continue
        resources[nid]["state"] = "removed"
        note("removed", nid)
    try:
        left = set(listing())
    except (DockerApiError, DockerTransportError, WorkerError):
        return {"?"}
    for nid in left:
        resources[nid]["state"] = "leaked"
        note("leaked", nid)
    return left


# ── negotiation ────────────────────────────────────────────────────────────────────────────────────────────

def negotiate(node, request, *, store=None, client=None, probe_executor=None, closure_check=None, continuity_check=None,
              selftest=None, pod_selftest=None, preflight=None, registry=None, run_id=None, attempt_id=None, session="controller",
              unattended=False, euid=None, accounts=None, console=None, nonce=None, track=None, deadline=None, egress_resolve=None,
              egress_selftest=None, binding=None):
    """Profile (the node's) x backend x network policy x capabilities -> `Negotiated`, or the §5.4 refusal. See the module
    docstring for the order; only the final probe mutates, and only through a fenced executor."""
    profile = node.profile
    c = cell(profile, request.backend, request.network_policy)
    if c.status == UNAVAILABLE:
        _refuse_cell(profile, request.backend, request.network_policy, c)
    if (request.network_policy == EGRESS) != (request.egress_profile is not None):
        raise WorkerError("network_policy_unsupported", "an egress profile is named by, and only by, a controlled-egress request",
                          {"policy": request.network_policy, "reason": "egress_profile_mismatch"})
    authz.check_session(node, session=session, unattended=unattended, euid=euid, accounts=accounts, console=console)
    _store_schema(store)
    done = []
    checks = {"closure": closure_check, "continuity": continuity_check, "selftest": selftest, "pod_selftest": pod_selftest}
    for need in c.needs:
        if need == "trusted_host" or need == "authorization" or need == "preflight":
            continue          # the authz gate below
        if need in checks:
            _run_check(need, checks[need])
            done.append(need)
    if request.network_policy == "unrestricted":
        authz.check_unrestricted(profile, request.backend, authorization=request.authorization, trusted_host=request.trusted_host,
                                 preflight=preflight)
        done.append("unrestricted")
    snap = None
    if request.network_policy == EGRESS:
        # the policy from the node (never the request), authorized by a trusted component, then the enforcement plane observed
        if egress_resolve is None or egress_selftest is None:
            raise WorkerError("unverifiable", "controlled-egress needs the egress resolver and self-test", {"check": "egress"})
        snap = egress_resolve()
        authz.check_egress(profile, snap, registry=registry, run_id=run_id, attempt_id=attempt_id, authorization=request.authorization,
                           binding=binding)
        done.append("egress_authorization")
        try:
            res = egress_selftest(snap)
        except WorkerError:
            raise
        except Exception as e:  # noqa: BLE001
            raise WorkerError("unverifiable", "the egress self-test failed to run: %s" % type(e).__name__, {"check": "egress_selftest"}) from None
        if res is not True:
            raise WorkerError("network_policy_unsupported", "the egress self-test did not pass", {"reason": "egress_unverified"})
        done.append("egress_selftest")
    daemon = probe = None
    if request.backend == "container":
        if client is None:
            raise WorkerError("unverifiable", "a container negotiation needs a daemon client", {"check": "daemon"})
        try:
            daemon = client.negotiate(deadline=deadline)
        except DockerTransportError as e:
            raise WorkerError("backend_unavailable", str(e), {"reason": getattr(e, "reason", None)}) from None
        done.append("api_version")
    # the gate of the autonomous grants: prerequisites and enforcement are what the checks above just established
    gd = authz.check_grants(profile, request.network_policy, tuple(request.grants), registry=registry, run_id=run_id,
                            attempt_id=attempt_id, prerequisites_verified=True,
                            enforcement_verified=c.status == ENFORCED_STATUS, authorization=request.authorization, egress=snap,
                            egress_verified=snap is not None and "egress_selftest" in done and "egress_authorization" in done,
                            binding=binding)
    if request.backend == "container":
        probe = probe_duplicate_network_name(probe_executor if probe_executor is not None else client, nonce=nonce, track=track,
                                             deadline=deadline)
        done.append("network_probe")
    return Negotiated(profile=profile, label=profile, backend=request.backend, network_policy=request.network_policy,
                      status=c.status, guarantees=guarantees_for(request.backend, request.network_policy),
                      enforced=ENFORCED[request.backend], daemon=daemon, probe=probe, authorization=gd.authorization or
                      (dict(request.authorization) if request.authorization else None), grants=gd.grants, checks=tuple(done), egress=snap)
