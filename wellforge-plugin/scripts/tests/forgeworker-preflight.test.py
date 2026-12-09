#!/usr/bin/env python3
"""The `unrestricted` preflight answer rule (WF-008 T17; plan 11, 19.5): only a successful TCP connection is a hit.

A refusal (RST), a timeout, an unreachable or unresolved destination is not a hit, and is not proof of isolation either (it is reported as an
observation). An unexpected probe failure or a missing probe stays explicit (`unverifiable`). Autonomous `unrestricted` stays refused, and the
`none`/`run-local` judge still counts a refusal as reaching the destination. Pure functions: no daemon, no store.
Run: python3 wellforge-plugin/scripts/tests/forgeworker-preflight.test.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402

from forgeworker import authz as Z  # noqa: E402
from forgeworker import policy as P  # noqa: E402
from forgeworker.backends import container as CB  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-preflight")
WHO = {"authorized_by": "t", "scope": "s", "time": "2026-12-09T00:00:00Z"}
GW = "172.20.0.1"


def obs(**over):
    probes = {"%s:%s" % t: "unreachable" for t in CB.PREFLIGHT_TARGETS}
    probes.update({"%s:2375" % GW: "timeout", "%s:2376" % GW: "timeout"})
    probes.update(over)
    return {"net": {"probes": probes, "gateway": GW}}


def code(fn):
    try:
        fn()
    except WorkerError as e:
        return e.code
    return None


def gate(report, profile="trusted_development"):
    return code(lambda: Z.check_unrestricted(profile, "container", authorization=WHO, preflight=lambda: CB.preflight_hits(report)))


C.check("nothing answered: no hit, the authorized preflight passes", (CB.preflight_hits(obs()), gate(obs())), ([], None))
C.check("a successful connection is a hit and the attempt is refused unrestricted_unsafe_host",
        (CB.preflight_hits(obs(**{"host.docker.internal:2375": "connected"})), gate(obs(**{"host.docker.internal:2375": "connected"}))),
        (["host.docker.internal:2375"], "unrestricted_unsafe_host"))
C.check("a connection to the default gateway's daemon port is a hit", CB.preflight_hits(obs(**{"%s:2376" % GW: "connected"})), ["%s:2376" % GW])
for v in ("refused", "timeout", "unreachable", "unresolved"):
    r = obs(**{"host.docker.internal:2375": v, "%s:2375" % GW: v})
    C.check("%s is not a hit: no hit, the authorized preflight passes" % v, (CB.preflight_hits(r), gate(r)), ([], None))
    C.check("%s is reported as an observation, never as isolation" % v, CB.preflight_observations(r)["host.docker.internal:2375"], v)
C.check("a connection is not an observation (it is a hit)", "host.docker.internal:2375" in CB.preflight_observations(obs(**{"host.docker.internal:2375": "connected"})), False)

# an unexpected probe failure stays explicit
for why, r in (("an unclassified errno", obs(**{"host.docker.internal:2375": "error:13"})),
               ("a malformed value", obs(**{"host.docker.internal:2375": 7})),
               ("a missing destination", {"net": {"probes": {k: v for k, v in obs()["net"]["probes"].items() if k != "192.168.5.2:2375"}, "gateway": GW}}),
               ("no probes", {"net": {"gateway": GW}}), ("no gateway", {"net": {"probes": obs()["net"]["probes"]}}), ("no observation", None)):
    C.check("%s: explicit `unverifiable`, never a pass" % why, (code(lambda r=r: CB.preflight_hits(r)), gate(r)), ("unverifiable", "unverifiable"))

# autonomous stays refused whatever the probes say
C.check("autonomous unrestricted: capability_unavailable even with a clean preflight and a valid record", gate(obs(), "autonomous_isolated"), "capability_unavailable")
C.check("autonomous unrestricted: capability_unavailable with a hit too", gate(obs(**{"host.docker.internal:2375": "connected"}), "autonomous_isolated"), "capability_unavailable")
C.check("the matrix cell of an autonomous container/unrestricted is unchanged", P.MATRIX[("container", "unrestricted")]["autonomous_isolated"].code,
        "capability_unavailable")

# none / run-local: the judge is unchanged (a refusal still reaches the destination)
def forbidden(v):
    probes = {"1.1.1.1:443": v}
    o = {"net": {"ifaces": ["lo"], "loopback": "connected", "pod": "connected", "probes": probes}}
    return [p for p in CB.judge(o, CB.Expect(net="none", targets=(("1.1.1.1", 443),))) if p["check"] == "net_forbidden"]


C.check("none/run-local: refused still fails the egress check", len(forbidden("refused")), 1)
C.check("none/run-local: connected still fails the egress check", len(forbidden("connected")), 1)
C.check("none/run-local: unreachable and unresolved still pass it", (forbidden("unreachable"), forbidden("unresolved")), ([], []))
C.done()
