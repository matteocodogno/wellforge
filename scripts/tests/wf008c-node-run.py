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
  judge MODE FACTS.json [--digest D] [--hv-image ID] [--slot NAME] [--host H] [--since T]
      Needs no release (any python3 >= 3.9). The verdict lines of one scenario from a `facts` document, one per check,
      `PASS|text`, `FAIL|text` or `OBSERVED|text`; exit 1 when any check failed. Modes: `accepted` (closed accepted, the
      native plan and its verifier tasks succeeded, the gates' trusted verdicts, the in-worker digest probe `match`, the
      egress probe allowed through the per-run relay, the A1 records consumed, the request digest), `enforcement` (an
      attempt failed `egress_enforcement_lost`, never accepted), `cancel` (the operator's cancel ended the run, never
      accepted; `egress_enforcement_lost` instead of `cancelled` is reported as the known finding), `restart` (every
      attempt terminal, nothing dispatched before the recovery after `--since`, no credential-bearing success without its
      consumed A1 record), `credential-refused` (an attempt refused `credential_unavailable`, nothing exposed, never
      accepted), `credential-free` (closed accepted with no A1 record and no exposure).
Exit status: 0, 1 when the run or the store cannot be read (judge: a check failed), 2 usage.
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


GATE_TASKS = ("prepare", "verify")
NATIVE_TASKS = ("close", "execute", "prepare", "prepare#hv1", "review", "spec-approval", "verify", "verify#hv1")


def _atts(f, ref=None):
    return [a for t in f.get("tasks") or [] if ref is None or t.get("ref") == ref for a in t.get("attempts") or []]


def _accepted(f):
    return (f.get("run") or {}).get("state") == "closed" and f.get("lifecycle_reason") == "accepted"


def judge(mode, f, a):
    """[(result, text)] for one scenario. Pure: a facts document in, verdicts out."""
    out = []

    def check(ok, text, observed=False):
        out.append(("PASS" if ok else ("OBSERVED" if observed else "FAIL"), text))
    run = f.get("run") or {}
    tasks = {t.get("ref"): t for t in f.get("tasks") or []}
    states = sorted((r, t.get("state")) for r, t in tasks.items())
    out.append(("OBSERVED", "run %s: %s %s (result %s); tasks %s" % (str(run.get("run_id"))[:16], run.get("state"),
                                                                   f.get("lifecycle_reason"), run.get("result"), states)))
    if not f.get("ok"):
        check(False, "the run's durable state is readable: %s" % (f.get("error") or f.get("message")))
        return out
    a1 = f.get("a1") or []
    exposures = f.get("exposures") or []
    if a.digest:
        check(((f.get("request") or {}).get("request_sha256")) == a.digest,
              "the stored request digest is the one the administrator's A1 records were written for")
    if mode in ("accepted", "credential-free"):
        check(_accepted(f), "the run closed accepted")
        check(states == sorted((r, "succeeded") for r in NATIVE_TASKS),
              "every task of the native plan succeeded, the verifier tasks prepare#hv1 and verify#hv1 included")
        for ref in GATE_TASKS:
            last = (_atts(f, ref) or [{}])[-1]
            check((last.get("delegated"), last.get("gate_verdict")) == ("accepted", "accepted"),
                  "%s: the shipped gate delegated history and the trusted verdict accepted it (%s/%s)"
                  % (ref, last.get("delegated"), last.get("gate_verdict")))
            check(bool(last.get("history_checks")) and (not a.hv_image or last.get("history_image") == a.hv_image),
                  "%s: the history verifier's checks are recorded, run by the pinned verifier image" % ref)
    if mode == "accepted":
        ex = _atts(f, "execute")
        evs = [e for at in ex for e in at.get("events") or []]
        probes = [e.get("result") for e in evs if e.get("type") == "probe"]
        check(probes[-1:] == ["match"], "the in-worker digest probe of the granted slot reports match (verdicts %s)" % probes)
        eg = [e for e in evs if e.get("type") == "egress"]
        check(any(e.get("host") == a.host and e.get("via") == "proxy" and e.get("result") == "allowed"
                  and e.get("status") == "200" for e in eg),
              "the egress probe through the attempt's proxy: CONNECT %s:443 answered 200 (%s)" % (a.host, eg[-1:] or "none"))
        relay = [d for at in ex for d in at.get("relay") or []]
        # the relay also logs WF-008A's egress self-check through it (denied hosts, the SNI mismatch, the positive control),
        # so: the probe's host was allowed, and every ALLOWED entry names that host on 443 (denials of others are expected)
        allowed = [d for d in relay if d.get("decision") == "allowed"]
        check(any(d.get("host") == a.host for d in allowed)
              and all(d.get("host") == a.host and str(d.get("port", 443)) == "443" for d in allowed),
              "the per-run relay allowed %s:443 and nothing else (%d allowed of %d logged: %s)" % (a.host, len(allowed), len(relay), allowed[:3]))
        procs = sorted({r.get("procedure") for r in a1})
        check({"native-execute", "native-review"} <= set(procs) and all(r.get("consumed_at") for r in a1),
              "the A1 records were consumed, one per attempt (%s)" % procs)
        check(any(e.get("grant_name") == a.slot for e in exposures),
              "the credential exposure of %s is recorded (name only)" % a.slot)
    elif mode == "credential-free":
        check(not a1 and not exposures, "no A1 record was needed or consumed and no credential was exposed")
    elif mode == "enforcement":
        lost = [at for at in _atts(f) if at.get("state_reason") == "egress_enforcement_lost"
                or at.get("class") == "egress_enforcement_lost"]
        check(bool(lost), "an attempt ended egress_enforcement_lost (%d)" % len(lost))
        check(not _accepted(f) and (tasks.get("close") or {}).get("state") != "succeeded",
              "the run never reached success after the enforcement loss")
        check(all(at.get("state") != "running" for at in _atts(f)), "no attempt is left running")
    elif mode == "cancel":
        atts = _atts(f)
        check(not _accepted(f), "the cancelled run is not accepted")
        cancelled = [at for at in atts if at.get("state") == "cancelled"]
        lost = [at for at in atts if at.get("state_reason") == "egress_enforcement_lost"]
        if cancelled:
            check(True, "the attempt in flight ended cancelled (%d)" % len(cancelled))
        elif lost:
            check(False, "KNOWN FINDING: the operator cancel also stopped the relay and the attempt ended "
                  "egress_enforcement_lost, not cancelled (fail-closed, but ambiguous)", observed=True)
        else:
            check(False, "the attempt in flight ended cancelled or (known finding) egress_enforcement_lost")
        check(all(at.get("state") != "running" for at in atts), "no attempt is left running")
    elif mode == "restart":
        atts = _atts(f)
        check(all(at.get("state") not in ("running", "pending", "launching") for at in atts),
              "every attempt reached a terminal state after the restart (%s)" % sorted({at.get("state") for at in atts}))
        rec = sorted(j.get("at") for j in f.get("node_journal") or []
                     if str(j.get("at")) >= (a.since or "") and j.get("event") == "acquired")   # not the old process's release
        check(bool(rec), "the restarted service journaled its ownership/recovery after %s" % a.since)
        late = [at for at in atts if str(at.get("created_at")) >= (a.since or "")]
        check(all(rec and str(at.get("created_at")) >= rec[0] for at in late),
              "no attempt was dispatched after the restart before the recovery entry (%d later attempts)" % len(late))
        consumed = {r.get("attempt_id") for r in a1}
        bad = [at.get("attempt_id") for t in ("execute", "review") for at in _atts(f, t)
               if at.get("state") == "succeeded" and at.get("attempt_id") not in consumed]
        check(not bad, "no credential-bearing attempt succeeded without its consumed A1 record")
        out.append(("OBSERVED", "after the restart the run is %s %s" % (run.get("state"), f.get("lifecycle_reason"))))
    elif mode == "credential-refused":
        atts = _atts(f)
        why = [at for at in atts if "credential_unavailable" in json.dumps(
            [at.get("state_reason"), at.get("class"), at.get("why")])]
        check(bool(why), "an attempt was refused credential_unavailable (%d)" % len(why))
        check(not exposures, "no credential was exposed")
        check(not _accepted(f), "the run is not accepted")
    else:
        raise SystemExit("unknown judge mode %r" % mode)
    return out


def cmd_judge(a):
    with open(a.facts, encoding="utf-8") as fh:
        f = json.load(fh)
    rows = judge(a.mode, f, a)
    for res, text in rows:
        print("%s|%s" % (res, " ".join(str(text).split())[:600]))
    return 1 if any(r == "FAIL" for r, _t in rows) else 0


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
    s = sub.add_parser("judge")
    s.add_argument("mode", choices=("accepted", "enforcement", "cancel", "restart", "credential-refused", "credential-free"))
    s.add_argument("facts")
    s.add_argument("--digest")
    s.add_argument("--hv-image", dest="hv_image")
    s.add_argument("--slot")
    s.add_argument("--host", default="example.com")
    s.add_argument("--since")
    a = ap.parse_args(argv)
    if a.cmd == "judge":
        return cmd_judge(a)
    try:
        return cmd_digest(a) if a.cmd == "digest" else cmd_facts(a)
    except Exception as e:  # noqa: BLE001 - an unreadable request or store: reported, never a traceback with data in it
        print(json.dumps({"ok": False, "error": getattr(e, "code", None) or type(e).__name__,
                          "message": str(getattr(e, "message", None) or e)[:300]}))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
