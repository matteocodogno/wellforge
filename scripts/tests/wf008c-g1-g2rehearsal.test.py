#!/usr/bin/env python3
"""The unpaid G2 rehearsal (WF-008C, operator request 2026-12-26; window g2r) judges what it claims and leaves the paid
G2 path unchanged.

1. `wf008c-node-run.py judge d7-rehearsal`: on a rehearsal-shaped run (the synthetic key granted and consumed, every
   CONNECT to the provider refused host_denied, execute failed, review never ran) it passes; for each check, a NEGATIVE
   control (one field changed) must produce a FAIL line: provider traffic allowed, no provider attempt at all, the A1
   record not consumed, no exposure, the run accepted, prepare's verifier missing, the cost over the stop, a retry.
2. Static checks of the driver: the g2r window's phase list; the paid window's phase list, key prompt, judge line and
   401 check unchanged; the rehearsal's profile is the synthetic one only in g2r; the only request to the provider (the
   401 check) is unreachable in g2r; the g2r key step reads nothing from a terminal.

Deterministic: hand-built facts in, verdict lines out; no guest, no network.
Run: python3 scripts/tests/wf008c-g1-g2rehearsal.test.py
"""
import importlib.util
import json
import os
import re
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
G1 = os.path.join(ROOT, "specs", "20261211-controlled-egress", "g1")
FAILS = []
D = "d" * 64
HV = "sha256:" + "e" * 64
PROVIDER = "api.anthropic.com"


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


ARGS = dict(digest=D, hv_image=HV, slot="ANTHROPIC_API_KEY", host=PROVIDER, since=None, no_probes=False,
            lost_role="relay", wrong_prefix=None, case="-", reason=None, consumed="0", events=None, expect_findings=None,
            expect_exclusions=None, forged=None, base=None, now=None, records_dir=None, model="claude-haiku-5-5",
            max_turns_execute=20, max_turns_review=10, max_cost=3.06)


def verdicts(f, **kw):
    return nr.judge("d7-rehearsal", f, types.SimpleNamespace(**dict(ARGS, **kw)))


def fails(vs):
    return [t for r, t in vs if r not in ("PASS", "OBSERVED")]


def rehearsal_facts():
    # the relay's real shape (first live rehearsal, §7.64.7): a denied CONNECT is logged without its host; the launch
    # self-check adds one ip_literal and one host_denied entry and one allowed entry to the profile host
    relay = [{"host": "invalid", "port": 443, "decision": "denied", "reason": "ip_literal"},
             {"host": "invalid", "port": 443, "decision": "denied", "reason": "host_denied"},
             {"host": "example.com", "port": 443, "decision": "allowed", "reason": None, "up": 10, "down": 10},
             {"host": "invalid", "port": 443, "decision": "denied", "reason": "host_denied"},
             {"host": "invalid", "port": 443, "decision": "denied", "reason": "host_denied"}]
    return {"ok": True, "request": {"request_sha256": D}, "run": {"run_id": "r", "state": "closed", "result": "failed"},
            "lifecycle_reason": "failed", "head": "0" * 40,
            "tasks": [
                {"ref": "prepare", "state": "succeeded",
                 "attempts": [{"attempt_id": "p1", "state": "succeeded", "seq": 1, "history_checks": [{"id": "x"}],
                               "history_image": HV}]},
                {"ref": "execute", "state": "failed",
                 "attempts": [{"attempt_id": "e1", "state": "failed", "seq": 1, "relay": relay,
                               "claude": {"subtype": "error_during_execution", "models": [], "total_cost_usd": 0}}]},
                {"ref": "review", "state": "blocked", "attempts": []},
                {"ref": "verify", "state": "blocked", "attempts": []}],
            "a1": [{"record_id": "a" * 32, "attempt_id": "e1", "procedure": "native-execute", "consumed_at": "t"}],
            "exposures": [{"attempt_id": "e1", "grant_name": "ANTHROPIC_API_KEY"}]}


def clone(o):
    return json.loads(json.dumps(o))


def ex(f):
    return [t for t in f["tasks"] if t["ref"] == "execute"][0]["attempts"][0]


def judge_checks():
    good = rehearsal_facts()
    vs = verdicts(good)
    check("rehearsal-shaped run: no FAIL (%s)" % fails(vs), not fails(vs))
    check("rehearsal-shaped run: the d7 judge's own lines are reported, OBSERVED, element 3 among them",
          any(r == "OBSERVED" and t.startswith("the d7 judge reports FAIL: element 3, execute:") for r, t in vs))
    check("rehearsal-shaped run: the negative control on element 3 is judged and passes",
          any(r == "PASS" and t.startswith("rehearsal negative control: the d7 judge fails 'element 3, execute:'") for r, t in vs))
    for key in ("execute: exactly one harness attempt", "element 2, execute:", "element 1, execute:",
                "stop condition: the CLI-reported cost", "element 5, prepare:", "element 6:"):
        check("rehearsal-shaped run: the plumbing element '%s' is judged and passes" % key,
              any(r == "PASS" and t.startswith("rehearsal: the d7 judge passes '%s'" % key) for r, t in vs))
    check("rehearsal-shaped run: the paid d7 judge itself does NOT pass it (no D7 pass without provider traffic)",
          any(r == "FAIL" for r, _t in nr.judge("d7", good, types.SimpleNamespace(**ARGS))))

    def allowed(m):
        ex(m)["relay"][3].update(host=PROVIDER, decision="allowed", reason=None)

    def named_denied(m):
        ex(m)["relay"][3]["host"] = PROVIDER

    def no_provider(m):
        ex(m)["relay"] = ex(m)["relay"][:3]

    def no_self_check(m):
        ex(m)["relay"] = [d for d in ex(m)["relay"] if d["reason"] != "ip_literal"]

    def all_provider_allowed(m):
        ex(m)["relay"] = [{"host": PROVIDER, "port": 443, "decision": "allowed", "reason": None}]

    def other_reason(m):
        for d in ex(m)["relay"][3:]:
            d["reason"] = "upstream_error"

    def unconsumed(m):
        m["a1"][0]["consumed_at"] = None

    def no_exposure(m):
        m["exposures"] = []

    def accepted(m):
        m["lifecycle_reason"] = "accepted"

    def no_verifier(m):
        m["tasks"][0]["attempts"][0]["history_checks"] = []

    def wrong_verifier(m):
        m["tasks"][0]["attempts"][0]["history_image"] = "sha256:" + "f" * 64

    def costly(m):
        ex(m)["claude"]["total_cost_usd"] = 3.5

    def retry(m):
        m["tasks"][1]["attempts"].append(dict(ex(m), attempt_id="e2", seq=2))

    def open_run(m):
        m["run"]["state"] = "open"

    def wrong_digest(m):
        m["request"]["request_sha256"] = "c" * 64

    for desc, mut in (("one provider CONNECT allowed", allowed), ("a relay entry naming the provider host", named_denied),
                      ("no CONNECT beyond the launch self-check", no_provider), ("no launch self-check", no_self_check),
                      ("only provider traffic, all allowed (element 3 would pass)", all_provider_allowed),
                      ("a provider CONNECT refused for another reason than host_denied", other_reason),
                      ("the execute A1 record not consumed", unconsumed), ("no exposure recorded", no_exposure),
                      ("the run accepted", accepted), ("prepare's trusted verifier did not run", no_verifier),
                      ("prepare's verifier not the pinned image", wrong_verifier),
                      ("CLI-reported cost over the USD 3.06 stop", costly), ("a second execute attempt", retry),
                      ("the run not closed", open_run), ("the request digest not the A1 records'", wrong_digest)):
        m = clone(good)
        mut(m)
        check("NEGATIVE: %s fails" % desc, bool(fails(verdicts(m))))
    check("NEGATIVE: unreadable facts fail", bool(fails(verdicts({"ok": False, "error": "x"}))))


def read(name):
    with open(os.path.join(G1, name), encoding="utf-8") as fh:
        return fh.read()


def between(s, start, end):
    i = s.index(start)
    return s[i:s.index(end, i + len(start))]


def static_checks(host=None, guest=None):
    host = read("g1-host.sh") if host is None else host
    guest = read("g1-guest.sh") if guest is None else guest
    bad = []

    def need(desc, ok):
        if not ok:
            bad.append(desc)
    need("host: the g2r window is 3 hours with the 70-minute operator limit",
         "  g2r) WALL_S=10800; OPERATOR_LATEST_S=4200 ;;\n" in host)
    need("host: the paid g2 phase list unchanged",
         '[ "$WINDOW" != g2 ] || POST_PHASES=(register harness d7config d7n3 d7run d7n5 final summary)\n' in host)
    need("host: the g2r phase list",
         '[ "$WINDOW" != g2r ] || POST_PHASES=(d7key register harness d7config d7n3 d7run d7n5 d7revoke final summary)\n'
         in host)
    need("host: the operator step asks for the provider key only in g2",
         re.search(r'\[ "\$WINDOW" != g2 \] \|\| limactl shell [^\n]* d7key\n', host) is not None
         and host.count("d7key\n") >= 1 and "g2r ] || limactl" not in host)
    need("host: the interactive d7revoke command stays g2-only",
         '[ "$WINDOW" = g2 ] || die "d7revoke is a G2-window command"' in host)
    need("guest: D7_PROFILE defaults to the paid profile", 'D7_PROFILE="$PROFILE"; D7_HOST=api.anthropic.com' in guest)
    need("guest: only g2r sets the synthetic profile", '[ "$WMODE" != g2r ] || D7_PROFILE="$SPROFILE"' in guest
         and len(re.findall(r'D7_PROFILE=', guest)) == 2)
    need("guest: the D7 request and A1 records use D7_PROFILE",
         '"$base" "$D7_PROFILE" > "$G1/req/d7-$1.json"' in guest and '--profile "$D7_PROFILE" --worker-image "$DID"' in guest)
    try:
        key = between(guest, "\nd7key)\n", "\n  ;;\n")
        g2r = between(key, '  if [ "$WMODE" = g2r ]; then\n', "\n  fi\n")
        paid = key[key.index("\n  fi\n"):]
    except ValueError:
        key = g2r = paid = ""
    need("guest d7key: the g2r branch reads no terminal and ends before the prompt",
         g2r and "read " not in g2r and "exit 0" in g2r and "/dev/tty" not in g2r)
    need("guest d7key: the paid branch still needs a terminal and prompts without echo",
         '[ -t 0 ] || { echo "refusing: the operator step needs a terminal' in paid
         and 'read -r -s -p "  Anthropic API key (no echo): " K' in paid)
    try:
        run = between(guest, "\nd7run)\n", "\n  ;;\n")
    except ValueError:
        run = ""
    need("guest d7run: the paid judge line unchanged",
         'judge D7 d7 "$G1/work/facts-d7.json" --digest "$RD" --hv-image "$HID" --slot "$KSLOT" --host api.anthropic.com '
         '--model "$D7_MODEL"' in run)
    need("guest d7run: g2r judges d7-rehearsal and the literal N1 judge",
         "judge D7 d7-rehearsal " in run and "njudge D7 judge-n1 --mode cli" in run)
    need("guest d7run: never a second paid run", '[ ! -e "$G1/state/d7run.submitted" ] || die D7' in run)
    try:
        rj = between(run, '  if [ "$WMODE" = g2r ] && [ -e "$G1/state/d7run.submitted" ]; then\n', "\n  else\n")
        rest = run[run.index(rj) + len(rj):]
    except ValueError:
        rj = rest = ""
    need("guest d7run: the re-judge branch is g2r-only and dispatches nothing",
         rj and "submit " not in rj and "authorize-attempt" not in rj and "d7_request" not in rj
         and rest.index('[ ! -e "$G1/state/d7run.submitted" ] || die D7') < rest.index('RUN="$(submit D7 "$F")"')
         < rest.index("\n  fi\n"))
    try:
        rv = between(guest, "\nd7revoke)\n", "\n  ;;\n")
        rv_g2r = between(rv, '  if [ "$WMODE" = g2r ]; then\n', "\n  else\n")
        rv_paid = between(rv, "\n  else\n", "\n  fi\n")
    except ValueError:
        rv = rv_g2r = rv_paid = ""
    need("guest: the only request to the provider is the 401 check, in d7revoke's paid branch",
         guest.count("https://api.anthropic.com") == 1 and "https://api.anthropic.com" in rv_paid
         and "https://api.anthropic.com" not in rv_g2r)
    need("guest d7revoke: the paid branch still waits for the operator's REVOKED", '[ "$A" = REVOKED ]' in rv_paid)
    need("guest d7revoke: credential remove and the capability check run in both", rv.count("fn credential remove") == 1
         and rv.index("fn credential remove") > rv.index("\n  fi\n"))
    for name in ("d7config", "d7n3", "d7run", "d7n5"):
        need("guest %s: a G2-family window only" % name,
             '\n%s)\n  [ "$G2W" = 1 ] || die D7 "a G2 phase outside a g2 window"' % name in guest)
    need("guest: G2W is set for g2 and g2r only", 'case "$WMODE" in g2|g2r) G2W=1 ;; *) G2W=0 ;; esac' in guest)
    return bad


def main():
    judge_checks()
    bad = static_checks()
    check("static: the driver's g2r rehearsal and the unchanged paid path (%s)" % bad, not bad)
    host, guest = read("g1-host.sh"), read("g1-guest.sh")
    for desc, h, g in (
            ("the paid phase list changed", host.replace("d7n5 final summary)", "d7n5 d7revoke final summary)", 1), guest),
            ("the g2r key step after register", host.replace("POST_PHASES=(d7key register harness d7config", "POST_PHASES=(register d7key harness d7config", 1), guest),
            ("the re-judge open to the paid window", host, guest.replace('  if [ "$WMODE" = g2r ] && [ -e "$G1/state/d7run.submitted" ]; then', '  if [ -e "$G1/state/d7run.submitted" ]; then')),
            ("the re-judge dispatching", host, guest.replace('ev D7 OBSERVED "rehearsal: re-judging the recorded run $RUN', 'RUN="$(submit D7 "$F")"; ev D7 OBSERVED "rehearsal: re-judging the recorded run $RUN')),
            ("g2r uses the paid profile", host, guest.replace('|| D7_PROFILE="$SPROFILE"', '|| D7_PROFILE="$PROFILE"')),
            ("the 401 check reachable in g2r", host, guest.replace(
                '    ev D7-R OBSERVED "rehearsal: steps 1 and 4', '    urllib="https://api.anthropic.com"\n    ev D7-R OBSERVED "rehearsal: steps 1 and 4')),
            ("the g2r key read from a terminal", host, guest.replace(
                '    K="sk-ant-api03-wf008c-rehearsal-', '    read -r -s K; K="sk-ant-api03-wf008c-rehearsal-')),
            ("the paid prompt removed", host, guest.replace('read -r -s -p "  Anthropic API key (no echo): " K', 'K=x')),
            ("the paid judge's host changed", host, guest.replace('--slot "$KSLOT" --host api.anthropic.com', '--slot "$KSLOT" --host "$D7_HOST"'))):
        check("MUTANT static: %s is caught" % desc, bool(static_checks(h, g)))
    print("\n%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
