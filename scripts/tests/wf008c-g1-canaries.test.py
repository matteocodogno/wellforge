#!/usr/bin/env python3
"""The G1 canary judge proves ownership by provenance, not by names or counts (WF-008C integration.md §7.62/§7.63).

Old epoch canaries are kept by design (one exited container per same-identity daemon restart, §7.59), so the final 5.7
check and every "nothing left on the daemon" check (left_wf) use `wf008c-g1-node.py canaries`: exactly one canary runs and
it is the runtime record's current canary (id, wf.runtime label, wf.nonce label); every other canary-like container
(canary role label or wf-canary-* name) has exited, carries this runtime's label and the canary role, and its id was
journaled by this runtime (`registered.canary`, `epoch.changed.to`) or is in the record's retained epoch history.

Deterministic, Docker-free: hand-built record, journal and `docker inspect` output.
NEGATIVE CONTROLS: two running canaries; a running look-alike with the right name but another nonce; the current canary
stopped; an exited container with the canary name and role but an id this runtime never journaled; an exited canary of
another runtime; an exited container named wf-canary-* without the role label; a journal line that is not JSON; the
`epoch.changed` of another runtime does not prove provenance. The CLI exits 1 on every problem.
Run: python3 scripts/tests/wf008c-g1-canaries.test.py
"""
import copy
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FAILS = []
RID = "wellforge-node"


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


node = load("g1node", "wf008c-g1-node.py")


def check(desc, ok):
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        FAILS.append(desc)


def cid(n):
    return ("%x" % n) * 64


def ctr(n, running, *, runtime=RID, role="canary", nonce=None, name=None):
    labels = {"wf.runtime": runtime, "wf.nonce": nonce or "n%d" % n}
    if role is not None:
        labels["wf.role"] = role
    return {"Id": cid(n)[:64], "Name": "/" + (name or "wf-canary-%s-%d" % (RID, n)), "State": {"Running": running},
            "Config": {"Labels": labels}}


def fixture():
    record = {"runtime_id": RID, "canary": {"id": cid(3)[:64], "name": "wf-canary-%s-3" % RID, "nonce": "n3", "seq": 3},
              "epochs": [{"id": cid(2)[:64], "seq": 2}, {"id": cid(3)[:64], "seq": 3}]}
    journal = [json.dumps({"ev": "registered", "runtime": RID, "canary": cid(1)[:64]}),
               json.dumps({"ev": "epoch.changed", "runtime": RID, "from": cid(1)[:64], "to": cid(2)[:64]}),
               json.dumps({"ev": "epoch.changed", "runtime": RID, "from": cid(2)[:64], "to": cid(3)[:64]})]
    containers = [ctr(1, False), ctr(2, False), ctr(3, True)]
    return record, journal, containers


def judge(record, journal, containers):
    return node.canary_provenance(record, journal, containers)


def main():
    r, j, c = fixture()
    p, out = judge(r, j, c)
    check("positive: one running current canary, two exited journaled ones, nothing unproven",
          p == [] and out["current"] == cid(3)[:64] and out["historical"] == sorted([cid(1)[:64], cid(2)[:64]])
          and out["unproven"] == [])

    # an exited canary proven only by the retained history (its journal line absent) is still proven
    r2, j2, c2 = fixture()
    j2 = [x for x in j2 if cid(2)[:64] not in json.loads(x).get("to", "")]
    p, out = judge(r2, j2, c2)
    check("positive: an exited canary in the record's retained history is proven without its journal line", p == [])

    def neg(desc, mutate, needle):
        r, j, c = fixture()
        mutate(r, j, c)
        p, _ = judge(r, j, c)
        check("NEGATIVE %s" % desc, any(needle in x for x in p))

    neg("two running canaries", lambda r, j, c: c.append(ctr(4, True)), "not exactly one")
    neg("a running look-alike with the current name but another nonce",
        lambda r, j, c: c.__setitem__(2, ctr(3, True, nonce="forged")), "not the record's current canary")
    neg("the current canary stopped", lambda r, j, c: c.__setitem__(2, ctr(3, False)), "does not run")
    neg("an exited canary-named, canary-labelled container never journaled by this runtime",
        lambda r, j, c: c.append(ctr(9, False)), "no provenance")
    neg("an exited canary of another runtime with a journaled id",
        lambda r, j, c: c.__setitem__(0, ctr(1, False, runtime="other-runtime")), "no provenance")
    neg("an exited wf-canary-* container without the canary role label",
        lambda r, j, c: c.__setitem__(0, ctr(1, False, role=None)), "no provenance")
    neg("a journal line that is not JSON", lambda r, j, c: j.append("{not json"), "not JSON")

    def other_rt(r, j, c):
        j[:] = [x for x in j if json.loads(x).get("ev") != "registered"]
        j.append(json.dumps({"ev": "registered", "runtime": "other-runtime", "canary": cid(1)[:64]}))
    neg("another runtime's journal does not prove provenance", other_rt, "no provenance")

    # the CLI: exit 0 with problems [] on the positive fixture, exit 1 on a negative one
    tmp = tempfile.mkdtemp(prefix="wf008c-g1-canaries-")
    try:
        def cli(record, journal, containers):
            for n, v in (("rec", json.dumps(record)), ("j", "\n".join(journal) + "\n"), ("i", json.dumps(containers))):
                with open(os.path.join(tmp, n), "w") as f:
                    f.write(v)
            p = subprocess.run([sys.executable, "-I", os.path.join(HERE, "wf008c-g1-node.py"), "canaries", "--record",
                                os.path.join(tmp, "rec"), "--journal", os.path.join(tmp, "j"), "--inspect",
                                os.path.join(tmp, "i")], capture_output=True, text=True)
            return p.returncode, json.loads(p.stdout)
        r, j, c = fixture()
        rc, out = cli(r, j, c)
        check("CLI positive: exit 0, problems []", rc == 0 and out["problems"] == [])
        r, j, c = fixture()
        c.append(ctr(9, False))
        rc, out = cli(r, j, c)
        check("CLI NEGATIVE: an unproven canary exits 1 and is listed", rc == 1 and out["unproven"] == ["wf-canary-%s-9" % RID])
        rc, out = cli(r, j, [])
        check("CLI NEGATIVE: no canary at all exits 1", rc == 1 and any("0 running" in x for x in out["problems"]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # the driver uses the provenance judge, not the old name/count rule
    drv = open(os.path.join(HERE, "..", "..", "specs", "20261211-controlled-egress", "g1", "g1-guest.sh")).read()
    check("driver: canary_ok and 5.7 go through canary_judge (the helper's canaries subcommand)",
          "canary_ok() { canary_judge > /dev/null; }" in drv and '"$HELPER" canaries' in drv
          and 'CJ="$(canary_judge)"' in drv)
    check("driver: the old count rule (exactly one canary container in total) is gone",
          "ps -a --filter label=wf.role=canary -q < /dev/null | wc -l" not in drv)
    check("driver: left_wf keeps only the ids canary_judge proved (no name/role exclusion)",
          "!($1 ~ /^wf-canary-/" not in drv and "index(keep" in drv)
    print("\n%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
