#!/usr/bin/env python3
"""The runtime-directory cycle judge of the G1 driver (WF-008C integration.md §7.64.1): PID 1's journal must record the
stop job of the old user-runtime-dir@<uid> invocation finishing before the start job of the new one.

NEGATIVE CONTROLS (each must be refused): no stop record; no start record; the stop recorded after the start; the
records written by a process other than PID 1; another unit's records; the invocation unchanged; ids not 32 hex; two stop
records for the old invocation; an unreadable line; a forged MESSAGE_ID from a non-PID-1 process. POSITIVE: systemd's
message ids alone; JOB_TYPE/JOB_RESULT alone; earlier cycles of other invocations ignored; no sequence id (line order).
Run: python3 scripts/tests/wf008c-g1-rtdir.test.py
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("g1node", os.path.join(HERE, "wf008c-g1-node.py"))
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)
FAILS = []
U = "user-runtime-dir@300.service"
I0, I1, IX = "a" * 32, "b" * 32, "c" * 32


def check(desc, ok):
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        FAILS.append(desc)


def rec(kind, inv, seq, pid=1, unit=U, how="mid", sid="s1"):
    e = {"_PID": str(pid), "UNIT": unit, "INVOCATION_ID": inv, "__SEQNUM": str(seq), "MESSAGE": kind}
    if sid is not None:
        e["__SEQNUM_ID"] = sid
    else:
        e.pop("__SEQNUM")
    if how in ("mid", "both"):
        e["MESSAGE_ID"] = M.UNIT_STOPPED if kind == "stop" else M.UNIT_STARTED
    if how in ("job", "both"):
        e["JOB_TYPE"], e["JOB_RESULT"] = kind, "done"
    return json.dumps(e)


def ok(lines, i0=I0, i1=I1):
    return M.rtdir_cycle(U, i0, i1, lines) == []


def main():
    good = [rec("stop", I0, 10), rec("start", I1, 12)]
    check("old stopped before new started (message ids): accepted", ok(good))
    check("JOB_TYPE/JOB_RESULT only: accepted", ok([rec("stop", I0, 10, how="job"), rec("start", I1, 12, how="job")]))
    check("both encodings on each record: accepted", ok([rec("stop", I0, 10, how="both"), rec("start", I1, 12, how="both")]))
    check("earlier cycles of other invocations are ignored",
          ok([rec("stop", IX, 2), rec("start", I0, 4), rec("stop", I0, 10), rec("start", I1, 12)]))
    check("no sequence id: line order decides, accepted when stop comes first",
          ok([rec("stop", I0, 0, sid=None), rec("start", I1, 0, sid=None)]))
    check("no stop record: refused", not ok([rec("start", I1, 12)]))
    check("no start record: refused", not ok([rec("stop", I0, 10)]))
    check("stop recorded after the start: refused", not ok([rec("start", I1, 10), rec("stop", I0, 12)]))
    check("stop after start by sequence even if listed first: refused", not ok([rec("stop", I0, 14), rec("start", I1, 12)]))
    check("no sequence id and the stop listed after the start: refused",
          not ok([rec("start", I1, 0, sid=None), rec("stop", I0, 0, sid=None)]))
    check("records from a process other than PID 1 (forged message ids): refused",
          not ok([rec("stop", I0, 10, pid=4242), rec("start", I1, 12, pid=4242)]))
    check("another unit's records: refused", not ok([rec("stop", I0, 10, unit="user@300.service"), rec("start", I1, 12, unit="user@300.service")]))
    check("the invocation unchanged: refused", not ok(good, I0, I0))
    check("an invocation id that is not 32 hex: refused", not ok(good, "xyz", I1))
    check("two stop records for the old invocation: refused", not ok([rec("stop", I0, 9), rec("stop", I0, 10), rec("start", I1, 12)]))
    check("a stop of the wrong (new) invocation only: refused", not ok([rec("stop", I1, 10), rec("start", I1, 12)]))
    check("an unreadable journal line: refused", not ok(good + ["{not json"]))
    check("a job that did not finish (JOB_RESULT failed): refused",
          not ok([json.dumps({"_PID": "1", "UNIT": U, "INVOCATION_ID": I0, "__SEQNUM": "10", "__SEQNUM_ID": "s1",
                              "JOB_TYPE": "stop", "JOB_RESULT": "failed"}), rec("start", I1, 12)]))
    with tempfile.TemporaryDirectory() as t:
        f = os.path.join(t, "j.json")
        open(f, "w").write("\n".join(good) + "\n")
        p = subprocess.run([sys.executable, "-I", os.path.join(HERE, "wf008c-g1-node.py"), "rtdircycle", "--unit", U,
                            "--inv0", I0, "--inv1", I1, "--journal", f], capture_output=True, text=True)
        check("CLI: exit 0 and no problems on a good cycle", p.returncode == 0 and json.loads(p.stdout)["problems"] == [])
        open(f, "w").write(rec("start", I1, 12) + "\n")
        p = subprocess.run([sys.executable, "-I", os.path.join(HERE, "wf008c-g1-node.py"), "rtdircycle", "--unit", U,
                            "--inv0", I0, "--inv1", I1, "--journal", f], capture_output=True, text=True)
        check("CLI: exit 1 with a problem when the stop is missing", p.returncode == 1 and json.loads(p.stdout)["problems"])
    src = open(os.path.join(HERE, "wf008c-g1-node.py")).read()
    fn = src[src.index("def rtdir_cycle("):src.index("\ndef canary_provenance(")]

    def mutant(desc, old, new, lines, i0=I0, i1=I1):
        assert old in fn, desc
        ns = {"json": json, "re": __import__("re"), "UNIT_STOPPED": M.UNIT_STOPPED, "UNIT_STARTED": M.UNIT_STARTED}
        exec(fn.replace(old, new, 1), ns)
        check("NEGATIVE mutant caught: %s" % desc, ns["rtdir_cycle"](U, i0, i1, lines) == [])
    mutant("PID 1 filter removed", 'str(e.get("_PID")) != "1" or ', "",
           [rec("stop", I0, 10, pid=4242), rec("start", I1, 12, pid=4242)])
    mutant("order not compared", "if not stop[0][order] < start[0][order]:", "if False:",
           [rec("start", I1, 10), rec("stop", I0, 12)])
    mutant("old invocation not bound", "stop = [r for r in stops if r[2] == inv0]", "stop = stops[:1]",
           [rec("stop", I1, 10), rec("start", I1, 12)])
    mutant("unchanged invocation accepted", "if inv0 == inv1:", "if False:", [rec("stop", I0, 10), rec("start", I0, 12)], I0, I0)
    print("wf008c-g1-rtdir: %d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
