#!/usr/bin/env python3
"""WF-008C G1 round 21 (§7.54): the host driver's diagnostic continuation is never a path to a PASS.

Runs the real `post_diagnostic` block of g1-host.sh under bash with stubs for the guest: a failing phase is recorded
FAIL and the window goes on, the open runs are reconciled (wrapup) after each failure, a skipped phase is recorded
NOT-RUN and never run, and the command exits non-zero whenever anything failed or was skipped.
"""
import os
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = os.path.join(HERE, "..", "..", "specs", "20261211-controlled-egress", "g1", "g1-host.sh")
failures = 0
passed = 0


def check(desc, got, want):
    global failures, passed
    if got == want:
        passed += 1
        print("  ok: %s" % desc)
    else:
        failures += 1
        print("  FAIL: %s\n        got  %r\n        want %r" % (desc, got, want))


src = open(HOST).read()
block = src[src.index("# ── diagnostic continuation"):src.index("# ── end post_diagnostic")]
check("the block defines post_diagnostic, guest_phase and guest_note", all(f in block for f in ("post_diagnostic()", "guest_phase()", "guest_note()")), True)
check("post runs post_diagnostic only when G1_DIAGNOSTIC_CONTINUE=1, the stop-on-failure loop otherwise",
      'if [ "${G1_DIAGNOSTIC_CONTINUE:-}" = 1 ]; then\n    post_diagnostic guest_phase "${POST_PHASES[@]}"' in src
      and 'die "phase $p failed: stop here (collect, then destroy)"' in src, True)


def run(phases, fail=(), skip="", reason=""):
    td = tempfile.mkdtemp(prefix="wf008c-diag-")
    log = os.path.join(td, "calls")
    ev = os.path.join(td, "evidence")
    stub = os.path.join(td, "host")
    with open(stub, "w") as f:
        f.write('#!/bin/bash\necho "self $*" >> "%s"\n' % log)
    os.chmod(stub, os.stat(stub).st_mode | stat.S_IXUSR)
    sh = ('say() { echo "say $*"; }; die() { echo "die $*"; exit 1; }\n'
          'lsh() { shift 2; cat >> "%s"; }\n'           # `lsh sudo /usr/bin/tee -a FILE`: the note goes to the stub evidence
          'STATE="%s"\n%s\n'
          'fake() { echo "run $1" >> "%s"; case " $FAIL " in *" $1 "*) return 1 ;; esac; return 0; }\n'
          'post_diagnostic fake %s\necho "RC $?"') % (ev, td, block, log, " ".join(phases))
    env = {"PATH": "/usr/bin:/bin", "FAIL": " ".join(fail), "G1_SKIP_PHASES": skip}
    if reason:
        env["G1_SKIP_REASON"] = reason
    r = subprocess.run(["bash", "-c", sh, stub], env=env, capture_output=True, text=True)
    calls = open(log).read().split("\n") if os.path.exists(log) else []
    notes = open(ev).read().split("\n") if os.path.exists(ev) else []
    return r.returncode, r.stdout, [c for c in calls if c], [n for n in notes if n]


print("# post_diagnostic")
rc, out, calls, notes = run(["a", "b", "c"])
check("all phases pass: exit 0, every phase run once, no note, no wrapup", (rc, calls, notes),
      (0, ["run a", "run b", "run c"], []))
rc, out, calls, notes = run(["a", "b", "c"], fail=["b"])
check("a failing phase: the window goes on to the next phase", calls, ["run a", "run b", "self guest wrapup", "run c"])
check("a failing phase: the open runs are reconciled before the next phase", "self guest wrapup" in calls, True)
check("a failing phase: recorded FAIL in the evidence", notes, ["G1-EVIDENCE b FAIL diagnostic continuation: phase b failed; the window goes on (G1 stays non-green)"])
check("negative control: a failing phase never exits 0 (never a PASS)", rc, 1)
check("the refusal names the failed phase", "failed: b" in out, True)
rc, out, calls, notes = run(["net", "nonglobal"], skip="net")
check("a skipped phase is never run", "run net" in calls, False)
check("a skipped phase is recorded NOT-RUN with the default reason", notes,
      ["G1-EVIDENCE net NOT-RUN diagnostic continuation: not rerun (already failed; its rerun would repeat a host-directed probe)"])
check("negative control: a skipped phase alone still exits non-zero", (rc, "not run: net" in out), (1, True))
rc, out, calls, notes = run(["net", "x"], skip="net", reason="5.2b security finding")
check("the operator's reason is recorded", notes[0].endswith("(5.2b security finding)"), True)
rc, out, calls, notes = run(["nett", "net", "x"], skip="net")
check("negative control: the skip list matches whole phase names only", ("run nett" in calls, "run net" in calls, len(notes)), (True, False, 1))
rc, out, calls, notes = run(["net", "x"], skip="nte")
check("negative control: a skip name that is no phase (a typo) is refused before anything runs", (rc, calls, "not a phase" in out), (1, [], True))
rc, out, calls, notes = run(["a", "b"], fail=["a", "b"])
check("two failures: both recorded, both reconciled, non-zero", (rc, len(notes), calls.count("self guest wrapup")), (1, 2, 2))

print("\nwf008c-g1-diagnostic: %d passed, %d failed" % (passed, failures))
sys.exit(1 if failures else 0)
