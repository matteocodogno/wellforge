#!/usr/bin/env python3
"""Tests for scripts/tests/wf008c-ac61.py (the explicit AC-6.1 judge over preserved D7 diagnostics): a fixture shaped like
the real run passes, and each negative control turns exactly the expected judgement into FAIL (or OBSERVED)."""
import copy
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("ac61", os.path.join(HERE, "wf008c-ac61.py"))
J = importlib.util.module_from_spec(spec)
spec.loader.exec_module(J)

HOST = "api.anthropic.com"
IMG = "sha256:" + "a7" * 32
ENF = "sha256:" + "d9" * 32
OTHER = "sha256:" + "4a" * 32
FAILS = []


def check(name, got, want):
    ok = got == want
    print("%s %s" % ("ok  " if ok else "FAIL", name))
    if not ok:
        print("     got  %r\n     want %r" % (got, want))
        FAILS.append(name)


def decisions():
    den = [{"decision": "denied", "reason": r, "host": "invalid", "port": 0, "up": 0, "down": 0} for r in J.REFUSALS]
    den[-1]["host"], den[-1]["port"] = HOST, 443
    return den + [{"decision": "allowed", "reason": "spliced", "host": HOST, "port": 443, "up": 1600, "down": 3800} for _ in range(4)]


def attempt(aid):
    return {"attempt": {"attempt_id": aid, "state": "succeeded"}, "completion": {"launched": True}, "dir": {"egress_decisions": decisions()}}


def diag():
    return {"tasks": [{"task": {"ref": "execute"}, "attempts": [attempt("attempt-exec")]},
                      {"task": {"ref": "review"}, "attempts": [attempt("attempt-rev")]},
                      {"task": {"ref": "prepare"}, "attempts": [{"attempt": {"attempt_id": "attempt-gate", "state": "succeeded"}}]}]}


def evs(aid="attempt-rev", chk_img=IMG, wrk_img=IMG, chk_exit="0", destroy=True):
    t = [100]

    def e(action, kind, image, exit_=""):
        t[0] += 1
        return {"ts": t[0], "action": action, "kind": kind, "attempt": aid, "image": image, "exit": exit_}
    out = [e("create", "sbx", IMG), e("start", "egr", ENF), e("start", "fwd", ENF),
           e("create", "chk", chk_img), e("start", "chk", chk_img), e("die", "chk", chk_img, chk_exit)]
    if destroy:
        out.append(e("destroy", "chk", chk_img))
    return out + [e("create", "wrk", wrk_img), e("start", "wrk", wrk_img), e("die", "wrk", wrk_img, "0")]


def results(d=None, ev=None, image=IMG, host=HOST):
    return J.judge(diag() if d is None else d, evs() if ev is None else ev, image, host)


def fails(rows):
    return [t for r, t in rows if r == "FAIL"]


def has(rows, res, needle):
    return any(r == res and needle in t for r, t in rows)


rows = results()
check("positive: the real-shaped run has no FAIL", fails(rows), [])
check("positive: the review attempt's image identity is PASS from events", has(rows, "PASS", "review attempt-rev: the check container ran"), True)
check("positive: an attempt outside the event window is OBSERVED, never PASS", has(rows, "OBSERVED", "execute attempt-exec: the daemon's event window"), True)

# event parsing on the real line format
txt = ("# daemon events since the run was created\n"
       "17983 create name=wf-chk-x kind=chk run=r attempt=attempt-rev image=%s exit=\n"
       "17984 die name=wf-chk-x kind=chk run=r attempt=attempt-rev image=%s exit=0\n" % (IMG, IMG))
check("events: the comment line is skipped and the labels are read", [(e["action"], e["kind"], e["exit"]) for e in J.events(txt)],
      [("create", "chk", ""), ("die", "chk", "0")])
check("provenance: the derived harness image is read", J.harness_image("x\ncapability:harness_image|ok|-|derived (%s)|\n" % IMG), IMG)
check("provenance: a missing line gives None", J.harness_image("capability:harness_image|fail|-|image_missing|"), None)


def mutate(fn):
    d = diag()
    fn(d)
    return results(d=d)


def rev(d):
    return d["tasks"][1]["attempts"][0]


for reason in J.REFUSALS:
    r = mutate(lambda d, reason=reason: rev(d)["dir"].__setitem__("egress_decisions", [x for x in decisions() if x["reason"] != reason]))
    check("negative: without the %s refusal the refusal row FAILs" % reason, any("every proxied refusal" in t for t in fails(r)), True)

r = mutate(lambda d: rev(d)["dir"].__setitem__("egress_decisions", decisions()[5:6] + decisions()[:5] + decisions()[6:]))
check("negative: refusals only after an allowed connection are not the check's: FAIL", any("every proxied refusal" in t for t in fails(r)), True)
r = mutate(lambda d: rev(d)["dir"]["egress_decisions"].append({"decision": "denied", "reason": "host_denied", "host": "invalid", "port": 0, "up": 0, "down": 0}))
check("negative: a refusal after the first allowed connection (the harness's own) FAILs", any("no refusal after" in t for t in fails(r)), True)
r = mutate(lambda d: rev(d)["dir"]["egress_decisions"][0].__setitem__("up", 12))
check("negative: bytes moved on a refused connection FAIL", any("zero bytes" in t for t in fails(r)), True)
r = mutate(lambda d: rev(d)["dir"]["egress_decisions"].append({"decision": "allowed", "reason": "spliced", "host": "example.com", "port": 443, "up": 1, "down": 1}))
check("negative: an allowed connection to another host FAILs", any("every allowed connection" in t for t in fails(r)), True)
r = mutate(lambda d: rev(d)["dir"].__setitem__("egress_decisions", decisions()[:5]))
check("negative: no allowed connection at all FAILs (the harness never reached the provider)", any("every allowed connection" in t for t in fails(r)), True)
r = mutate(lambda d: rev(d)["completion"].__setitem__("launched", False))
check("negative: an attempt that did not launch FAILs both its own row and the product-gate row",
      (any("review attempt-rev: launched" in t for t in fails(r)), any("product gate" in t for t in fails(r))), (True, True))
r = mutate(lambda d: d["tasks"].pop(1))
check("negative: a missing review attempt FAILs", any("execute and a review" in t for t in fails(r)), True)

for name, ev, needle in (("the check container ran from another image", evs(chk_img=OTHER), "the check container ran"),
                         ("the worker ran from another image", evs(wrk_img=OTHER), "the check container ran"),
                         ("the check container exited non-zero", evs(chk_exit="1"), "the check container ran"),
                         ("the check container was not removed before the worker", evs(destroy=False), "the check container ran"),
                         ("no attempt is covered by the events", evs(aid="attempt-none"), "at least one harness attempt")):
    check("negative: %s FAILs" % name, any(needle in t for t in fails(results(ev=ev))), True)
check("negative: no harness image in the provenance FAILs", any("names the derived harness image" in t for t in fails(results(image=None))), True)
check("negative: a different profile host FAILs the allowed rows", any("every allowed connection" in t for t in fails(results(host="example.com"))), True)

# an earlier check container (a self-test) before the launch's own one does not mask a wrong image in the launch's check
ev = evs()
early = [dict(e, ts=e["ts"] - 50) for e in evs(chk_img=IMG) if e["kind"] == "chk"]
late = evs(chk_img=OTHER)
check("negative: only the LAST check container before the worker counts (a good earlier one cannot mask it)",
      any("the check container ran" in t for t in fails(results(ev=early + late))), True)
check("positive: a good earlier check container next to a good launch check is still PASS", fails(results(ev=early + ev)), [])

after = [dict(e, ts=e["ts"] + 500) for e in evs(chk_img=OTHER) if e["kind"] == "chk"]
check("positive: a check container created AFTER the worker (another check) is not the launch's own and does not change the verdict",
      fails(results(ev=evs() + after)), [])

print("wf008c-ac61: %d failure(s)" % len(FAILS))
sys.exit(1 if FAILS else 0)
