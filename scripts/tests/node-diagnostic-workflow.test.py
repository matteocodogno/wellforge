#!/usr/bin/env python3
"""node-diagnostic.yml is exactly ci.yml's two node jobs (WF-008C integration.md §7.63), so a diagnostic CI execution runs
the same node jobs as the integration run and nothing else. NEGATIVE CONTROLS: a step edited in ci.yml but not regenerated,
a third job added to the diagnostic workflow, and a trigger widened beyond `diagnostic/node-*` each fail.
Run: python3 scripts/tests/node-diagnostic-workflow.test.py"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
spec = importlib.util.spec_from_file_location("gen", os.path.join(ROOT, "scripts", "gen-node-diagnostic-workflow.py"))
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)
FAILS = []


def check(desc, ok):
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        FAILS.append(desc)


cur = open(gen.OUT).read()
ci = open(gen.CI).read()
check("node-diagnostic.yml is the generator's output from the current ci.yml", cur == gen.render())
jobs = [l[2:-2] for l in cur.splitlines(keepends=True) if l.startswith("  ") and not l.startswith("   ") and l.rstrip().endswith(":")
        and cur.index(l) > cur.index("\njobs:\n")]
check("exactly the two node jobs", jobs == list(gen.JOBS))
check("trigger: a push to diagnostic/node-* only (no pull_request, no main, no dispatch)",
      "      - 'diagnostic/node-*'\n" in cur and "pull_request" not in cur.split("\njobs:\n")[0]
      and "workflow_dispatch" not in cur.split("\njobs:\n")[0] and "[main]" not in cur.split("\njobs:\n")[0])
for j in gen.JOBS:
    check("job %s is byte-identical to ci.yml's" % j, gen.job_block(ci, j) in cur)

# negative controls
step = "      - name: forgenode-linux-e2e.sh\n"
assert step in ci
check("NEGATIVE an edited ci.yml step without regeneration is drift",
      gen.job_block(ci.replace(step, step.replace("e2e.sh", "e2e.sh (edited)")), "forgenode-linux-e2e") not in cur)
check("NEGATIVE a third job is caught", (cur + "  adapter-smoke:\n    runs-on: x\n") != gen.render())
check("NEGATIVE a widened trigger is caught", cur.replace("'diagnostic/node-*'", "'**'") != gen.render())
print("\n%d failure(s)" % len(FAILS))
sys.exit(1 if FAILS else 0)
