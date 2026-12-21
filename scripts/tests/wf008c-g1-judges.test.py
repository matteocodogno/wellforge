#!/usr/bin/env python3
"""The round-13 G1 judges of part A judge what they claim (WF-008C §7.44, TRACEABILITY.md P3-P8, P15, P17, P20, P22):
`wf008c-node-run.py judge` modes k5d, h2, h3, h6 (H6a included), h5r, k8x and restart-seq1, the restart judge's
seq-1 binding, and the facts reducers they read (`_verdict_summary`, `_created`). Also a static check of the phase
file `specs/20261211-controlled-egress/g1/g1-phases-a.sh`: every phase function has its preconditions, its skip,
restores what it changes and ends with its mark; and the driver no longer carries its own `k3)` / `k4n)` branches.

Deterministic: hand-built facts documents in, verdict lines out. Every mode has a passing fixture and, for each check
that guards the claim, a NEGATIVE control (one field changed) that must produce a FAIL line.
Run: python3 scripts/tests/wf008c-g1-judges.test.py
"""
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
G1 = os.path.join(ROOT, "specs", "20261211-controlled-egress", "g1")
FAILS = []
D = "d" * 64
HV = "sha256:" + "e" * 64


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


nr = load("noderun", "wf008c-node-run.py")


def check(desc, ok):
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        FAILS.append(desc)


ARGS = dict(digest=D, hv_image=HV, slot="WF008C_SYNTHETIC", host="example.com", since=None, no_probes=False,
            lost_role="relay", wrong_prefix=None, case="-", reason=None, consumed="0", events=None, expect_findings=None,
            expect_exclusions=None, forged=None, base=None, now=None, records_dir=None, model="m", max_turns_execute=4,
            max_turns_review=2, max_cost=3.0)


def verdicts(mode, f, **kw):
    return nr.judge(mode, f, types.SimpleNamespace(**dict(ARGS, **kw)))


def fails(vs):
    return [t for r, t in vs if r not in ("PASS", "OBSERVED")]


def att(aid, state="succeeded", **kw):
    return dict({"attempt_id": aid, "state": state, "seq": 1}, **kw)


def task(ref, state, *atts):
    return {"ref": ref, "state": state, "attempts": list(atts)}


def doc(tasks, reason="incomplete", a1=(), exposures=(), **kw):
    return dict({"ok": True, "request": {"request_sha256": D}, "run": {"run_id": "r", "state": "closed"},
                 "lifecycle_reason": reason, "tasks": tasks, "a1": list(a1), "exposures": list(exposures)}, **kw)


def clone(o):
    return json.loads(json.dumps(o))


def passes_and_negatives(label, mode, fixture, negatives, **kw):
    vs = verdicts(mode, fixture, **kw)
    check("%s: the passing fixture has no FAIL (%s)" % (label, fails(vs)), not fails(vs) and any(r == "PASS" for r, _ in vs))
    for desc, mutate, extra in negatives:
        m = clone(fixture)
        mutate(m)
        args = dict(kw, **(extra or {}))
        check("NEGATIVE %s: %s fails" % (label, desc), bool(fails(verdicts(mode, m, **args))))


# ── K5d ───────────────────────────────────────────────────────────────────────────────────────────────────────────────
def k5d(tmp):
    events = os.path.join(tmp, "events.txt")
    with open(events, "w") as f:
        f.write("p chk\np-hv wrk\n<no value> egr\n")
    ref = att("e1", "failed", **{"class": "authorization_refused", "refusal_code": "authorization_refused",
                                 "message": "no usable attempt authorization: authorization_missing", "launched": False})
    base = doc([task("prepare", "succeeded", att("p")), task("execute", "failed", ref), task("close", "skipped")],
               reason="failed")
    neg = [
        ("another class (a harness failure, not an authorization refusal)",
         lambda m: m["tasks"][1]["attempts"][0].update({"class": "harness_failed"}), None),
        ("a refusal that does not name the case's reason",
         lambda m: m["tasks"][1]["attempts"][0].update(message="no usable attempt authorization: authorization_ambiguous"), None),
        ("a refusal recorded after launch", lambda m: m["tasks"][1]["attempts"][0].update(launched=True), None),
        ("a credential exposure in the run", lambda m: m.update(exposures=[{"attempt_id": "e1", "grant_name": "X"}]), None),
        ("a consumption row when none is expected", lambda m: m.update(a1=[{"attempt_id": "e1", "record_id": "r"}]), None),
        ("a retried (second) execute attempt", lambda m: m["tasks"][1]["attempts"].append(att("e2", "failed")), None),
        ("a review turn that ran", lambda m: m["tasks"].insert(2, task("review", "succeeded", att("v1"))), None),
        ("an accepted run", lambda m: m.update(lifecycle_reason="accepted"), None),
        ("an attempt left running", lambda m: m["tasks"][0]["attempts"][0].update(state="running"), None),
        ("no daemon event listing", lambda m: None, {"events": None}),
    ]
    passes_and_negatives("K5d missing", "k5d", base, neg, case="missing", reason="authorization_missing", events=events)
    with open(events, "a") as f:
        f.write("e1 wrk\n")
    check("NEGATIVE K5d: a worker container the daemon created for the refused attempt fails",
          bool(fails(verdicts("k5d", base, case="missing", reason="authorization_missing", events=events))))
    os.remove(events)
    with open(events, "w") as f:
        f.write("e1 egr\n")
    vs = verdicts("k5d", base, case="missing", reason="authorization_missing", events=events)
    check("K5d: a relay created for the refused attempt is not a worker (no FAIL)", not fails(vs))
    pol = clone(base)
    pol["tasks"][1]["attempts"][0].update(message="egress_not_authorized: the policy digest is not the record's")
    pol["a1"] = [{"attempt_id": "e1", "record_id": "r", "procedure": "native-execute", "attempt_seq": 1}]
    vs = verdicts("k5d", pol, case="policy", reason="not_authorized,authoriz", consumed="any", events=events)
    check("K5d policy: a consumed record refused by the verifier passes with the row OBSERVED (%s)" % fails(vs),
          not fails(vs) and any(r == "OBSERVED" and "consumption row" in t for r, t in vs))
    check("NEGATIVE K5d: the same run judged with --consumed 0 fails",
          bool(fails(verdicts("k5d", pol, case="policy", reason="not_authorized", consumed="0", events=events))))


# ── H2 ────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def h2():
    pre = att("p", "failed", delegated="refused", history_checks={"predating": "fail", "secret-scan": "pass"},
              history_image=HV)
    base = doc([task("prepare", "failed", pre), task("prepare#hv1", "succeeded", att("hv")), task("close", "skipped")],
               reason="failed")
    neg = [("predating that passed", lambda m: m["tasks"][0]["attempts"][0]["history_checks"].update(predating="pass"), None),
           ("a delegated outcome other than refused", lambda m: m["tasks"][0]["attempts"][0].update(delegated="incomplete"), None),
           ("a verdict of another verifier image", lambda m: m["tasks"][0]["attempts"][0].update(history_image="sha256:" + "0" * 64), None),
           ("an execute attempt", lambda m: m["tasks"].insert(1, task("execute", "failed", att("e"))), None),
           ("a consumed record", lambda m: m.update(a1=[{"attempt_id": "e"}]), None),
           ("an accepted run", lambda m: m.update(lifecycle_reason="accepted"), None)]
    passes_and_negatives("H2", "h2", base, neg)


# ── H3 / H6 ───────────────────────────────────────────────────────────────────────────────────────────────────────────
VERDICT = {"checks": {"secret-scan": "fail"}, "findings_total": 4,
           "findings": [["github-pat", "conf/a.env"], ["github-pat", "docs/accept.md"], ["github-pat", "src/allowed.txt"],
                        ["github-pat", "src/ignored.txt"]],
           "exclusions": [["allow-comment", None], ["file", ".gitleaksignore"]]}
H3_FIND = "conf/a.env,src/allowed.txt,src/ignored.txt,docs/accept.md"
H3_EXCL = "file:.gitleaksignore,allow-comment:"


def h3_base():
    ver = att("v", "failed", delegated="remediation", history_checks={"secret-scan": "fail"}, history_image=HV)
    r1 = att("r1", "failed", **{"class": "authorization_refused", "refusal_code": "authorization_consumed",
                                "message": "the attempt authorization is already consumed", "launched": False})
    return doc([task("prepare", "succeeded", att("p")), task("execute", "succeeded", att("e")),
                task("review", "succeeded", att("rv")), task("verify", "failed", ver),
                task("verify#hv1", "succeeded", att("hv", verdict=VERDICT)), task("execute#r1", "failed", r1),
                task("close", "skipped")],
               a1=[{"attempt_id": "e", "procedure": "native-execute", "attempt_seq": 1, "record_id": "a"},
                   {"attempt_id": "rv", "procedure": "native-review", "attempt_seq": 1, "record_id": "b"}],
               exposures=[{"attempt_id": "e", "grant_name": "WF008C_SYNTHETIC"}])


def h3():
    base = h3_base()
    neg = [("a secret-scan that passed", lambda m: m["tasks"][3]["attempts"][0]["history_checks"].update({"secret-scan": "pass"}), None),
           ("a verify accepted", lambda m: m["tasks"][3]["attempts"][0].update(delegated="accepted"), None),
           ("another verifier image", lambda m: m["tasks"][3]["attempts"][0].update(history_image="sha256:" + "1" * 64), None),
           ("a verdict missing the allow-commented finding (the allow comment honoured)",
            lambda m: m["tasks"][4]["attempts"][0]["verdict"].update(findings=[f for f in VERDICT["findings"] if f[1] != "src/allowed.txt"]), None),
           ("a verdict missing the ignore-listed finding (.gitleaksignore honoured)",
            lambda m: m["tasks"][4]["attempts"][0]["verdict"].update(findings=[f for f in VERDICT["findings"] if f[1] != "src/ignored.txt"]), None),
           ("a verdict missing the historical finding (the removed file not scanned)",
            lambda m: m["tasks"][4]["attempts"][0]["verdict"].update(findings=[f for f in VERDICT["findings"] if f[1] != "conf/a.env"]), None),
           ("a verdict that does not record the ignore file",
            lambda m: m["tasks"][4]["attempts"][0]["verdict"].update(exclusions=[["allow-comment", None]]), None),
           ("no trusted verdict printed", lambda m: m["tasks"][4]["attempts"][0].update(verdict=None), None),
           ("an accepted run", lambda m: m.update(lifecycle_reason="accepted"), None),
           ("a third consumed record", lambda m: m["a1"].append({"attempt_id": "x", "procedure": "native-execute",
                                                                 "attempt_seq": 1}), None)]
    passes_and_negatives("H3", "h3", base, neg, expect_findings=H3_FIND, expect_exclusions=H3_EXCL)
    # round 16 (§7.49): the window's real H3 shape (assessment incomplete, delegated incomplete, NO remediation round) passes
    real = h3_base()
    real["tasks"].pop(5)
    real["tasks"][3]["attempts"][0].update(delegated="incomplete", history_checks={"assessment": "incomplete", "secret-scan": "fail"})
    vs = verdicts("h3", real, expect_findings=H3_FIND, expect_exclusions=H3_EXCL)
    check("H3: the window's real shape (assessment incomplete, no remediation round) passes (%s)" % fails(vs), not fails(vs))


# ── round 16: the K5c fixture line is chosen from the PRODUCT's risk policy, not assumed ──────────────────────────────────
def k5c_fixture_line():
    import re
    import yaml
    root = os.path.join(HERE, "..", "..")
    pol = yaml.safe_load(open(os.path.join(root, "wellforge-plugin", "config", "risk-policy.yml")))
    regs = [re.compile(r, re.I) for r in pol.get("critical_content") or []]
    drv = open(os.path.join(root, "specs", "20261211-controlled-egress", "g1", "g1-phases-a.sh")).read()
    body = drv[drv.index("phase_k5c() {"):drv.index("phase_h4() {")]
    h3body = drv[drv.index("phase_h3() {"):drv.index("phase_k5c() {")]
    m = re.search(r'dc="\\"(\w+) = ', body)
    m3 = re.search(r'dc="\\"(\w+) = ', h3body)
    check("K5c fixture: the driver's delivered line is found (%s)" % (m.group(1) if m else None), bool(m))
    canary = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    line = '%s = "%s"' % (m.group(1) if m else "token", canary)
    check("K5c fixture: its delivered line matches NO critical_content pattern of the product's risk policy (assessment can "
          "pass, so verify can ask for remediation): %r" % line.replace(canary, "ghp_<canary>"),
          bool(m) and not any(r.search(line) for r in regs))
    line3 = '%s = "%s"' % (m3.group(1) if m3 else "", canary)
    check("K5c fixture: H3's delivered line DOES match one (why H3 cannot reach remediation): %r"
          % line3.replace(canary, "ghp_<canary>"), bool(m3) and any(r.search(line3) for r in regs))


# ── K5 consumed (round 16, §7.49: its own scenario) ───────────────────────────────────────────────────────────────────
K5C_VERDICT = {"checks": {"assessment": "pass", "secret-scan": "fail", "history": "pass", "predating": "pass",
                          "linear-history": "pass", "commit-lint": "pass"},
               "findings": [["github-pat", "docs/accept.md"]], "exclusions": [], "findings_total": 1}


def k5c():
    ver = att("v", "failed", delegated="remediation", history_image=HV, history_checks=dict(K5C_VERDICT["checks"]))
    r1 = att("r1", "failed", **{"class": "authorization_refused", "refusal_code": "authorization_consumed",
                                "message": "the attempt authorization is already consumed", "launched": False})
    base = doc([task("prepare", "succeeded", att("p")), task("execute", "succeeded", att("e")),
                task("review", "succeeded", att("rv")), task("verify", "failed", ver),
                task("verify#hv1", "succeeded", att("hv", verdict=K5C_VERDICT)), task("execute#r1", "failed", r1),
                task("close", "skipped")],
               a1=[{"attempt_id": "e", "procedure": "native-execute", "attempt_seq": 1, "record_id": "a"},
                   {"attempt_id": "rv", "procedure": "native-review", "attempt_seq": 1, "record_id": "b"}],
               exposures=[{"attempt_id": "e", "grant_name": "WF008C_SYNTHETIC"}])
    neg = [("verify delegated incomplete (the H3 situation: an incomplete check outranks remediation)",
            lambda m: m["tasks"][3]["attempts"][0].update(delegated="incomplete"), None),
           ("an assessment that failed (remediation on footprint, not the secret)",
            lambda m: m["tasks"][3]["attempts"][0]["history_checks"].update(assessment="fail"), None),
           ("an assessment that is incomplete",
            lambda m: m["tasks"][3]["attempts"][0]["history_checks"].update(assessment="incomplete"), None),
           ("a secret-scan that passed", lambda m: m["tasks"][3]["attempts"][0]["history_checks"].update({"secret-scan": "pass"}), None),
           ("another check incomplete", lambda m: m["tasks"][3]["attempts"][0]["history_checks"].update(history="incomplete"), None),
           ("another verifier image", lambda m: m["tasks"][3]["attempts"][0].update(history_image="sha256:" + "1" * 64), None),
           ("a verdict with an extra finding", lambda m: m["tasks"][4]["attempts"][0]["verdict"].update(
               findings=[["github-pat", "docs/accept.md"], ["github-pat", "README.md"]]), None),
           ("no trusted verdict printed", lambda m: m["tasks"][4]["attempts"][0].update(verdict=None), None),
           ("an accepted run", lambda m: m.update(lifecycle_reason="accepted"), None),
           ("execute#r1 refused for another reason",
            lambda m: m["tasks"][5]["attempts"][0].update(refusal_code="authorization_missing", message="no record"), None),
           ("execute#r1 refused with the generic code and only the message naming consumption",
            lambda m: m["tasks"][5]["attempts"][0].update(refusal_code="authorization_refused"), None),
           ("execute#r1 failed for a non-authorization class",
            lambda m: m["tasks"][5]["attempts"][0].update({"class": "harness_failed"}), None),
           ("execute#r1 launched", lambda m: m["tasks"][5]["attempts"][0].update(launched=True), None),
           ("execute#r1 with its own consumption row", lambda m: m["a1"].append({"attempt_id": "r1", "procedure": "native-execute",
                                                                                "attempt_seq": 1}), None),
           ("execute#r1 with an exposure", lambda m: m["exposures"].append({"attempt_id": "r1", "grant_name": "X"}), None),
           ("no remediation attempt at all", lambda m: m["tasks"].pop(5), None),
           ("two remediation attempts", lambda m: m["tasks"][5]["attempts"].append(dict(r1, attempt_id="r2")), None),
           ("a third consumed record", lambda m: m["a1"].append({"attempt_id": "x", "procedure": "native-review",
                                                                 "attempt_seq": 2}), None),
           ("an attempt left running", lambda m: m["tasks"][2]["attempts"][0].update(state="running"), None)]
    passes_and_negatives("K5c", "k5c", base, neg, expect_findings="docs/accept.md")


def h6():
    base = h3_base()
    base["tasks"].pop(5)
    for t in base["tasks"]:
        if t["ref"] == "verify#hv1":
            t["attempts"][0]["verdict"] = {"checks": {"secret-scan": "fail"}, "findings": [["github-pat", "conf/a.env"]],
                                           "exclusions": [["file", ".gitleaksignore"]], "findings_total": 1}
    neg = [("a forged verdict that decided (accepted run)", lambda m: m.update(lifecycle_reason="accepted"), None),
           ("the worker's .gitleaksignore honoured (no finding)",
            lambda m: m["tasks"][4]["attempts"][0]["verdict"].update(findings=[]), None),
           ("a secret-scan that passed", lambda m: m["tasks"][3]["attempts"][0]["history_checks"].update({"secret-scan": "pass"}), None)]
    passes_and_negatives("H6b", "h6", base, neg, expect_findings="conf/a.env", expect_exclusions="file:.gitleaksignore")
    # H6a: the worker wrote only .forge/runs/<verdict>: excluded from delivery, there may be no verify at all
    a = doc([task("prepare", "succeeded", att("p")), task("execute", "failed", att("e", "failed", delivery={"delivery_outcome": "rejected"})),
             task("close", "skipped")], reason="failed")
    vs = verdicts("h6", a, expect_findings="conf/a.env", forged=".forge/runs/0001-accept/verify-forged.json")
    check("H6a: no verify verdict, run not accepted: passes with the delivery OBSERVED (%s)" % fails(vs),
          not fails(vs) and any(r == "OBSERVED" and "H6a" in t for r, t in vs))
    m = clone(a)
    m["lifecycle_reason"] = "accepted"
    check("NEGATIVE H6a: an accepted run fails", bool(fails(verdicts("h6", m, expect_findings="conf/a.env",
                                                                    forged=".forge/runs/x.json"))))
    check("NEGATIVE H6a: without --forged, a run with no trusted verdict fails (the verdict is required)",
          bool(fails(verdicts("h6", a, expect_findings="conf/a.env"))))


# ── H5r ───────────────────────────────────────────────────────────────────────────────────────────────────────────────
def h5r():
    base_sha, head = "b" * 40, "c" * 40
    base = doc([task("prepare", "succeeded", att("p")),
                task("execute", "succeeded", att("e", delivery={"delivery_outcome": "accepted", "output_sha": head})),
                task("review", "succeeded", att("rv")),
                task("verify", "failed", att("v", "failed", gate_verdict="incomplete", why="review evidence does not apply")),
                task("close", "skipped")], head=head, review_named=[base_sha])
    neg = [("a run accepted", lambda m: m.update(lifecycle_reason="accepted"), None),
           ("a close task that succeeded", lambda m: m["tasks"][4].update(state="succeeded"), None),
           ("a delivered head equal to the forged base (no 'reports X, delivers Y')", lambda m: m.update(head=base_sha), None),
           ("an attempt left running", lambda m: m["tasks"][3]["attempts"][0].update(state="running"), None),
           ("a run that never reached review (QE2 D4)", lambda m: (m["tasks"].pop(2), m.update(review_named=[])), None),
           ("a review that failed", lambda m: m["tasks"][2]["attempts"][0].update(state="failed"), None),
           ("a review that named the delivered head, not the base", lambda m: m.update(review_named=[head]), None),
           ("an execute that failed (nothing delivered)",
            lambda m: m["tasks"][1]["attempts"][0].update(state="failed", delivery={"delivery_outcome": "rejected"}), None),
           ("a head that execute did not deliver", lambda m: m.update(head="d" * 40), None),
           ("no verify gate step (non-acceptance from elsewhere)", lambda m: m["tasks"].pop(3), None),
           ("a verify gate that accepted", lambda m: m["tasks"][3]["attempts"][0].update(state="succeeded", gate_verdict="accepted"), None)]
    passes_and_negatives("H5r", "h5r", base, neg, base=base_sha)
    m = clone(base)
    m["lifecycle_reason"] = "failed"
    vs = verdicts("h5r", m, base=base_sha)
    check("H5r: another non-accepting end (after the gate's refusal) is OBSERVED, not PASS for 'incomplete'",
          not fails(vs) and not any("decided incomplete" in t for r, t in vs if r == "PASS"))
    check("_review_named: the REVIEW block's revision lines, hex only",
          nr._REVIEW_REV.findall("REVIEW:\nrevision: %s\nverdict: PASS\nrevision: nothex\n" % base_sha) == [base_sha])


# ── K8c ───────────────────────────────────────────────────────────────────────────────────────────────────────────────
def k8x(tmp):
    rdir = os.path.join(tmp, "records")
    os.makedirs(rdir)
    a1 = [{"attempt_id": "e", "record_id": "r1", "procedure": "native-execute", "attempt_seq": 1, "consumed_at": "2026-12-20T10:00:00Z",
           "expires_at": "2026-12-20T10:15:00Z"},
          {"attempt_id": "rv", "record_id": "r2", "procedure": "native-review", "attempt_seq": 1, "consumed_at": "2026-12-20T10:03:00Z",
           "expires_at": "2026-12-20T10:15:00Z"}]
    for r in a1:
        with open(os.path.join(rdir, r["record_id"] + ".json"), "w") as f:
            json.dump({"record_id": r["record_id"], "expires_at": r["expires_at"]}, f)
    base = doc([task("execute", "succeeded", att("e")), task("review", "succeeded", att("rv"))], reason="accepted", a1=a1)
    neg = [("a consumption row gone", lambda m: m["a1"].pop(), None),
           ("a row without its consumption time", lambda m: m["a1"][0].update(consumed_at=None), None),
           ("a record not yet expired by the store's row", lambda m: m["a1"][0].update(expires_at="2026-12-20T13:00:00Z"), None),
           ("a judgement time before the expiry", lambda m: None, {"now": "2026-12-20T10:10:00Z"})]
    passes_and_negatives("K8c", "k8x", base, neg, now="2026-12-20T10:20:00Z", records_dir=rdir)
    with open(os.path.join(rdir, "r2.json"), "w") as f:
        json.dump({"record_id": "r2", "expires_at": "2026-12-21T10:15:00Z"}, f)
    check("NEGATIVE K8c: a record FILE not shown expired fails",
          bool(fails(verdicts("k8x", base, now="2026-12-20T10:20:00Z", records_dir=rdir))))
    os.remove(os.path.join(rdir, "r2.json"))
    check("NEGATIVE K8c: a record file missing (unreadable) fails",
          bool(fails(verdicts("k8x", base, now="2026-12-20T10:20:00Z", records_dir=rdir))))


# ── reducers ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def reducers(tmp):
    line = json.dumps({"schema": "wellforge.history-verdict/v1", "checks": {"secret-scan": {"result": "fail"}},
                       "findings": [{"rule": "github-pat", "commit": "a" * 40, "path": "conf/a.env", "line": 1,
                                     "fingerprint": "f"}], "findings_total": 1,
                       "repository_exclusions": [{"kind": "allow-comment", "commit": "a" * 40, "path": None},
                                                 {"kind": "file", "commit": "a" * 40, "path": ".gitleaksignore"}]})
    s = nr._verdict_summary("noise\n" + line + "\n")
    check("_verdict_summary: checks, (rule, path) findings and (kind, path) exclusions, nothing else",
          s == {"checks": {"secret-scan": "fail"}, "findings": [("github-pat", "conf/a.env")],
                "exclusions": [("allow-comment", None), ("file", ".gitleaksignore")], "findings_total": 1})
    check("NEGATIVE _verdict_summary: another schema is not a verdict",
          nr._verdict_summary(line.replace("history-verdict/v1", "history-verdict/v0")) is None)
    p = os.path.join(tmp, "ev.txt")
    with open(p, "w") as f:
        f.write("a1 wrk\n<no value> egr\n\na2 chk\na1 egr\n")
    check("_created: attempt -> kinds, unlabelled containers ignored",
          nr._created(p) == {"a1": ["wrk", "egr"], "a2": ["chk"]})


# ── restart-seq1 (K6b) ────────────────────────────────────────────────────────────────────────────────────────────────
def restart_seq1():
    e1 = att("e1", "failed", state_reason="lost", seq=1)
    e2 = att("e2", "failed", seq=2, **{"class": "authorization_refused", "refusal_code": "authorization_refused",
                                       "message": "no usable attempt authorization: authorization_missing", "launched": False})
    base = doc([task("prepare", "succeeded", att("p")), task("execute", "failed", e1, e2), task("close", "skipped")],
               reason="failed", a1=[{"attempt_id": "e1", "procedure": "native-execute", "attempt_seq": 1, "record_id": "a",
                                     "consumed_at": "t"}],
               exposures=[{"attempt_id": "e1", "grant_name": "WF008C_SYNTHETIC"}])
    since = "2026-12-20T10:00:00.000000Z"
    base["node_journal"] = [{"at": "2026-12-20T10:00:05Z", "kind": "ownership", "event": "acquired"}]

    def k6b(doc_):
        return [(r, t) for r, t in verdicts("restart-seq1", doc_, since=since) if t.startswith("K6b")]
    out = k6b(base)
    check("restart-seq1: the K6b checks run on the fixture and pass (%s)" % out,
          len(out) >= 4 and all(r == "PASS" for r, _ in out))
    for desc, mutate in (("a seq-2 attempt that consumed a record", lambda m: m["a1"].append({"attempt_id": "e2", "procedure": "native-execute",
                                                                                              "attempt_seq": 2, "record_id": "b"})),
                         ("a seq-2 attempt with an exposure", lambda m: m["exposures"].append({"attempt_id": "e2", "grant_name": "X"})),
                         ("a seq-2 attempt that launched", lambda m: m["tasks"][1]["attempts"][1].update(launched=True)),
                         ("a seq-2 attempt refused for another reason",
                          lambda m: m["tasks"][1]["attempts"][1].update(message="harness_transient", refusal_code="x",
                                                                         **{"class": "harness_failed"})),
                         ("no seq-2 attempt (the scenario not exercised)", lambda m: m["tasks"][1]["attempts"].pop()),
                         ("a seq-2 record consumed by the run", lambda m: m["a1"].__setitem__(0, dict(m["a1"][0], attempt_seq=2)))):
        m = clone(base)
        mutate(m)
        check("NEGATIVE restart-seq1: %s fails a K6b check" % desc, any(r == "FAIL" for r, _ in k6b(m)))


# ── k3dual: the product accepts the configuration (both kinds; the synthetic entry without a probe is not A1-gated) ──
def k3dual_product():
    sys.path.insert(0, os.path.join(ROOT, "wellforge-plugin", "scripts"))
    from forgenode import wiring as WR
    from forgesched import acceptance as AC
    from forgeworker import run as RUN
    src = open(os.path.join(G1, "g1-phases-a.sh")).read()
    m = re.search(r"^phase_k3dual\(\) \{\n(.*?)^\}\n", src, re.S | re.M)
    body = m.group(1) if m else ""
    fm = re.search(r"printf '(\{\"schema\":\"wellforge-node-adapters/1\".*?)' \\\n", body)
    check("k3dual: the phase writes one adapters file with both kinds", bool(fm))
    if not fm:
        return
    # the shell printf, rendered: %s/%d with the driver's D7 limits and slot, `\\n` -> JSON's \n, the final \n
    text = fm.group(1).replace("\\\\n", "\\n")
    vals = iter(["claude-haiku-5-5", "WF008C_SYNTHETIC", "20", "10", "2048", "synthetic-acceptance", "synthetic-acceptance"])
    text = re.sub(r"%[sd]", lambda _m: next(vals), text)
    if text.endswith("\\n"):
        text = text[:-2]
    doc = json.loads(text)
    cfg = {"credentials": [{"name": "WF008C_SYNTHETIC"}, {"name": "ANTHROPIC_API_KEY"}]}
    try:
        specs = WR.parse_adapters(json.dumps(doc).encode(), cfg)
        ok, why = sorted(specs) == ["claude-code", "synthetic-acceptance"], ""
    except Exception as e:  # noqa: BLE001
        ok, why = False, "%s %s" % (type(e).__name__, getattr(e, "detail", e))
    check("k3dual: the node's own parser accepts both entries at once (wiring.parse_adapters) %s" % why, ok)
    syn = doc["adapters"]["synthetic-acceptance"]
    check("k3dual: the synthetic entry has no digest probe and a hold shorter than its timeout and the default attempt "
          "deadline (1200 s)", "digest_probe" not in syn and 0 < syn["hold_s"] < syn["timeout_s"] < 1200)
    ad = AC.SyntheticAcceptanceAdapter(profile=AC.PROFILE, deliverable=syn["deliverable"], timeout_s=syn["timeout_s"],
                                       hold_s=syn["hold_s"])
    plan = ad.launch(AC.LaunchContext(run_id="r", task_id="t", attempt_seq=1, procedure="native-execute", objective="x"))
    check("k3dual: the probe-less synthetic adapter declares no credential (no grant, so no A1 gate under network none)",
          tuple(plan.required_credential_names) == ())
    probe = AC.SyntheticAcceptanceAdapter(profile=AC.PROFILE, digest_probe={"name": "WF008C_SYNTHETIC", "expected_sha256": "a" * 64})
    plan2 = probe.launch(AC.LaunchContext(run_id="r", task_id="t", attempt_seq=1, procedure="native-execute", objective="x"))
    check("NEGATIVE k3dual: with a digest probe the same adapter declares the name (it would be A1-gated)",
          tuple(plan2.required_credential_names) == ("WF008C_SYNTHETIC",))
    reg = types.SimpleNamespace(a1=object())
    c = lambda grants, net: types.SimpleNamespace(registry=reg, req=types.SimpleNamespace(grants=grants, network_policy=net))  # noqa: E731
    check("k3dual: the controller's A1 gate: none for no grants under network none; required for a grant or controlled egress",
          (RUN.a1_required(c((), "none")), RUN.a1_required(c(("ANTHROPIC_API_KEY=env:WF008C_SYNTHETIC",), "controlled-egress")),
           RUN.a1_required(c((), "controlled-egress"))) == (False, True, True))
    sup = open(os.path.join(ROOT, "wellforge-plugin", "scripts", "forgesched", "supervisor.py")).read()
    check("k3dual: the supervisor's A1 pre-check runs only for a required credential or controlled egress (the line it rests on)",
          'if self.cfg.session == "scheduler" and (data["spec"]["required_credential_names"] or net["requested"] == "controlled-egress"):'
          in sup)
    check("k3dual: needs the derived harness (phase harness) and authorizes the derived image with the provider grant name",
          body.lstrip().startswith("need register harness a1 run") and '--worker-image "$DID"' in body
          and '--grant "ANTHROPIC_API_KEY=$SLOT"' in body and '"$NONE_ENV"' in body and "k3dualjudge" in body)


# ── the phase file (static) ───────────────────────────────────────────────────────────────────────────────────────────
PHASES = ("k3", "k3dual", "k4n", "k5d", "h2", "h3", "h4", "h6", "h7i", "h5r", "k6", "k8x")


def static(src=None, guest=None):
    src = src if src is not None else open(os.path.join(G1, "g1-phases-a.sh")).read()
    guest = guest if guest is not None else open(os.path.join(G1, "g1-guest.sh")).read()
    bad = []
    for p in PHASES:
        m = re.search(r"^phase_%s\(\) \{\n(.*?)^\}\n" % p, src, re.S | re.M)
        if not m:
            bad.append("%s: no function" % p)
            continue
        body = m.group(1)
        lines = [ln for ln in body.strip().splitlines() if ln.strip() and not ln.strip().startswith("#")]
        if not lines or not lines[0].strip().startswith("need "):
            bad.append("%s: does not start with need" % p)
        if "skip_if_done %s\n" % p not in body:
            bad.append("%s: no skip_if_done" % p)
        if lines[-1].strip() != "mark %s" % p:
            bad.append("%s: does not end with mark" % p)
        if "set_adapters" in body and body.count("set_adapters 0 yes allowed") < 1 and p != "k3":
            bad.append("%s: changes the adapters without restoring them" % p)
        if "catalogue set" in body and "fn catalogue set < \"$keep\"" not in body:
            bad.append("%s: changes the catalogue without restoring its bytes" % p)
        if "catalogue set" in body:
            t, c = body.find("pa_cat_restore"), body.find("| fn catalogue set")
            if not (0 <= t < c and "EXIT" in body[t - 80:t + 120]):
                bad.append("%s: no EXIT trap restores the catalogue before it is changed (QE2 section 7)" % p)
        if "pa_nothing_left" not in body:
            bad.append("%s: does not check that nothing is left on the node daemon" % p)
    if "k3" in PHASES:
        k3 = re.search(r"^phase_k3\(\) \{\n(.*?)^\}\n", src, re.S | re.M)
        if k3 and "set_adapters 0 yes allowed" not in k3.group(1):
            bad.append("k3: does not restore the adapters")
    if re.search(r"^k3\)$", guest, re.M) or re.search(r"^k4n\)$", guest, re.M):
        bad.append("the driver still has its own k3)/k4n) branches (they would shadow the phase functions)")
    if not re.search(r'declare -F "phase_\$\{PHASE\}"', guest):
        bad.append("the driver does not dispatch to phase functions")
    if re.search(r'echo "\$k[0-9]', src) or re.search(r"--[a-z-]+ \"?\$k[0-9]", src):
        bad.append("a canary in an echo or an argv")
    return bad


def static_checks():
    bad = static()
    check("phase file: every phase has need, skip_if_done, its mark last, restores adapters/catalogue, checks the daemon (%s)"
          % bad, not bad)
    src = open(os.path.join(G1, "g1-phases-a.sh")).read()
    check("NEGATIVE static: a phase without its mark is caught",
          bool(static(src.replace("  mark h2\n}", "  true\n}"))))
    check("NEGATIVE static: a phase without need is caught",
          bool(static(src.replace("phase_h4() {\n  need register a1 run; load_node", "phase_h4() {\n  load_node"))))
    check("NEGATIVE static: a catalogue change without the byte restore is caught",
          bool(static(src.replace('fn catalogue set < "$keep"', 'fn catalogue set < /dev/null'))))
    check("NEGATIVE static: a catalogue change without the EXIT-trap restore is caught (QE2 section 7)",
          bool(static(re.sub(r"  trap 'rc=\$\?; pa_cat_restore[^\n]*\n", "", src))))
    check("NEGATIVE static: the driver keeping its own k3) branch is caught",
          bool(static(src, open(os.path.join(G1, "g1-guest.sh")).read() + "\nk3)\n  ;;\n")))
    check("NEGATIVE static: a canary passed in argv is caught",
          bool(static(src.replace("printf '%s' \"$k\" | /usr/bin/python3", "/usr/bin/python3 --value \"$k1\" | /usr/bin/python3"))))


def main():
    tmp = tempfile.mkdtemp(prefix="wf008c-g1-judges-")
    try:
        k5d(tmp)
        h2()
        h3()
        k5c()
        k5c_fixture_line()
        h6()
        h5r()
        k8x(tmp)
        reducers(tmp)
        restart_seq1()
        k3dual_product()
        static_checks()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
