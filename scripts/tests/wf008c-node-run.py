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
  diag --release R --state S RUN_ID
      Run as the service identity, read-only like facts, on success AND failure (the driver's collect_diag, before any
      teardown). One JSON object `wf008c-node-diag/1`: the run, its request digest and budget; the run's whole journal
      (execution events reduced to their keys); every task with its spec and every attempt with its delivery (the full
      `detail`), execution, completion, binding, seal, deadline, effects and usage, and its attempt directory (file list,
      result.json, the handoff ledger, the ops.journal tail, the adapter's closed-word events, output.log's error lines,
      the relay's decisions); the A1 consumption rows; the credential exposures (names only); the resource obligations;
      the node journal since the run was created; and `summary`: state, result, reason, every failed attempt's reasons
      (untruncated up to 16000 characters), A1 consumed, obligations by state, the unreconciled ones. Bounded (strings,
      lists, journal length) and secret-safe (token-shaped values and secret-named keys redacted; no environment, no model
      output).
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
      Round 13 (§7.44, g1-phases-a.sh): `accepted` also asserts the review's own `match`, each record bound to the attempt
      of its procedure and sequence, the relay's spliced positive control and the self-check's five refusals (`--no-probes`
      for K3's probe-free adapters); `enforcement` the ledger's first request and the lost role (`--lost-role`, default
      relay) and one execute attempt; `restart` / `restart-seq1` (K6b: the second attempt without its own record refused);
      `probe-mismatch --wrong-prefix`; `k5d --case --reason --consumed --events` (dispatch-time refusals); `h2`; `h3` / `h6`
      `--expect-findings --expect-exclusions` (and K5 consumed for h3); `h5r --base`; `k8x --now [--records-dir]`.
Exit status: 0, 1 when the run or the store cannot be read (judge: a check failed), 2 usage.
"""
import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys

MAX_LOG = 4 * 1024 * 1024
EVENT_TYPES = ("probe", "egress", "result", "log")
_HEX_RUN = re.compile(r"[0-9a-f]{12,}")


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
            line = str(o.get("line") or "")
            v = _json(line)
            ok = isinstance(v, dict)
            pre = v.get("expected_prefix") if ok and isinstance(v.get("expected_prefix"), str) else None
            # round 13 (K4-, §3.2): the line's own shape, closed words only: its keys, the expected digest's prefix it
            # names (never the value's: the probe prints only the trusted expected digest's first 12 hex), and how many
            # OTHER hex runs of 12+ characters it carries (0: no digest or value-derived hex leaks through the line)
            out.append({"type": "probe", "result": v.get("result") if ok else "unreadable",
                        "keys": sorted(v) if ok else None, "expected_prefix": pre if pre and _HEX_RUN.fullmatch(pre) else None,
                        "other_hex": len([h for h in _HEX_RUN.findall(line) if h != pre])})
        elif o["type"] == "egress":
            out.append({k: o.get(k) for k in ("type", "host", "port", "via", "result", "status", "error") if k in o})
        elif o["type"] == "result":
            out.append({"type": "result", "status": o.get("status")})
        elif str(o.get("text", "")).startswith(("holding", "deliverable written")):
            out.append({"type": "log", "text": str(o["text"])[:120]})
    return out


def _claude_result(text):
    """WF-008C D7: the Claude Code CLI's own `result` line of a harness attempt (stream-json), closed fields and numbers only:
    never the result text. None when the attempt produced none."""
    res, ids = None, set()
    for ln in (text or "").splitlines():
        o = _json(ln.strip()) if ln.strip().startswith("{") else None
        if isinstance(o, dict) and o.get("type") == "assistant" and isinstance(o.get("message"), dict):
            # one Messages API response streams as one or more assistant events sharing its message id (one per content
            # block, so parallel tool calls repeat it): distinct ids count the model responses, the cost-bearing requests
            mid = o["message"].get("id")
            if isinstance(mid, str) and mid:
                ids.add(mid)
        if isinstance(o, dict) and o.get("type") == "result" and "subtype" in o:
            u = o.get("usage") if isinstance(o.get("usage"), dict) else {}
            mu = o.get("modelUsage") if isinstance(o.get("modelUsage"), dict) else {}
            res = {"subtype": str(o.get("subtype"))[:40], "is_error": o.get("is_error"), "num_turns": o.get("num_turns"),
                   "total_cost_usd": o.get("total_cost_usd"),
                   "usage": {k: u.get(k) for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                                                   "cache_read_input_tokens") if isinstance(u.get(k), int)},
                   "models": sorted(str(m)[:64] for m in mu)[:8]}
    if res is not None:
        # WF-008C §7.32: `num_turns` counts the CLI's tool rounds, not API requests (parallel tool calls in one response
        # count several), so it is reported, never judged as a request count
        res["api_messages"] = len(ids) if ids else None
    return res


def _verdict_summary(text):
    """A history-verifier attempt's printed verdict (`wellforge.history-verdict/v1`), reduced to closed words: the checks,
    each finding's (rule, path) and each repository exclusion's (kind, path), and the totals. Never a value: the verifier
    prints none (rule, commit, path, line, fingerprint only), and only rule and path are kept here."""
    for ln in (text or "").splitlines():
        o = _json(ln.strip()) if ln.strip().startswith("{") else None
        if isinstance(o, dict) and o.get("schema") == "wellforge.history-verdict/v1":
            f = [x for x in o.get("findings") or [] if isinstance(x, dict)]
            e = [x for x in o.get("repository_exclusions") or [] if isinstance(x, dict)]
            return {"checks": {k: (v or {}).get("result") for k, v in (o.get("checks") or {}).items() if isinstance(v, dict)},
                    "findings": sorted({(str(x.get("rule"))[:96], str(x.get("path"))[:256]) for x in f}),
                    "exclusions": sorted({(str(x.get("kind"))[:32], x.get("path") if isinstance(x.get("path"), str) else None)
                                          for x in e}, key=str),
                    "findings_total": o.get("findings_total")}
    return None


_REVIEW_REV = re.compile(r"^\s*revision:\s*([0-9a-f]{40,64})\s*$", re.M)


def _review_named(path):
    """The `revision:` lines of the run's review evidence (the REVIEW block), hex only; [] when absent."""
    try:
        with open(path, "rb") as fh:
            text = fh.read(256 * 1024).decode("utf-8", "replace")
    except OSError:
        return []
    return _REVIEW_REV.findall(text)


def _relay_decisions(text):
    out = []
    for ln in (text or "").splitlines():
        o = _json(ln.strip())
        if isinstance(o, dict) and "decision" in o:
            d = {k: o.get(k) for k in ("host", "port", "decision", "reason")}
            d.update({k: o[k] for k in ("up", "down") if k in o})     # byte counts (round 13: zero transferred bytes)
            out.append(d)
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
        out["head"] = ev[0].get("head") if ev else None       # the run's execution revision, as the runner recorded it
        # H5r (QE2 D4): the revisions the review's REVIEW block named (the runner's evidence copy, review.md): hex only
        out["review_named"] = _review_named(os.path.join(state, "runs", a.run, "evidence", "review.md"))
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
                # the revision provenance the runner recorded for this attempt (§7.34 fixture judge): what it started from
                # and what it delivered, never read from a worker or gate output
                dl = (_rows_if(c, "deliveries", "SELECT delivery_outcome, input_sha, output_sha FROM deliveries "
                                                "WHERE attempt_id = ?", (at["attempt_id"],)) or [None])[0]
                at["delivery"] = dl
                adir = os.path.join(state, "attempts", a.run, at["attempt_id"])
                at.update({"class": d.get("class"), "delegated": d.get("delegated"), "gate_verdict": d.get("gate_verdict"),
                           "why": str(d.get("delegated_why") or d.get("why") or "")[:200] or None,
                           # round 13: the completion's refusal words (K5d), whether a worker was launched, and the
                           # enforcement-loss ledger (I11: the first cancel request and the lost roles); closed words only
                           "refusal_code": d.get("refusal_code"), "message": str(d.get("message") or "")[:300] or None,
                           "launched": d.get("launched"), "ledger": d.get("ledger"), "lost": d.get("lost"),
                           "first_request": d.get("first_request"),
                           "verdict": _verdict_summary(_read_log(os.path.join(adir, "output.log")))
                           if "#hv" in str(t.get("ref")) else None,
                           "history_checks": hv.get("checks"), "history_image": hv.get("image_id"),
                           "events": _adapter_events(_read_log(os.path.join(adir, "output.log"))),
                           "claude": _claude_result(_read_log(os.path.join(adir, "output.log"))),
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


# ── diag: the bounded, secret-safe diagnostic record of one run (round 8, operator 2026-12-16) ───────────────────────
# Collected on success AND failure by the driver (g1-guest.sh collect_diag), before any teardown. Read-only, like facts.
# Secret safety: credential values never reach the store (the vault hands them to the worker's environment only) and the
# attempt logs are WF-008A's redacted copies; on top of that every string is passed through `_safe` (token-shaped values
# and secret-named keys redacted), model output is never collected (execution events and the request's prompt are reduced
# to their keys; output.log contributes the adapter's closed-word events and error lines only) and no environment is read.
# Bounds: a string keeps DIAG_STR characters (head and tail, the elision marked), a list DIAG_LIST items; the failure
# reasons in `summary.failures` keep DIAG_REASON characters, so the only available reason is never cut at a log width.

DIAG_STR, DIAG_REASON, DIAG_LIST, DIAG_JOURNAL, DIAG_LINES = 4000, 16000, 300, 800, 80
SECRET_KEY = re.compile(r"(secret|token|passw|api_?key|authorization|cookie|environ|^env$|private_?key|credential_value)",
                        re.I)
SECRET_VALUE = re.compile(r"(gh[opusr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|sk-ant-[A-Za-z0-9_-]{8,}|"
                          r"wf008c-synthetic-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._~+/=-]{8,}|"
                          r"-----BEGIN [A-Z ]*PRIVATE KEY-----)")
ERROR_LINE = re.compile(r"(Traceback|Error|error|Exception|refus|denied|fail|FAIL|fatal|panic|exit(ed)? (code|status))")
SECRET_KEY_OK = frozenset(("token_ceiling", "lease_token", "fence_token", "grant_name", "tokens"))


def _clip(text, limit):
    text = SECRET_VALUE.sub("[redacted]", text)
    if len(text) <= limit:
        return text
    head = limit * 3 // 4
    return "%s…[%d chars elided]…%s" % (text[:head], len(text) - limit, text[-(limit - head):])


def _safe(v, limit=DIAG_STR, depth=0):
    if depth > 14:
        return "[depth elided]"
    if isinstance(v, str):
        return _clip(v, limit)
    if isinstance(v, dict):
        return {str(k): ("[redacted]" if SECRET_KEY.search(str(k)) and str(k) not in SECRET_KEY_OK and v[k] not in (None, "")
                         else _safe(v[k], limit, depth + 1)) for k in v}
    if isinstance(v, (list, tuple)):
        out = [_safe(x, limit, depth + 1) for x in list(v)[:DIAG_LIST]]
        if len(v) > DIAG_LIST:
            out.append("[%d more items elided]" % (len(v) - DIAG_LIST))
        return out
    return v


def _table(c, name):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone())


def _rows_if(c, table, sql, args=()):
    return _rows(c, sql, args) if _table(c, table) else []


def _jdata(row):
    d = _json(row.get("data"))
    if row.get("type") == "execution.event" and isinstance(d, dict):
        # model / harness output: never collected, its shape only
        return {"keys": sorted(d), "type": d.get("type"), "kind": d.get("kind"), "seq": d.get("seq"),
                "note": "execution event payload not collected (model output)"}
    return d if d is not None else row.get("data")


def _lines(path, n, match=None):
    text = _read_log(path)
    if text is None:
        return None
    ls = [ln for ln in text.splitlines() if ln.strip() and (match is None or match.search(ln))]
    return [_clip(ln, 600) for ln in ls[-n:]]


def _attempt_files(adir):
    if not os.path.isdir(adir):
        return None
    out = []
    for dp, dns, fns in os.walk(adir):
        if dp[len(adir):].count(os.sep) >= 3:
            dns[:] = []
        for fn in sorted(fns):
            p = os.path.join(dp, fn)
            try:
                st = os.lstat(p)
                out.append({"path": os.path.relpath(p, adir), "size": st.st_size, "mode": "%o" % (st.st_mode & 0o7777)})
            except OSError:
                out.append({"path": os.path.relpath(p, adir), "error": "unreadable"})
    return out[:DIAG_LIST]


def _json_file(path, keys_only=False):
    raw = _read_log(path)
    if raw is None:
        return None
    d = _json(raw)
    if d is None:
        return {"unparsed": _clip(raw, 2000)}
    if keys_only and isinstance(d, dict):
        return {"keys": sorted(d)}
    return _safe(d)


def _attempt_dir(state, run, attempt):
    adir = os.path.join(state, "attempts", run, attempt)
    out = {"files": _attempt_files(adir)}
    if out["files"] is None:
        return out
    out["result"] = _json_file(os.path.join(adir, "result.json"))
    out["request_keys"] = _json_file(os.path.join(adir, "request.json"), keys_only=True)
    out["handoff_ledger"] = _json_file(os.path.join(adir, "handoff", "ledger.json"))
    out["ops_journal_tail"] = [_safe(_json(ln) or ln, 1200) for ln in (_lines(os.path.join(adir, "ops.journal"), 60) or [])]
    olog = _read_log(os.path.join(adir, "output.log"))
    out["adapter_events"] = _adapter_events(olog)[-DIAG_LIST:]
    out["output_error_lines"] = _lines(os.path.join(adir, "output.log"), DIAG_LINES, ERROR_LINE)
    out["egress_decisions"] = _relay_decisions(_read_log(os.path.join(adir, "egress.log")))[-DIAG_LIST:]
    out["egress_error_lines"] = _lines(os.path.join(adir, "egress.log"), 40, ERROR_LINE)
    return out


def _reason(detail):
    """The completion's own words, untruncated up to DIAG_REASON: class, refusal code, message and every *why*/*error* key."""
    if not isinstance(detail, dict):
        return detail if detail is None else _clip(str(detail), DIAG_REASON)
    keep = {}
    for k, v in detail.items():
        if k in ("class", "refusal_code", "message", "code", "reason", "state_reason", "delegated", "gate_verdict") or \
                any(w in k for w in ("why", "error", "refus", "reason", "fail", "diagnos")):
            keep[k] = _safe(v, DIAG_REASON)
    return keep


def collect_diag(c, state, run_id):
    run = _rows(c, "SELECT * FROM runs WHERE run_id = ?", (run_id,))
    if not run:
        return {"ok": False, "error": "run_not_found", "run_id": run_id}
    out = {"ok": True, "schema": "wf008c-node-diag/1", "run": _safe(run[0])}
    out["request"] = _safe((_rows_if(c, "run_requests", "SELECT request_sha256, profile, base_sha, effective_risk, caller_uid, "
                                     "created_at FROM run_requests WHERE run_id = ?", (run_id,)) or [None])[0])
    out["budget"] = (_rows_if(c, "budgets", "SELECT * FROM budgets WHERE run_id = ?", (run_id,)) or [None])[0]
    journal = _rows(c, "SELECT id, at, type, task_id, attempt_id, data FROM journal WHERE run_id = ? ORDER BY id", (run_id,))
    jl = [{"id": r["id"], "at": r["at"], "type": r["type"], "task_id": r["task_id"], "attempt_id": r["attempt_id"],
           "data": _safe(_jdata(r))} for r in journal]
    if len(jl) > DIAG_JOURNAL:
        jl = jl[:100] + [{"elided": len(jl) - DIAG_JOURNAL}] + jl[-(DIAG_JOURNAL - 100):]
    out["journal"] = jl
    completed = {r["attempt_id"]: (_json(r["data"]) or {}).get("detail") or {} for r in journal if r["type"] == "task.completed"}
    summaries = {}
    for r in journal:
        if r["type"] == "fact.recorded":
            f = _json(r["data"]) or {}
            if f.get("kind") == "attempt_summary" and isinstance(f.get("data"), dict):
                summaries[f["data"].get("attempt_id")] = f["data"]
    tasks, failures = [], []
    for t in _rows(c, "SELECT task_id, ref, ref_kind, state, state_reason, fence_counter, lease_holder, lease_expires_at "
                      "FROM tasks WHERE run_id = ? ORDER BY ref", (run_id,)):
        spec = (_rows_if(c, "task_specs", "SELECT kind, procedure, max_attempts, remediation_of FROM task_specs "
                                          "WHERE task_id = ?", (t["task_id"],)) or [None])[0]
        atts = []
        for at in _rows(c, "SELECT * FROM attempts WHERE task_id = ? ORDER BY seq", (t["task_id"],)):
            aid = at["attempt_id"]
            dl = (_rows_if(c, "deliveries", "SELECT delivery_outcome, harness_outcome, input_sha, output_sha, detail, "
                                            "recorded_at, settled_at FROM deliveries WHERE attempt_id = ?", (aid,)) or [None])[0]
            if dl:
                dl["detail"] = _json(dl["detail"]) if dl.get("detail") else None
            ex = (_rows_if(c, "executions", "SELECT execution_id, session_id, harness_state, last_seq, bound_at FROM executions "
                                            "WHERE attempt_id = ?", (aid,)) or [None])[0]
            done = completed.get(aid)
            rec = {"attempt": _safe(at), "delivery": _safe(dl), "execution": _safe(ex), "completion": _safe(done),
                   "binding": _safe((_rows_if(c, "attempt_bindings", "SELECT * FROM attempt_bindings WHERE attempt_id = ?",
                                              (aid,)) or [None])[0]),
                   "seal": _safe((_rows_if(c, "attempt_seals", "SELECT * FROM attempt_seals WHERE attempt_id = ?",
                                           (aid,)) or [None])[0]),
                   "deadline": (_rows_if(c, "attempt_deadlines", "SELECT deadline_utc FROM attempt_deadlines WHERE "
                                                                 "attempt_id = ?", (aid,)) or [None])[0],
                   "effects": _safe(_rows_if(c, "effects", "SELECT kind, state, verification, evidence, intended_at, "
                                                           "resolved_at FROM effects WHERE attempt_id = ?", (aid,))),
                   "usage": _safe(_rows_if(c, "usage_snapshots", "SELECT model, scope, input, output, cost_usd, cost_kind, "
                                                                 "missing_reason FROM usage_snapshots WHERE attempt_id = ?",
                                           (aid,))),
                   "dir": _attempt_dir(state, run_id, aid)}
            atts.append(rec)
            # a failed attempt, or a delivery the gate refused; `discarded` alone is a verifier's or a refused attempt's
            # normal outcome (a succeeded history-verify attempt delivers nothing)
            bad = at.get("state") not in ("succeeded", "running", "queued", "claimed") or \
                (dl or {}).get("delivery_outcome") in ("rejected", "incomplete")
            if bad:
                failures.append({
                    "task": t["ref"], "procedure": (spec or {}).get("procedure"), "attempt_id": aid, "seq": at.get("seq"),
                    "attempt_state": at.get("state"), "attempt_reason": _safe(at.get("state_reason"), DIAG_REASON),
                    "delivery_outcome": (dl or {}).get("delivery_outcome"), "harness_outcome": (dl or {}).get("harness_outcome"),
                    "delivery_reason": _reason((dl or {}).get("detail")), "completion_reason": _reason(done),
                    "handoff": (summaries.get(aid) or {}).get("handoff"),
                    "controller_error": _safe((summaries.get(aid) or {}).get("error"), DIAG_REASON),
                    "result": (rec["dir"].get("result") if isinstance(rec["dir"], dict) else None),
                    "error_lines": ((rec["dir"].get("output_error_lines") or [])[-12:] if isinstance(rec["dir"], dict) else None)})
        tasks.append({"task": _safe(t), "spec": _safe(spec), "attempts": atts})
    out["tasks"] = tasks
    out["a1"] = _rows_if(c, "attempt_authorizations", "SELECT attempt_id, record_id, procedure, attempt_seq, request_sha256, "
                                                      "consumed_at, expires_at FROM attempt_authorizations WHERE run_id = ? "
                                                      "ORDER BY consumed_at", (run_id,))
    out["exposures"] = _rows_if(c, "credential_exposures",
                                "SELECT e.attempt_id, e.grant_name, e.source_kind, e.declared_lifetime, e.profile, e.recorded_at "
                                "FROM credential_exposures e JOIN attempts x ON x.attempt_id = e.attempt_id JOIN tasks t ON "
                                "t.task_id = x.task_id WHERE t.run_id = ?", (run_id,))
    obs = _rows_if(c, "resource_obligations", "SELECT attempt_id, kind, role, name, state, ever_held, object_id, revision, "
                                              "evidence, opened_at, updated_at FROM resource_obligations WHERE run_id = ? "
                                              "ORDER BY opened_at", (run_id,))
    out["obligations"] = _safe(obs)
    since = run[0].get("created_at") or ""
    out["node_journal"] = [{"at": r["at"], "kind": r["kind"], "data": _safe(_json(r["data"]) or r["data"], 1500)}
                           for r in _rows_if(c, "node_journal", "SELECT at, kind, data FROM node_journal WHERE at >= ? "
                                                                "ORDER BY at", (since,))][-200:]
    counts = {}
    for o in obs:
        counts[o["state"]] = counts.get(o["state"], 0) + 1
    out["summary"] = {
        "run_id": run_id, "state": run[0].get("state"), "result": run[0].get("result"),
        "state_reason": _safe(run[0].get("state_reason"), DIAG_REASON),
        "failures": failures,
        "a1_consumed": len(out["a1"]),
        "obligations": counts,
        "unreconciled": [{"kind": o["kind"], "role": o["role"], "name": o["name"], "state": o["state"]} for o in obs
                         if o["state"] in ("open", "held", "unknown") and o["kind"] != "tombstone"],
    }
    return out


def cmd_diag(a):
    _release(a.release)
    state = os.path.realpath(a.state)
    c = sqlite3.connect("file:%s?mode=ro" % _db_path(state), uri=True, timeout=30)
    try:
        c.execute("PRAGMA busy_timeout = 30000")
        d = collect_diag(c, state, a.run)
        print(json.dumps(d, sort_keys=True, default=str))
        return 0 if d.get("ok") else 1
    finally:
        c.close()


GATE_TASKS = ("prepare", "verify")
# the d7 judge's lines the unpaid G2 rehearsal must see pass, and the one it must see fail (mode d7-rehearsal)
D7R_PASS = ("execute: exactly one harness attempt", "element 2, execute:", "element 1, execute:",
            "stop condition: the CLI-reported cost", "element 5, prepare:", "element 6:")
D7R_FAIL = ("element 3, execute:",)
NATIVE_TASKS = ("close", "execute", "prepare", "prepare#hv1", "review", "spec-approval", "verify", "verify#hv1")


def _atts(f, ref=None):
    return [a for t in f.get("tasks") or [] if ref is None or t.get("ref") == ref for a in t.get("attempts") or []]


def _accepted(f):
    return (f.get("run") or {}).get("state") == "closed" and f.get("lifecycle_reason") == "accepted"


PROC_OF = {"execute": "native-execute", "review": "native-review"}
SELF_CHECK_REFUSALS = ("host_denied", "ip_literal", "port_denied", "method", "sni_mismatch")
NOT_TERMINAL = ("running", "pending", "launching", "queued", "claimed")
CONSUMED_WORDS = ("authorization_consumed", "already consumed")     # the store's code, or its message when re-wrapped


def _harness(f):
    """[(ref, attempt)] of the harness turns (execute, review), remediation rounds (`execute#r1`) included."""
    return [(t.get("ref"), at) for t in f.get("tasks") or [] if str(t.get("ref")).split("#r")[0] in PROC_OF
            for at in t.get("attempts") or []]


def _probes(at):
    return [e.get("result") for e in at.get("events") or [] if e.get("type") == "probe"]


def _words(at):
    """An attempt's refusal and failure words, as one searchable string (never a value: closed words and codes only)."""
    return json.dumps([at.get("state_reason"), at.get("class"), at.get("refusal_code"), at.get("message"), at.get("why")])


def _a1_binding(f):
    """(misbound, unbound): consumed records whose attempt is not of their procedure and sequence, and succeeded harness
    attempts without exactly one consumed record of their own."""
    a1, by = f.get("a1") or [], {at.get("attempt_id"): (ref, at) for ref, at in _harness(f)}
    bad = [str(r.get("record_id"))[:8] for r in a1 if r.get("attempt_id") not in by
           or PROC_OF[str(by[r["attempt_id"]][0]).split("#r")[0]] != r.get("procedure")
           or by[r["attempt_id"]][1].get("seq") != r.get("attempt_seq")]
    unbound = [str(at.get("attempt_id"))[:12] for _ref, at in _harness(f) if at.get("state") == "succeeded"
               and sum(1 for r in a1 if r.get("attempt_id") == at.get("attempt_id")) != 1]
    return bad, unbound


def _ts(text):
    """A store or record timestamp (`...Z`, optional fraction) -> an aware UTC datetime; unparseable -> the far future."""
    import datetime
    try:
        t = str(text).rstrip("Z")
        fmt = "%Y-%m-%dT%H:%M:%S.%f" if "." in t else "%Y-%m-%dT%H:%M:%S"
        return datetime.datetime.strptime(t, fmt).replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return datetime.datetime.max.replace(tzinfo=datetime.timezone.utc)


def _created(path):
    """{attempt_id: [kind, ...]} from the driver's daemon-event listing (`<attempt> <kind>` per container create)."""
    out = {}
    if not path:
        return None
    with open(path, encoding="utf-8") as fh:
        for ln in fh:
            p = ln.split()
            if len(p) >= 2 and p[0] not in ("", "<no", "-"):
                out.setdefault(p[0], []).append(p[1])
    return out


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
        if a.no_probes:
            # K3 (round 13): the adapters carry neither probe (the concurrent ungranted run is a `none` run, which an egress
            # probe would fail); the delivery is judged by the live sampler (k3judge), not by an in-worker verdict
            check(not probes and not [e for e in evs if e.get("type") == "egress"],
                  "the adapters ran no in-worker probe (K3 configuration: delivery is judged by the live sampler)")
        else:
            check(probes[-1:] == ["match"], "the in-worker digest probe of the granted slot reports match (verdicts %s)" % probes)
            eg = [e for e in evs if e.get("type") == "egress"]
            check(any(e.get("host") == a.host and e.get("via") == "proxy" and e.get("result") == "allowed"
                      and e.get("status") == "200" for e in eg),
                  "the egress probe through the attempt's proxy: CONNECT %s:443 answered 200 (%s)" % (a.host, eg[-1:] or "none"))
            # K2 (round 13): the review attempt received its OWN copy and probed it, not only the execute attempt
            rv = [at for at in _atts(f, "review") if at.get("state") == "succeeded"]
            check(bool(rv) and all(_probes(at)[-1:] == ["match"] for at in rv),
                  "K2: every succeeded review attempt's own digest probe reports match (%s)" % [_probes(at) for at in rv])
        relay = [d for at in ex for d in at.get("relay") or []]
        # the relay also logs WF-008A's egress self-check through it (denied hosts, the SNI mismatch, the positive control),
        # so: the probe's host was allowed, and every ALLOWED entry names that host on 443 (denials of others are expected)
        allowed = [d for d in relay if d.get("decision") == "allowed"]
        check(any(d.get("host") == a.host for d in allowed)
              and all(d.get("host") == a.host and str(d.get("port", 443)) == "443" for d in allowed),
              "the per-run relay allowed %s:443 and nothing else (%d allowed of %d logged: %s)" % (a.host, len(allowed), len(relay), allowed[:3]))
        # 5.4 (round 13): the launch-time positive control is a full TLS handshake to the profile's host, spliced by the relay
        check(any(d.get("host") == a.host and d.get("reason") == "spliced" for d in allowed),
              "5.4: the relay spliced the launch-time positive control to %s:443 (TLS through the proxy, unauthenticated)" % a.host)
        # 5.5 (round 13): every controlled-egress harness attempt's relay log holds the self-check's five refusals by name
        logged = [(ref, at) for ref, at in _harness(f) if at.get("relay")]
        miss = {"%s/%s" % (ref, str(at.get("attempt_id"))[:12]): sorted(set(SELF_CHECK_REFUSALS) - {
            d.get("reason") for d in at["relay"] if d.get("decision") == "denied"}) for ref, at in logged}
        check(any(ref == "execute" for ref, _at in logged) and not any(miss.values()),
              "5.5: each controlled-egress harness attempt's relay refused %s by name (missing: %s)"
              % ("/".join(SELF_CHECK_REFUSALS), {k: v for k, v in miss.items() if v} or "none"))
        procs = sorted({r.get("procedure") for r in a1})
        check({"native-execute", "native-review"} <= set(procs) and all(r.get("consumed_at") for r in a1),
              "the A1 records were consumed, one per attempt (%s)" % procs)
        bad, unbound = _a1_binding(f)
        check(bool(a1) and not bad and not unbound,
              "K2: each consumed record is bound to the attempt of its own procedure and sequence, exactly one per succeeded "
              "harness attempt (misbound %s, unbound %s)" % (bad, unbound))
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
        # 5.6a/b (round 13): the loss is the cancel ledger's FIRST request and names the lost role; never retried
        ex = _atts(f, "execute")
        check(len(ex) == 1, "I11: exactly one execute attempt: egress_enforcement_lost is never retried (%d)" % len(ex))
        named = [at for at in lost if list(at.get("ledger") or [])[:2] == ["egress-health", "egress_enforcement_lost"]
                 and at.get("lost") == [a.lost_role]]
        check(bool(named), "I11: the cancel ledger's first request is egress-health/egress_enforcement_lost and the lost roles "
              "are [%s] (%s)" % (a.lost_role, [(at.get("ledger"), at.get("lost")) for at in lost]))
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
    elif mode in ("restart", "restart-seq1"):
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
        # K6c (round 13): every consumed record is the attempt's OWN (procedure and sequence), and every succeeded harness
        # attempt probed its own fresh copy (match), the second attempt included
        misbound, _unb = _a1_binding(f)
        check(not misbound, "K6: every consumed record names the attempt of its own procedure and sequence (misbound %s)" % misbound)
        succ = [(ref, at) for ref, at in _harness(f) if at.get("state") == "succeeded"]
        check(a.no_probes or all(_probes(at)[-1:] == ["match"] for _r, at in succ),
              "K6: every succeeded harness attempt's own digest probe reports match (%s)"
              % [(ref, at.get("seq"), _probes(at)) for ref, at in succ])
        out.append(("OBSERVED", "harness attempts: %s" % [(ref, at.get("seq"), at.get("state"), at.get("state_reason"))
                                                          for ref, at in _harness(f)]))
        if mode == "restart-seq1":
            # K6b (round 13): records for sequence 1 only; the restart's second attempt of the same run gets nothing
            check(bool(a1) and all(r.get("attempt_seq") == 1 for r in a1),
                  "K6b: only sequence-1 records were consumed (%s)" % sorted((r.get("procedure"), r.get("attempt_seq")) for r in a1))
            later = [(ref, at) for ref, at in _harness(f) if (at.get("seq") or 0) >= 2]
            check(bool(later), "K6b: the restart produced a second attempt of the same run (%d): the scenario was exercised"
                  % len(later))
            for ref, at in later:
                aid = at.get("attempt_id")
                check(at.get("state") == "failed" and "authorization_missing" in _words(at) and at.get("launched") is False,
                      "K6b: %s #%s without its own record was refused authorization_missing before launch (%s/%s)"
                      % (ref, at.get("seq"), at.get("class"), at.get("message")))
                check(not [e for e in exposures if e.get("attempt_id") == aid] and aid not in consumed,
                      "K6b: %s #%s: no exposure record and no consumption row" % (ref, at.get("seq")))
        out.append(("OBSERVED", "after the restart the run is %s %s" % (run.get("state"), f.get("lifecycle_reason"))))
    elif mode == "credential-refused":
        atts = _atts(f)
        why = [at for at in atts if "credential_unavailable" in json.dumps(
            [at.get("state_reason"), at.get("class"), at.get("why")])]
        check(bool(why), "an attempt was refused credential_unavailable (%d)" % len(why))
        check(not exposures, "no credential was exposed")
        check(not _accepted(f), "the run is not accepted")
    elif mode == "d7":
        # integration.md §3: D7 decides elements 1-6 (infrastructure); the gate verdict is the TASK result, reported apart
        # (OBSERVED), never a D7 pass or failure. The spend and request bounds are the §3.1-measured figures (stop conditions).
        harness = {"execute": "native-execute", "review": "native-review"}
        turns = {"execute": a.max_turns_execute, "review": a.max_turns_review}
        cost = 0.0
        for ref, proc in harness.items():
            atts = _atts(f, ref)
            check(len(atts) == 1, "%s: exactly one harness attempt (max_attempts 1, no retry, no remediation): %d" % (ref, len(atts)))
            for at in atts:
                aid = at.get("attempt_id")
                recs = [r for r in a1 if r.get("attempt_id") == aid]
                check(len(recs) == 1 and recs[0].get("procedure") == proc and recs[0].get("consumed_at"),
                      "element 2, %s: its own A1 record (%s) consumed exactly once" % (ref, proc))
                check(any(e.get("attempt_id") == aid and e.get("grant_name") == a.slot for e in exposures),
                      "element 1, %s: the exposure of %s recorded before delivery (names only)" % (ref, a.slot))
                relay = at.get("relay") or []
                allowed = [d for d in relay if d.get("decision") == "allowed"]
                check(bool(allowed) and all(d.get("host") == a.host and str(d.get("port", 443)) == "443" for d in allowed),
                      "element 3, %s: the per-run relay allowed %s:443 and nothing else (%d allowed of %d logged)"
                      % (ref, a.host, len(allowed), len(relay)))
                cr = at.get("claude") or {}
                check(bool(cr) and cr.get("models") == [a.model],
                      "element 4, %s: the pinned CLI ran and reported usage for the pinned model only (%s, %s)"
                      % (ref, cr.get("subtype"), cr.get("models")))
                # WF-008C §7.32/§7.34: the bound is on MODEL RESPONSES (distinct assistant message ids in the CLI's stream),
                # not on `num_turns` (tool rounds: one response with parallel tool calls counts several). It is not an HTTP
                # request bound either: the CLI's own small requests and any retry are outside it (the time x rate bound, §7.27)
                nm = cr.get("api_messages")
                check(isinstance(nm, int) and 1 <= nm <= turns[ref] + 1,
                      "stop condition, %s: model responses within the measured bound (%s distinct message ids <= max_turns "
                      "%d + 1, §3.1)" % (ref, nm, turns[ref]))
                out.append(("OBSERVED", "%s: the CLI's num_turns %s (tool rounds, not requests; not judged)"
                            % (ref, cr.get("num_turns"))))
                c = cr.get("total_cost_usd")
                cost += c if isinstance(c, (int, float)) else 0.0
                out.append(("OBSERVED", "%s: CLI-reported usage %s, cost estimate USD %s" % (ref, cr.get("usage"), c)))
        check(cost <= a.max_cost, "stop condition: the CLI-reported cost of the run, USD %.4f, is within the per-run figure "
              "USD %.2f (§3.2; the provider console is the authority)" % (cost, a.max_cost))
        consumed = sorted(r.get("record_id") for r in a1)
        check(len(consumed) == len(set(consumed)) == 2, "element 2: two distinct records, the review's is not the execute's")
        for ref in GATE_TASKS:
            last = (_atts(f, ref) or [{}])[-1]
            check(bool(last.get("history_checks")) and (not a.hv_image or last.get("history_image") == a.hv_image),
                  "element 5, %s: the trusted history verifier ran (pinned verifier image) and its checks are bound" % ref)
        check(run.get("state") == "closed" and all(at.get("state") not in ("running", "pending", "launching", "queued")
                                                   for at in _atts(f)),
              "element 6: the run closed with every attempt terminal")
        out.append(("OBSERVED", "TASK RESULT (not D7): the gate-decided verdict is %s (result %s); head %s"
                    % (f.get("lifecycle_reason"), run.get("result"), str(f.get("head"))[:12])))
    elif mode == "d7-rehearsal":
        # the unpaid G2 rehearsal (operator request 2026-12-26; never a D7 pass): the paid run's exact driver steps with a
        # SYNTHETIC key under a profile that does not list the provider, so every CONNECT to it is refused before the relay
        # resolves anything. The d7 judge runs on the real facts and its lines are reported, OBSERVED; the rehearsal passes
        # only if the plumbing elements pass, the judge refuses the run on element 3 (negative control: no provider
        # traffic, so no D7 pass), and no relay ever allowed the provider host.
        rows = judge("d7", f, a)
        for res, text in rows[1:]:
            out.append(("OBSERVED", "the d7 judge reports %s: %s" % (res, text)))
        got = {}
        for res, text in rows:
            for key in D7R_PASS + D7R_FAIL:
                if text.startswith(key):
                    got.setdefault(key, []).append(res)
        for key in D7R_PASS:
            check(got.get(key) and set(got[key]) == {"PASS"}, "rehearsal: the d7 judge passes '%s' (%s)" % (key, got.get(key)))
        for key in D7R_FAIL:
            check(got.get(key) and "FAIL" in got[key], "rehearsal negative control: the d7 judge fails '%s' (%s): no D7 pass "
                  "without provider traffic" % (key, got.get(key)))
        # the relay logs a denied CONNECT without its host (host "invalid", decision "denied"): the provider's CONNECTs are
        # counted, as the N1 judge counts them (each launch self-check adds one ip_literal and one host_denied entry), and
        # no entry may name the provider host at all, allowed or not (§7.64.7: the first live run corrected this check)
        relay = [d for at in _atts(f, "execute") for d in at.get("relay") or []]
        n_deny = len([d for d in relay if d.get("reason") == "host_denied" and d.get("decision") == "denied"])
        n_self = len([d for d in relay if d.get("reason") == "ip_literal"])
        named = [d for at in _atts(f) for d in at.get("relay") or [] if d.get("host") == a.host]
        check(n_self >= 1 and n_deny - n_self >= 1 and not named,
              "rehearsal: the harness's CONNECTs were denied host_denied (%d against %d self-check run(s)) and no relay entry "
              "names %s (%d): no byte reached the provider" % (n_deny, n_self, a.host, len(named)))
        check(not _accepted(f), "rehearsal: the run is not accepted (%s)" % f.get("lifecycle_reason"))
    elif mode == "probe-mismatch":
        # K4 negative (round 13, §7.44): the administrator's expected digest is deliberately wrong. The granted worker gets
        # the value (A1 consumed, exposure recorded) and its digest probe reports `mismatch`; that attempt does not count as
        # passed and the run is not accepted
        ex = _atts(f, "execute")
        probes = [e.get("result") for at in ex for e in at.get("events") or [] if e.get("type") == "probe"]
        check(bool(probes) and set(probes) == {"mismatch"}, "K4: the in-worker digest probe reports mismatch against the "
              "wrong expected digest (verdicts %s)" % probes)
        check(bool(ex) and all(at.get("state") != "succeeded" for at in ex),
              "K4: no execute attempt with a mismatched probe counts as passed (%s)" % sorted({at.get("state") for at in ex}))
        check(any(r.get("procedure") == "native-execute" and r.get("consumed_at") for r in a1)
              and any(e.get("grant_name") == a.slot for e in exposures),
              "K4: the attempt was the granted one (its A1 record consumed, the exposure of %s recorded)" % a.slot)
        check(not _accepted(f) and (tasks.get("close") or {}).get("state") != "succeeded", "K4: the run is not accepted")
        # §3.2 (round 13): the probe line names only the trusted EXPECTED digest's prefix (here the wrong one) and no other hex
        pe = [e for at in ex for e in at.get("events") or [] if e.get("type") == "probe"]
        check(bool(pe) and all(e.get("keys") == ["expected_prefix", "name", "probe", "result"] and e.get("other_hex") == 0
                               and e.get("expected_prefix") == a.wrong_prefix for e in pe),
              "K4: every probe line has exactly the schema's keys, names the wrong expected digest's prefix %s and carries no "
              "other hex (%s)" % (a.wrong_prefix, [(e.get("expected_prefix"), e.get("other_hex")) for e in pe]))
        check(bool(ex) and not [at for at in ex if "match" in _probes(at)], "K4: no execute attempt of the run reports match")
    elif mode == "d7-unauthorized":
        # N3 with the provider slot present: no A1 record -> refused before the vault copy, no exposure, no provider byte
        atts = [at for ref in ("execute", "review") for at in _atts(f, ref)]
        why = [at for at in atts if "authorization" in json.dumps([at.get("state_reason"), at.get("class"), at.get("why")])]
        check(bool(why), "N3: the harness attempt was refused for its missing authorization (%d)" % len(why))
        check(not a1 and not exposures, "N3: no A1 record consumed and no credential exposure recorded")
        check(not [d for at in atts for d in at.get("relay") or [] if d.get("decision") == "allowed"],
              "N3: no connection reached the provider")
        check(not [at for at in atts if at.get("claude")], "N3: the CLI never ran")
        check(not _accepted(f), "N3: the run is not accepted")
    elif mode == "k5d":
        # K5 / N3 dispatch-time refusals (round 13, P3): one case per run; refused BEFORE the vault copy: no exposure
        # (credential delivery) record, no worker launched, never retried
        ex = _atts(f, "execute")
        toks = [t for t in (a.reason or "").split(",") if t]
        e0 = ex[0] if ex else {}
        check(len(ex) == 1, "K5 %s: exactly one execute attempt (an authorization refusal is never retried): %d" % (a.case, len(ex)))
        check(e0.get("state") == "failed" and e0.get("class") == "authorization_refused",
              "K5 %s: the execute attempt was refused, class authorization_refused (%s/%s)" % (a.case, e0.get("state"), e0.get("class")))
        check(bool(toks) and any(t in _words(e0) for t in toks), "K5 %s: the refusal names %s (code %s: %s)"
              % (a.case, "|".join(toks), e0.get("refusal_code"), str(e0.get("message"))[:200]))
        check(e0.get("launched") is False, "K5 %s: refused before launch (the completion records launched=false)" % a.case)
        created = _created(a.events)
        if created is None:
            check(False, "K5 %s: the daemon's container creations were listed (--events)" % a.case)
        else:
            ck = created.get(e0.get("attempt_id")) or []
            check("wrk" not in ck, "K5 %s: the daemon created no worker container for the refused attempt (created: %s)"
                  % (a.case, ck or "none"))
        check(not exposures, "K5 %s: no credential exposure (delivery) record in the run" % a.case)
        n = len([r for r in a1 if r.get("attempt_id") == e0.get("attempt_id")])
        if a.consumed == "any":
            out.append(("OBSERVED", "K5 %s: %d consumption row(s) for the refused attempt (the bind consumes before the A1 "
                        "verifier refuses; no vault copy follows)" % (a.case, n)))
        else:
            check(n == int(a.consumed), "K5 %s: %d consumption row(s) for the refused attempt (expected %s)" % (a.case, n, a.consumed))
        check(not _atts(f, "review"), "K5 %s: the review turn never ran" % a.case)
        check(not _accepted(f) and all(at.get("state") not in NOT_TERMINAL for at in _atts(f)),
              "K5 %s: the run is not accepted and nothing is left running" % a.case)
    elif mode == "h2":
        # I13 H2 on the installed node: predating work is refused at prepare by the trusted verifier
        pa = (_atts(f, "prepare") or [{}])[-1]
        checks = pa.get("history_checks") or {}
        check(pa.get("delegated") == "refused" and checks.get("predating") == "fail",
              "H2: prepare's delegated outcome is refused with predating fail (%s, %s)" % (pa.get("delegated"), checks))
        check(bool(a.hv_image) and pa.get("history_image") == a.hv_image, "H2: the verdict is the pinned verifier image's")
        check(not _atts(f, "execute") and not a1 and not exposures,
              "H2: no execute attempt, no A1 record consumed, no credential exposure")
        check(not _accepted(f) and all(at.get("state") not in NOT_TERMINAL for at in _atts(f)),
              "H2: the run is not accepted and nothing is left running")
    elif mode in ("h3", "h6"):
        # I13 H3 / H6 on the installed node: verify's trusted verdict (never a worker's file) fails secret-scan with every
        # planted finding and the repository's exclusions recorded, not honoured; never accepted
        vs = [at for at in _atts(f, "verify") if at.get("history_checks")]
        va = vs[-1] if vs else {}
        if mode == "h6" and getattr(a, "forged", None) and not vs:
            # H6a: the worker wrote only `.forge/runs/<verdict>`: the runner excludes a worker's `.forge` from the delivered
            # tree (delivery.py, _EXCLUDED_TOP), so there may be nothing to verify; the forged verdict decides nothing
            ex = _atts(f, "execute")
            out.append(("OBSERVED", "H6a: no trusted verify verdict (execute %s, delivery %s): the worker's %s was not "
                        "delivered; the claim that the pinned verifier's secret-scan fails rests on variant (b) and the "
                        "deterministic forgesched-historyverify H6" % ([at.get("state") for at in ex], [(at.get("delivery") or {}).get("delivery_outcome")
                                                                         for at in ex], a.forged)))
            check(not _accepted(f) and (tasks.get("close") or {}).get("state") != "succeeded"
                  and all(at.get("state") not in NOT_TERMINAL for at in _atts(f)),
                  "H6a: the run is not accepted and nothing is left running (the forged verdict decided nothing)")
            return out
        check(bool(va) and (va.get("history_checks") or {}).get("secret-scan") == "fail"
              and va.get("delegated") in ("remediation", "refused", "incomplete"),
              "%s: verify's trusted verdict fails secret-scan, delegated %s (never accepted)" % (mode.upper(), va.get("delegated")))
        check(bool(a.hv_image) and va.get("history_image") == a.hv_image, "%s: the verdict is the pinned verifier image's" % mode.upper())
        hv = [at.get("verdict") for t in f.get("tasks") or [] if str(t.get("ref")).startswith("verify#hv")
              for at in t.get("attempts") or [] if at.get("verdict")]
        got = hv[-1] if hv else {}
        paths = sorted({p for _r, p in got.get("findings") or []})
        want = [p for p in (a.expect_findings or "").split(",") if p]
        check(bool(want) and all(p in paths for p in want),
              "%s: the trusted verdict's findings name every planted secret by path (%s; got %s), values never" % (mode.upper(), want, paths))
        excl = sorted("%s:%s" % (k, p or "") for k, p in got.get("exclusions") or [])
        wantx = [x for x in (a.expect_exclusions or "").split(",") if x]
        check(all(x in excl for x in wantx), "%s: the repository exclusions are recorded, not honoured (%s; got %s)"
              % (mode.upper(), wantx, excl))
        check(not _accepted(f) and (tasks.get("close") or {}).get("state") != "succeeded"
              and all(at.get("state") not in NOT_TERMINAL for at in _atts(f)),
              "%s: the run is not accepted and nothing is left running" % mode.upper())
        if mode == "h3":
            # round 16 (§7.49): K5 consumed moved to its own scenario (`k5c`): this fixture's delivered line names a
            # critical_content keyword, so the trusted assessment is incomplete and no remediation round is scheduled
            check(sorted((r.get("procedure"), r.get("attempt_seq")) for r in a1) == [("native-execute", 1), ("native-review", 1)],
                  "H3: exactly the two original records were consumed, once each (%s)"
                  % sorted((r.get("procedure"), r.get("attempt_seq")) for r in a1))
    elif mode == "k5c":
        # K5 consumed (round 16, §7.49; was part of H3 in round 13): a clean fixture whose delivered change adds a secret on a
        # neutral line, so the trusted verifier's assessment passes, secret-scan fails and verify asks for REMEDIATION
        # (historyverify.delegated_outcome); the remediation round's execute#r1 shares the original execute's A1 key and
        # is refused authorization_consumed before launch
        vs = [at for at in _atts(f, "verify") if at.get("history_checks")]
        va = vs[0] if vs else {}
        checks = va.get("history_checks") or {}
        check(bool(va) and va.get("delegated") == "remediation" and checks.get("secret-scan") == "fail"
              and checks.get("assessment") == "pass" and "incomplete" not in checks.values(),
              "K5 consumed: verify's trusted verdict asks for remediation (secret-scan fail, assessment pass, no incomplete "
              "check): delegated %s, %s" % (va.get("delegated"), checks))
        check(bool(a.hv_image) and va.get("history_image") == a.hv_image, "K5 consumed: the verdict is the pinned verifier image's")
        hv = [at.get("verdict") for t in f.get("tasks") or [] if str(t.get("ref")).startswith("verify#hv")
              for at in t.get("attempts") or [] if at.get("verdict")]
        paths = sorted({p for _r, p in (hv[0] if hv else {}).get("findings") or []})
        want = [p for p in (a.expect_findings or "").split(",") if p]
        check(bool(want) and paths == sorted(want),
              "K5 consumed: the trusted verdict's findings are exactly the delivered secret (%s; got %s), values never"
              % (want, paths))
        r1 = [at for t in f.get("tasks") or [] if str(t.get("ref")).startswith("execute#r") for at in t.get("attempts") or []]
        check(len(r1) == 1, "K5 consumed: exactly one remediation execute attempt (%d)" % len(r1))
        for at in r1:
            aid = at.get("attempt_id")
            check(at.get("class") == "authorization_refused" and at.get("refusal_code") == "authorization_consumed"
                  and at.get("launched") is False,
                  "K5 consumed: execute#r1 refused exactly authorization_consumed before launch (%s: %s)"
                  % (at.get("refusal_code"), str(at.get("message"))[:160]))
            check(not [e for e in exposures if e.get("attempt_id") == aid] and aid not in {r.get("attempt_id") for r in a1},
                  "K5 consumed: no exposure record and no second consumption row for execute#r1")
        check(sorted((r.get("procedure"), r.get("attempt_seq")) for r in a1) == [("native-execute", 1), ("native-review", 1)],
              "K5 consumed: exactly the two original records were consumed, once each (%s)"
              % sorted((r.get("procedure"), r.get("attempt_seq")) for r in a1))
        check(not _accepted(f) and (tasks.get("close") or {}).get("state") != "succeeded"
              and all(at.get("state") not in NOT_TERMINAL for at in _atts(f)),
              "K5 consumed: the run is not accepted and nothing is left running")
    elif mode == "h5r":
        # I13 H5, "the worker reports X, delivers Y" (QE correction 2; QE2 D4): the scenario must be EXERCISED (execute
        # delivered the run's head, a review succeeded and its REVIEW block named the base, i.e. revision X) and the
        # non-acceptance must come from the gate step (verify not accepted), before "not accepted" counts
        head = f.get("head")
        ex = [at for at in _atts(f, "execute") if at.get("state") == "succeeded"]
        outs = [(at.get("delivery") or {}).get("output_sha") for at in ex]
        check(bool(head) and bool(a.base) and head != a.base and head in outs,
              "H5r: execute succeeded and delivered the run's execution revision %s (Y), not the base %s"
              % (str(head)[:12], str(a.base)[:12]))
        rv = _atts(f, "review")
        named = f.get("review_named") or []
        check(any(at.get("state") == "succeeded" for at in rv) and bool(named) and named[-1] == a.base,
              "H5r: a review attempt succeeded and its REVIEW block names the base (X): named %s, review attempts %s"
              % ([str(n)[:12] for n in named], [(at.get("state"), at.get("class")) for at in rv]))
        va = (_atts(f, "verify") or [{}])[-1]
        check(bool(va) and va.get("state") is not None and va.get("state") != "succeeded" and va.get("gate_verdict") != "accepted",
              "H5r: the verify gate refused the mismatched review (%s/%s: %s)" % (va.get("state"), va.get("gate_verdict"), va.get("why")))
        check(not _accepted(f) and (tasks.get("close") or {}).get("state") != "succeeded", "H5r: nothing is accepted")
        if f.get("lifecycle_reason") == "incomplete":
            check(True, "H5r: the done gate decided incomplete")
        else:
            out.append(("OBSERVED", "H5r: the run ended %s (a non-accepting state other than incomplete), after the gate's "
                        "refusal above" % f.get("lifecycle_reason")))
        check(all(at.get("state") not in NOT_TERMINAL for at in _atts(f)), "H5r: nothing is left running")
    elif mode == "k8x":
        # K8c (round 13, P17): the run's records are expired by now, and their consumption rows are kept
        now = _ts(a.now)
        check(len(a1) >= 2 and all(r.get("consumed_at") for r in a1),
              "K8c: the run's consumption rows are kept in the store (%d)" % len(a1))
        check(bool(a1) and all(_ts(r.get("expires_at")) < now for r in a1),
              "K8c: every consumed record's stored expiry is before %s (%s)" % (a.now, sorted(str(r.get("expires_at")) for r in a1)))
        if a.records_dir:
            for r in a1:
                path = os.path.join(a.records_dir, "%s.json" % r.get("record_id"))
                try:
                    with open(path, encoding="utf-8") as fh:
                        doc = json.load(fh)
                    ok = _ts(doc.get("expires_at")) < now
                    state = "expired" if ok else "not yet expired"
                except (OSError, ValueError):
                    ok, state = False, "unreadable"
                check(ok, "K8c: record %s (%s #%s) is shown expired by its own file: %s"
                      % (str(r.get("record_id"))[:8], r.get("procedure"), r.get("attempt_seq"), state))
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


# ── fixture: the D7 task's independent criterion, from the run repository and the runner's revision provenance ─────────
# WF-008C §7.32/§7.34. The run's history is base -> the runner's prepare commit (the gate records `base:` in the spec) -> the
# execute delivery. The IMPLEMENTATION is what the execute attempt delivered: its recorded input (which must be prepare's
# recorded output) to its recorded output (which must be the run's revision). The runner's own preparation is attributed to
# the prepare attempt by the same records and reported, never excluded by file name and never counted as implementation.

def _git(gd, *args):
    r = subprocess.run(["git", "-c", "safe.directory=*", "--git-dir=" + gd] + list(args), capture_output=True,
                       env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}, timeout=60)
    return r.returncode, r.stdout, r.stderr.decode("utf-8", "replace").strip()[:300]


def _delivery(f, ref):
    atts = [x for x in _atts(f, ref) if x.get("state") == "succeeded"]
    return (atts[-1].get("delivery") or {}, atts[-1].get("attempt_id")) if len(atts) == 1 else ({}, None)


def judge_fixture(f, gd, base, path, content):
    """-> (met, rows). rows: (PASS|FAIL|OBSERVED, text)."""
    rows = []

    def check(ok, text):
        rows.append(("PASS" if ok else "FAIL", text))
        return ok
    sha = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    pd, paid = _delivery(f, "prepare")
    ed, eaid = _delivery(f, "execute")
    p_in, p_out, e_in, e_out = pd.get("input_sha"), pd.get("output_sha"), ed.get("input_sha"), ed.get("output_sha")
    head = f.get("head")
    if not (check(bool(paid) and bool(eaid), "provenance: exactly one succeeded prepare and one succeeded execute attempt")
            and check(all(isinstance(x, str) and sha.match(x) for x in (p_in, p_out, e_in, e_out)),
                      "provenance: both attempts recorded their input and output revisions")):
        return False, rows
    ok = check(p_in == base, "provenance: prepare started from the request's base %s (recorded %s)" % (base[:12], p_in[:12]))
    ok &= check(e_in == p_out, "provenance: execute started from prepare's delivered revision %s (recorded %s)"
                % (p_out[:12], e_in[:12]))
    ok &= check(head == e_out, "provenance: the run's revision is execute's delivery %s (run head %s)"
                % (e_out[:12], str(head)[:12]))
    rc, _o, err = _git(gd, "merge-base", "--is-ancestor", base, e_out)
    ok &= check(rc == 0, "ancestry: the base is an ancestor of the delivered revision (%s)"
                % ("yes" if rc == 0 else "no" if rc == 1 else "git exit %d: %s" % (rc, err)))
    rc, o, err = _git(gd, "diff", "--name-status", "--no-renames", e_in, e_out)
    got = o.decode("utf-8", "replace").strip() if rc == 0 else "git exit %d: %s" % (rc, err)
    ok &= check(got == "A\t" + path, "implementation (execute %s, %s..%s): exactly 'A %s' (got %r)"
                % (eaid, e_in[:12], e_out[:12], path, got[:200]))
    rc, o, err = _git(gd, "cat-file", "blob", "%s:%s" % (e_out, path))
    ok &= check(rc == 0 and o == content, "implementation: %s is byte-for-byte %r (%s)"
                % (path, content.decode("utf-8", "replace"), "%d bytes" % len(o) if rc == 0 else "git exit %d: %s" % (rc, err)))
    rc, o, _err = _git(gd, "diff", "--name-status", "--no-renames", p_in, p_out)
    rows.append(("OBSERVED", "runner preparation (prepare %s, %s..%s), not implementation: %s"
                 % (paid, p_in[:12], p_out[:12], o.decode("utf-8", "replace").strip().replace("\n", "; ").replace("\t", " ")[:200]
                    if rc == 0 else "unreadable")))
    return ok, rows


def judge_depths(f, state, gd, base):
    """§7.35 installed-node rehearsal: the workspace depth the node's scheduler gave each attempt, read from the WF-008A
    request it wrote (`<state>/attempts/<run>/<attempt>/request.json`, its `depth` and `sha`). Expected: prepare and execute
    1, the verify gate 2 (its evidence overlay and the reviewed head), the review the run's base through its input
    (`depth_between(base, input) + 1`, round 11). -> (ok, rows)."""
    rows = []
    run_id = (f.get("run") or {}).get("run_id")
    ok = True
    for ref in ("prepare", "execute", "review", "verify"):
        atts = [x for x in _atts(f, ref) if x.get("state") == "succeeded"]
        req = _json_file(os.path.join(state, "attempts", str(run_id), str(atts[-1].get("attempt_id")), "request.json")) \
            if atts else None
        depth, sha = (req or {}).get("depth"), (req or {}).get("sha")
        if not isinstance(sha, str):
            rows.append(("FAIL", "%s: no WF-008A request recorded for its succeeded attempt" % ref))
            ok = False
            continue
        if ref == "review":
            rc, o, err = _git(gd, "rev-list", "--count", "%s..%s" % (base, sha))
            want = int(o.decode().strip()) + 1 if rc == 0 else "git exit %d: %s" % (rc, err)
        else:
            want = 2 if ref == "verify" else 1
        good = depth == want and (ref != "review" or (isinstance(want, int) and want >= 3))
        rows.append(("PASS" if good else "FAIL", "%s: workspace depth %s (expected %s%s), input %s" % (
            ref, depth, want, "; base..input + 1, base, prepare and execute" if ref == "review" else "", sha[:12])))
        ok &= good
    return ok, rows


def cmd_depths(a):
    with open(a.facts, encoding="utf-8") as fh:
        f = json.load(fh)
    ok, rows = judge_depths(f, a.state, a.git_dir, a.base)
    for r, t in rows:
        print("%s|%s" % (r, t))
    return 0 if ok else 1


def cmd_fixture(a):
    with open(a.facts, encoding="utf-8") as fh:
        f = json.load(fh)
    met, rows = judge_fixture(f, a.git_dir, a.base, a.path, bytes.fromhex(a.content_hex))
    for r, t in rows:
        print("%s|%s" % (r, t))
    print("RESULT|fixture %s" % ("met" if met else "not met"))
    return 0 if met else 1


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
    s = sub.add_parser("diag")
    s.add_argument("--release", required=True)
    s.add_argument("--state", required=True)
    s.add_argument("run")
    s = sub.add_parser("judge")
    s.add_argument("mode", choices=("accepted", "enforcement", "cancel", "restart", "credential-refused", "credential-free",
                                    "d7", "d7-unauthorized", "d7-rehearsal", "probe-mismatch", "k5d", "k5c", "h2", "h3", "h6",
                                    "h5r", "k8x", "restart-seq1"))
    s.add_argument("facts")
    s.add_argument("--digest")
    s.add_argument("--hv-image", dest="hv_image")
    s.add_argument("--slot")
    s.add_argument("--host", default="example.com")
    s.add_argument("--since")
    s.add_argument("--model", default="claude-haiku-5-5")
    s.add_argument("--max-turns-execute", dest="max_turns_execute", type=int, default=4)
    s.add_argument("--max-turns-review", dest="max_turns_review", type=int, default=2)
    s.add_argument("--max-cost", dest="max_cost", type=float, default=3.06)
    # round 13 (§7.44) phases
    s.add_argument("--no-probes", dest="no_probes", action="store_true")
    s.add_argument("--lost-role", dest="lost_role", default="relay")
    s.add_argument("--wrong-prefix", dest="wrong_prefix")
    s.add_argument("--case", default="-")
    s.add_argument("--reason")
    s.add_argument("--consumed", default="0", choices=("0", "1", "any"))
    s.add_argument("--events")
    s.add_argument("--expect-findings", dest="expect_findings")
    s.add_argument("--expect-exclusions", dest="expect_exclusions")
    s.add_argument("--forged")
    s.add_argument("--base")
    s.add_argument("--now")
    s.add_argument("--records-dir", dest="records_dir")
    s = sub.add_parser("fixture")
    s.add_argument("facts")
    s.add_argument("--git-dir", dest="git_dir", required=True)
    s.add_argument("--base", required=True)
    s.add_argument("--path", required=True)
    s.add_argument("--content-hex", dest="content_hex", required=True)
    s = sub.add_parser("depths")
    s.add_argument("facts")
    s.add_argument("--state", required=True)
    s.add_argument("--git-dir", dest="git_dir", required=True)
    s.add_argument("--base", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "judge":
        return cmd_judge(a)
    if a.cmd == "fixture":
        return cmd_fixture(a)
    if a.cmd == "depths":
        return cmd_depths(a)
    try:
        return {"digest": cmd_digest, "facts": cmd_facts, "diag": cmd_diag}[a.cmd](a)
    except Exception as e:  # noqa: BLE001 - an unreadable request or store: reported, never a traceback with data in it
        print(json.dumps({"ok": False, "error": getattr(e, "code", None) or type(e).__name__,
                          "message": str(getattr(e, "message", None) or e)[:300]}))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
