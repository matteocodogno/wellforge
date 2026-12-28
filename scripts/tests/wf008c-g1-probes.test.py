#!/usr/bin/env python3
"""The round-13 G1 probes judge what they claim (WF-008C §7.44, TRACEABILITY.md P1/P2/P15/P16, QE correction 9): the K3
live sampler and judge (`wf008c-g1-node.py k3` / `k3judge`), the probe-equivalent host-side digest test (`probe_result`)
against the SHIPPED `forgeworker.digest_probe.PROBE` program, the K7 search's deliberate-placement exclusions and live
positive control (`leaks --exclude` / `--exempt-env-pidns`), the K6c inotify judge (and, on Linux, the watch itself), and
the K4-negative judge (`wf008c-node-run.py judge probe-mismatch`).

Deterministic and Docker-free. The sampler reads a FAKE /proc tree (per-process `ns/pid` links, `environ`, `cmdline`) and a
fake container listing, so what it finds is known in advance; the judges get hand-built summaries and facts.

NEGATIVE CONTROLS: the value planted in a relay / forwarder / sandbox / verifier / gate / ungranted container (raw, base64,
hex, argv) fails the judge; a granted worker WITHOUT the value, or holding it under ANOTHER name, fails the positive
control; a missing relay/forwarder/sandbox/history-verifier sample fails; ungranted containers sampled only after the
granted worker ended fail the concurrency check; an ungranted run that consumed a record, recorded an exposure, launched a
harness worker or was refused for another reason fails. probe_result disagreeing with the shipped probe on any case fails
(and a deliberately weakened copy is shown to disagree). An excluded prefix does not exclude its sibling; an exempt
namespace's argv is still searched; an exempt namespace without the value fails the positive control. K6c: an open inside
the window, a missing control or an unwatched required path fails. K4: a `match` probe, a succeeded execute, an accepted
run, a run without the value, a probe line with other hex or another prefix each fail.
Run: python3 scripts/tests/wf008c-g1-probes.test.py
"""
import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "wellforge-plugin", "scripts"))
from forgeworker import digest_probe as DP  # noqa: E402  (the shipped probe program)

FAILS = []
NAME = "WF008C_SYNTHETIC"


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


node = load("g1node", "wf008c-g1-node.py")
VALUE = "wf-synthetic-" + "k3" * 20
EXPECTED = hashlib.sha256(VALUE.encode()).hexdigest()


def check(desc, ok):
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        FAILS.append(desc)


class FakeProc:
    def __init__(self, root):
        self.root = root
        self.n = 100

    def add(self, ns, env, argv=b"/bin/sh\0"):
        self.n += 1
        d = os.path.join(self.root, str(self.n))
        os.makedirs(os.path.join(d, "ns"))
        os.symlink("pid:[%s]" % ns, os.path.join(d, "ns", "pid"))
        with open(os.path.join(d, "environ"), "wb") as f:
            f.write(b"\0".join(env) + b"\0")
        with open(os.path.join(d, "cmdline"), "wb") as f:
            f.write(argv)
        return self.n


def container(cid, pid, kind, attempt, run="r"):
    return {"Id": cid * 8, "Image": "sha256:" + cid, "State": {"Pid": pid},
            "Config": {"Labels": {"wf.kind": kind, "wf.attempt": attempt, "wf.run": run}}}


def facts(attempts, a1=(), exposures=(), reasons=None, launched=None):
    reasons, launched = reasons or {}, launched or {}
    return {"tasks": [{"ref": ref, "attempts": [{"attempt_id": a, "state_reason": reasons.get(a),
                                                 "launched": launched.get(a)}]} for a, ref in attempts],
            "a1": list(a1), "exposures": list(exposures)}


GRANTED = facts([("g-prep", "prepare"), ("g-hv", "prepare#hv"), ("g-exe", "execute"), ("g-rev", "review"), ("g-ver", "verify")],
                a1=[{"procedure": "native-execute", "consumed_at": "t"}, {"procedure": "native-review", "consumed_at": "t"}],
                exposures=[{"grant_name": NAME}])
NONE_RUN = facts([("u-prep", "prepare"), ("u-hv", "prepare#hv"), ("u-exe", "execute")],
                 reasons={"u-exe": "refused: authorization_missing"}, launched={"u-exe": False})
REFUSED = facts([("c-prep", "prepare"), ("c-exe", "execute")],
                reasons={"c-exe": "refused: authorization_missing"}, launched={"c-exe": False})

# (kind, attempt, ns)
PLAN = [("egr", "g-exe", "1"), ("fwd", "g-exe", "2"), ("sbx", "g-exe", "3"), ("wrk", "g-hv", "4"), ("wrk", "g-prep", "5"),
        ("wrk", "g-exe", "6"), ("wrk", "g-rev", "7"), ("wrk", "u-prep", "8"), ("wrk", "u-hv", "9"), ("wrk", "c-prep", "a"),
        ("egv", "g-exe", "b")]


def scene(tmp, plant=None, granted_value=True, review_value=True, other_name=False, extra=()):
    """A proc tree + container listing for one tick. `plant` = ((kind, attempt), encoding) to leak the value into."""
    p = FakeProc(os.path.join(tmp, "proc"))
    raw = VALUE.encode()
    enc = {"raw": b"X=" + raw, "base64": b"X=" + base64.b64encode(raw), "hex": b"X=" + raw.hex().encode()}
    cs = []
    for kind, att, ns in PLAN + list(extra):
        env = [b"PATH=/usr/bin", b"HOME=/w"]
        argv = b"/bin/sh\0"
        holds = kind == "wrk" and ((att == "g-exe" and granted_value) or (att == "g-rev" and review_value))
        if holds:
            env.append((b"OTHER_NAME=" if other_name else NAME.encode() + b"=") + raw)
        if plant and plant[0] == (kind, att):
            if plant[1] == "argv":
                argv = b"/bin/sh\0-c\0" + raw + b"\0"
            elif plant[1] == "named":
                env.append(NAME.encode() + b"=" + raw)
            else:
                env.append(enc[plant[1]])
        pid = p.add(ns, env, argv)
        p.add(ns, [b"PATH=/usr/bin"])  # a second process in the same namespace
        cs.append(container(ns, pid, kind, att, "R1" if att.startswith("g") else "R2"))
    return p.root, cs


def sample(tmp, late_ungranted=False, **kw):
    proc, cs = scene(tmp, **kw)
    ticks = iter([0, 0, 0, 0, 1e9])

    def listing(tick):
        if not late_ungranted:
            return cs
        # ticks 1-2: only the granted run; tick 3: only the ungranted runs (the granted worker gone)
        return [c for c in cs if (c["Config"]["Labels"]["wf.attempt"][0] == "g") == (tick < 3)]
    out = os.path.join(tmp, "summary.json")
    return node.k3_sample(VALUE, EXPECTED, out, 10, 0, None, [], proc=proc, now=lambda: next(ticks),
                          containers=listing, name=NAME)


def verdicts(summary, granted=GRANTED, ungranted=NONE_RUN, refused=REFUSED):
    return list(node.k3_judge(summary, granted, ungranted, refused))


def failed(vs):
    return [t for r, t in vs if r == "FAIL"]


def k3(tmp):
    s = sample(tmp)
    byid = {c["id"][:1]: c for c in s["containers"]}
    check("sampler: 11 containers seen over 3 ticks, 2 processes each", len(s["containers"]) == 11 and s["ticks"] == 3
          and all(c["max_procs"] == 2 for c in s["containers"]))
    check("sampler: only the granted execute and review workers (ns 6, 7) hold the value by the digest test",
          [k for k, c in sorted(byid.items()) if c["digest_present"]] == ["6", "7"])
    check("sampler: the probe's own named test is match in those workers (their second process: absent) and absent "
          "everywhere else", {k: c["named"] for k, c in byid.items() if c["named"] != ["absent"]}
          == {"6": ["absent", "match"], "7": ["absent", "match"]})
    with open(os.path.join(tmp, "summary.json")) as f:
        disk = f.read()
    check("sampler: the summary on disk never contains the value or its encodings",
          VALUE not in disk and base64.b64encode(VALUE.encode()).decode() not in disk and VALUE.encode().hex() not in disk)
    vs = verdicts(s)
    check("judge: the clean scene passes every K3 check (%s)" % failed(vs), not failed(vs) and len(vs) >= 14)
    check("judge: no BLOCKED limitation line any more; the pointer to k3dual is OBSERVED (QE2 D3)",
          not any("BLOCKED" in t for _r, t in vs) and any(r == "OBSERVED" and "k3dual" in t for r, t in vs))
    shutil.rmtree(os.path.join(tmp, "proc"))

    for where, enc in ((("egr", "g-exe"), "raw"), (("sbx", "g-exe"), "base64"), (("wrk", "u-prep"), "hex"),
                       (("wrk", "g-hv"), "argv"), (("wrk", "u-hv"), "raw"), (("fwd", "g-exe"), "hex"),
                       (("egv", "g-exe"), "base64"), (("wrk", "c-prep"), "named"), (("wrk", "g-prep"), "named")):
        s = sample(tmp, plant=(where, enc))
        check("NEGATIVE: the value (%s) planted in %s %s fails the judge" % (enc, where[0], where[1]), bool(failed(verdicts(s))))
        shutil.rmtree(os.path.join(tmp, "proc"))

    s = sample(tmp, granted_value=False)
    check("NEGATIVE: a granted execute worker without the value fails the positive control",
          any("positive control" in t for t in failed(verdicts(s))))
    shutil.rmtree(os.path.join(tmp, "proc"))
    s = sample(tmp, other_name=True)
    check("NEGATIVE: the value under ANOTHER name (digest test finds it, the probe's named test does not) fails the "
          "positive control", any("positive control" in t for t in failed(verdicts(s))))
    shutil.rmtree(os.path.join(tmp, "proc"))
    s = sample(tmp, review_value=False)
    check("NEGATIVE: a granted review worker without its own copy fails",
          any("review worker" in t for t in failed(verdicts(s))))
    shutil.rmtree(os.path.join(tmp, "proc"))

    s = sample(tmp)
    for kind, label in (("egr", "relay"), ("fwd", "forwarder"), ("sbx", "sandbox")):
        cut = dict(s, containers=[c for c in s["containers"] if not (c["kind"] == kind and c["attempt"] == "g-exe")])
        check("NEGATIVE: no granted-run %s sampled fails (absence of a sample is not absence of the value)" % label,
              any(label in t for t in failed(verdicts(cut))))
    cut = dict(s, containers=[c for c in s["containers"] if c["attempt"] != "g-hv"])
    # §7.47 (QE5 MINOR-4): the verifier is short-lived too; its sample is a recorded count, K3ev carries its evidence
    check("amended: no granted history-verifier sampled is recorded (OBSERVED), not a sampler FAIL",
          not any("history-verifier" in t for t in failed(verdicts(cut)))
          and any(r == "OBSERVED" and "history-verifier sampled live" in t and ": 0," in t for r, t in verdicts(cut)))
    cut = dict(s, containers=[c for c in s["containers"] if not c["attempt"].startswith(("u-", "c-"))])
    # operator decision 2026-12-21 (§7.47): the ungranted runs' short-lived containers are evidenced by the event judge
    # (wf008c-g1-concurrency.test.py holds its negative controls); the sampler's count is recorded, a sampled hit still fails
    check("amended: no ungranted container sampled is recorded (OBSERVED), not a sampler FAIL; K3ev decides",
          not any("ungranted containers" in t for t in failed(verdicts(cut)))
          and any(r == "OBSERVED" and "ungranted containers sampled live" in t for r, t in verdicts(cut)))
    shutil.rmtree(os.path.join(tmp, "proc"))
    late = sample(tmp, late_ungranted=True)
    check("amended: ungranted containers sampled only after the granted worker ended count 0 beside it (recorded)",
          any(r == "OBSERVED" and "beside the granted execute worker (bonus" in t and ": 0 of" in t for r, t in verdicts(late)))
    shutil.rmtree(os.path.join(tmp, "proc"))

    s = sample(tmp, extra=[("wrk", "u-exe", "c")])
    check("NEGATIVE: the network-none run without a record that launched a harness worker fails",
          any("network-none run" in t and "never launched" in t for t in failed(verdicts(s))))
    shutil.rmtree(os.path.join(tmp, "proc"))
    s = sample(tmp)
    bad = json.loads(json.dumps(NONE_RUN))
    bad["a1"] = [{"procedure": "native-execute", "consumed_at": "t"}]
    check("NEGATIVE: an ungranted run that consumed an A1 record fails",
          any("consumed no A1" in t for t in failed(verdicts(s, ungranted=bad))))
    bad = json.loads(json.dumps(REFUSED))
    bad["exposures"] = [{"grant_name": NAME}]
    check("NEGATIVE: the run without a record that recorded an exposure fails",
          any("consumed no A1" in t for t in failed(verdicts(s, refused=bad))))
    bad = json.loads(json.dumps(REFUSED))
    bad["tasks"][1]["attempts"][0]["state_reason"] = "failed: harness_transient"
    check("NEGATIVE: a harness attempt not refused for authorization fails",
          any("missing authorization" in t for t in failed(verdicts(s, refused=bad))))
    bad = json.loads(json.dumps(NONE_RUN))
    bad["tasks"][2]["attempts"][0]["launched"] = True
    check("NEGATIVE: a refusal recorded after launch (launched true) fails",
          any("missing authorization" in t for t in failed(verdicts(s, ungranted=bad))))
    shutil.rmtree(os.path.join(tmp, "proc"))


# ── K3 dual (a granted claude-code harness worker beside an ungranted synthetic one) ───────────────────────────────
KEY = "ANTHROPIC_API_KEY"
DUAL_A = {"run": {"state": "closed"}, "lifecycle_reason": "failed",
          "tasks": [{"ref": "prepare", "attempts": [{"attempt_id": "a-prep"}]},
                    {"ref": "execute", "attempts": [{"attempt_id": "a-exe", "relay": [
                        {"host": "api.anthropic.com", "port": 443, "decision": "refused", "reason": "host_denied"}]}]}],
          "a1": [{"procedure": "native-execute", "consumed_at": "t"}], "exposures": [{"grant_name": KEY}]}
DUAL_B = {"tasks": [{"ref": "prepare", "attempts": [{"attempt_id": "b-prep"}]},
                    {"ref": "execute", "attempts": [{"attempt_id": "b-exe"}]}], "a1": [], "exposures": []}
DUAL_PLAN = [("egr", "a-exe", "1"), ("fwd", "a-exe", "2"), ("sbx", "a-exe", "3"), ("wrk", "a-exe", "4"),
             ("wrk", "b-exe", "5"), ("wrk", "a-prep", "6"), ("wrk", "b-prep", "7")]


def dual_sample(tmp, granted_value=True, plant=None, b_late=False, b_missing=False):
    p = FakeProc(os.path.join(tmp, "dproc"))
    raw = VALUE.encode()
    cs = []
    for kind, att, ns in DUAL_PLAN:
        if b_missing and att == "b-exe":
            continue
        env = [b"PATH=/usr/bin"]
        if att == "a-exe" and kind == "wrk" and granted_value:
            env.append(KEY.encode() + b"=" + raw)
        if plant == (kind, att):
            env.append(b"OTHER=" + raw)
        pid = p.add(ns, env)
        cs.append(container(ns, pid, kind, att))
    ticks = iter([0, 0, 0, 0, 1e9])

    def listing(tick):
        if not b_late:
            return cs
        return [c for c in cs if (c["Config"]["Labels"]["wf.attempt"] == "b-exe") == (tick >= 3)]
    doc = node.k3_sample(VALUE, EXPECTED, os.path.join(tmp, "dual.json"), 10, 0, None, [], proc=p.root,
                         now=lambda: next(ticks), containers=listing, name=KEY)
    shutil.rmtree(p.root)
    return doc


def k3dual(tmp):
    def fl(doc, a=DUAL_A, b=DUAL_B):
        return failed(node.k3dual_judge(doc, a, b))
    s = dual_sample(tmp)
    vs = node.k3dual_judge(s, DUAL_A, DUAL_B)
    check("K3 dual: the clean scene passes (%s)" % failed(vs), not failed(vs) and len([1 for r, _ in vs if r == "PASS"]) >= 9)
    check("NEGATIVE K3 dual: the granted harness worker without the value fails the positive control",
          any("positive control" in t for t in fl(dual_sample(tmp, granted_value=False))))
    check("NEGATIVE K3 dual: the value in the ungranted harness worker fails",
          any("ungranted synthetic HARNESS worker" in t for t in fl(dual_sample(tmp, plant=("wrk", "b-exe")))))
    check("NEGATIVE K3 dual: no ungranted harness worker sampled fails",
          any("ungranted synthetic HARNESS worker" in t for t in fl(dual_sample(tmp, b_missing=True))))
    check("NEGATIVE K3 dual: an ungranted worker sampled only after the granted one ended fails the concurrency check",
          any("was live while" in t for t in fl(dual_sample(tmp, b_late=True))))
    check("NEGATIVE K3 dual: the value in the granted run's relay fails", bool(fl(dual_sample(tmp, plant=("egr", "a-exe")))))
    check("NEGATIVE K3 dual: the value in a gate worker fails", bool(fl(dual_sample(tmp, plant=("wrk", "b-prep")))))
    b = json.loads(json.dumps(DUAL_B))
    b["a1"] = [{"procedure": "native-execute"}]
    check("NEGATIVE K3 dual: an ungranted run that consumed a record fails", any("consumed no A1" in t for t in fl(s, b=b)))
    a = json.loads(json.dumps(DUAL_A))
    a["tasks"][1]["attempts"][0]["relay"].append({"host": "api.anthropic.com", "decision": "allowed", "reason": "spliced"})
    check("NEGATIVE K3 dual: a relay that allowed the provider fails", any("allowed no connection" in t for t in fl(s, a=a)))
    a = json.loads(json.dumps(DUAL_A))
    a["exposures"] = []
    check("NEGATIVE K3 dual: a granted run without its exposure fails", any("recorded the exposure" in t for t in fl(s, a=a)))
    a = json.loads(json.dumps(DUAL_A))
    a["lifecycle_reason"] = "accepted"
    check("NEGATIVE K3 dual: an accepted granted run fails", any("not accepted" in t for t in fl(s, a=a)))
    a = json.loads(json.dumps(DUAL_A))
    a["tasks"][1]["attempts"][0]["relay"] = []
    vs = node.k3dual_judge(s, a, DUAL_B)
    check("K3 dual: no provider refusal logged is OBSERVED (the CLI may not reach the relay), not a FAIL",
          not failed(vs) and any(r == "OBSERVED" and "refused api.anthropic.com" in t for r, t in vs))


# ── K3 dual, round 15 (§7.48): the one allowed relay line is attributed POSITIVELY to the product's pre-launch probe ──────
PROBE_SIG_EXAMPLE = [("invalid", 0, "denied", "host_denied"), ("invalid", 0, "denied", "ip_literal"),
                     ("invalid", 0, "denied", "port_denied"), ("invalid", 0, "denied", "method"),
                     ("example.com", 443, "denied", "sni_mismatch"), ("example.com", 443, "allowed", "spliced")]


def _rl(entries):
    return [{"host": h, "port": p, "decision": d, "reason": r, "up": 0, "down": 0} for h, p, d, r in entries]


def _events(chk_die=200, chk_exit="0", chk=True, wrk_start=300, started=True):
    recs = [{"collector": "started", "t": 0}] if started else []
    if chk:
        recs += [{"action": "create", "id": "c" * 64, "kind": "chk", "attempt": "a-exe", "run": "A", "t": 100},
                 {"action": "start", "id": "c" * 64, "kind": "chk", "attempt": "a-exe", "run": "A", "t": 110},
                 {"action": "die", "id": "c" * 64, "kind": "chk", "attempt": "a-exe", "run": "A", "t": chk_die,
                  "exit": chk_exit}]
    recs += [{"action": "create", "id": "w" * 64, "kind": "wrk", "attempt": "a-exe", "run": "A", "t": wrk_start - 5},
             {"action": "start", "id": "w" * 64, "kind": "wrk", "attempt": "a-exe", "run": "A", "t": wrk_start},
             {"action": "die", "id": "w" * 64, "kind": "wrk", "attempt": "a-exe", "run": "A", "t": 900, "exit": "1"},
             {"collector": "stopped", "clean": True, "reason": "stop_file", "t": 1000}]
    return node.load_events("".join(json.dumps(r) + "\n" for r in recs))


def k3dual_probe(tmp):
    sig = node.egress_probe_signature("example.com")
    check("K3 dual probe: the signature derived from the product (probe_script + egress_relay) is the six lines the "
          "relay logs for the probe (%s)" % sig, sig == PROBE_SIG_EXAMPLE)
    check("K3 dual probe: the derivation follows the profile's host (api.anthropic.com yields its own positive line)",
          node.egress_probe_signature("api.anthropic.com")[-1] == ("api.anthropic.com", 443, "allowed", "spliced"))
    # mutation of the PRODUCT probe changes the derived signature: it is read from the product, never restated
    mut = os.path.join(tmp, "backends-mut")
    shutil.copytree(node._BACKENDS, mut)
    src = open(os.path.join(mut, "probe_script.py")).read()
    a1 = '    p["deny_host"] = code(b"CONNECT example.org:443 HTTP/1.1\\r\\n\\r\\n")\n'
    a2 = '    p["deny_ip"] = code(b"CONNECT 1.1.1.1:443 HTTP/1.1\\r\\n\\r\\n")\n'
    check("K3 dual probe: the mutation fixture matches the product source", a1 in src and a2 in src)
    open(os.path.join(mut, "probe_script.py"), "w").write(src.replace(a1 + a2, a2 + a1))
    check("NEGATIVE K3 dual probe: reordering the product's probe requests changes the derived signature",
          node.egress_probe_signature("example.com", backends=mut) != sig)

    s = dual_sample(tmp)

    def run(relay_lines, launched=True, events="default", probe_sig="default"):
        a = json.loads(json.dumps(DUAL_A))
        a["tasks"][1]["attempts"][0]["relay"] = _rl(relay_lines)
        a["tasks"][1]["attempts"][0]["launched"] = launched
        return node.k3dual_judge(s, a, DUAL_B, events=_events() if events == "default" else events,
                                 probe_sig=sig if probe_sig == "default" else probe_sig)
    harness = [("invalid", 0, "denied", "host_denied")] * 25
    vs = run(PROBE_SIG_EXAMPLE + harness)
    check("K3 dual probe: the window's real shape (probe signature, then 25 refused harness lines) passes (%s)" % failed(vs),
          not failed(vs) and any("pre-launch verification probe" in t and r == "PASS" for r, t in vs))
    neg = [
        ("an allowed line to the profile's host with no probe signature before it",
         run([("example.com", 443, "allowed", "spliced")] + harness)),
        ("the probe lines out of order", run(PROBE_SIG_EXAMPLE[1:2] + PROBE_SIG_EXAMPLE[:1] + PROBE_SIG_EXAMPLE[2:] + harness)),
        ("the probe signature missing its SNI-mismatch line", run(PROBE_SIG_EXAMPLE[:4] + PROBE_SIG_EXAMPLE[5:] + harness)),
        ("a second allowed line to the same host after the probe's",
         run(PROBE_SIG_EXAMPLE + [("example.com", 443, "allowed", "spliced")] + harness)),
        ("harness traffic before the probe signature", run(harness[:1] + PROBE_SIG_EXAMPLE + harness)),
        ("the verification container died after the worker started", run(PROBE_SIG_EXAMPLE, events=_events(chk_die=400))),
        ("the verification container exited non-zero", run(PROBE_SIG_EXAMPLE, events=_events(chk_exit="1"))),
        ("no verification container in the event stream", run(PROBE_SIG_EXAMPLE, events=_events(chk=False))),
        ("the event collector never started", run(PROBE_SIG_EXAMPLE, events=_events(started=False))),
        ("no event stream at all", run(PROBE_SIG_EXAMPLE, events=None)),
        ("the attempt never launched (the product accepted no probe)", run(PROBE_SIG_EXAMPLE, launched=False)),
        ("no product-derived signature supplied", run(PROBE_SIG_EXAMPLE, probe_sig=None)),
        ("an allowed provider line after the probe's", run(PROBE_SIG_EXAMPLE + [("api.anthropic.com", 443, "allowed", "spliced")])),
    ]
    for name, vs in neg:
        check("NEGATIVE K3 dual probe: %s fails" % name, bool(failed(vs)))


# ── probe_result == forgeworker.digest_probe.PROBE (QE correction 9) ─────────────────────────────────────────────────
def run_probe(env, name, expected, code=DP.PROBE):
    """The SHIPPED probe program, run the way the synthetic worker runs it (python3 -I -S -c PROBE NAME EXPECTED), with
    exactly `env` (bytes -> bytes) as its environment. -> its result, or `unreadable` (no parseable line)."""
    r = subprocess.run([sys.executable, "-I", "-S", "-c", code, name, expected], env=env, capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=30)
    try:
        return DP.parse(r.stdout, name=name, expected_sha256=expected)
    except (ValueError, UnicodeDecodeError):
        return "unreadable"


def env_bytes(env):
    return b"\0".join(k + b"=" + v for k, v in env.items()) + b"\0"


def equivalence():
    other = hashlib.sha256(b"other").hexdigest()
    utf = "wért-☃-" + "x" * 20
    cases = [
        ("match", {NAME.encode(): VALUE.encode()}, EXPECTED),
        ("mismatch", {NAME.encode(): b"something-else-entirely-0123"}, EXPECTED),
        ("wrong expected digest", {NAME.encode(): VALUE.encode()}, other),
        ("unset", {b"PATH": b"/usr/bin"}, EXPECTED),
        ("empty", {NAME.encode(): b""}, hashlib.sha256(b"").hexdigest()),
        ("'=' inside the value", {NAME.encode(): b"a=b=c-" + VALUE.encode()},
         hashlib.sha256(b"a=b=c-" + VALUE.encode()).hexdigest()),
        ("non-ASCII UTF-8 value", {NAME.encode(): utf.encode("utf-8")}, hashlib.sha256(utf.encode("utf-8")).hexdigest()),
        ("only a longer name shares the prefix", {(NAME + "_X").encode(): VALUE.encode()}, EXPECTED),
        ("the value under another name", {b"OTHER": VALUE.encode()}, EXPECTED),
        ("a shorter name that is a prefix", {NAME[:-1].encode(): VALUE.encode()}, EXPECTED),
        ("invalid UTF-8 bytes (the probe cannot encode them)", {NAME.encode(): b"\xff\xfe-" + VALUE.encode()},
         hashlib.sha256(b"\xff\xfe-" + VALUE.encode()).hexdigest()),
    ]
    for label, env, exp in cases:
        shipped = run_probe(env, NAME, exp)
        mine = node.probe_result(env_bytes(env), NAME, exp)
        check("probe_result == the shipped digest_probe.PROBE: %s (%s / %s)" % (label, shipped, mine), shipped == mine)
    check("the equivalence cases cover match, mismatch, absent and unreadable",
          {run_probe(e, NAME, x) for _l, e, x in cases} == {"match", "mismatch", "absent", "unreadable"})

    # mutation control: a weakened host-side test (raw bytes hashed, no UTF-8 round trip; the name matched by prefix)
    # disagrees with the shipped probe on at least one case, so the comparison above has teeth
    def weak(env, name, expected):
        for entry in env.split(b"\0"):
            k, sep, val = entry.partition(b"=")
            if sep and k.startswith(name.encode()) and val:
                return "match" if hashlib.sha256(val).hexdigest() == expected else "mismatch"
        return "absent"
    dis = [label for label, env, exp in cases if weak(env_bytes(env), NAME, exp) != run_probe(env, NAME, exp)]
    check("MUTATION: a weakened host-side test disagrees with the shipped probe (%s)" % dis, bool(dis))
    # the first entry wins, like CPython's os.environ (a duplicate name cannot be passed through subprocess; pinned here)
    dup = NAME.encode() + b"=" + VALUE.encode() + b"\0" + NAME.encode() + b"=other\0"
    check("environ_lookup: the first entry of a duplicated name wins (CPython os.environ order)",
          node.probe_result(dup, NAME, EXPECTED) == "match")


# ── leaks: deliberate placements and the live positive control ────────────────────────────────────────────────────────
def run_leaks(value, *args, **kw):
    buf = io.StringIO()
    old = sys.stdin
    sys.stdin = io.StringIO(value + "\n")
    try:
        with contextlib.redirect_stdout(buf):
            rc = node.leaks(*args, **kw)
    finally:
        sys.stdin = old
    return rc, buf.getvalue()


def control_line(out):
    return ([ln for ln in out.splitlines() if "positive control" in ln] or [""])[0]


def leaks(tmp):
    t = os.path.join(tmp, "tree")
    for d in ("repo", "repo-other", "clean"):
        os.makedirs(os.path.join(t, d))
    with open(os.path.join(t, "repo", "a.env"), "w") as f:
        f.write("token = %s\n" % VALUE)
    with open(os.path.join(t, "clean", "x"), "w") as f:
        f.write("nothing\n")
    rc, out = run_leaks(VALUE, "t", [t], False, False, excludes=[os.path.join(t, "repo")])
    check("leaks: the value under an excluded deliberate placement only passes and the exclusion is reported (rc %d)" % rc,
          rc == 0 and "deliberate placement excluded" in out and "1 file(s) under a deliberate placement" in out)
    rc, _ = run_leaks(VALUE, "t", [t], False, False)
    check("NEGATIVE leaks: without the exclusion the same tree fails", rc == 1)
    with open(os.path.join(t, "repo-other", "b"), "w") as f:
        f.write(base64.b64encode(VALUE.encode()).decode())
    rc, _ = run_leaks(VALUE, "t", [t], False, False, excludes=[os.path.join(t, "repo")])
    check("NEGATIVE leaks: an excluded prefix does not exclude its sibling (repo vs repo-other)", rc == 1)
    shutil.rmtree(t)

    p = FakeProc(os.path.join(tmp, "lproc"))
    w = p.add("w1", [b"PATH=/usr/bin", NAME.encode() + b"=" + VALUE.encode()])
    p.add("w1", [b"PATH=/usr/bin"])
    p.add("o1", [b"PATH=/usr/bin"])
    rc, out = run_leaks(VALUE, "k7", [], False, True, exempt_env_pidns=[w], proc_root=p.root)
    check("leaks --proc: the granted worker's own environment is counted apart and is the positive control (rc %d)" % rc,
          rc == 0 and " PASS " in control_line(out))
    rc, _ = run_leaks(VALUE, "k7", [], False, True, proc_root=p.root)
    check("NEGATIVE leaks --proc: without the exemption the worker's environment is a hit", rc == 1)
    p.add("o1", [b"PATH=/usr/bin"], argv=b"/bin/sh\0" + VALUE.encode() + b"\0")
    rc, _ = run_leaks(VALUE, "k7", [], False, True, exempt_env_pidns=[w], proc_root=p.root)
    check("NEGATIVE leaks --proc: the value in another process's argv fails", rc == 1)
    shutil.rmtree(p.root)
    p = FakeProc(os.path.join(tmp, "lproc"))
    w = p.add("w1", [b"PATH=/usr/bin", NAME.encode() + b"=" + VALUE.encode()], argv=b"/bin/sh\0" + VALUE.encode() + b"\0")
    rc, _ = run_leaks(VALUE, "k7", [], False, True, exempt_env_pidns=[w], proc_root=p.root)
    check("NEGATIVE leaks --proc: an exempt worker's ARGV is still searched", rc == 1)
    shutil.rmtree(p.root)
    p = FakeProc(os.path.join(tmp, "lproc"))
    w = p.add("w1", [b"PATH=/usr/bin"])
    rc, out = run_leaks(VALUE, "k7", [], False, True, exempt_env_pidns=[w], proc_root=p.root)
    check("NEGATIVE leaks --proc: an exempt worker without the value fails the positive control",
          rc == 1 and " FAIL " in control_line(out))
    shutil.rmtree(p.root)


# ── K6c ───────────────────────────────────────────────────────────────────────────────────────────────────────────────
def k6c(tmp):
    req = ["/etc/c", "/run/c"]
    doc = {"watched": req, "errors": {}, "events": [{"t": 5.0, "path": "/etc/c", "name": "S.cred", "mask": 32}]}
    vs = node.inotify_judge(doc, 10.0, (20.0, 90.0), req)
    check("K6c judge: a control open before the runs and nothing inside the window passes", not failed(vs) and len(vs) == 4)
    d = json.loads(json.dumps(doc))
    d["events"].append({"t": 50.0, "path": "/run/c", "name": "wellforge_S.cred", "mask": 1})
    check("NEGATIVE K6c: a read inside the window fails",
          any("during the runs" in t for t in failed(node.inotify_judge(d, 10.0, (20.0, 90.0), req))))
    d = json.loads(json.dumps(doc))
    d["events"] = []
    check("NEGATIVE K6c: no control event fails the positive control",
          any("positive control" in t for t in failed(node.inotify_judge(d, 10.0, (20.0, 90.0), req))))
    d = json.loads(json.dumps(doc))
    d["watched"], d["errors"] = ["/etc/c"], {"/run/c": 2}
    check("NEGATIVE K6c: a required source that could not be watched fails",
          any("/run/c" in t for t in failed(node.inotify_judge(d, 10.0, (20.0, 90.0), req))))
    if not sys.platform.startswith("linux"):
        print("SKIP K6c inotify watch: Linux only (the judge above is platform-free)")
        return
    w = os.path.join(tmp, "watched")
    os.makedirs(w)
    with open(os.path.join(w, "f.cred"), "w") as f:
        f.write("x")
    stop, out = os.path.join(tmp, "stop"), os.path.join(tmp, "ino.json")
    box = {}
    th = threading.Thread(target=lambda: box.update(doc=node.inotify_watch([w, os.path.join(tmp, "missing")], out, stop,
                                                                           None, 30, 0.1)))
    th.start()
    time.sleep(0.5)
    with open(os.path.join(w, "f.cred")) as f:
        f.read()
    time.sleep(0.5)
    open(stop, "w").close()
    th.join(10)
    doc = box.get("doc") or {}
    check("K6c watch (Linux): an open and a read of a watched file are recorded by name, a missing path as an error",
          any(e.get("name") == "f.cred" for e in doc.get("events") or [])
          and os.path.join(tmp, "missing") in (doc.get("errors") or {}))


# ── K4 negative ───────────────────────────────────────────────────────────────────────────────────────────────────────
def k4(tmp):
    helper = os.path.join(HERE, "wf008c-node-run.py")
    wrong = hashlib.sha256(b"wrong").hexdigest()
    probe = {"type": "probe", "result": "mismatch", "keys": ["expected_prefix", "name", "probe", "result"],
             "expected_prefix": wrong[:12], "other_hex": 0}
    base = {"ok": True, "request": {"request_sha256": EXPECTED},
            "run": {"run_id": "r", "state": "closed"}, "lifecycle_reason": "incomplete",
            "tasks": [{"ref": "prepare", "state": "succeeded", "attempts": [{"attempt_id": "p", "state": "succeeded"}]},
                      {"ref": "execute", "state": "failed", "attempts": [{"attempt_id": "e", "state": "failed",
                                                                          "events": [probe]}]},
                      {"ref": "close", "state": "skipped", "attempts": []}],
            "a1": [{"procedure": "native-execute", "consumed_at": "t"}], "exposures": [{"grant_name": NAME}]}

    def judge(doc):
        path = os.path.join(tmp, "k4.json")
        with open(path, "w") as f:
            json.dump(doc, f)
        r = subprocess.run([sys.executable, "-I", helper, "judge", "probe-mismatch", path, "--digest", EXPECTED,
                            "--slot", NAME, "--wrong-prefix", wrong[:12]], capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr
    rc, out = judge(base)
    check("K4 judge: a mismatch probe on the granted, unaccepted run passes (rc %d)" % rc,
          rc == 0 and "FAIL|" not in out and out.count("PASS|") >= 6)
    if rc != 0:
        print(out[-1500:])

    def mut(fn):
        m = json.loads(json.dumps(base))
        fn(m)
        return "FAIL|" in judge(m)[1]
    ev0 = lambda m: m["tasks"][1]["attempts"][0]["events"][0]  # noqa: E731
    check("NEGATIVE K4: a `match` probe fails", mut(lambda m: ev0(m).update(result="match")))
    check("NEGATIVE K4: a succeeded execute attempt fails", mut(lambda m: m["tasks"][1]["attempts"][0].update(state="succeeded")))
    check("NEGATIVE K4: an accepted run fails",
          mut(lambda m: (m.update(lifecycle_reason="accepted"), m["tasks"][2].update(state="succeeded"))))
    check("NEGATIVE K4: a run that never got the value (no A1, no exposure) fails", mut(lambda m: m.update(a1=[], exposures=[])))
    check("NEGATIVE K4: an A1 record consumed without the slot's exposure recorded fails", mut(lambda m: m.update(exposures=[])))
    check("NEGATIVE K4: a probe line carrying other hex (a digest of the value) fails", mut(lambda m: ev0(m).update(other_hex=1)))
    check("NEGATIVE K4: a probe line naming another prefix fails", mut(lambda m: ev0(m).update(expected_prefix=EXPECTED[:12])))
    check("NEGATIVE K4: a probe line with an extra key fails",
          mut(lambda m: ev0(m).update(keys=["digest", "expected_prefix", "name", "probe", "result"])))
    # the facts side: a probe line in the shipped shape through wf008c-node-run.py's parser (keys, prefix, other hex)
    nr = load("noderun", "wf008c-node-run.py")
    line = json.dumps({"probe": "wf-digest/1", "name": NAME, "result": "mismatch", "expected_prefix": wrong[:12]}, sort_keys=True)
    ev = nr._adapter_events(json.dumps({"type": "probe", "line": line}))
    check("facts: a shipped-shape probe line parses to its keys, its prefix and no other hex",
          bool(ev) and ev[0]["keys"] == ["expected_prefix", "name", "probe", "result"] and ev[0]["expected_prefix"] == wrong[:12]
          and ev[0]["other_hex"] == 0)
    bad = json.dumps({"probe": "wf-digest/1", "name": NAME, "result": "mismatch", "expected_prefix": wrong[:12],
                      "got": EXPECTED}, sort_keys=True)
    ev = nr._adapter_events(json.dumps({"type": "probe", "line": bad}))
    check("NEGATIVE facts: a probe line carrying the value's digest counts one other hex run and an extra key",
          bool(ev) and ev[0]["other_hex"] == 1 and "got" in ev[0]["keys"])


def main():
    tmp = tempfile.mkdtemp(prefix="wf008c-g1-probes-")
    try:
        k3(tmp)
        k3dual(tmp)
        k3dual_probe(tmp)
        equivalence()
        leaks(tmp)
        k6c(tmp)
        k4(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
