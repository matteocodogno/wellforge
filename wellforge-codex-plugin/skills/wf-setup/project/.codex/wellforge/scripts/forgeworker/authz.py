"""The autonomous capability gate, in code (WF-008 T8; plan §3, §5.1, §10.4, §11, M7, AC-16.2, AC-4.5).

* Credential grants on an **autonomous** node need all of: a registered authorization verifier (registered once per
  process, in process, by WF-009/WF-010) that approves each grant for this run and attempt, prerequisites verified now,
  and a policy of `none`/`run-local` whose enforcement was verified. A registered verifier is necessary, not
  sufficient. `unrestricted` is refused on autonomous nodes whatever the authorization.
* On a trusted-development node a grant needs the caller's authorization record: evidence, never proof.
* `scheduler` sessions and unattended entry points are refused on trusted-development nodes; on autonomous nodes only the
  service identity passes the §5.1 checks (delegated to `node.check_invocation`).
* The `runner` session (WF-009 amendment A1): attended trusted automated execution on a trusted-development node only;
  refused on an autonomous node (`runner_on_autonomous`) and, on every profile, when unattended (`runner_unattended`).
* WF-008C `controlled-egress` (plan §5): the egress policy is authorized by a SEPARATE egress verifier (`register_egress`, once,
  never replaced) on autonomous nodes, or by the caller's record on trusted-development ones (`check_egress`). Grants under it need
  the egress checks of the negotiation (`egress_verified`) on EVERY profile, checked before anything else, and the grant verifier is
  told the policy (`egress_profile`, `policy_digest`) so a credential and a destination set are approved together.
* WF-008C A1 (integration.md §7.3): a caller that has the attempt's full binding passes it (`binding`: the worker and
  enforcement image Ids and every grant's `(name, slot)`); both verifiers then also receive `worker_image_id`,
  `enforcement_image_id` and `grants`, and the grant verifier this grant's `slot`. The production verifier
  (`attempt_auth.Verifier`) refuses any call without them; a verifier that ignores them is unaffected.

There is no bypass: no flag, environment variable or configuration key reaches this module. A synthetic-credential test
registers its verifier through `register`, the same API production uses, inside the test process. The module reads no
environment and no file, and holds no credential value: verifiers see names, never values.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import node as _node
from .errors import WorkerError

AUTONOMOUS, TRUSTED_DEV = "autonomous_isolated", "trusted_development"
GRANT_POLICIES = ("none", "run-local", "controlled-egress")


class Registry:
    """The authorization-verifier registry. One verifier, registered once; it can be neither replaced nor removed."""

    def __init__(self):
        self._verifier = None
        self._egress = None

    @property
    def verifier(self):
        return self._verifier

    @property
    def egress_verifier(self):
        return self._egress

    def register_egress(self, verifier):
        if not callable(verifier):
            raise TypeError("an egress verifier must be callable")
        if self._egress is not None:
            raise WorkerError("capability_unavailable", "an egress verifier is already registered in this process",
                              {"reason": "verifier_already_registered"})
        self._egress = verifier

    def register(self, verifier):
        if not callable(verifier):
            raise TypeError("an authorization verifier must be callable")
        if self._verifier is not None:
            raise WorkerError("capability_unavailable", "an authorization verifier is already registered in this process",
                              {"reason": "verifier_already_registered"})
        self._verifier = verifier


_DEFAULT = Registry()


def default_registry():
    return _DEFAULT


def register(verifier):
    """Register the process's authorization verifier (once). Called with `name=`, `run_id=`, `attempt_id=` (never a value);
    it approves a grant only by returning exactly `True`."""
    _DEFAULT.register(verifier)


def register_egress(verifier):
    """Register the process's egress-policy verifier (once). Called with `profile=`, `policy_digest=`, `run_id=`, `attempt_id=`; it
    approves only by returning exactly `True`. Production code registers none: WF-009/WF-010 does (decision D4)."""
    _DEFAULT.register_egress(verifier)


def _binding_kw(binding):
    """The A1 binding as verifier keywords: `worker_image_id`, `enforcement_image_id`, `grants` (sorted pairs)."""
    if binding is None:
        return {}
    if not isinstance(binding, dict) or set(binding) != {"worker_image_id", "enforcement_image_id", "grants"}:
        raise ValueError("binding is exactly worker_image_id, enforcement_image_id and grants")
    pairs = tuple(sorted(tuple(p) for p in binding["grants"]))
    if not all(len(p) == 2 and all(isinstance(x, str) for x in p) for p in pairs):
        raise ValueError("binding grants are (name, slot) pairs")
    return {"worker_image_id": binding["worker_image_id"], "enforcement_image_id": binding["enforcement_image_id"], "grants": pairs}


def check_egress(profile, snapshot, *, registry=None, run_id, attempt_id, authorization=None, binding=None):
    """Authorize a bound egress snapshot (plan §5): autonomous: the registered egress verifier returns exactly True for this
    profile, policy digest, run and attempt; trusted development: the caller's authorization record (evidence, never proof).
    Anything else is `egress_not_authorized`."""
    if profile not in _node.PROFILES:
        raise ValueError("unknown profile %r" % (profile,))
    if getattr(snapshot, "run_id", None) != run_id or getattr(snapshot, "attempt_id", None) != attempt_id:
        raise WorkerError("egress_not_authorized", "the egress snapshot is bound to another run or attempt", {"reason": "binding_mismatch"})
    if profile == TRUSTED_DEV:
        if not valid_authorization(authorization):
            raise WorkerError("egress_not_authorized", "controlled-egress on a trusted-development node needs the caller's authorization record",
                              {"reason": "authorization_missing"})
        return dict(authorization)
    verifier = (registry or _DEFAULT).egress_verifier
    if verifier is None:
        raise WorkerError("egress_not_authorized", "no egress verifier is registered: controlled-egress is unavailable on an autonomous node",
                          {"reason": "no_verifier"})
    try:
        ok = verifier(profile=snapshot.profile, policy_digest=snapshot.policy_digest, run_id=run_id, attempt_id=attempt_id,
                      **_binding_kw(binding))
    except Exception as e:  # noqa: BLE001 - a verifier that fails is a refusal, never a pass
        raise WorkerError("egress_not_authorized", "the egress verifier failed: %s" % type(e).__name__, {"reason": "verifier_error"}) from None
    if ok is not True:
        raise WorkerError("egress_not_authorized", "the egress verifier did not approve this policy", {"reason": "not_approved"})
    return None


def valid_authorization(record):
    """The caller authorization record (`authorized_by`, `scope`, `time`): present and non-blank. Evidence, not proof."""
    return (isinstance(record, dict)
            and all(isinstance(record.get(k), str) and record[k].strip() for k in ("authorized_by", "scope", "time")))


@dataclass(frozen=True)
class GrantDecision:
    grants: tuple
    authorization: dict | None = None


def check_grants(profile, network_policy, grants, *, registry=None, run_id, attempt_id, prerequisites_verified=False,
                 enforcement_verified=False, authorization=None, egress=None, egress_verified=False, binding=None):
    """Raise a `WorkerError` unless the grants may be delivered; returns a `GrantDecision`. Never sees a value. Under
    `controlled-egress`, `egress` is the bound snapshot and `egress_verified` must be exactly True, on every profile."""
    if profile not in _node.PROFILES:
        raise ValueError("unknown profile %r" % (profile,))
    if not isinstance(grants, tuple) or not all(isinstance(g, str) for g in grants):
        raise TypeError("grants must be a tuple of credential names")
    if not grants:
        return GrantDecision(())
    if network_policy == "controlled-egress" and (egress_verified is not True or egress is None):
        raise WorkerError("capability_unavailable", "grants under controlled-egress need the authorized, verified egress policy",
                          {"reason": "egress_unverified"})
    if profile == TRUSTED_DEV:
        if not valid_authorization(authorization):
            raise WorkerError("grant_not_authorized", "grants on a trusted-development node need the caller's authorization record",
                              {"reason": "authorization_missing"})
        return GrantDecision(grants, dict(authorization))
    if network_policy == "unrestricted":
        raise WorkerError("capability_unavailable", "grants are not available under `unrestricted` on an autonomous node (M7)",
                          {"reason": "unrestricted_on_autonomous"})
    if network_policy not in GRANT_POLICIES:
        raise WorkerError("network_policy_unsupported", "grants are allowed only under none or run-local",
                          {"policy": network_policy})
    verifier = (registry or _DEFAULT).verifier
    if verifier is None:
        raise WorkerError("capability_unavailable", "no authorization verifier is registered: grants are unavailable on an autonomous node",
                          {"reason": "no_verifier"})
    if prerequisites_verified is not True:
        raise WorkerError("capability_unavailable", "the deployment prerequisites are not verified", {"reason": "prerequisites_unverified"})
    if enforcement_verified is not True:
        raise WorkerError("capability_unavailable", "the network policy's enforcement is not verified", {"reason": "enforcement_unverified"})
    extra = {"egress_profile": egress.profile, "policy_digest": egress.policy_digest} if network_policy == "controlled-egress" else {}
    bkw = _binding_kw(binding)
    slots = dict(bkw.get("grants", ()))
    for name in grants:
        if bkw and name not in slots:
            raise WorkerError("grant_not_authorized", "grant %s is not part of the attempt's binding" % name, {"grant": name})
        try:
            approved = verifier(name=name, run_id=run_id, attempt_id=attempt_id, **extra,
                                **(dict(bkw, slot=slots[name]) if bkw else {}))
        except Exception as e:  # noqa: BLE001 - a verifier that fails is a refusal, never a pass
            raise WorkerError("grant_not_authorized", "the authorization verifier failed for %s: %s" % (name, type(e).__name__),
                              {"grant": name, "reason": "verifier_error"}) from None
        if approved is not True:
            raise WorkerError("grant_not_authorized", "the authorization verifier did not approve %s" % name, {"grant": name})
    return GrantDecision(grants)


def check_unrestricted(profile, backend, *, authorization=None, trusted_host=False, preflight=None):
    """`unrestricted` (plan §11): never on an autonomous node; on a trusted-development node the host backend needs
    `trusted_host=True` and the authorization record, the container backend the record and a clean preflight (no probe
    of the denylist may answer; one that cannot run refuses: absence is never isolation)."""
    if profile == AUTONOMOUS:
        raise WorkerError("capability_unavailable", "`unrestricted` is unavailable on an autonomous node whatever the authorization (M7)",
                          {"reason": "unrestricted_on_autonomous"})
    if backend == "host" and trusted_host is not True:
        raise WorkerError("host_not_trusted", "the host backend needs trusted_host=True", {})
    if not valid_authorization(authorization):
        raise WorkerError("unrestricted_not_authorized", "`unrestricted` needs the caller's authorization record", {})
    if backend == "host":
        return
    if preflight is None:
        raise WorkerError("unverifiable", "the `unrestricted` preflight did not run", {"check": "preflight"})
    try:
        hits = list(preflight())
    except Exception as e:  # noqa: BLE001
        raise WorkerError("unverifiable", "the `unrestricted` preflight failed: %s" % type(e).__name__, {"check": "preflight"}) from None
    if hits:
        raise WorkerError("unrestricted_unsafe_host", "the preflight reached %d denied address(es)" % len(hits), {"hits": hits})


def check_session(node, *, session="controller", unattended=False, euid=None, accounts=None, console=None, platform=None):
    """The trusted invocation boundary (§5.1): euid 0 refused; trusted-development refuses a `scheduler` session and any
    unattended entry point (`capability_unavailable`); autonomous passes only the service identity (`identity_mismatch`).
    `runner` (A1): allowed only attended on trusted-development; refused on autonomous (`runner_on_autonomous`) and
    whenever unattended (`runner_unattended`), both `capability_unavailable`. `platform` is the A19 test seam (default: this
    host), passed through to `check_invocation`."""
    return _node.check_invocation(node, euid=euid, accounts=accounts, console=console, session=session, unattended=unattended,
                                  platform=platform)
