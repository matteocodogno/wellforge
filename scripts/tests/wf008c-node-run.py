#!/usr/bin/env python3
"""WF-008C installed-node acceptance: the run-level reads of the installed-node driver (specs/20261211-controlled-egress/g1/
g1-guest.sh: the G1 guest window and the CI job `forgenode-installed-acceptance` run the same phases). NOT shipped.

Run with the node's own interpreter and flags: `<node python3.13> -I -S -B wf008c-node-run.py <command> --release R ...`.
It imports ONLY the installed release's modules (`R/wellforge` is the first and only code directory on sys.path), so what it
computes is what the installed service computes; it changes nothing.

  digest --release R FILE
      The request digest the installed gateway stores for this request (`forgesched.request`: check_command_args,
      parse_request, request_digest), printed as 64 hex. It is what `forge-node authorize-attempt --request-digest` takes,
      so the administrator can write the A1 records BEFORE the submit (a dispatch without its record is refused, never
      retried).
  facts --release R --state S RUN_ID
      Run as the service identity (the store and the attempt directories are owner-only). One JSON object from the run's
      durable state, read-only (SQLite `mode=ro`): the run's state, reason and result; every task with its attempts (seq,
      state, reason, created/ended, the completion's class, delegated outcome, gate verdict and history-verdict checks);
      the A1 consumption rows; the credential exposures (names only); per attempt, the synthetic adapter's events found in
      its `output.log` (digest-probe verdicts, egress-probe records: closed words only) and the relay's `egress.log`
      decisions; the node journal's ownership and reconcile entries (recovery ordering). No credential value can be in any
      of it: the probes print verdicts only and the logs are WF-008A's redacted copies.
Exit status: 0, 1 when the run or the store cannot be read, 2 usage.
"""
import argparse
import json
import os
import sqlite3
import sys

MAX_LOG = 4 * 1024 * 1024
EVENT_TYPES = ("probe", "egress", "result", "log")


def _release(rel):
    code = os.path.join(os.path.realpath(rel), "wellforge")
    if not os.path.isfile(os.path.join(code, "forgesched", "request.py")):
        raise SystemExit("not an installed release: %s" % rel)
    sys.path.insert(0, code)
    return code


def cmd_digest(a):
    _release(a.release)
    from forgesched import request as RQ
    with open(a.file, encoding="utf-8") as f:
        raw = json.load(f)
    print(RQ.request_digest(RQ.parse_request(RQ.check_command_args("submit", raw))))
    return 0


def _db_path(state):
    from forgerun import location
    try:
        return location.resolve(os.path.join(state, "repo.git")).path
    except Exception:  # noqa: BLE001 - fall back to the one file name the store uses
        for dp, _dns, fns in os.walk(os.path.join(state, "repo.git")):
            if location.DB_NAME in fns:
                return os.path.join(dp, location.DB_NAME)
        raise


def _rows(c, sql, args=()):
    cur = c.execute(sql, args)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _json(text):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _read_log(path):
    try:
        with open(path, "rb") as f:
            return f.read(MAX_LOG).decode("utf-8", "replace")
    except OSError:
        return None


def _adapter_events(text):
    """The synthetic adapter's JSON lines (probe, egress, result, holding log) in an attempt's combined output."""
    out = []
    for ln in (text or "").splitlines():
        ln = ln.strip()
        if not ln.startswith("{"):
            continue
        o = _json(ln)
        if not isinstance(o, dict) or o.get("type") not in EVENT_TYPES:
            continue
        if o["type"] == "probe":
            v = _json(o.get("line"))
            out.append({"type": "probe", "result": v.get("result") if isinstance(v, dict) else "unreadable"})
        elif o["type"] == "egress":
            out.append({k: o.get(k) for k in ("type", "host", "port", "via", "result", "status", "error") if k in o})
        elif o["type"] == "result":
            out.append({"type": "result", "status": o.get("status")})
        elif str(o.get("text", "")).startswith(("holding", "deliverable written")):
            out.append({"type": "log", "text": str(o["text"])[:120]})
    return out


def _relay_decisions(text):
    out = []
    for ln in (text or "").splitlines():
        o = _json(ln.strip())
        if isinstance(o, dict) and "decision" in o:
            out.append({k: o.get(k) for k in ("host", "port", "decision", "reason")})
    return out


def cmd_facts(a):
    _release(a.release)
    state = os.path.realpath(a.state)
    c = sqlite3.connect("file:%s?mode=ro" % _db_path(state), uri=True, timeout=30)
    try:
        c.execute("PRAGMA busy_timeout = 30000")
        run = _rows(c, "SELECT run_id, state, state_reason, result, created_at, closed_at FROM runs WHERE run_id = ?", (a.run,))
        if not run:
            print(json.dumps({"ok": False, "error": "run_not_found", "run_id": a.run}))
            return 1
        out = {"ok": True, "run": run[0]}
        life = _rows(c, "SELECT data FROM journal WHERE run_id = ? AND type = 'fact.recorded' "
                        "AND json_extract(data, '$.kind') = 'lifecycle' ORDER BY id", (a.run,))
        ev = ((_json(life[-1]["data"]) or {}).get("data") or {}).get("events") if life else None
        out["lifecycle_reason"] = ev[0].get("state_reason") if ev else None
        req = _rows(c, "SELECT request_sha256, profile FROM run_requests WHERE run_id = ?", (a.run,))
        out["request"] = req[0] if req else None
        details = {}
        for r in _rows(c, "SELECT attempt_id, data FROM journal WHERE run_id = ? AND type = 'task.completed' ORDER BY id",
                       (a.run,)):
            details[r["attempt_id"]] = (_json(r["data"]) or {}).get("detail") or {}
        tasks = []
        for t in _rows(c, "SELECT task_id, ref, state, state_reason FROM tasks WHERE run_id = ? ORDER BY ref", (a.run,)):
            atts = []
            for at in _rows(c, "SELECT attempt_id, seq, state, state_reason, created_at, ended_at FROM attempts "
                               "WHERE task_id = ? ORDER BY seq", (t["task_id"],)):
                d = details.get(at["attempt_id"]) or {}
                hv = d.get("history_verdict") or {}
                adir = os.path.join(state, "attempts", a.run, at["attempt_id"])
                at.update({"class": d.get("class"), "delegated": d.get("delegated"), "gate_verdict": d.get("gate_verdict"),
                           "why": str(d.get("delegated_why") or d.get("why") or "")[:200] or None,
                           "history_checks": hv.get("checks"), "history_image": hv.get("image_id"),
                           "events": _adapter_events(_read_log(os.path.join(adir, "output.log"))),
                           "relay": _relay_decisions(_read_log(os.path.join(adir, "egress.log")))})
                atts.append(at)
            t["attempts"] = atts
            tasks.append(t)
        out["tasks"] = tasks
        out["a1"] = _rows(c, "SELECT attempt_id, record_id, procedure, attempt_seq, consumed_at, expires_at FROM "
                             "attempt_authorizations WHERE run_id = ? ORDER BY consumed_at", (a.run,))
        out["exposures"] = _rows(c, "SELECT e.attempt_id, e.grant_name, e.source_kind, e.profile FROM credential_exposures e "
                                    "JOIN attempts x ON x.attempt_id = e.attempt_id JOIN tasks t ON t.task_id = x.task_id "
                                    "WHERE t.run_id = ?", (a.run,))
        out["node_journal"] = [{"at": r["at"], "kind": r["kind"], "event": (_json(r["data"]) or {}).get("event")}
                               for r in _rows(c, "SELECT at, kind, data FROM node_journal WHERE kind IN ('ownership', 'node') "
                                                 "ORDER BY at")][-40:]
        print(json.dumps(out, sort_keys=True, default=str))
        return 0
    finally:
        c.close()


def main(argv):
    ap = argparse.ArgumentParser(prog="wf008c-node-run.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("digest")
    s.add_argument("--release", required=True)
    s.add_argument("file")
    s = sub.add_parser("facts")
    s.add_argument("--release", required=True)
    s.add_argument("--state", required=True)
    s.add_argument("run")
    a = ap.parse_args(argv)
    try:
        return cmd_digest(a) if a.cmd == "digest" else cmd_facts(a)
    except Exception as e:  # noqa: BLE001 - an unreadable request or store: reported, never a traceback with data in it
        print(json.dumps({"ok": False, "error": getattr(e, "code", None) or type(e).__name__,
                          "message": str(getattr(e, "message", None) or e)[:300]}))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
