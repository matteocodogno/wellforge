"""Recovery (plan §11 "Recovery", §17 R4; AC-4.1, AC-4.2, AC-4.6): at `serve` start, on `reconcile`, and for every
attempt the supervisor could not conclude itself.

One pass (`Recovery.run`):

1. `Store.recover(reconcile_resources=True, authorized_by="runner:<uid>", session_probe=self.probe, verifier=...)`.
   The store scans what is in flight under an expired lease and asks the probe about each execution. The probe is
   backed by WF-008A's verifier: `forgeworker` `reconcile_attempt(..., take_over_active_lease=True)` run in a
   **verifier child process per attempt** (one (role, attempt) per process). It answers `not_found` (gone) ONLY when
   the verifier's report says the controller is verified dead (or its boot session is gone) AND every obligation is
   settled (`complete`); anything else - a live or unidentified controller, a blocking obligation, a verifier that
   failed, timed out or could not run - is `unknown`, which the store turns into `needs_human`. An expired lease or a
   passed deadline is never evidence of termination. An attempt the supervisor itself saw end with verified
   termination (a `completed` or `failed`-settled controller result it could not complete because an effect is
   unresolved) is answered from that result. The verifier settles the attempt's obligations itself, so the store
   may refuse the pass's decision as raced (the obligations changed under it); the proof that pass obtained is then
   kept in memory (`verified`, source `verifier_earlier_pass`) and the supervisor asks again on its next tick: a
   second verifier run of the now sealed attempt reports no controller verdict and would otherwise be `unknown`.
   The store's effect verifier answers `unknown` for every unresolved effect: an intent nobody confirmed is not
   guessed `done` or `not_done`, so the task waits for a person (`effect_outcome_unknown`).
2. For each attempt the probe found gone and the store moved to `lost`/`abandoned`, the runner records the
   `termination_verified` and `reconciled` facts (the reconcile record the retry policy requires) with the failure
   class: `timeout_verified` when the attempt's cancel ledger says `controller/timeout`, `worker_failed_verified`
   otherwise. The task itself is `ready` (the store's decision); whether it runs again is the retry policy's, applied
   by the scheduler's prior-attempt hook before any dispatch (R4a).
3. `reopen_run` for every run in `recovery_required`, attempted only where the store's invariant holds (no task
   waiting for reconciliation, no unsettled obligation); a refusal leaves the run as it is.

The probe runs in the store's worker thread and touches no store: facts are recorded after `recover` returns.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid

from . import SchedError

_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from forgerun.errors import StoreError  # noqa: E402

FORGE_WORKER = os.path.join(_SCRIPTS, "forge-worker.py")
VERIFIER_TIMEOUT_S = 600
GONE, UNKNOWN = "not_found", "unknown"


def report_says_gone(report):
    """The verifier's report proves the attempt is over: controller verified dead (or its boot gone) and nothing
    blocking. A report with no controller verdict (the attempt needed no worker reconciliation) proves nothing about
    a controller that may still be starting, so it is not gone."""
    if not isinstance(report, dict) or report.get("complete") is not True or report.get("blocking"):
        return False
    ctl = report.get("controller")
    return isinstance(ctl, dict) and (ctl.get("dead") is True or ctl.get("boot_changed") is True)


def summary(report):
    """What of a verifier report goes into the journal: verdicts and ids, never a command line or an environment."""
    if not isinstance(report, dict):
        return {"report": None}
    ctl = report.get("controller")
    return {"complete": report.get("complete"), "seal_id": report.get("seal_id"), "rounds": report.get("rounds"),
            "blocking": list(report.get("blocking") or [])[:20],
            "controller": None if not isinstance(ctl, dict) else {"dead": ctl.get("dead"),
                                                                  "boot_changed": ctl.get("boot_changed")},
            "error": report.get("error")}


def cli_verifier(*, python, node_state, runs_root, repo, authorized_by, timeout_s=VERIFIER_TIMEOUT_S, script=FORGE_WORKER,
                 data_root=None):
    """`verifier(run_id, attempt_id) -> report`: `forge-worker.py reconcile ... --take-over-active-lease` in its own
    process (the protected interpreter, `-I -S`, an environment of PATH only, stdin closed). A process that fails,
    times out or prints no report raises: the probe turns that into `unknown`. `data_root` (the node's runtime data-root path)
    crosses as `--data-root`, so the verifier can prove daemon continuity instead of leaving every obligation `unknown`."""
    def verify(run_id, attempt_id):
        argv = [python, "-I", "-S", script, "reconcile", "--state-dir", node_state, "--runs-root", runs_root,
                "--repo", repo, "--run", run_id, "--attempt", attempt_id, "--authorized-by", authorized_by,
                "--request-id", "reconcile:%s:%s" % (attempt_id, uuid.uuid4().hex[:12]), "--take-over-active-lease"]
        if data_root:
            argv += ["--data-root", data_root]
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout_s,
                           env={"PATH": "/usr/bin:/bin"}, close_fds=True)
        try:
            out = json.loads(r.stdout.decode("utf-8") or "null")
        except ValueError:
            out = None
        if not isinstance(out, dict):
            raise RuntimeError("the verifier printed no report (exit %d)" % r.returncode)
        return out
    return verify


class Recovery:
    """`verifier(run_id, attempt_id) -> report` (WF-008A's reconcile report); `ledger_reason(run_id, attempt_id) ->
    (by, reason) | None` (the attempt's cancel ledger); `verified` maps attempt ids the supervisor saw terminate
    (verified) to that evidence."""

    def __init__(self, store, *, verifier, uid=None, ledger_reason=None, verified=None,
                 probe_timeout_s=VERIFIER_TIMEOUT_S + 30):
        self.store = store
        self.probe_timeout_s = probe_timeout_s
        self.verifier = verifier
        self.uid = os.geteuid() if uid is None else uid
        self.ledger_reason = ledger_reason or (lambda run_id, attempt_id: None)
        self.verified = verified if verified is not None else {}
        self._gone = {}
        self._asked = {}

    @property
    def authorized_by(self):
        return "runner:%d" % self.uid

    # the probe: no store access (it runs in the store's worker thread)
    def probe(self, execution):
        run_id, attempt_id = execution.get("run_id"), execution.get("attempt_id")
        if attempt_id in self.verified:
            got = self.verified[attempt_id]
            ev = dict(got) if isinstance(got, dict) and got.get("source") == "verifier_earlier_pass" else \
                {"source": "controller_result", "evidence": got}
            self._gone[attempt_id] = dict(ev, run_id=run_id, task_id=execution.get("task_id"))
            return GONE, ev
        try:
            report = self.verifier(run_id, attempt_id)
        except Exception as e:  # noqa: BLE001 - a verifier that could not answer is uncertainty, never an answer
            ev = {"source": "verifier", "error": type(e).__name__, "message": str(e)[:200]}
            self._asked[attempt_id] = ev
            return UNKNOWN, ev
        ev = {"source": "verifier", "report": summary(report)}
        self._asked[attempt_id] = ev
        if report_says_gone(report):
            self._gone[attempt_id] = dict(ev, run_id=run_id, task_id=execution.get("task_id"))
            return GONE, ev
        return UNKNOWN, ev

    @staticmethod
    def effect_verifier(effect):
        """No one can observe a harness effect after the fact: an unconfirmed intent stays uncertain."""
        return "unknown", {"why": "an effect intent the harness never confirmed is not observable afterwards"}

    def failure_class(self, run_id, attempt_id):
        got = self.ledger_reason(run_id, attempt_id)
        return "timeout_verified" if got == ("controller", "timeout") else "worker_failed_verified"

    def run(self, request_id=None):
        """One pass (module docstring). Returns {"recover": store report, "reconciled": [...], "reopened": [...]}."""
        rid = request_id or "recover:" + uuid.uuid4().hex
        self._gone.clear()
        rep = self.store.recover(request_id=rid, session_probe=self.probe, verifier=self.effect_verifier,
                                 reconcile_resources=True, authorized_by=self.authorized_by,
                                 probe_timeout_s=self.probe_timeout_s)
        reconciled, carried = [], []
        for entry in rep.get("tasks") or []:
            att = entry.get("attempt") or {}
            aid = entry.get("attempt_id")
            if entry.get("outcome") == "raced" and aid in self._gone and self._gone[aid].get("source") == "verifier":
                # the verifier's own settling of the obligations is the change the store saw under its decision, and
                # a later verifier run of a sealed attempt no longer re-checks the controller (`controller: null`): the
                # proof this pass obtained (controller verified dead, nothing blocking) answers the next pass. It is
                # kept only in memory (the supervisor's `verified`), so a restarted serve asks again (step 1).
                self.verified[aid] = {"source": "verifier_earlier_pass",
                                      "report": self._gone[aid].get("report")}
                carried.append(aid)
            if entry.get("outcome") != "applied" or att.get("to") not in ("lost", "abandoned") or aid not in self._gone:
                continue
            gone = self._gone[aid]
            cls = self.failure_class(entry["run_id"], aid)
            data = {"attempt_id": aid, "task_id": entry["task_id"], "class": cls, "attempt_state": att["to"],
                    "task_state": entry.get("to"), "authorized_by": self.authorized_by,
                    "evidence": {k: v for k, v in gone.items() if k not in ("run_id", "task_id")}}
            for kind in ("termination_verified", "reconciled"):
                try:
                    self.store.record_fact(request_id="%s:%s" % (kind, aid), run_id=entry["run_id"], kind=kind,
                                           data=data)
                except (StoreError, ValueError):
                    pass
            reconciled.append(data)
        reopened = []
        for run_id in self._recovery_runs():
            try:
                self.store.reopen_run(request_id="reopen:%s:%s" % (run_id, rid), run_id=run_id,
                                      reconciled_by=self.authorized_by)
                reopened.append(run_id)
            except StoreError:
                pass
        return {"recover": rep, "reconciled": reconciled, "reopened": reopened, "asked": dict(self._asked),
                "carried": carried}

    def _recovery_runs(self):
        from .request import _query
        return [r["run_id"] for r in _query(self.store, "SELECT run_id FROM runs WHERE state = 'recovery_required' "
                                                        "AND kind = 'native' ORDER BY created_at, run_id")]


__all__ = ["Recovery", "cli_verifier", "report_says_gone", "SchedError"]
