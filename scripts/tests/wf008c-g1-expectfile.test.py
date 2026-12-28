#!/usr/bin/env python3
"""The test-image expected-values file between the host's `push` and the guest's `suites` phase (WF-008C §7.64.5).
Executes the host's exact printf (extracted from g1-host.sh) and the guest's exact `read` line (extracted from
g1-guest.sh) under `set -euo pipefail`, as the guest runs it: the guest must reach the next line with every field set.
NEGATIVE CONTROL: the same read on the unterminated line the first suites window received must stop (set -e), which is
the defect this test pins. Run: python3 scripts/tests/wf008c-g1-expectfile.test.py
"""
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
G1 = os.path.join(HERE, "..", "..", "specs", "20261211-controlled-egress", "g1")
FAILS = []


def check(desc, ok):
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        FAILS.append(desc)


def run(printf_fmt, read_line):
    with tempfile.TemporaryDirectory() as d:
        tex = os.path.join(d, "expect")
        script = ("set -euo pipefail\nTI_SHA=%s TI_ID=sha256:%s TI_RUN=42 TI_GIT=%s\nprintf %s \"$TI_SHA\" \"$TI_ID\" \"$TI_RUN\" \"$TI_GIT\" > %s\n"
                  "unset TI_SHA TI_ID TI_RUN TI_GIT\nTEX=%s\n%s\necho \"reached $TI_SHA $TI_ID $TI_RUN $TI_GIT\"\n"
                  % ("a" * 64, "b" * 64, "c" * 40, printf_fmt, tex, tex, read_line))
        p = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        return p.returncode, p.stdout.strip()


host = open(os.path.join(G1, "g1-host.sh")).read()
guest = open(os.path.join(G1, "g1-guest.sh")).read()
push = host[host.index("push)\n"):host.index("guest)\n")]
fmt = re.search(r"printf ('%s %s %s %s[^']*') \"\$TI_SHA\" \"\$TI_ID\" \"\$TI_RUN\" \"\$TI_GIT\" \| lsh", push).group(1)
rd = re.search(r"^\s*(read -r TI_SHA TI_ID TI_RUN TI_GIT < \"\$TEX\")$", guest, re.M).group(1)
rc, out = run(fmt, rd)
check("host push format %s + guest `%s` under set -e: the guest reaches the next line" % (fmt, rd), rc == 0 and out.startswith("reached "))
check("every field arrives intact", out == "reached %s sha256:%s 42 %s" % ("a" * 64, "b" * 64, "c" * 40))
rc2, out2 = run("'%s %s %s %s'", rd)
check("NEGATIVE: the unterminated line (the first suites window) stops the guest under set -e", rc2 != 0 and "reached" not in out2)
print("wf008c-g1-expectfile: %d failure(s)" % len(FAILS))
sys.exit(1 if FAILS else 0)
