#!/usr/bin/env python3
"""The G1 driver's `wait_worker` binds to the run it is called for (WF-008C §7.45: a leftover held plane of an earlier
pass was taken for the new run's worker, so the live K7 judge examined the wrong attempt).

Deterministic: the function is extracted from g1-guest.sh and run under bash with a stub `wfdocker` that answers `ps`
filters and `inspect` labels from a fixed table, and a no-op `sleep`.

NEGATIVE CONTROLS: with a leftover plane of another run present, the unbound call refuses (ambiguous) instead of taking
the leftover; the bound call returns the requested run's worker, never the leftover's; a bound call for a run with no
plane times out.
Run: python3 scripts/tests/wf008c-g1-waitworker.test.py
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DRIVER = os.path.join(os.path.dirname(HERE), "..", "specs", "20261211-controlled-egress", "g1", "g1-guest.sh")
FAILS = []

with open(DRIVER) as f:
    src = f.read()
m = re.search(r"^wait_worker\(\) \{\n.*?^\}\n", src, re.S | re.M)
assert m, "wait_worker not found in g1-guest.sh"
FUNC = m.group(0)

# containers: id kind run attempt
STUB = r'''
CONTAINERS="%s"
sleep() { :; }
wfdocker() {
  if [ "$1" = ps ]; then
    shift; local want=() a
    while [ $# -gt 0 ]; do case "$1" in --filter) want+=("$2"); shift 2 ;; *) shift ;; esac; done
    while read -r id kind run att; do
      [ -n "$id" ] || continue
      local ok=1
      for a in "${want[@]}"; do
        case "$a" in
          label=wf.kind=*) [ "${a#label=wf.kind=}" = "$kind" ] || ok=0 ;;
          label=wf.run=*) [ "${a#label=wf.run=}" = "$run" ] || ok=0 ;;
          label=wf.attempt=*) [ "${a#label=wf.attempt=}" = "$att" ] || ok=0 ;;
        esac
      done
      [ "$ok" = 1 ] && echo "$id"
    done <<< "$CONTAINERS"
    return 0
  fi
  if [ "$1" = inspect ]; then
    local id="${!#}"
    while read -r cid kind run att; do [ "$cid" = "$id" ] && echo "$att"; done <<< "$CONTAINERS"
    return 0
  fi
}
'''


def run(containers, args):
    script = (STUB % containers) + FUNC + 'wait_worker %s\n' % args
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def check(desc, ok, detail=""):
    print("%s %s%s" % ("PASS" if ok else "FAIL", desc, (" (%s)" % (detail,)) if detail and not ok else ""))
    if not ok:
        FAILS.append(desc)


NEW = "e1 egr runNEW attNEW\nw1 wrk runNEW attNEW"
OLD = "e0 egr runOLD attOLD\nw0 wrk runOLD attOLD"

rc, out, err = run(NEW, "30")
check("one plane, unbound: its worker", rc == 0 and out == "w1", (rc, out, err))
rc, out, err = run(OLD + "\n" + NEW, "30 runNEW")
check("leftover plane present, bound to the new run: the new run's worker, never the leftover's",
      rc == 0 and out == "w1", (rc, out, err))
rc, out, err = run(OLD + "\n" + NEW, "30")
check("NEGATIVE: leftover plane present, unbound: refused as ambiguous (not the first relay's worker)",
      rc != 0 and out == "" and "ambiguous" in err, (rc, out, err))
rc, out, err = run(OLD, "9 runNEW")
check("NEGATIVE: bound to a run with no plane: times out, never the leftover's worker", rc != 0 and out == "",
      (rc, out, err))
print("\n%d failure(s)" % len(FAILS))
sys.exit(1 if FAILS else 0)
