"""The attempt supervisor (plan §11, §17 R1, R3, R4, R5, R10, R12; AC-4.1-4.4, AC-4.6, AC-6.1-6.3, AC-10.1, AC-11.3).

**Attempt flow** (`Supervisor.dispatch`, the scheduler's callback; one supervisor thread per live attempt under
`serve`, or inline with `threaded=False`):

1. `claim` (900 s), then `bind_execution(execution_id=<attempt_id>)` - `complete` needs `running` (R3);
2. `set_attempt_deadline(min(now + attempt_timeout_s, run_deadline))`, an absolute UTC time in the store, so a
   restart recomputes what is left from it (AC-4.3);
3. `adapter.launch(ctx)` (or the gate argv of a gate task);
4. the WF-008A `RunRequest`: `repo = <state>/repo.git`, `sha` = the attempt's input commit, the backend from the envelope
   (`trusted_host` = the envelope chose the host backend) and the network from `attempt_network`: the envelope's policy for a
   workload attempt, `none` for a gate attempt on a backend that enforces it (never inherited; plan §6, D-NET-1),
   `authorization` / `authorized_by` from the run's request binding (the submitting uid and the request digest),
   `lease_s` = the deadline plus a margin (A3),
   `spec.timeout_s` = the deadline minus now, the harness config dir (A2) under `<state>/harness`;
5. host attempts run `[<python>, -I, -S, <wsinit.py>, --repo, <repo.git>, --sha, <input>, --, *launch.argv]`;
6. `run_attempt` runs in its own thread; this thread renews the lease every 300 s while it runs, delivers an
   operator cancel (`forgeworker.request_cancel`) as soon as the attempt's directory exists, and re-checks
   `cancel_requested` right after the controller is spawned and again before the result is mapped (R12).

**Result mapping** (`_map`):

| `run_attempt` status | what the supervisor records |
|---|---|
| `completed` | output decoded (head+tail capture, the adapter's whole-line rules), usage snapshots, effects, the harness outcome; the delivery collected (host: `RunRepo.snapshot` of the result's workspace, `collect_evidence` for a native GATE attempt only - never for a harness attempt - the workspace deleted; container: `import_container` of the accepted commits plus the collected uncommitted patch), the head moved by compare-and-set; `complete(succeeded)`, or `complete(failed)` when the harness outcome is not `success` |
| `cancelled`, cancel ledger `controller/timeout` (termination verified) | `complete(failed)`, class `timeout_verified` (R5) |
| `cancelled` by an operator | `complete(cancelled)`, facts `termination_verified` and `reconciled` |
| `refused` | `complete(failed)`, class `authorization_refused` / `credential_unavailable` / `harness_unavailable` / `policy_violation` - never retried |
| `failed`, no blocking obligation, abort cleanup ran and no worker exit (it never launched) | `complete(failed)`, the refusal's class (`refusal_class`: any code, policy included; an unknown or missing code is `policy_violation`), `refusal_code` and `message` in the record - never retried (AC-6.3) |
| `failed` with no blocking obligation otherwise (a worker ran) | `complete(failed)`, class `worker_failed_verified` |
| `termination_unverified`, `controller_died`, `controller_timeout`, `cleanup_incomplete`, `failed` with something blocking | no `complete`: the attempt is handed to recovery |

**Hand-off to recovery.** The holder gives its lease up explicitly (`renew(duration_s=1)`: nothing but the holder can
shorten it), and once it has lapsed `maintain()` runs a `recovery.Recovery` pass: the verifier child process decides
whether the attempt is verifiably over (then the task follows the retry policy) or not (`needs_human`). An expired
lease alone is never taken as proof of termination: the store only lets recovery look, the verifier decides.

**Retry** (`retry_verdict`, R4a): every failed attempt is judged by `policy.retry_eligible` on what the store holds
(class, reconcile record, every effect of the task, the effect scope, the attempt count, the remaining budget); when
it is eligible the task is `requeue`d (`eligible=True` with the policy's reason), otherwise it stays `failed`. The
scheduler asks the same question before it dispatches any task that already has an attempt.

**Effects.** The harness's `effect` events (`Decoded.effects`) are recorded `record_effect_intent` + `confirm_effect`
(id `<attempt>/<effect>`); an intent the harness never confirmed is left `intended`, `complete` refuses to bury it,
and recovery's effect verifier makes it `unknown` (a person decides). LIMITATION: declared effects are recorded after
the fact, from the captured stream, once the worker has ended; the store's "intent before the effect" ordering holds
for the record, not for the moment the harness acted.

**Budgets.** Deadlines are absolute UTC in the store (`budgets.run_deadline_utc`, `attempt_deadlines`) and every
remaining time is recomputed from them. Before each dispatch the cost and token ceilings are compared with the
per-turn deltas (`accounting`); dispatch is refused once what remains is below the minimum for one attempt
(`policy.budget_allows`). `cap_kind` comes from the adapter (`soft` unless it declares a strict pre-consumption cap).

**Cancel.** The gateway records `cancel_requested` and calls `request_cancel(run_id)`: live attempts get
`forgeworker.request_cancel`, queued tasks `cancel_queued`; the run closes `cancelled` once every attempt is
terminal and reconciled (`maintain`).

**Adapters** are given as built objects (`config.load_adapters` for `serve`; tests inject theirs in-process) with
their contract module (for `LaunchContext` and `usage_delta`). The supervisor names no adapter package.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from . import SchedError, accounting, delivery as DL, dispatch as D, policy, privstate
from .request import _query

_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from forgerun.clock import format_ts, parse_ts  # noqa: E402
from forgerun.errors import StoreError  # noqa: E402
from forgeworker import fs as _fs  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

from .recovery import Recovery, cli_verifier  # noqa: E402

PLUGIN_DIR = os.path.dirname(_SCRIPTS)
WSINIT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wsinit.py")
NATIVE_GATE = os.path.join(_SCRIPTS, "native-gate.py")
# `-I` keeps the scripts dir off sys.path (safe path), so a plugin script run in its own interpreter would not see the
# modules shipped beside it (an installed node's bundled PyYAML, `wellforge/yaml/`). The boot puts the scripts dir - and
# only it: never the cwd, a worker-authored checkout - first, then runs the script as __main__.
_GATE_BOOT = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); del sys.argv[:2]; "
              "runpy.run_path(sys.argv[0], run_name='__main__')")


def gate_script_argv(python, script, *args):
    """argv running plugin `script` under `python -I` with the scripts dir first on sys.path."""
    return [python, "-I", "-c", _GATE_BOOT, _SCRIPTS, script] + list(args)
CLAIM_S = 900
RENEW_S = 300
LEASE_MARGIN_S = 120
LEASE_MIN_S = 180            # forgeworker.run: 3 x (T_boot + T_op) with the default Timeouts
LEASE_MAX_S = 14400          # forgeworker.run.LEASE_S_MAX (A3)
POLL_S = 0.2
OUTPUT_READ_MAX = 9 * 1024 * 1024
MIN_ATTEMPT = {"cost_usd": 0.01, "tokens": 1, "seconds": 10}
HANDOFF_STATUSES = ("termination_unverified", "controller_died", "controller_timeout", "cleanup_incomplete")


def a1_exposure_notes(rec, pairs):
    """WF-008C (round 10, integration.md §7.23): the exposure declaration of each A1 grant, `{name: note}`, recorded by
    WF-008A before delivery (`credentials.record_exposures`). On an autonomous node the declaring caller is the node
    administrator, through the node's vault slot and the A1 record; a vault slot carries no expiry the node could vouch
    for, so its lifetime class is `static`, and only the administrator can revoke it at its provider (`manual:<slot>`).
    The scope names the slot, the procedure and the record (names only, never a value). Nothing here relaxes the
    note's validation: a slot or reference the screen refuses still refuses the attempt."""
    rid = str(rec.get("record_id") or "")[:12]
    return {n: {"declared_lifetime": "static", "declared_revocation": "manual:%s" % s,
                "scope_note": ("node vault slot %s, delivered as %s for %s attempt %s under A1 record %s"
                               % (s, n, rec.get("procedure"), rec.get("attempt_seq"), rid))[:256]}
            for n, s in pairs}


def result_error(res):
    """What the controller said when an attempt did not complete, bounded and value-free, for the attempt summary: its error
    code and message, the detail's closed words (reason, op, check names) and what still blocked (obligation role, kind,
    state). A hand-off used to keep only its status, so the reason of a controller that failed with something blocking was
    nowhere in the store (WF-008C diagnostic window: the installed node's execute attempt). None when there is no error."""
    if not isinstance(res, dict):
        return None
    err, blocking = res.get("error"), res.get("blocking")
    if not isinstance(err, dict) and not blocking:
        return None
    out = {}
    if isinstance(err, dict):
        out["code"] = str(err.get("code"))[:80] if err.get("code") is not None else None
        out["message"] = str(err.get("message") or "")[:500] or None
        det = err.get("detail") if isinstance(err.get("detail"), dict) else {}
        for k in ("reason", "op", "field", "check"):
            if isinstance(det.get(k), (str, int)):
                out[k] = str(det[k])[:120]
        probs = det.get("problems")
        if isinstance(probs, list):
            out["problems"] = [str(p.get("check") if isinstance(p, dict) else p)[:80] for p in probs[:20]]
    if isinstance(blocking, list):
        # an entry is an obligation record (its role, kind, state) or, as the controller reports it, an obligation id
        out["blocking"] = [{k: str(b.get(k))[:60] for k in ("role", "kind", "state", "obligation_id") if b.get(k) is not None}
                           if isinstance(b, dict) else str(b)[:60] for b in blocking[:20]]
    return out
HEAD_PROCEDURES_GATE = ("prepare",)
VERIFY_GATE_DEPTH = 2        # a container verify gate: the evidence overlay and the reviewed head (`_request`)
REVIEW_DEPTH_MAX = 32        # a container review harness: at most this many commits, base included (`_review_depth`)
NO_HEAD_PROCEDURES = ("native-review",)


API_KEY_CONTAINER = "api-key-container"     # WF-008C: the Claude Code adapter's container API-key mode (§3.1)
EGRESS_LOST = "egress_enforcement_lost"     # WF-008C I11: forgeworker.run.EGRESS_LOST, a failure class of its own (never retried)


def refusal_class(code):
    """A WF-008A refusal code -> the failure class (never retried: AC-6.3)."""
    c = str(code or "")
    if "credential" in c:
        return "credential_unavailable"
    if any(k in c for k in ("authoriz", "trusted", "unattended", "session", "runner_on", "not_permitted")):
        return "authorization_refused"
    if any(k in c for k in ("capability_unavailable", "closure", "node", "harness", "binding", "image", "runtime")):
        return "harness_unavailable"
    return "policy_violation"


def _pre_launch_refusal(res):
    """A `failed` controller result whose worker never launched: the controller's abort cleanup ran and there is no exit. Such
    a result is a refusal whatever its code (credential, authorization, harness AND policy): AC-6.3 never retries any of them,
    and neither WF-008A's closed error catalogue nor WF-007's classes mark any pre-launch code as transient infrastructure, so
    nothing here is retried. A code outside the catalogue, or none, fails closed (`refusal_class` -> policy_violation)."""
    return "cleanup" in (res or {}) and not (res or {}).get("exit")


def harness_class(outcome):
    """A decoded harness outcome that is not `success` -> its failure class."""
    return "resume_failed" if outcome == "resume_failed" else "harness_transient"


def moves_head(spec):
    """Only execute / stage tasks and `prepare` move the run head (plan §7)."""
    kind, proc = (spec or {}).get("kind"), (spec or {}).get("procedure")
    if kind == "harness":
        return proc not in NO_HEAD_PROCEDURES
    return kind == "gate" and proc in HEAD_PROCEDURES_GATE


def _epoch(ts):
    return parse_ts(ts).timestamp()


GATE_NETWORK = "none"      # plan §6: a gate or verification attempt asks for no network at all


def network_isolated(backend, policy):
    """Does `backend` ENFORCE "no outbound network" under `policy`? Read from WF-008A's own tables, never assumed: the backend
    must declare the guarantee (`ENFORCED`) and the (backend, policy) column of the guarantee table must say enforced. The host
    backend declares nothing; an unknown backend or policy has no column. So an unknown is never reported as isolated."""
    from forgeworker import policy as wp
    return ("no_outbound_network" in wp.ENFORCED.get(backend, ())
            and str(wp.guarantees_for(backend, policy).get("no_outbound_network", "N")).startswith("E"))


def attempt_network(kind, backend, envelope_policy, *, adapter_policy=None):
    """The network of one attempt, decided here from the task kind and never from adapter-supplied launch info (D-NET-1).

    * a gate attempt (native `prepare` / `verify`, a full-profile `gate:<producer>`) WANTS `none` (plan §6) whatever the
      workload's envelope says: it never inherits `unrestricted`, or a controlled-egress policy WF-008C adds. On a backend that
      enforces `none` it asks for `none`. On a backend that cannot isolate (host) it asks for `unrestricted` only when the
      envelope itself chose that (the one value the host backend accepts, the trust being the operator's), else it still asks
      for `none` and WF-008A refuses it. Either way the record says `isolated: False`: no isolation is claimed there.
    * any other attempt keeps the envelope's policy (an adapter's own `network_policy` still applies, as before).

    -> {"backend", "envelope", "wanted", "requested", "isolated", "why"?}: `requested` is what WF-008A is asked for,
    `isolated` whether the backend enforces "no outbound network" under it."""
    if kind != "gate":
        policy = adapter_policy or envelope_policy
        return {"backend": backend, "envelope": envelope_policy, "wanted": policy, "requested": policy,
                "isolated": network_isolated(backend, policy)}
    if network_isolated(backend, GATE_NETWORK):
        policy = GATE_NETWORK
    else:
        policy = "unrestricted" if envelope_policy == "unrestricted" else GATE_NETWORK
    rec = {"backend": backend, "envelope": envelope_policy, "wanted": GATE_NETWORK, "requested": policy,
           "isolated": network_isolated(backend, policy)}
    if not rec["isolated"]:
        rec["why"] = "the %s backend cannot isolate the network: this gate attempt is not network-isolated" % backend
    return rec


class _GateIncomplete(Exception):
    """A native gate that cannot be run on what the run holds (no review, record-review refused): incomplete."""

    def __init__(self, why):
        super().__init__(why)
        self.why = why


# native-gate.py exit codes (its EXIT table) -> what the runner makes of them, per procedure
GATE_EXIT = {"accepted": 0, "remediation": 1, "incomplete": 2, "refused": 3, "not_ready": 4, "usage": 5,
             # WF-008C I13-P1: a DELEGATED gate (container backend) that found nothing to stop on - never an acceptance on
             # its own: the runner runs the trusted history verifier and applies `historyverify.delegated_outcome`
             "pending_verifier": 6}
HISTORY_VERIFY = "history-verify"   # the procedure of the trusted verifier's own (fenced, WF-008A) attempt
_DELEGATED_CODE = {"accepted": 0, "remediation": 1, "incomplete": 2, "refused": 3}


class _Attempt:
    """What one attempt is: ids, lease, input, deadline, and what was observed."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


class Supervisor:
    """Runs the tasks the scheduler dispatches. `run_repo` is the run's `delivery.RunRepo`; `adapters` {name: built
    execution adapter}; `contracts` {name: the adapter's contract module} (`LaunchContext`, `usage_delta`).
    Injection points for tests: `run_attempt(req, *, timeout, popen)`, `request_cancel(run_id, attempt_id)`,
    `verifier(run_id, attempt_id)`, `gate_runner(argv, cwd)`."""

    def __init__(self, store, cfg, adapters, *, run_repo, contracts=None, node_state=None, runs_root=None,
                 scratch_root=None, run_attempt=None, request_cancel=None, verifier=None, gate_runner=None,
                 python=None, plugin_dir=PLUGIN_DIR, uid=None, open_store=None, threaded=False, claim_s=CLAIM_S,
                 renew_s=RENEW_S, lease_margin_s=LEASE_MARGIN_S, container=None, min_attempt=None, billing=None,
                 controller_python=None, gate_python=None, history_pin=None):
        self.store, self.cfg, self.adapters = store, cfg, dict(adapters or {})
        self.contracts = dict(contracts or {})
        self.repo = run_repo
        self.state = cfg.state_dir
        self.kw = dict(allow_sticky=cfg.allow_sticky)
        self.node_state = node_state or cfg.node_state
        self.runs_root = runs_root or os.path.join(self.state, "attempts")
        self.scratch_root = scratch_root or os.path.join(self.state, "scratch")
        self.harness_root = os.path.join(self.state, "harness")
        for d in (self.runs_root, self.scratch_root, self.harness_root, os.path.join(self.state, "runs")):
            os.close(_fs.open_dir_chain(d, create_missing=True, private_leaf=True, **self.kw))
        self.controller_python = controller_python or self._node_interpreter() or sys.executable
        self.python = python or self.controller_python
        # native-gate.py needs the plugin's own dependencies (pyyaml): the runner's interpreter, `-I` without `-S`
        self.gate_python = gate_python or sys.executable
        self.plugin_dir = plugin_dir
        self.uid = os.geteuid() if uid is None else uid
        self.holder = "runner:%d:%d:%s" % (self.uid, os.getpid(), uuid.uuid4().hex[:8])
        self._run_attempt = run_attempt or self._default_run_attempt
        self._request_cancel = request_cancel or self._default_request_cancel
        self.verifier = verifier or cli_verifier(python=self.controller_python, node_state=self.node_state,
                                                 runs_root=self.runs_root, repo=self.repo.path,
                                                 authorized_by="runner:%d" % self.uid,
                                                 data_root=((container if container is not None else getattr(cfg, "container", None))
                                                            or {}).get("data_root"))
        self.gate_runner = gate_runner or self._default_gate_runner
        self.open_store = open_store
        self.threaded = threaded
        self.claim_s, self.renew_s, self.lease_margin_s = claim_s, renew_s, lease_margin_s
        self.container = container if container is not None else getattr(cfg, "container", None)
        self.credentials = getattr(cfg, "credentials", None)          # WF-008C: the node's vault reader (autonomous only)
        self.authorizations = getattr(cfg, "authorizations", None)    # WF-008C: the A1 record reader (autonomous only)
        self.history_pin = history_pin        # WF-008C I13: the verifier's library pin (historyverify's when None; tests inject)
        self._gate_digest_memo = None
        self.min_attempt = dict(MIN_ATTEMPT, **(min_attempt or {}))
        self.billing = dict(billing or {})
        self._lock = threading.Lock()
        self._tls = threading.local()
        self._owner_thread = threading.current_thread()
        self._cancel_runs = set()
        self._reconcile_wanted = False
        self.wake = None
        self._live = {}               # attempt_id -> _Attempt (ours)
        self._handoffs = {}           # attempt_id -> {"run_id", "task_id", "expires_at"}
        self._verified = {}           # attempt_id -> evidence of a verified termination we could not complete
        self._bases = set()
        self._threads = []
        self.events = []              # (event, ids...) - the order things happened in, for tests and doctor

    # ── wiring for the scheduler ─────────────────────────────────────────────────────────────────────
    def scheduler_kwargs(self):
        return {"budget_ok": self.budget_ok, "retry_eligible": self.retry_verdict,
                "on_prior_attempt": self.on_prior_attempt}

    def _store(self):
        """The store for the calling thread: a supervisor thread opens its own connection (`open_store`)."""
        if self.threaded and self.open_store and threading.current_thread() is not self._owner_thread:
            st = getattr(self._tls, "store", None)
            if st is None:
                st = self._tls.store = self.open_store()
            return st
        return self.store

    def _now(self, store=None):
        return (store or self.store).clock.now()

    def _rid(self, *parts):
        """A store request id of the runner's own (prefixed: WF-008A's controller uses `bind:<attempt>` and the like)."""
        return "sched:" + ":".join(str(p) for p in parts)

    # ── budgets ──────────────────────────────────────────────────────────────────────────────────────
    def adapter_of(self, view):
        name = (((view.get("request") or {}).get("request") or {}).get("harness") or {}).get("adapter")
        return name, self.adapters.get(name)

    def contract_of(self, name):
        """The adapter's contract module (`LaunchContext`, `usage_delta`): the declared one, else the adapter's own."""
        mod = self.contracts.get(name)
        if mod is None and self.adapters.get(name) is not None:
            mod = sys.modules.get(type(self.adapters[name]).__module__)
        return mod

    def usage_delta_of(self, name):
        return getattr(self.contract_of(name), "usage_delta", None)

    def totals(self, view):
        name, _a = self.adapter_of(view)
        rows = accounting.run_rows(view)
        deltas = accounting.per_turn_deltas(rows, self.usage_delta_of(name))
        return accounting.totals(deltas, billing=self.billing.get(name, "metered")), self.usage_delta_of(name) is not None

    def remaining_budget(self, view, now=None):
        budget = view.get("budget") or {}
        tot, ok = self.totals(view)
        deadline = budget.get("run_deadline_utc")
        return accounting.remaining(budget, tot, now_s=_epoch(now or self._now()),
                                    deadline_s=None if deadline is None else _epoch(deadline), deltas_available=ok)

    def minimum_for(self, view):
        _name, adapter = self.adapter_of(view)
        caps = {}
        try:
            caps = (adapter.capabilities() or {}) if adapter is not None else {}
        except Exception:  # noqa: BLE001
            caps = {}
        out = dict(self.min_attempt)
        for dim, key in (("cost_usd", "min_attempt_cost_usd"), ("tokens", "min_attempt_tokens")):
            if isinstance(caps.get(key), (int, float)) and not isinstance(caps.get(key), bool):
                out[dim] = caps[key]
        return out

    def budget_ok(self, view):
        """The pre-dispatch budget rule (AC-11.3): the remaining cost, tokens and time each cover one attempt."""
        return policy.budget_allows(self.remaining_budget(view), self.minimum_for(view))

    # ── retry (R4a) ──────────────────────────────────────────────────────────────────────────────────
    def _facts(self, store, run_id, kind, attempt_id=None):
        rows = _query(store, "SELECT data FROM journal WHERE run_id = ? AND type = 'fact.recorded' "
                             "AND json_extract(data, '$.kind') = ? ORDER BY id", (run_id, kind))
        import json
        out = [json.loads(r["data"])["data"] for r in rows]
        return [d for d in out if attempt_id is None or d.get("attempt_id") == attempt_id]

    def _completion_detail(self, store, attempt_id):
        import json
        rows = _query(store, "SELECT data FROM journal WHERE attempt_id = ? AND type = 'task.completed' "
                             "ORDER BY id DESC LIMIT 1", (attempt_id,))
        return (json.loads(rows[0]["data"]).get("detail") or {}) if rows else {}

    def _task_effects(self, store, task_id):
        import json
        rows = _query(store, "SELECT e.effect_id, e.state, e.intent FROM effects e JOIN attempts a ON "
                             "a.attempt_id = e.attempt_id WHERE a.task_id = ? ORDER BY e.rowid", (task_id,))
        out = []
        for r in rows:
            try:
                intent = json.loads(r["intent"] or "{}")
            except ValueError:
                intent = {}
            out.append({"effect_id": r["effect_id"], "state": r["state"], "repeatable": intent.get("repeatable") is True})
        return out

    def retry_inputs(self, store, task, view):
        """The arguments of `policy.retry_eligible` for `task`, read from the store."""
        attempts = task.get("attempts") or []
        last = attempts[-1] if attempts else {}
        aid = last.get("attempt_id")
        detail = self._completion_detail(store, aid) if aid else {}
        rec = self._facts(store, view["run_id"], "reconciled", aid) if aid else []
        cls = detail.get("class") if last.get("state") == "failed" else (rec[-1].get("class") if rec else None)
        spec = task.get("spec") or {}
        env = (((view.get("request") or {}).get("request") or {}).get("envelope") or {})
        return {"retry_class": cls, "attempt_state": last.get("state"), "reconciled": bool(rec),
                "effects": self._task_effects(store, task["task_id"]), "effect_scope": env.get("effect_scope"),
                "reached_running": detail.get("launched", True) is not False, "attempts": len(attempts),
                "max_attempts": spec.get("max_attempts") or 1, "allowed_classes": spec.get("retry_class"),
                "remaining_budget": self.remaining_budget(view), "min_attempt_budget": self.minimum_for(view)}

    def retry_verdict(self, *, task, run):
        """The scheduler's prior-attempt hook: `policy.retry_eligible` on the store's facts."""
        store = self._store()
        view = run if run is not None else store.run_view(task["run_id"])
        return policy.retry_eligible(**self.retry_inputs(store, task, view))

    def on_prior_attempt(self, task, reason):
        """A ready task whose retry the policy refused: recorded once; `maintain` then closes the run incomplete
        (the task is cancelled with the run's other queued work - the store has no `ready -> failed`)."""
        store = self._store()
        try:
            store.record_fact(request_id=self._rid("retry-refused", task["task_id"], len(task.get("attempts") or [])),
                              run_id=task["run_id"], kind="refusal",
                              data={"task_id": task["task_id"], "ref": task.get("ref"), "reason": reason,
                                    "attempts": len(task.get("attempts") or []), "what": "retry_refused"})
        except (StoreError, ValueError):
            pass

    def _after_failure(self, store, task_id, run_id):
        """Apply the retry policy to a task this supervisor just completed `failed`."""
        view = store.run_view(run_id)
        task = next(t for t in view["tasks"] if t["task_id"] == task_id)
        ok, why = policy.retry_eligible(**self.retry_inputs(store, task, view))
        if ok:
            try:
                store.requeue(request_id=self._rid("requeue", task_id, len(task["attempts"])), task_id=task_id,
                              eligible=True, policy_reason=why)
            except StoreError as e:
                why = "requeue_refused:%s" % e.detail.get("reason", e.code)
                ok = False
        self.events.append(("retry", task_id, ok, why))
        return ok, why

    # ── cancel ───────────────────────────────────────────────────────────────────────────────────────
    def request_cancel(self, run_id):
        """The gateway's `on_cancel` (any thread; the `cancel_requested` fact is already recorded): live attempts of
        the run are marked, and their supervisor threads deliver `forgeworker.request_cancel`; queued tasks are
        cancelled and the run closed by `maintain` on the scheduler's thread. Touches no store."""
        with self._lock:
            self._cancel_runs.add(run_id)
            live = [a for a in self._live.values() if a.run_id == run_id]
        for a in live:
            a.cancel_wanted = True
        if self.wake is not None:
            self.wake()

    def request_reconcile(self, run_id=None):
        """The gateway's `on_reconcile` (any thread): the next `maintain` runs a recovery pass."""
        with self._lock:
            self._reconcile_wanted = True
        if self.wake is not None:
            self.wake()

    def cancel_requested(self, store, run_id):
        with self._lock:
            if run_id in self._cancel_runs:
                return True
        if self._facts(store, run_id, "cancel_requested"):
            with self._lock:
                self._cancel_runs.add(run_id)
            return True
        return False

    def _worker_env(self):
        """The forgeworker wiring of this process's controller, cancel and verifier calls: the state rules, and the runtime's
        data-root path from the node-injected container config (never from a request), so the dedicated controller re-reads
        the continuity evidence `runtime register` recorded (pre-CI rehearsal 2026-12-16: without it every container attempt
        was refused `continuity_lost: data_root_unverifiable`)."""
        from forgeworker import run as RUN
        return RUN.Env(allow_sticky=self.cfg.allow_sticky, data_root=(self.container or {}).get("data_root"))

    def _default_request_cancel(self, run_id, attempt_id):
        from forgeworker import run as RUN
        return RUN.request_cancel(self.node_state, self.runs_root, run_id, attempt_id,
                                  by="operator:%d" % self.uid, reason="operator_cancel",
                                  env=self._worker_env())

    def ledger_reason(self, run_id, attempt_id):
        from forgeworker import cancel as CN
        try:
            rec = CN.CancelLedger(os.path.join(self.runs_root, run_id, attempt_id), **self.kw).requested()
        except (WorkerError, OSError):
            return None
        return None if not rec else (rec.get("by"), rec.get("reason"))

    # ── dispatch ─────────────────────────────────────────────────────────────────────────────────────
    def dispatch(self, task):
        """The scheduler's callback. Returns False when the task is not taken (it is offered again)."""
        if self.threaded:
            th = threading.Thread(target=self._run_task_safe, args=(task,), name="forgesched-attempt", daemon=True)
            self._threads.append(th)
            th.start()
            return True
        return self._run_task(self.store, task)

    def _run_task_safe(self, task):
        try:
            self._run_task(self._store(), task)
        except Exception as e:  # noqa: BLE001 - a supervisor thread never takes the runner down
            self.events.append(("error", task.get("task_id"), type(e).__name__, str(e)[:300]))
        finally:
            st = getattr(self._tls, "store", None)
            if st is not None and st is not self.store:
                self._tls.store = None
                st.close()
            if self.wake is not None:
                self.wake()

    def join(self, timeout=None):
        for th in list(self._threads):
            th.join(timeout)

    def _run_task(self, store, task):
        run_id, task_id = task["run_id"], task["task_id"]
        view = store.run_view(run_id)
        if view["state"] != "open":
            return False
        if self.cancel_requested(store, run_id):
            self._cancel_queued(store, view)
            return False
        spec = task.get("spec") or {}
        kind = spec.get("kind")
        if kind in ("harness", "gate") and not self.budget_ok(view):
            self.events.append(("budget_refused", task_id))
            return False
        prepared = self._prepare(store, view, task)
        if prepared is False:
            return False
        claim = store.claim(request_id=self._rid("claim", task_id, uuid.uuid4().hex[:12]), task_id=task_id,
                            holder=self.holder, duration_s=self.claim_s)
        self.events.append(("claim", task_id, claim["attempt_id"]))
        store.bind_execution(request_id=self._rid("bind", claim["attempt_id"]), task_id=task_id, holder=self.holder,
                             token=claim["token"], execution_id=claim["attempt_id"])
        self.events.append(("bind", task_id, claim["attempt_id"]))
        a = _Attempt(run_id=run_id, task_id=task_id, ref=task.get("ref"), spec=spec, attempt_id=claim["attempt_id"],
                     seq=claim["seq"], token=claim["token"], claimed_at=self._now(store), view=view, task=task,
                     cancel_wanted=False, cancel_delivered=False, prepared=prepared, started_at=None, ended_at=None)
        if kind in ("approval", "close"):
            return self._runner_task(store, a)
        deadline = self._deadline(store, view)
        store.set_attempt_deadline(request_id=self._rid("deadline", a.attempt_id), task_id=task_id, holder=self.holder,
                                   token=a.token, deadline_utc=deadline)
        a.deadline = deadline
        self.events.append(("deadline", task_id, deadline))
        with self._lock:
            self._live[a.attempt_id] = a
        try:
            return self._attempt(store, a)
        finally:
            with self._lock:
                self._live.pop(a.attempt_id, None)

    def _prepare(self, store, view, task):
        """Before a claim: a task with completion prerequisites (the close task after a `gate:<producer>`, R6) is
        declined while one is unfinished or failed - its delivery could not be accepted (AC-3.2); `maintain` closes
        the run incomplete when one failed. None: nothing to prepare."""
        if any(e.get("kind") == "completion" for e in task.get("edges") or []):
            by_id = {t["task_id"]: t for t in view["tasks"]}
            if policy.completion_state(task, by_id) != "clear":
                self.events.append(("completion_wait", task["task_id"]))
                return False
        return None

    def _deadline(self, store, view):
        """min(now + attempt_timeout_s, run deadline), absolute UTC (AC-4.3)."""
        b = view.get("budget") or {}
        now = parse_ts(self._now(store))
        cand = now + datetime.timedelta(seconds=b.get("attempt_timeout_s") or 1200)
        if b.get("run_deadline_utc"):
            cand = min(cand, parse_ts(b["run_deadline_utc"]))
        return format_ts(cand)

    def remaining_s(self, store, attempt_id):
        """Seconds left before an attempt's stored deadline (recomputed from the absolute time, e.g. after a restart)."""
        rows = _query(store, "SELECT deadline_utc FROM attempt_deadlines WHERE attempt_id = ?", (attempt_id,))
        if not rows:
            return None
        return _epoch(rows[0]["deadline_utc"]) - _epoch(self._now(store))

    # ── runner-side tasks (no worker) ────────────────────────────────────────────────────────────────
    def _runner_task(self, store, a):
        """An approval task (already granted: the scheduler only offers it then) or the close task."""
        if a.spec.get("kind") == "close":
            return self._close_task(store, a)
        self._complete(store, a, "succeeded", {"class": None, "what": "approval_granted", "launched": False})
        return True

    def _close_task(self, store, a):
        head = ((a.view.get("head") or {}).get("head_sha"))
        ref = self.repo.publish(a.run_id, head) if head else None
        self._complete(store, a, "succeeded", {"class": None, "what": "close", "published": ref, "launched": False})
        self.maintain_run(store, a.run_id)
        return True

    # ── one attempt ──────────────────────────────────────────────────────────────────────────────────
    def _input_sha(self, store, a):
        head = (a.view.get("head") or {}).get("head_sha")
        if a.run_id not in self._bases:
            req = (a.view.get("request") or {}).get("request") or {}
            base = req.get("base")
            if base:
                try:
                    if (a.view.get("request") or {}).get("profile") == "native" or req.get("profile") == "native":
                        self.repo.fetch_base(req["repo"], base, history="complete")
                    else:
                        self.repo.fetch_base(req["repo"], base)
                except Exception as e:  # noqa: BLE001 - already present, or unreachable: the attempt input decides
                    self.events.append(("fetch_base", a.run_id, type(e).__name__))
            self._bases.add(a.run_id)
        return head

    def _launch(self, store, a):
        """-> (argv, plan_info) for the attempt. Raises SchedError(harness_unavailable / policy_violation)."""
        req = (a.view.get("request") or {}).get("request") or {}
        name = (req.get("harness") or {}).get("adapter")
        adapter = self.adapters.get(name)
        if adapter is None:
            raise SchedError("harness_unavailable", "adapter %s is not available to this runner" % name, {"adapter": name})
        ctx_cls = getattr(self.contract_of(name), "LaunchContext", None)
        if ctx_cls is None:
            raise SchedError("harness_unavailable", "adapter %s has no LaunchContext" % name, {"adapter": name})
        tools = tuple((req.get("harness") or {}).get("tools") or ())
        if not tools:
            # submit refuses `tools: []`; a stored request that has none is never run on the adapter's own default
            raise SchedError("policy_violation", "the request names no tools for its harness", {"adapter": name})
        remaining = self.remaining_budget(a.view)
        ctx = ctx_cls(run_id=a.run_id, task_id=a.task_id, attempt_seq=a.seq, procedure=a.spec.get("procedure"),
                      objective=self._objective(store, a, req), acceptance=tuple(req.get("acceptance") or ()),
                      workdir="/", resume_session=None, model=(req.get("harness") or {}).get("model"),
                      effort=(req.get("harness") or {}).get("effort"), tools=tools,
                      budget_usd=None if remaining.get("cost_usd") is None else max(0.0, float(remaining["cost_usd"])))
        try:
            plan = adapter.launch(ctx)
        except Exception as e:  # noqa: BLE001 - an adapter that cannot plan this attempt runs nothing
            raise SchedError("harness_unavailable", "adapter %s cannot launch %s: %s" % (name, a.spec.get("procedure"),
                             type(e).__name__), {"adapter": name}) from None
        return list(plan.argv), {"adapter": name, "plan": plan, "required": list(plan.required_credential_names),
                                 "harness_config": plan.harness_config_dir, "session_id": plan.session_id}

    def _objective(self, store, a, req):
        """The prompt's objective: the request's, plus what this procedure needs to know - the revision a review
        must name, and for a remediation round the verify findings it must address."""
        text = req.get("objective") or ""
        proc = a.spec.get("procedure")
        if proc == "native-review":
            text += "\n\nReview revision %s. End with a REVIEW: block naming that revision." % a.input_sha
            text += "\n\n" + self._preparation_note(store, a)
        if a.spec.get("remediation_of") and proc == "native-execute":
            findings = self.read_evidence(a.run_id).get("verify-findings.txt")
            if findings:
                text += "\n\nThe last verify asked for remediation. Its findings:\n%s" % findings.decode("utf-8", "replace")[:8000]
        return text

    def _argv(self, store, a, input_sha):
        """The attempt's argv and launch info: `native-gate.py <procedure>` for a native gate task, the adapter's
        launch for everything else (a full-profile `gate:<producer>` runs adapter procedure `<producer>`)."""
        if self.native_gate(a):
            if self._backend(a) == "container":
                # WF-008C I13-P1: a fresh WF-008A container of the pinned worker image runs the image's own read-only gate
                # closure, admitted only when the protected record, the control plane's digest and the pinned Id agree;
                # network none (attempt_network), no grants, no mounts; history-dependent checks are the verifier's
                from . import gateruntime as GR
                self._admit_gate_runtime((self.container or {}).get("image"))
                a.delegated = True
                return (GR.gate_argv(a.spec.get("procedure"), self.feature_slug(a.view), self.plugin_dir) + ["--delegate-history"],
                        {"gate": a.spec.get("procedure"), "delegated": True})
            return [self.gate_python, "-I", NATIVE_GATE, a.spec.get("procedure"), "--feature", self.feature_slug(a.view),
                    "--root", "."], {"gate": a.spec.get("procedure")}
        return self._launch(store, a)

    def _request(self, store, a, input_sha, argv, info):
        """The WF-008A RunRequest data (plain, no credential value)."""
        req = (a.view.get("request") or {}).get("request") or {}
        rq = a.view.get("request") or {}
        env = req.get("envelope") or {}
        backend = env.get("backend", "host")
        now = _epoch(self._now(store))
        left = _epoch(a.deadline) - now
        timeout_s = int(max(1, min(left, LEASE_MAX_S - self.lease_margin_s)))
        lease_s = int(min(LEASE_MAX_S, max(LEASE_MIN_S, timeout_s + self.lease_margin_s)))
        if backend == "host":
            argv = [self.python, "-I", "-S", WSINIT, "--repo", self.repo.path, "--sha", input_sha, "--"] + list(argv)
        required = list(info.get("required") or [])
        # WF-008A's launch contract (backends.base.check_launch): grants are delivered on the `bootstrap` stdin protocol
        # only, and `bootstrap` without grants has nothing to deliver. The adapter declares the names; the supervisor
        # assembles the spec, so it selects the protocol: an attempt that requires a credential is a bootstrap launch
        # (an ungranted name is refused credential_unavailable before the launch, run.py). Found on the installed node
        # (WF-008C diagnostic window, round 8): every credential-bearing execute was refused LaunchSpecInvalid.
        spec = {"argv": argv, "timeout_s": timeout_s, "required_credential_names": required,
                "stdin_protocol": "bootstrap" if required else "none"}
        if info.get("harness_config"):
            spec["harness_config"] = list(info["harness_config"])
        net = a.network = attempt_network(a.spec.get("kind"), backend, env.get("network_policy", "none"),
                                          adapter_policy=info.get("network_policy"))
        key_container = (getattr(self.adapters.get(info.get("adapter")), "__dict__", None) or {}).get("credential_mode") == API_KEY_CONTAINER
        if key_container and (backend != "container" or net["requested"] != "controlled-egress" or self.cfg.session != "scheduler"):
            # WF-008C §3.1: the container API-key mode runs only isolated, under controlled egress, with an A1 record
            raise SchedError("policy_violation", "the %s mode runs only on an autonomous node's container backend under "
                             "controlled-egress" % API_KEY_CONTAINER, {"reason": "api_key_container_not_isolated"})
        who = "uid:%s" % rq.get("caller_uid")
        data = {"run_id": a.run_id, "task_id": a.task_id, "attempt_id": a.attempt_id, "holder": self.holder,
                "token": a.token, "repo": self.repo.path, "sha": input_sha, "state_dir": self.node_state, "spec": spec,
                "runs_root": self.runs_root, "scratch_root": self.scratch_root, "backend": backend,
                "network_policy": net["requested"],
                "trusted_host": backend == "host",
                "authorization": {"authorized_by": who, "time": rq.get("created_at") or self._now(store),
                                  "scope": "run %s request %s" % (a.run_id, rq.get("request_sha256"))},
                "authorized_by": who, "grants": list(info.get("grants") or []), "lease_s": lease_s,
                "harness_config_root": self.harness_root, "unattended": False}
        if backend == "container" and self.native_gate(a) and a.spec.get("procedure") == "verify":
            # The verify input is `RunRepo.overlay_input`'s evidence commit; its parent is the head the review named. The
            # gate's review evidence must resolve that revision and diff it against the input (forge-state
            # `evidence_applies`), which a depth-1 workspace cannot: there the review never applies ("revision ... does not
            # resolve", exit 2). So this gate container gets the overlay and its parent: two commit objects, no ancestry
            # (WF-008A's provisioning grafts the workspace at the input; history stays the trusted verifier's).
            data["depth"] = VERIFY_GATE_DEPTH
        elif backend == "container" and a.spec.get("procedure") == "native-review":
            data["depth"] = self._review_depth(a, input_sha)
        if backend == "container":
            c = self.container or {}
            if not c.get("runtime_id") or not c.get("image"):
                raise SchedError("harness_unavailable", "no container runtime is configured for this runner", {})
            # WF-008C §7.7: the container API-key mode runs the node-derived harness image only (never the published worker,
            # never a pulled image); every other container attempt runs the configured worker image
            data.update(runtime_id=c["runtime_id"], image=self._harness_image(c) if key_container else self._image_data(c["image"]))
            if net["requested"] == "controlled-egress":
                data.update(self._egress_fields(env, c))
        if self.cfg.session == "scheduler" and (data["spec"]["required_credential_names"] or net["requested"] == "controlled-egress"):
            data["grants"], data["grant_notes"] = self._a1_grants(store, a, data)
        a.timeout_s, a.lease_s = timeout_s, lease_s
        return data

    def _preparation(self, store, a):
        """WF-008C §7.39: the runner's own preparation commit, verified from the runner's records -> (prep, base, spec path,
        added line or None) or (None, reason). The source is the run's accepted `prepare` delivery (input = the request's base,
        output = the preparation commit), never anything the workspace says; the commit is then checked in repo.git: the base
        is its parent chain, the reviewed revision descends from it, and `base..prep` changes exactly one path, the feature's
        `spec.md`, by adding exactly the single line `base: "<base>"` (native-gate `prepare`'s write) and removing nothing.
        `prep == base` (the spec already named its base, nothing to write) is a verified preparation with no change.
        Anything else is not verified: the review is told every change from the base is the implementation's."""
        req = ((a.view.get("request") or {}).get("request") or {})
        base, feature = req.get("base") or "", (req.get("feature") or "").strip("/")
        if not base or not feature or feature.startswith(("/", "-")) or ".." in feature.split("/") or "\\" in feature:
            return None, "the request names no base or no feature"
        rows = _query(store, "SELECT d.input_sha, d.output_sha FROM deliveries d JOIN attempts a ON a.attempt_id = d.attempt_id "
                             "JOIN task_specs s ON s.task_id = a.task_id JOIN tasks t ON t.task_id = a.task_id "
                             "WHERE t.run_id = ? AND s.procedure = 'prepare' AND a.state = 'succeeded' "
                             "AND d.delivery_outcome = 'accepted' ORDER BY d.recorded_at DESC, d.rowid DESC", (a.run_id,))
        if len(rows) != 1:
            return None, "%d accepted prepare deliveries in this run" % len(rows)
        inp, prep = rows[0]["input_sha"], rows[0]["output_sha"] or rows[0]["input_sha"]
        if inp != base:
            return None, "the prepare delivery's input is not the request's base"
        return self.verify_preparation(base, prep, a.input_sha, feature + "/spec.md")

    def verify_preparation(self, base, prep, head, spec):
        """`_preparation`'s repository half: `prep` (from the runner's own delivery record) against repo.git."""
        try:
            self.repo.depth_between(prep, head)
            n, names, added, removed = self.repo.preparation_delta(base, prep, spec)
        except Exception as e:  # noqa: BLE001 - not a descendant, unknown commit: not verified
            return None, "the preparation commit does not verify (%s)" % type(e).__name__
        if prep == base and n == 0 and not names:
            return (prep, base, spec, None), ""
        want = "base: %s" % json.dumps(base)
        if n != 1 or names != ["M\t" + spec] or added != [want] or removed:
            return None, "the preparation commit changes more than the runner's base line"
        return (prep, base, spec, want), ""

    def _preparation_note(self, store, a):
        """The review objective's statement of the runner's preparation (`_preparation`). It exempts nothing but the one
        verified change, and tells the reviewer to check that too; it never says what the verdict should be."""
        got, why = self._preparation(store, a)
        self.events.append(("review_preparation", a.run_id, "verified" if got else why))
        if not got:
            return ("Runner preparation: no verified preparation record (%s). Treat every change from the base as the "
                    "implementation's." % why)
        prep, base, spec, line = got
        if line is None:
            return ("Runner preparation (verified from the runner's own delivery records): it changed nothing; the feature's "
                    "base is %s and every change from it is the implementation's." % base)
        return ("Runner preparation (verified from the runner's own delivery records, not from the workspace): commit %s, "
                "the only commit between base %s and it, adds exactly one line to `%s`, `%s`, and changes nothing else. "
                "That line is the runner's bookkeeping, not the implementation's; confirm the commit matches this statement. "
                "The implementation delta is `git diff %s..HEAD`: judge scope and every criterion on it; any change it makes "
                "to the spec, and any path in it outside the footprint, is the implementation's." % (prep, base, spec, line, prep))

    def _review_depth(self, a, input_sha):
        """The commits a container review workspace gets: the run's base through the reviewed head (`base..head` plus the base
        itself), so the review can diff the delivered revision against the base it was asked about. A depth-1 workspace holds the
        head only, and the review's base-to-head comparison fails on a missing object (WF-008C §7.32, second paid D7 run).

        Minimum ancestry, not history: provisioning still grafts the workspace at the input (WF-008A), so the base is present as
        an object to compare with, never as walkable history; the history checks stay the trusted verifier's. Depth 1 (the
        previous behavior) when the request names no base, the base is not an ancestor of the head, or the distance exceeds
        REVIEW_DEPTH_MAX; the review then cannot prove its criteria and says so (blocking), it is never handed more."""
        base = (((a.view.get("request") or {}).get("request") or {}).get("base")) or ""
        if not base or base == input_sha:
            return 1
        try:
            n = self.repo.depth_between(base, input_sha) + 1
        except Exception as e:  # noqa: BLE001 - not a descendant, or unknown: the review gets the head only
            self.events.append(("review_depth", a.run_id, type(e).__name__))
            return 1
        if n > REVIEW_DEPTH_MAX:
            self.events.append(("review_depth", a.run_id, "too_far:%d" % n))
            return 1
        return n

    def _egress_fields(self, env, c):
        """WF-008C T9: a controlled-egress workload attempt carries the envelope's catalogue profile and the configured enforcement
        image, re-checked against the node's capability at dispatch (the catalogue or the image may have changed since submit).
        A gate attempt never gets here: `attempt_network` keeps it on `none`."""
        from .request import egress_capability
        eimg = c.get("egress_image") or {}
        cap = egress_capability(self.cfg)
        why = None
        if not eimg.get("image_id"):
            why = "egress_image_missing"
        elif not cap["available"]:
            why = "egress_unavailable"
        elif env.get("egress_profile") not in cap["profiles"]:
            why = "egress_profile_unknown"
        elif cap["enforcement_image_id"] != eimg["image_id"]:
            why = "egress_image_mismatch"
        if why:
            raise SchedError("harness_unavailable", "controlled egress cannot run this attempt (%s)" % why,
                             {"reason": why, "capability_reason": cap["reason"]})
        return {"egress_profile": env["egress_profile"], "egress_image": dict(eimg)}

    def _a1_grants(self, store, a, data):
        """WF-008C A1 (integration.md §7.3), autonomous node: a credential-bearing or controlled-egress attempt needs exactly ONE
        administrator record for (request digest, procedure, attempt sequence), read through the injected reader. Its grants
        become the attempt's `NAME=env:SLOT` grants (no record: no grant); it must cover the adapter's required credentials and
        name this attempt's profile and both image Ids. Pre-checked here so a wrong record refuses before a controller starts;
        expiry and the one-shot consumption stay the controller's verifier's (the record is re-read and consumed there)."""
        from forgeworker import attempt_auth as AA

        def refuse(why, **d):
            return SchedError("authorization_refused", "no usable attempt authorization: %s" % why, dict(d, reason=why))
        if self.authorizations is None:
            raise refuse("authorization_reader_missing")
        ident = AA.store_identity(store, a.attempt_id)
        if ident is None or None in ident:
            raise refuse("authorization_missing")
        try:
            found, bad = self.authorizations(request_digest=ident[0], procedure=ident[1], attempt_seq=ident[2])
        except Exception as e:  # noqa: BLE001 - an unreadable record directory authorizes nothing
            raise refuse("authorization_unreadable", error=type(e).__name__) from None
        if len(found or ()) != 1:
            raise refuse("authorization_ambiguous" if found else "authorization_missing",
                         unusable=[str(b[0])[:64] for b in (bad or ())][:8])
        rec = found[0][0] if isinstance(found[0], (list, tuple)) else None
        if not isinstance(rec, dict) or not isinstance(rec.get("grants"), list):
            raise refuse("authorization_invalid")
        pairs = sorted((g.get("name"), g.get("slot")) for g in rec["grants"] if isinstance(g, dict))
        names = {n for n, _s in pairs}
        missing = sorted(set(data["spec"]["required_credential_names"]) - names)
        if missing:
            raise refuse("authorization_mismatch", field="grants", missing=missing)
        for field, want in (("egress_profile", data.get("egress_profile")), ("worker_image_id", data["image"]["image_id"]),
                            ("enforcement_image_id", (data.get("egress_image") or {}).get("image_id"))):
            if rec.get(field) != want:
                raise refuse("authorization_mismatch", field=field)
        return ["%s=env:%s" % (n, s) for n, s in pairs], a1_exposure_notes(rec, pairs)

    def _attempt(self, store, a):
        if a.spec.get("procedure") == HISTORY_VERIFY:
            # the verifier runs only inside its gate attempt (_history_verdict); dispatched on its own (its gate attempt was
            # interrupted) it is never run: that gate attempt is recovered and verified again
            return self._finish(store, a, "failed", "gate_incomplete", harness="not_run", delivery="discarded",
                                launched=False, extra={"why": "history_verifier_orphaned"})
        a.input_sha = self._input_sha(store, a)
        a.gate_head = a.input_sha
        try:
            if self.native_gate(a):
                a.input_sha = self._gate_input(store, a, a.input_sha)
        except _GateIncomplete as e:
            return self._finish(store, a, "failed", "gate_incomplete", harness="not_run", delivery="discarded",
                                launched=False, extra={"gate_verdict": "incomplete", "why": e.why})
        try:
            argv, info = self._argv(store, a, a.input_sha)
            data = self._request(store, a, a.input_sha, argv, info)
            from forgeworker import run as RUN
            req = RUN.RunRequest.from_data(data)
        except SchedError as e:
            return self._finish_refused(store, a, e.code, e.message)
        except (ValueError, WorkerError) as e:
            return self._finish_refused(store, a, "policy_violation", str(getattr(e, "message", e))[:300])
        a.info = info
        if a.cancel_wanted or self.cancel_requested(store, a.run_id):
            a.cancel_wanted = True
        res = self._supervise(store, a, req)
        if self.cancel_requested(store, a.run_id):       # R12: again before the result is mapped
            a.cancel_wanted = True
        a.ended_at = self._now(store)
        return self._map(store, a, res)

    def _supervise(self, store, a, req):
        """run_attempt in its own thread; renew the lease, deliver a cancel, re-check after the spawn (R12)."""
        box = {}
        spawned = threading.Event()

        def popen(*args, **kw):
            p = subprocess.Popen(*args, **kw)
            spawned.set()
            return p

        def work():
            try:
                box["res"] = self._run_attempt(req, timeout=a.lease_s + self.lease_margin_s, popen=popen)
            except Exception as e:  # noqa: BLE001
                box["exc"] = e
            finally:
                spawned.set()

        a.started_at = self._now(store)
        self.events.append(("run_attempt", a.task_id, a.attempt_id))
        th = threading.Thread(target=work, name="forgesched-run-attempt", daemon=True)
        th.start()
        next_renew = time.monotonic() + self.renew_s
        checked = False
        while True:
            th.join(POLL_S)
            if spawned.is_set() and not checked:
                checked = True
                if self.cancel_requested(store, a.run_id):
                    a.cancel_wanted = True
            if a.cancel_wanted and not a.cancel_delivered:
                try:
                    self._request_cancel(a.run_id, a.attempt_id)
                    a.cancel_delivered = True
                    self.events.append(("cancel_delivered", a.task_id, a.attempt_id))
                except Exception:  # noqa: BLE001 - the attempt dir may not exist yet: try again next slice
                    pass
            if not th.is_alive():
                break
            if time.monotonic() >= next_renew:
                next_renew += self.renew_s
                try:
                    store.renew(request_id=self._rid("renew", a.attempt_id, uuid.uuid4().hex[:8]), task_id=a.task_id,
                                holder=self.holder, token=a.token)
                except StoreError as e:
                    self.events.append(("renew_failed", a.task_id, e.code))
        if "exc" in box:
            return {"ok": False, "status": "controller_died", "error": {"code": type(box["exc"]).__name__,
                                                                        "message": str(box["exc"])[:300]},
                    "blocking": None}
        return box.get("res") or {"ok": False, "status": "controller_died", "blocking": None}

    def _default_run_attempt(self, req, *, timeout=None, popen=None):
        from forgeworker import run as RUN
        kw = {"popen": popen} if popen is not None else {}
        if self.cfg.session == "scheduler":
            kw["environ"] = self.vault_environ(req)        # never the service's own environment (WF-008C I15)
        return RUN.run_attempt(req, timeout=timeout, env=self._worker_env(),
                               interpreter=self.controller_python, **kw)

    def vault_environ(self, req):
        """The controller's credential environment on an autonomous node: exactly the slots the attempt's `env:` grants name, read
        from the injected vault reader (nothing injected, or a reader that fails: no value; the controller then refuses
        `credential_unavailable`). Values pass straight to the controller process; nothing here records them."""
        slots = sorted({g.partition("=")[2].partition(":")[2] for g in req.grants if g.partition("=")[2].startswith("env:")})
        if not slots or self.credentials is None:
            return {}
        try:
            got = self.credentials(slots) or {}
        except Exception:  # noqa: BLE001 - an unreadable vault grants nothing
            return {}
        return {k: v for k, v in got.items() if k in slots and isinstance(v, str)}

    def _node_interpreter(self):
        """The node's protected interpreter (node.json `interpreter`): the controller and wsinit run under it."""
        try:
            from forgeworker import node as N
            return N.load(self.node_state, allow_sticky=self.cfg.allow_sticky).interpreter
        except Exception:  # noqa: BLE001 - no node yet: the runner's own interpreter
            return None

    # ── mapping ──────────────────────────────────────────────────────────────────────────────────────
    def _map(self, store, a, res):
        self.last_result = res
        status = (res or {}).get("status")
        a.result = res
        a.exit = ((res or {}).get("exit") or {}).get("exit_code")
        self.events.append(("result", a.task_id, status))
        if status == "completed":
            return self._completed(store, a, res)
        if status == "cancelled":
            self._decode_and_record(store, a, res, complete=False)
            led = self.ledger_reason(a.run_id, a.attempt_id)
            err = (res or {}).get("error")
            err = err if isinstance(err, dict) else {}
            if err.get("code") == EGRESS_LOST or (led is not None and led[1] == EGRESS_LOST):
                # WF-008C I11/I11a: the run's egress enforcement was lost - its own failure, never retried, never an operator
                # cancel. A first request by someone else (an operator, a timeout) stands and is named next to the loss.
                d = err.get("detail") if isinstance(err.get("detail"), dict) else {}
                return self._finish(store, a, "failed", EGRESS_LOST, harness=EGRESS_LOST, delivery="discarded", launched=True,
                                    retry=False, extra={"ledger": list(led or []), "lost": d.get("lost"),
                                                        "first_request": d.get("first_request")})
            if led == ("controller", "timeout") and not a.cancel_wanted:
                return self._finish(store, a, "failed", "timeout_verified", harness="timeout", delivery="discarded",
                                    launched=True, retry=True)
            return self._finish_cancelled(store, a, harness="cancelled", ledger=led)
        if status == "refused":
            err = (res or {}).get("error") or {}
            return self._finish_refused(store, a, err.get("code"), err.get("message"))
        if status == "failed" and (res or {}).get("blocking") == [] and _pre_launch_refusal(res):
            # WF-008A reports a check that fails after its session opened (a declared credential nobody granted, the
            # `unrestricted` preflight) as `failed` with its abort cleanup; no worker ran, so it is the refusal it names, of
            # any class, policy included - never retried (AC-6.3, D-RETRY-1). The original code and message stay in the evidence.
            err = res.get("error") or {}
            err = err if isinstance(err, dict) else {}
            return self._finish_refused(store, a, err.get("code"), err.get("message"))
        if status == "failed" and (res or {}).get("blocking") == []:
            self._decode_and_record(store, a, res, complete=False)
            return self._finish(store, a, "failed", "worker_failed_verified", harness="worker_failed",
                                delivery="discarded", launched=bool((res or {}).get("exit") or (res or {}).get("workspace")),
                                retry=True)
        return self._handoff(store, a, status or "unknown")

    def _finish_refused(self, store, a, code, message):
        cls = code if code in ("harness_unavailable", "credential_unavailable", "authorization_refused",
                               "policy_violation") else refusal_class(code)
        return self._finish(store, a, "failed", cls, harness="refused", delivery="discarded", launched=False,
                            retry=True, extra={"refusal_code": code, "message": (message or "")[:300]})

    def _finish_cancelled(self, store, a, *, harness, ledger=None):
        a.delivery = "discarded"
        self._record_delivery(store, a, harness, "discarded", None, {"why": "cancelled", "ledger": list(ledger or [])})
        ok = self._complete(store, a, "cancelled", {"class": None, "harness_outcome": harness,
                                                    "delivery_outcome": "discarded", "launched": True})
        if ok:
            for kind in ("termination_verified", "reconciled"):
                self._fact(store, a.run_id, kind, "%s:%s" % (kind, a.attempt_id),
                           {"attempt_id": a.attempt_id, "task_id": a.task_id, "class": None, "by": "controller_result",
                            "cancel": "operator"})
            self.maintain_run(store, a.run_id)
        return True

    def _finish(self, store, a, outcome, cls, *, harness, delivery, launched, retry=False, extra=None, output_sha=None):
        a.delivery = delivery
        detail = {"class": cls, "harness_outcome": harness, "delivery_outcome": delivery, "launched": launched}
        detail.update(extra or {})
        self._record_delivery(store, a, harness, delivery, output_sha, {k: v for k, v in detail.items()
                                                                       if k not in ("harness_outcome", "delivery_outcome")})
        if not self._complete(store, a, outcome, detail):
            return True
        if outcome == "failed" and retry:
            self._after_failure(store, a.task_id, a.run_id)
        self.maintain_run(store, a.run_id)
        return True

    def _complete(self, store, a, outcome, detail):
        """`complete`; an unresolved effect (or any refusal) hands the attempt to recovery instead."""
        try:
            store.complete(request_id=self._rid("complete", a.attempt_id), task_id=a.task_id, holder=self.holder,
                           token=a.token, outcome=outcome, detail=detail)
        except StoreError as e:
            self.events.append(("complete_refused", a.task_id, e.code, e.detail.get("reason")))
            if e.code == "invalid_transition" and e.detail.get("reason") == "effect_unresolved":
                # the controller verified the end of the attempt; only an effect is uncertain: recovery's effect
                # verifier makes it `unknown` and a person decides (never retried blind)
                self._verified[a.attempt_id] = {"status": (getattr(a, "result", None) or {}).get("status"),
                                                "why": "effect_unresolved"}
                self._handoff(store, a, "effect_unresolved")
            else:                                   # an expired lease, a lost fence: recovery owns the attempt now
                self._handoff(store, a, "complete_refused:%s" % e.code)
            return False
        self.events.append(("complete", a.task_id, outcome, detail.get("class")))
        with self._lock:
            self._live.pop(a.attempt_id, None)          # terminal: no longer in flight for maintain_run
        self._summary(store, a, outcome, detail)
        return True

    def _record_delivery(self, store, a, harness, delivery, output_sha, detail):
        if not getattr(a, "input_sha", None):
            return
        try:
            store.record_delivery(request_id=self._rid("delivery", a.attempt_id), attempt_id=a.attempt_id,
                                  input_sha=a.input_sha, harness_outcome=str(harness), delivery_outcome=delivery,
                                  output_sha=output_sha, detail=detail)
        except (StoreError, ValueError) as e:
            self.events.append(("delivery_refused", a.task_id, getattr(e, "code", type(e).__name__)))

    def _fact(self, store, run_id, kind, rid, data):
        try:
            store.record_fact(request_id=rid, run_id=run_id, kind=kind, data=data)
        except (StoreError, ValueError) as e:
            self.events.append(("fact_refused", kind, getattr(e, "code", type(e).__name__)))

    def _summary(self, store, a, outcome, detail):
        """One `attempt_summary` fact per attempt (plan §12): ids, procedure, adapter, backend, times, exit, harness and
        delivery outcomes, model/effort (reported, else unknown; and requested), this attempt's usage deltas and
        costs, retry and reconcile references. Never a prompt, a transcript or an environment value."""
        req = (a.view.get("request") or {}).get("request") or {}
        h = req.get("harness") or {}
        d = getattr(a, "decoded", None)
        name = h.get("adapter") if not self.native_gate(a) else None
        mine = []
        if name:
            all_rows = accounting.run_rows(store.run_view(a.run_id))
            deltas = accounting.per_turn_deltas(all_rows, self.usage_delta_of(name))
            mine = [(r, dl, note) for r, dl, note in deltas if r.get("attempt_id") == a.attempt_id]
        tot = accounting.totals(mine, billing=self.billing.get(name, "metered")) if mine else None
        data = {
            "attempt_id": a.attempt_id, "task_id": a.task_id, "run_id": a.run_id, "ref": a.ref, "seq": a.seq,
            "procedure": a.spec.get("procedure"), "kind": a.spec.get("kind"), "adapter": name,
            "backend": (req.get("envelope") or {}).get("backend"),
            "network": getattr(a, "network", None),
            "claimed_at": a.claimed_at, "started_at": a.started_at, "ended_at": a.ended_at or self._now(store),
            "deadline_utc": getattr(a, "deadline", None), "exit_code": getattr(a, "exit", None),
            "status": (getattr(a, "result", None) or {}).get("status"), "outcome": outcome,
            "class": detail.get("class"), "harness_outcome": detail.get("harness_outcome"),
            "delivery_outcome": detail.get("delivery_outcome"), "gate_verdict": detail.get("gate_verdict"),
            "model": {"reported": getattr(d, "model", None) or "unknown", "requested": h.get("model")},
            "effort": {"reported": getattr(d, "effort", None) or "unknown", "requested": h.get("effort")},
            "session_id": getattr(d, "session_id", None),
            "usage": None if tot is None else {
                "tokens": tot["tokens"],
                "scopes": {sc: {f: v[f] for f in accounting.FIGURES} for sc, v in tot["scopes"].items()},
                "missing": sorted({m for v in tot["scopes"].values() for m in v["missing"]})},
            "cost": None if tot is None else {"estimate": tot["cost"]["estimate"], "actual": tot["cost"]["actual"],
                                              "actual_reason": tot["actual_reason"]},
            "usage_rows": len(mine),
            "handoff": detail.get("handoff"),
            "error": result_error(getattr(a, "result", None)),
            "retry_of": [x["attempt_id"] for x in (a.task.get("attempts") or [])],
            "reconcile": "recovery" if detail.get("handoff") else None,
        }
        self._fact(store, a.run_id, "attempt_summary", "attempt-summary:%s:%s" % (a.attempt_id, outcome or "handoff"),
                   data)

    # ── hand-off ─────────────────────────────────────────────────────────────────────────────────────
    def _handoff(self, store, a, why):
        """No `complete`: give the lease up (1 s) so recovery may look; the verifier decides (module docstring)."""
        try:
            r = store.renew(request_id=self._rid("handoff", a.attempt_id), task_id=a.task_id, holder=self.holder,
                            token=a.token, duration_s=1)
            expires = r["expires_at"]
        except StoreError as e:
            expires = None
            self.events.append(("handoff_renew_failed", a.task_id, e.code))
        with self._lock:
            self._handoffs[a.attempt_id] = {"run_id": a.run_id, "task_id": a.task_id, "expires_at": expires, "why": why}
            self._live.pop(a.attempt_id, None)
        self.events.append(("handoff", a.task_id, a.attempt_id, why))
        self._summary(store, a, None, {"class": None, "handoff": why, "harness_outcome": why,
                                       "delivery_outcome": None, "launched": True})
        return True

    def recovery(self, store=None):
        return Recovery(store or self._store(), verifier=self.verifier, uid=self.uid, ledger_reason=self.ledger_reason,
                        verified=self._verified)

    def reconcile(self, store=None, request_id=None):
        """One recovery pass now (serve start, the `reconcile` command, or a hand-off whose lease lapsed)."""
        store = store or self._store()
        rep = self.recovery(store).run(request_id)
        with self._lock:
            for aid in list(self._handoffs):
                if any(e.get("attempt_id") == aid and e.get("outcome") in ("applied", "unchanged")
                       for e in rep["recover"].get("tasks") or []):
                    self._handoffs.pop(aid, None)
                    self._verified.pop(aid, None)
        if rep.get("carried"):
            # a pass the verifier's own settling raced: the next tick asks again, answered from the kept proof
            with self._lock:
                self._reconcile_wanted = True
        self.events.append(("reconcile", [r["attempt_id"] for r in rep["reconciled"]]))
        for run_id in {e["run_id"] for e in rep["recover"].get("tasks") or []}:
            self.maintain_run(store, run_id)
        return rep

    # ── upkeep ───────────────────────────────────────────────────────────────────────────────────────
    def maintain(self, store=None):
        """Called before every scheduler tick: lapsed hand-offs are reconciled, cancels carried out, finished
        runs closed."""
        store = store or self._store()
        now = self._now(store)
        with self._lock:
            due = [h for h in self._handoffs.values() if h["expires_at"] is None or now >= h["expires_at"]]
            wanted, self._reconcile_wanted = self._reconcile_wanted, False
        if due or wanted:
            self.reconcile(store)
        for run_id in self._open_runs(store):
            self.maintain_run(store, run_id)

    def _open_runs(self, store):
        # a run without a head is still being submitted (scheduler.open_runs): nothing to maintain or close yet
        return [r["run_id"] for r in _query(store, "SELECT r.run_id FROM runs r JOIN run_requests q ON q.run_id = "
                                                   "r.run_id JOIN run_heads h ON h.run_id = r.run_id "
                                                   "WHERE r.state = 'open' ORDER BY r.created_at, r.run_id")]

    def _cancel_queued(self, store, view):
        for t in view["tasks"]:
            if t["state"] in ("ready",) or (t["state"] == "pending" and not t["attempts"]):
                try:
                    store.cancel_queued(request_id=self._rid("cancel-queued", t["task_id"]), task_id=t["task_id"])
                except StoreError:
                    pass

    def maintain_run(self, store, run_id):
        """Close the run when its outcome is decided and nothing is in flight (AC-10.1)."""
        try:
            view = store.run_view(run_id)
        except StoreError:
            return None
        if view["state"] != "open":
            return None
        with self._lock:
            ours = any(x.run_id == run_id for x in self._live.values())
        if self.cancel_requested(store, run_id):
            self._cancel_queued(store, view)
            view = store.run_view(run_id)
        verdict = self.run_verdict(store, view)
        if verdict is None or ours:
            return None
        busy = [t for t in view["tasks"] if t["state"] in ("claimed", "running", "recovery_required", "needs_human")]
        if busy:
            return None
        return self._close(store, view, verdict)

    def run_verdict(self, store, view):
        """The run's outcome once decided, or None while work can still change it. `cancelled` (a cancel was
        requested), `budget_exhausted` (the budget no longer covers an attempt and something is left), `rejected`
        (an approval was rejected), `incomplete` (a task ended failed or cancelled with no retry), `accepted` (every
        task succeeded). T10 refines it with the native gate verdicts."""
        tasks = view["tasks"]
        if self.cancel_requested(store, view["run_id"]):
            return "cancelled"
        if all(t["state"] == "succeeded" for t in tasks):
            return "accepted"
        if any(a["state"] == "rejected" for t in tasks for a in t["approvals"]):
            return "rejected"
        for t in tasks:
            if t["state"] == "failed" and t["attempts"] and \
                    self._completion_detail(store, t["attempts"][-1]["attempt_id"]).get("gate_verdict") == "rejected":
                return "rejected"
        if any(t["state"] in ("failed", "cancelled") for t in tasks):
            return "incomplete"
        left = [t for t in tasks if t["state"] in ("pending", "ready")]
        if left and not self.budget_ok(view):
            return "budget_exhausted"
        if any(t["state"] == "ready" and t["attempts"] and not self.retry_verdict(task=t, run=view)[0] for t in tasks):
            return "incomplete"
        return None

    RESULTS = {"accepted": "completed", "incomplete": "partial", "rejected": "escalated", "cancelled": "partial",
               "budget_exhausted": "partial"}

    def _close(self, store, view, verdict):
        run_id = view["run_id"]
        self._cancel_queued(store, view)
        view = store.run_view(run_id)
        if any(t["state"] not in ("succeeded", "failed", "cancelled") for t in view["tasks"]):
            return None
        head = (view.get("head") or {}).get("head_sha")
        published = None
        if head:
            try:
                published = self.repo.publish(run_id, head)
            except Exception as e:  # noqa: BLE001 - the verdict stands; publication is reported
                self.events.append(("publish_failed", run_id, type(e).__name__))
        self._fact(store, run_id, "lifecycle", "close-verdict:%s" % run_id,
                   {"events": [{"event": "closed", "state_reason": verdict, "head": head, "published": published}]})
        if verdict == "cancelled":
            self._fact(store, run_id, "reconciled", "reconciled-run:%s" % run_id,
                       {"run_id": run_id, "what": "every attempt terminal and reconciled"})
        try:
            store.close_run(request_id="close:%s" % run_id, run_id=run_id, result=self.RESULTS[verdict])
        except StoreError as e:
            self.events.append(("close_refused", run_id, e.code))
            return None
        self.events.append(("closed", run_id, verdict))
        return verdict

    # ── output, usage, effects ───────────────────────────────────────────────────────────────────────
    def read_output(self, a):
        path = os.path.join(self.runs_root, a.run_id, a.attempt_id, "output.log")
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return None
        try:
            chunks, n = [], 0
            while n <= OUTPUT_READ_MAX:
                b = os.read(fd, 1024 * 1024)
                if not b:
                    break
                chunks.append(b)
                n += len(b)
            return b"".join(chunks)[:OUTPUT_READ_MAX]
        finally:
            os.close(fd)

    def _decode(self, a, res, *, complete):
        name = getattr(a, "info", {}).get("adapter") if hasattr(a, "info") else None
        adapter = self.adapters.get(name)
        data = self.read_output(a)
        if adapter is None or data is None:
            return None
        try:
            return adapter.decode([data], complete=complete)
        except Exception as e:  # noqa: BLE001 - an adapter that cannot decode reports nothing usable
            self.events.append(("decode_failed", a.task_id, type(e).__name__))
            return None

    def _decode_and_record(self, store, a, res, *, complete):
        if not hasattr(a, "info") or not a.info.get("adapter"):
            return None
        d = self._decode(a, res, complete=complete)
        a.decoded = d
        self._record_usage(store, a, d)
        if d is not None:
            self._record_effects(store, a, d)
        return d

    def _record_usage(self, store, a, d):
        now = self._now(store)
        snaps = list(getattr(d, "usage", ()) or ()) if d is not None else []
        if not snaps:
            store.record_usage(request_id=self._rid("usage", a.attempt_id, "none"), attempt_id=a.attempt_id,
                               scope="unknown", observed_at=now, cumulative_across_resume=False,
                               missing_reason="usage_not_reported" if d is not None else "output_unavailable")
            return
        for i, u in enumerate(snaps):
            counts = {k: u.get(f) for f, k in accounting.STORE_FIGURES.items()}
            cost, kind = u.get("cost_usd"), u.get("cost_kind")
            if cost is None or kind not in ("estimate", "actual"):
                cost, kind = None, None
            missing = None if cost is not None and all(v is not None for v in counts.values()) else "not_reported"
            scope = u.get("scope") if u.get("scope") in accounting.SCOPES else "unknown"
            store.record_usage(request_id=self._rid("usage", a.attempt_id, i), attempt_id=a.attempt_id, scope=scope,
                               observed_at=now, cumulative_across_resume=bool(u.get("cumulative_across_resume")),
                               session_id=u.get("session_id") or None, model=u.get("model") or None,
                               cost_usd=cost, cost_kind=kind, missing_reason=missing, **counts)

    def _record_effects(self, store, a, d):
        for e in getattr(d, "effects", ()) or ():
            eid = "%s/%s" % (a.attempt_id, e.get("effect_id"))
            try:
                store.record_effect_intent(request_id=self._rid("effect", eid), task_id=a.task_id, holder=self.holder,
                                           token=a.token, effect_id=eid, kind="harness_effect",
                                           intent={"effect": e.get("effect_id"), "repeatable": e.get("repeatable") is True},
                                           verification={"source": "harness_stream", "attempt_id": a.attempt_id})
                if e.get("state") == "done":
                    store.confirm_effect(request_id=self._rid("effect-done", eid), task_id=a.task_id, holder=self.holder,
                                         token=a.token, effect_id=eid, outcome="done",
                                         evidence={"source": "harness_stream", "confirmed": True})
            except StoreError as err:
                self.events.append(("effect_refused", a.task_id, err.code))

    # ── completed ────────────────────────────────────────────────────────────────────────────────────
    def _completed(self, store, a, res):
        if a.cancel_wanted:
            self._decode_and_record(store, a, res, complete=True)
            self._discard_workspace(res)
            return self._finish_cancelled(store, a, harness="completed_after_cancel")
        if a.spec.get("procedure") == HISTORY_VERIFY:
            return self._completed_history(store, a, res)
        if self.native_gate(a):
            return self._completed_gate(store, a, res)
        return self._completed_harness(store, a, res)

    def _completed_harness(self, store, a, res):
        d = self._decode_and_record(store, a, res, complete=True)
        outcome = getattr(d, "outcome", None) or "malformed"
        if outcome != "success":
            self._discard_workspace(res)
            return self._finish(store, a, "failed", harness_class(outcome), harness=outcome, delivery="rejected",
                                launched=True, retry=True)
        if a.spec.get("procedure") == "native-review":
            # the review's text is evidence (review.md); its workspace is never delivered (plan §7)
            text = getattr(d, "final_text", None)
            if not isinstance(text, str) or not text.strip():
                self._discard_workspace(res)
                return self._finish(store, a, "failed", "harness_transient", harness="no_review_text",
                                    delivery="rejected", launched=True, retry=True)
            self.write_evidence(a.run_id, {"review.md": text.encode("utf-8")})
            return self._deliver(store, a, res, harness=outcome,
                                 extra={"review_session": getattr(d, "session_id", None), "review": "review.md",
                                        "reviewed": a.input_sha})
        return self._deliver(store, a, res, harness=outcome)

    def _deliver(self, store, a, res, *, harness, delivery_override=None, extra=None):
        """Collect the delivery; move the head by compare-and-set for head-moving tasks."""
        ws = (res or {}).get("workspace")
        out_sha, delivery, detail = None, delivery_override or "accepted", dict(extra or {})
        try:
            if ws and self.native_gate(a):         # M1: `.forge/runs/*` is evidence only from a gate; never from a harness attempt
                ev = self._collect_evidence(a, ws)
                detail["evidence"] = sorted(ev)
            if moves_head(a.spec) and delivery_override is None:
                out_sha = self._collect_tree(a, res)
                if out_sha and out_sha != a.input_sha:
                    store.cas_run_head(request_id=self._rid("head", a.attempt_id), run_id=a.run_id,
                                       expected_sha=a.input_sha, new_sha=out_sha)
                    self.events.append(("head", a.run_id, a.input_sha, out_sha))
            elif delivery_override is None:
                delivery = "discarded"
        except StoreError as e:
            if e.detail.get("reason") == "head_moved":
                self._discard_workspace(res)
                return self._finish(store, a, "failed", "policy_violation", harness=harness, delivery="rejected",
                                    launched=True, extra={"why": "head_moved", "output_sha": out_sha})
            raise
        except Exception as e:  # noqa: BLE001 - a hostile or broken workspace is refused, never half-delivered
            self._discard_workspace(res)
            return self._finish(store, a, "failed", "policy_violation", harness=harness, delivery="rejected",
                                launched=True, extra={"why": getattr(e, "reason", type(e).__name__)})
        self._discard_workspace(res)
        return self._finish(store, a, "succeeded", None, harness=harness, delivery=delivery, launched=True,
                            output_sha=out_sha if out_sha != a.input_sha else None, extra=detail)

    def _collect_tree(self, a, res):
        subject = "chore(run): %s attempt %d [wf-run %s]" % (a.ref, a.seq, a.run_id)
        body = "run %s\ntask %s\nattempt %s\n" % (a.run_id, a.task_id, a.attempt_id)
        date = int(_epoch(self._now()))
        if (res or {}).get("workspace"):
            return self.repo.snapshot(res["workspace"], a.input_sha, subject=subject, body=body, date=date)
        if (res or {}).get("accepted") is not None or "accepted" in (res or {}):
            from forgeworker import workspace as W
            import hashlib
            acc = res.get("accepted")
            src = None
            if acc:
                common = W.resolve_common_dir(self.repo.path, **self.kw)
                src = os.path.join(self.runs_root, ".quarantine", hashlib.sha256(common.encode()).hexdigest()[:24],
                                   "repo.git")
            return self.repo.import_container(acc, a.input_sha, subject=subject, body=body, date=date, source=src,
                                              patch=self._collected_patch(a, res))
        return a.input_sha

    def _collected_patch(self, a, res):
        """The worker's uncommitted changes, as WF-008A collected them (`<attempt>/handoff/files/uncommitted.patch`),
        checked against the sha256 the handoff ledger recorded for it. None when nothing was collected. Without it a
        container worker that edits and does not commit (the real native prepare writing `base:`, a harness that
        leaves its work in the tree) delivered nothing: `import_container` was given no patch."""
        if "uncommitted.patch" not in ((res or {}).get("collected") or []):
            return None
        import hashlib
        from forgeworker import handoff as HO
        d = os.path.join(self.runs_root, a.run_id, a.attempt_id, "handoff")
        hfd = _fs.open_dir_chain(d, **self.kw)
        try:
            ledger = json.loads(_fs.read_file_at(hfd, "ledger.json", 1024 * 1024).decode("utf-8"))
            ffd = os.open("files", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=hfd)
            try:
                data = HO.read_collected(ffd, "uncommitted.patch", DL.PATCH_MAX + 1)
            finally:
                os.close(ffd)
        finally:
            os.close(hfd)
        want = (ledger.get("collected") or {}).get("uncommitted.patch")
        if not want or hashlib.sha256(data).hexdigest() != want:
            raise SchedError("policy_violation", "the collected patch is not the one the handoff ledger recorded",
                             {"reason": "patch_changed"})
        if len(data) > DL.PATCH_MAX:
            raise SchedError("policy_violation", "the collected patch exceeds %d bytes" % DL.PATCH_MAX,
                             {"reason": "patch_too_large"})
        return data or None

    def evidence_dir(self, run_id):
        d = os.path.join(self.state, "runs", run_id, "evidence")
        os.close(_fs.open_dir_chain(d, create_missing=True, private_leaf=True, **self.kw))
        return d

    def write_evidence(self, run_id, files):
        d = self.evidence_dir(run_id)
        for name, data in sorted(files.items()):
            tmp = os.path.join(d, ".%s.tmp-%s" % (name, uuid.uuid4().hex[:8]))
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                os.write(fd, bytes(data))
            finally:
                os.close(fd)
            os.replace(tmp, os.path.join(d, name))

    def read_evidence(self, run_id):
        from .delivery import collect_evidence  # noqa: F401 - same caps
        d = self.evidence_dir(run_id)
        out = {}
        for name in sorted(os.listdir(d)):
            if name.startswith("."):
                continue
            p = os.path.join(d, name)
            fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                out[name] = os.read(fd, 1024 * 1024 + 1)[:1024 * 1024]
            finally:
                os.close(fd)
        return out

    def _collect_evidence(self, a, ws):
        from .delivery import collect_evidence
        ev = collect_evidence(ws)
        if ev:
            self.write_evidence(a.run_id, ev)
        return ev

    def _discard_workspace(self, res):
        ws = (res or {}).get("workspace")
        if ws and os.path.isabs(ws) and os.path.realpath(ws).startswith(os.path.realpath(self.scratch_root) + os.sep):
            shutil.rmtree(ws, ignore_errors=True)

    # ── the native pipeline (plan §6, §7; R8) ────────────────────────────────────────────────────────
    def native_gate(self, a):
        """A native-profile gate task (prepare, verify): the runner runs `native-gate.py`, not an adapter."""
        return a.spec.get("kind") == "gate" and (a.view.get("request") or {}).get("profile") == "native"

    @staticmethod
    def feature_slug(view):
        return os.path.basename((((view.get("request") or {}).get("request") or {}).get("feature") or "").rstrip("/"))

    def _last_review(self, store, run_id):
        """(review session id, reviewed revision) of the run's latest succeeded native-review attempt, or None."""
        import json
        rows = _query(store, "SELECT d.detail FROM deliveries d JOIN attempts a ON a.attempt_id = d.attempt_id "
                             "JOIN task_specs s ON s.task_id = a.task_id JOIN tasks t ON t.task_id = a.task_id "
                             "WHERE t.run_id = ? AND s.procedure = 'native-review' AND a.state = 'succeeded' "
                             "ORDER BY d.recorded_at DESC, d.rowid DESC LIMIT 1", (run_id,))
        if not rows:
            return None
        det = json.loads(rows[0]["detail"] or "{}")
        return (det.get("review_session"), det.get("reviewed")) if det.get("review_session") else None

    def _gate_input(self, store, a, head):
        """The input commit of a native gate attempt. `prepare`: the head. `verify`: first the runner itself runs
        `native-gate.py record-review` on a scratch checkout of the head with the review's own session as
        `--context` (a refusal is incomplete), then the verify input is the head overlaid with the run's evidence
        (`RunRepo.overlay_input`: `.forge/runs/*`, never published)."""
        if a.spec.get("procedure") != "verify":
            return head
        rv = self._last_review(store, a.run_id)
        if rv is None:
            raise _GateIncomplete("no_review: the run has no succeeded native-review to record")
        session, reviewed = rv
        review = os.path.join(self.evidence_dir(a.run_id), "review.md")
        if not os.path.isfile(review):
            raise _GateIncomplete("no_review_text")
        checkout = self.repo.scratch_checkout(head)
        try:
            argv = gate_script_argv(self.gate_python, NATIVE_GATE, "record-review", "--feature", self.feature_slug(a.view),
                                    "--file", review, "--context", session, "--root", ".")
            rc, out = self.gate_runner(argv, checkout)
            self.events.append(("record_review", a.task_id, rc))
            if rc != 0:
                raise _GateIncomplete("record_review_failed: exit %s" % rc)
            from .delivery import collect_evidence
            ev = collect_evidence(checkout)
            if ev:
                self.write_evidence(a.run_id, ev)
        finally:
            shutil.rmtree(checkout, ignore_errors=True)
        files = {n: b for n, b in self.read_evidence(a.run_id).items() if n.endswith(".json")}
        if not files:
            raise _GateIncomplete("no_evidence")
        return self.repo.overlay_input(head, files)

    def _completed_gate(self, store, a, res):
        """A native gate attempt that ran: its exit code is the gate's verdict (module docstring). A delegated gate (container
        backend, WF-008C I13-P1) never accepts on its own: its `pending_verifier` exit becomes the trusted history verifier's
        bound verdict (`historyverify.delegated_outcome`), stored with this step; any other acceptance claim is incomplete."""
        proc, code = a.spec.get("procedure"), a.exit
        ws = (res or {}).get("workspace")
        if ws:
            try:
                self._collect_evidence(a, ws)
            except Exception as e:  # noqa: BLE001 - hostile evidence is not carried; the verdict still stands
                self.events.append(("evidence_refused", a.task_id, getattr(e, "reason", type(e).__name__)))
        harness = "gate:%s" % code
        hx = {}
        if getattr(a, "delegated", False):
            if code == GATE_EXIT["pending_verifier"]:
                outcome, why, rec = self._history_verdict(store, a)
                hx = {"delegated": outcome, "delegated_why": why, "history_verdict": rec}
                code = _DELEGATED_CODE[outcome]
                if proc == "prepare" and outcome == "remediation":
                    code = GATE_EXIT["incomplete"]
            elif code == GATE_EXIT["accepted"]:
                hx = {"delegated": "incomplete", "delegated_why": "a delegated gate claimed acceptance on its own"}
                code = GATE_EXIT["incomplete"]
        elif code == GATE_EXIT["pending_verifier"]:
            code = None                  # never on a host gate: an unknown exit (worker_failed_verified, below)

        def x(d):
            return dict(d, **hx)
        if proc == "prepare":
            if code == GATE_EXIT["accepted"]:
                return self._deliver(store, a, res, harness=harness, extra=x({"gate_verdict": "accepted"}))
            verdict, cls = {GATE_EXIT["refused"]: ("rejected", "gate_rejected"),
                            GATE_EXIT["incomplete"]: ("incomplete", "gate_incomplete"),
                            GATE_EXIT["not_ready"]: ("incomplete", "gate_incomplete"),
                            GATE_EXIT["usage"]: ("incomplete", "policy_violation")}.get(code, (None, "worker_failed_verified"))
            if code == GATE_EXIT["incomplete"] and not hx:
                verdict, cls = None, "worker_failed_verified"      # host prepare never exits 2: unchanged mapping
            self._discard_workspace(res)
            return self._finish(store, a, "failed", cls, harness=harness, delivery="rejected", launched=True,
                                retry=True, extra=x({"gate_verdict": verdict}))
        # verify
        if code == GATE_EXIT["accepted"]:
            return self._deliver(store, a, res, harness=harness, extra=x({"gate_verdict": "accepted"}))
        if code == GATE_EXIT["remediation"]:
            out = self.read_output(a) or b""
            if hx.get("history_verdict"):
                out += ("\ntrusted history verifier: %s\n" % json.dumps(hx["history_verdict"].get("checks"), sort_keys=True)).encode()
            self.write_evidence(a.run_id, {"verify-findings.txt": out[-16000:]})
            added = self._remediate(store, a)
            if added:
                self._discard_workspace(res)
                return self._finish(store, a, "succeeded", None, harness=harness, delivery="discarded", launched=True,
                                    extra=x({"gate_verdict": "remediation", "remediation": added}))
            self._discard_workspace(res)
            return self._finish(store, a, "failed", "gate_incomplete", harness=harness, delivery="discarded",
                                launched=True, extra=x({"gate_verdict": "incomplete", "why": "remediation_rounds_exhausted"}))
        if code == GATE_EXIT["incomplete"]:
            self._discard_workspace(res)
            return self._finish(store, a, "failed", "gate_incomplete", harness=harness, delivery="discarded",
                                launched=True, extra=x({"gate_verdict": "incomplete"}))
        self._discard_workspace(res)
        return self._finish(store, a, "failed", "worker_failed_verified", harness=harness, delivery="discarded",
                            launched=True, retry=True, extra=x({"gate_verdict": None}))

    # ── WF-008C I13: the trusted history verifier (integration.md §4, amendment I13-P1) ──────────────────────────────
    def _backend(self, a):
        return (((a.view.get("request") or {}).get("request") or {}).get("envelope") or {}).get("backend", "host")

    def _gate_digest(self):
        """THE gate runtime digest of the control plane's own plugin revision (forgesched/gateruntime.py)."""
        if self._gate_digest_memo is None:
            from . import gateruntime as GR
            self._gate_digest_memo = GR.digest(self.plugin_dir)
        return self._gate_digest_memo

    def _image_data(self, image):
        """A container attempt's image: a gate-runtime image also carries the control plane's digest, which WF-008A's image
        verification requires its protected record and label to equal (never the image's own claim)."""
        from forgeworker import images as WI
        img = dict(image)
        if img.get("definition"):
            try:
                gate = WI.load_definition(img["definition"]).gate_runtime
            except (OSError, ValueError, KeyError):
                gate = False                 # WF-008A refuses an unreadable definition itself
            if gate:
                img["gate_runtime_sha256"] = self._gate_digest()
        return img

    def _harness_image(self, c):
        """WF-008C §7.7: the api-key-container mode's image is the node-derived harness image (`forge-node image derive-harness`),
        admitted only when its definition pins a harness and the node's protected provenance record of its Id is that
        derivation: the record's harness fields equal the definition's pin and its base is the pinned published worker.
        Nothing is pulled; WF-008A then verifies the image itself at launch, against the same definition and the control
        plane's gate runtime digest. -> the image data, or SchedError(harness_unavailable / harness_image_unverified)."""
        from forgeworker import images as WI

        def refuse(why):
            return SchedError("harness_unavailable", "the harness image cannot be admitted: %s" % why,
                              {"reason": "harness_image_unverified", "why": why})
        img = c.get("harness_image")
        if not isinstance(img, dict) or not img.get("image_id") or not img.get("definition"):
            raise refuse("harness_image_unconfigured")
        try:
            defn = WI.load_definition(img["definition"])
        except (OSError, ValueError, KeyError):
            raise refuse("definition_unreadable") from None
        pin = WI.harness_pin(defn)
        if pin is None or not defn.gate_runtime or defn.base_image_digest is None:
            raise refuse("not_a_derived_harness_image")
        try:
            rec = WI.recorded_provenance(self.node_state, img["image_id"], gate_runtime=True, harness=True, **self.kw)
        except WorkerError as e:
            raise refuse("record_%s" % e.detail.get("reason", "unusable")) from None
        if {k: rec[k] for k in WI.HARNESS_FIELDS} != WI.harness_provenance(pin):
            raise refuse("record_differs_from_pin")
        if rec["base_image_digest"] != defn.base_image_digest:
            raise refuse("record_base_differs_from_pin")
        return self._image_data(img)

    def _admit_gate_runtime(self, image, published=None):
        """The pre-launch three-way check: the node's protected provenance record of the pinned Id, the digest computed from
        the control plane's own plugin and (for a published image) the publication pin must agree. -> the digest, or
        SchedError(harness_unavailable / gate_runtime_unverified): a refusal before any launch, never retried."""
        from forgeworker import images as WI

        def refuse(why):
            return SchedError("harness_unavailable", "the gate runtime cannot be admitted: %s" % why,
                              {"reason": "gate_runtime_unverified", "why": why})
        if not isinstance(image, dict) or not image.get("definition") or not image.get("image_id"):
            raise refuse("image_unconfigured")
        try:
            defn = WI.load_definition(image["definition"])
        except (OSError, ValueError, KeyError):
            raise refuse("definition_unreadable") from None
        if not defn.gate_runtime:
            raise refuse("not_a_gate_runtime_image")
        try:
            rec = WI.recorded_provenance(self.node_state, image["image_id"], gate_runtime=True, **self.kw)
        except WorkerError as e:
            raise refuse("record_%s" % e.detail.get("reason", "unusable")) from None
        local = self._gate_digest()
        if rec[WI.GATE_FIELD] != local:
            raise refuse("record_differs_from_control_plane")
        if published is not None and published != local:
            raise refuse("publication_differs_from_control_plane")
        return local

    def _policy_version(self):
        """The control plane's risk-policy version (config/risk-policy.yml, never the project's)."""
        import re as _re
        try:
            with open(os.path.join(self.plugin_dir, "config", "risk-policy.yml"), encoding="utf-8") as f:
                m = _re.search(r"^version:\s*([A-Za-z0-9._-]+)\s*$", f.read(), _re.M)
        except OSError:
            return None
        return m.group(1) if m else None

    def _prepared_base(self, store, run_id):
        """The base the run's trusted prepare verdict was bound to (the runner's record), or None."""
        rows = _query(store, "SELECT d.detail FROM deliveries d JOIN attempts a ON a.attempt_id = d.attempt_id "
                             "JOIN task_specs s ON s.task_id = a.task_id JOIN tasks t ON t.task_id = a.task_id "
                             "WHERE t.run_id = ? AND s.procedure = 'prepare' AND a.state = 'succeeded' "
                             "ORDER BY d.recorded_at DESC, d.rowid DESC LIMIT 1", (run_id,))
        det = json.loads(rows[0]["detail"] or "{}") if rows else {}
        rec = det.get("history_verdict") if det.get("delegated") == "accepted" else None
        return rec.get("base") if isinstance(rec, dict) else None

    def _history_verdict(self, store, a):
        """Run the trusted history verifier for a delegated gate attempt -> (outcome, why, verdict record | None)."""
        from . import historyverify as HV
        proc = a.spec.get("procedure")
        work = tempfile.mkdtemp(prefix="hv-", dir=self.scratch_root)
        try:
            pin = self.history_pin if self.history_pin is not None else HV.HISTORY_VERIFIER_IMAGE
            pub = HV.require_published(pin)
            img = (self.container or {}).get("history_verifier_image")
            if not img or img.get("image_id") != pub["image_id"]:
                raise SchedError("verification_unavailable", "the configured history verifier is not the pinned one",
                                 {"reason": "history_verifier_not_configured"})
            self._admit_gate_runtime(img, published=pub["gate_runtime_sha256"])
            revision = a.gate_head
            base = revision if proc == "prepare" else self._prepared_base(store, a.run_id)
            if not base:
                raise SchedError("verification_unavailable", "no trusted prepare verdict names the base",
                                 {"reason": "no_prepared_base"})
            rows = _query(store, "SELECT plan_sha256 FROM runs WHERE run_id = ?", (a.run_id,))
            plan_sha = rows[0]["plan_sha256"] if rows else None
            feature = (((a.view.get("request") or {}).get("request") or {}).get("feature") or "").rstrip("/")
            bundle = os.path.join(work, "history.bundle")
            bsha = HV.make_bundle(self.repo.path, base, revision, bundle)
            plan = HV.make_plan(procedure=proc, base=base, revision=revision, spec_path=feature + "/spec.md", run_id=a.run_id,
                                attempt_id=a.attempt_id, plan_digest=plan_sha or "", bundle_sha256=bsha)
            irepo, _isha = HV.input_repository(work, bundle, plan)
            isha = self.repo.import_input(os.path.join(irepo, ".git"), ("history.bundle", "plan.json"))
            out, hv_attempt = self._verifier_attempt(store, a, self.repo.path, isha, img, pin)
            v = HV.parse_output(out, plan) if out is not None else None
            if v is None:
                return "incomplete", "the trusted verifier gave no bound verdict", None
            rec = HV.verdict_record(v, image_id=pub["image_id"], gate_attempt_id=a.attempt_id, verifier_attempt_id=hv_attempt)
            outcome, why = HV.delegated_outcome(rec, {"procedure": proc, "base": base, "revision": revision,
                                                      "plan_hash": plan_sha, "run_id": a.run_id, "attempt_id": a.attempt_id,
                                                      "image_id": pub["image_id"], "policy_version": self._policy_version()})
            self.events.append(("history_verdict", a.task_id, outcome))
            return outcome, why, rec
        except SchedError as e:
            self.events.append(("history_verdict", a.task_id, "incomplete", e.detail.get("reason")))
            return "incomplete", "%s: %s" % (e.code, e.detail.get("why") or e.detail.get("reason")), None
        except (ValueError, OSError, StoreError, WorkerError) as e:
            self.events.append(("history_verdict", a.task_id, "incomplete", type(e).__name__))
            return "incomplete", "the trusted verifier could not run: %s" % type(e).__name__, None
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _verifier_attempt(self, store, a, irepo, isha, img, pin):
        """The verifier as a fenced WF-008A attempt of its own task (`<gate ref>#hv<seq>`, started only by its gate attempt):
        the pinned verifier image as uid 10001, network none, no grants, no credential, its workspace the input repository's
        one data commit. -> (stdout bytes | None, the verifier attempt id)."""
        from . import historyverify as HV
        from forgeworker import run as RUN
        ref = "%s#hv%d" % (a.ref, a.seq)
        tid = store.add_task(request_id=self._rid("hv", a.attempt_id), run_id=a.run_id, ref=ref, ref_kind="task")["task_id"]
        store.add_task_spec(request_id=self._rid("hv-spec", a.attempt_id), task_id=tid, kind="gate", procedure=HISTORY_VERIFY,
                            footprint=dict(a.spec.get("footprint") or {}), retry_class=[], max_attempts=1)
        # the start edge keeps the scheduler from ever offering it: its gate attempt is running until it is done
        store.add_edge(request_id=self._rid("hv-edge", a.attempt_id), run_id=a.run_id, task_id=tid, prereq_task_id=a.task_id,
                       kind="start")
        claim = store.claim(request_id=self._rid("claim", tid, uuid.uuid4().hex[:12]), task_id=tid, holder=self.holder,
                            duration_s=self.claim_s)
        store.bind_execution(request_id=self._rid("bind", claim["attempt_id"]), task_id=tid, holder=self.holder,
                             token=claim["token"], execution_id=claim["attempt_id"])
        hv = _Attempt(run_id=a.run_id, task_id=tid, ref=ref, spec={"kind": "gate", "procedure": HISTORY_VERIFY},
                      attempt_id=claim["attempt_id"], seq=claim["seq"], token=claim["token"], claimed_at=self._now(store),
                      view=a.view, task={"task_id": tid}, cancel_wanted=False, cancel_delivered=False, prepared=None,
                      started_at=None, ended_at=None, deadline=a.deadline, input_sha=isha, verifier_output=None)
        store.set_attempt_deadline(request_id=self._rid("deadline", hv.attempt_id), task_id=tid, holder=self.holder,
                                   token=hv.token, deadline_utc=a.deadline)
        with self._lock:
            self._live[hv.attempt_id] = hv
        try:
            try:
                c = self.container or {}
                net = hv.network = attempt_network("gate", "container", "none")
                if not net["isolated"] or net["requested"] != GATE_NETWORK:
                    raise SchedError("harness_unavailable", "the container backend does not isolate the verifier", {})
                left = _epoch(a.deadline) - _epoch(self._now(store))
                timeout_s = int(max(1, min(left, LEASE_MAX_S - self.lease_margin_s)))
                hv.timeout_s = timeout_s
                hv.lease_s = int(min(LEASE_MAX_S, max(LEASE_MIN_S, timeout_s + self.lease_margin_s)))
                rq = a.view.get("request") or {}
                who = "uid:%s" % rq.get("caller_uid")
                req = RUN.RunRequest.from_data({
                    "run_id": a.run_id, "task_id": tid, "attempt_id": hv.attempt_id, "holder": self.holder, "token": hv.token,
                    "repo": irepo, "sha": isha, "state_dir": self.node_state,
                    "spec": {"argv": HV.verifier_argv(pin), "timeout_s": timeout_s, "required_credential_names": []},
                    "runs_root": self.runs_root, "scratch_root": self.scratch_root, "backend": "container",
                    "network_policy": GATE_NETWORK, "trusted_host": False,
                    "authorization": {"authorized_by": who, "time": rq.get("created_at") or self._now(store),
                                      "scope": "run %s request %s" % (a.run_id, rq.get("request_sha256"))},
                    "authorized_by": who, "grants": [], "lease_s": hv.lease_s, "harness_config_root": self.harness_root,
                    "unattended": False, "runtime_id": c.get("runtime_id"), "image": self._image_data(img)})
            except SchedError as e:
                self._finish_refused(store, hv, e.code, e.message)
                return None, hv.attempt_id
            except (ValueError, WorkerError) as e:
                self._finish_refused(store, hv, "policy_violation", str(getattr(e, "message", e))[:300])
                return None, hv.attempt_id
            hv.info = {"gate": HISTORY_VERIFY}
            res = self._supervise(store, hv, req)
            hv.ended_at = self._now(store)
            self._map(store, hv, res)
            return hv.verifier_output, hv.attempt_id
        finally:
            with self._lock:
                self._live.pop(hv.attempt_id, None)

    def _completed_history(self, store, a, res):
        """The verifier's own attempt ended: its stdout is kept for its gate attempt to parse; nothing is delivered."""
        a.verifier_output = self.read_output(a) if (a.exit == 0 and not a.cancel_wanted) else None
        self._discard_workspace(res)
        ok = a.verifier_output is not None
        return self._finish(store, a, "succeeded" if ok else "failed", None if ok else "gate_incomplete",
                            harness="verifier:%s" % a.exit, delivery="discarded", launched=True,
                            extra={"verifier_output_sha256": __import__("hashlib").sha256(a.verifier_output).hexdigest()
                                   if ok else None})

    def _remediate(self, store, a):
        """Insert one remediation round - `execute#rN`, `review#rN`, `verify#rN` (`remediation_of` the originals),
        chained by start edges, and `close` after `verify#rN` - BEFORE the verify that asked for it completes, so the
        close can never start in between. None when `max_remediation` rounds were already inserted."""
        view = store.run_view(a.run_id)
        by_ref = {t["ref"]: t for t in view["tasks"]}
        n = 1 + sum(1 for r in by_ref if r.startswith("verify#r"))
        if n > ((view.get("budget") or {}).get("max_remediation") or 0):
            return None
        close = next((t for t in view["tasks"] if (t.get("spec") or {}).get("kind") == "close"), None)
        if close is None or close["state"] != "pending":
            return None
        made, prev = {}, a.task_id
        for base_ref in ("execute", "review", "verify"):
            orig = by_ref.get(base_ref)
            if orig is None:
                return None
            ref = "%s#r%d" % (base_ref, n)
            tid = store.add_task(request_id=self._rid("remediate", a.run_id, ref), run_id=a.run_id, ref=ref,
                                 ref_kind="task")["task_id"]
            sp = orig["spec"]
            store.add_task_spec(request_id=self._rid("remediate-spec", a.run_id, ref), task_id=tid, kind=sp["kind"],
                                procedure=sp["procedure"], footprint=sp["footprint"], retry_class=sp["retry_class"],
                                max_attempts=sp["max_attempts"], remediation_of=orig["task_id"])
            store.add_edge(request_id=self._rid("remediate-edge", a.run_id, ref), run_id=a.run_id, task_id=tid,
                           prereq_task_id=prev, kind="start")
            made[ref], prev = tid, tid
        store.add_edge(request_id=self._rid("remediate-close", a.run_id, n), run_id=a.run_id, task_id=close["task_id"],
                       prereq_task_id=prev, kind="start")
        self.events.append(("remediation", a.run_id, n))
        return made

    def _default_gate_runner(self, argv, cwd):
        """Run a runner-side gate command in `cwd` (a scratch checkout the worker authored). Its HOME is a fresh, empty, private
        (0700) directory of the runner's own tmp, removed afterwards: never `cwd`, where a worker-written `~/.gitconfig`,
        `~/.config` or `~/.python` would be read as the user's."""
        home = tempfile.mkdtemp(prefix="gate-home-", dir=self.repo.tmp)
        try:
            r = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=1800, umask=privstate.PRIVATE_UMASK,
                               env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C.UTF-8",
                                    "HOME": home, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
        finally:
            shutil.rmtree(home, ignore_errors=True)
        return r.returncode, r.stdout.decode("utf-8", "replace")[-65536:]


__all__ = ["Supervisor", "refusal_class", "moves_head", "D"]
