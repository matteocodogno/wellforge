"""The scheduler on an autonomous node (WF-008B T12; specs/20261211-autonomous-deployment plan §10, spec AC-8, AC-11).

The node service (`forgenode.service`, target `scheduler`) calls `serve` once it is `ready`: after the WF-008A closure, the
node and binding checks, the bounded runtime wait and the A20 kernel-credential check. This module adds no second
serving path and no second recovery state machine: it builds the autonomous configuration and hands over to
`forgesched.serve.run`, the sequence `forge-sched.py serve` uses.

* **Session.** `scheduler`, unattended, on an `autonomous_isolated` node, as the service identity
  (`authz.check_session`); the WF-009 `runner` session stays refused here (`runner_on_autonomous`).
* **Configuration.** From the root-owned deployment only (`config.autonomous`): the operators file is
  `<etc>/operators.json` (root 0644, read with `forgenode.config.read_protected`), the gateway is `<ipc>/sched.sock`
  (service-owned, ops group, 0660), the service uid is never an operator, the backend is `container`.
* **Capabilities (WF-008C, installed-node integration closure).** The node service injects `container`, `egress`,
  `credentials` and `authorizations`, and the declarations of the node's execution adapters, each built from root-owned
  deployment state (forgenode.wiring). Each absent one leaves its capability refused. `serve` loads the declared adapters
  with `config.load_adapters` (a test double is refused here as on a runner); a refused one, and any name the node refused
  itself (`refused`), is offered as a `config.RefusedAdapter`, so a submit naming it is refused `harness_unavailable` with
  the action that fixes it, never silently.
* **State.** `<state>` (service 0700): `sched.lock`, `repo.git` and the store, never reachable by an operator.
* **Identity before every dispatch.** `verify_identity` (A20) runs before each dispatch; a refusal dispatches nothing
  more, stops the loop and is re-raised (`serve.DispatchRefused`) for the service to record `phase: refused`.
"""
from __future__ import annotations

from . import SchedError
from . import config as CF
from . import scheduler as SC
from . import serve as SV


def check_scheduler_session(node, **kw):
    """`authz.check_session(node, session="scheduler", unattended=True)`; a refusal becomes a `SchedError` with its code.
    `kw` (`accounts`, `console`, `euid`) are the WF-008A test seams; the node service passes none."""
    from forgeworker import authz as AZ
    from forgeworker.errors import WorkerError
    try:
        AZ.check_session(node, session="scheduler", unattended=True, **kw)
    except WorkerError as e:
        raise SchedError(e.code, e.message, e.detail) from None


def configure(*, state_dir, ipc_dir, ops_gid, service_uid, operators_file, read_protected, container=None, egress=None,
              credentials=None, authorizations=None, adapters=None):
    """The autonomous `Config`; `read_protected(path) -> bytes` is the root-owned-file reader (forgenode.config).
    WF-008C: `container`, `egress`, `credentials`, `authorizations` and the adapter declarations (`adapters`) are injected
    the same way (`config.autonomous`; forgesched never imports forgenode, AC-9); each absent one leaves its capability
    refused.
    The operators file is read once, here, when the scheduler starts: a change to it (adding or revoking an operator)
    takes effect when the node service restarts (`systemctl restart`), documented in docs/NODE-DEPLOYMENT.md."""
    try:
        raw = read_protected(operators_file)
    except Exception as e:  # noqa: BLE001 - NodeError or OSError: the operators file cannot be trusted
        raise SchedError("config_missing" if getattr(e, "detail", {}).get("reason") == "missing" else "state_unsafe",
                         "%s cannot be trusted or read: %s" % (operators_file, getattr(e, "message", e)),
                         {"path": operators_file}) from None
    return CF.autonomous(state_dir, ipc_dir=ipc_dir, ops_gid=ops_gid, operators_raw=raw, operators_file=operators_file,
                         node_state=state_dir, service_uid=service_uid, container=container, egress=egress,
                         credentials=credentials, authorizations=authorizations, adapters=adapters)


def offered_adapters(cfg, refused=None):
    """(adapters, contracts, problems) the node offers: `cfg.adapters` loaded by `config.load_adapters`, plus a
    `config.RefusedAdapter` under every name that was refused (by the loader, or by the node itself: `refused`
    {name: action}). A refused name never falls back to anything."""
    adapters, contracts, problems = CF.load_adapters(cfg)
    for name, action in sorted((refused or {}).items()):
        problems[name] = {"code": "harness_unavailable", "action": str(action)}
    for name, p in problems.items():
        adapters[name] = CF.RefusedAdapter(name, p["code"], p["action"])
        contracts[name] = None
    return adapters, contracts, problems


def serve(node, cfg, stop, *, verify_identity, adapters=None, contracts=None, supervisor_factory=None, emit=None,
          session_kw=None, refused=None):
    """Check the session, take `<state>/sched.lock`, then `forgesched.serve.run` with `verify_identity` before every
    dispatch, until `stop`. Raises `SchedError` (refused before serving, or the store unusable), `serve.DispatchRefused`
    (identity refused while serving); returns None when stopped. The adapters are the node's declarations
    (`offered_adapters`); test suites may still inject built `adapters`/`supervisor_factory` in-process exactly as they do
    for `forge-sched.py serve`; the node service never does."""
    if cfg.session != "scheduler" or cfg.socket_gid is None:
        raise SchedError("config_invalid", "the autonomous scheduler needs the autonomous configuration", {})
    if verify_identity is None:
        raise SchedError("config_invalid", "the autonomous scheduler needs the node's identity check", {})
    from forgerun.errors import StoreError
    check_scheduler_session(node, **(session_kw or {}))
    SV.check_private_state(cfg.state_dir)
    problems = {}
    if adapters is None:
        adapters, contracts, problems = offered_adapters(cfg, refused)
    own = SC.take_lock(cfg.state_dir, allow_sticky=cfg.allow_sticky)
    try:
        return SV.run(cfg, node, own, stop, state=cfg.state_dir, adapters=dict(adapters or {}), contracts=contracts,
                      refused=problems, supervisor_factory=supervisor_factory, before_dispatch=verify_identity, emit=emit)
    except StoreError as e:     # the store's own codes stay in its detail; the node sees one closed word
        code = "schema_incompatible" if e.code == "schema_incompatible" else "store_unavailable"
        raise SchedError(code, "the run store cannot be used: %s" % e.message, {"store_code": e.code}) from None
    finally:
        own.release()
