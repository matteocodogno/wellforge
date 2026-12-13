#!/usr/bin/env python3
"""WF-008C I15 / AC-6.2: the in-worker digest probe, and the deterministic halves of K1-K8 (integration.md §2.3 step 6a).

REAL: the probe program itself (run with this interpreter, `-I -S -c`, exactly as the worker image runs it), the worker
image's bootstrap (as a library, its exec replaced by a real subprocess), WF-008A's `_child_environ` (what the controller
process receives) and the scheduler's `vault_environ` rule. A high-entropy synthetic value with a non-provider prefix; never a
provider key, never printed by this suite. What only an installed node can show (K1 provisioning into `/etc/wellforge/
credentials` and `systemd-creds`, K3 across the real relay/forwarder/sandbox containers, K7 over journald and image layers,
K8 `credential remove` + restart) stays G1's. K2/K5/K6 (one-shot, bound, refused before any copy; no cross-run or
cross-attempt access) are the A1 suites': forgerun-a1.test.py and forgeworker-a1.test.py, and forgesched-supervisor's T9 part.
Run: python wellforge-plugin/scripts/tests/forgeworker-i15.test.py
"""
import base64
import hashlib
import importlib.util
import json
import os
import secrets
import subprocess
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

from forgeworker import digest_probe as P  # noqa: E402
from forgeworker import run as RUN  # noqa: E402

C = T.Checker("forgeworker-i15")
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
SLOT = "WF008C_SYNTHETIC"
VALUE = "wf008c-synthetic-" + secrets.token_urlsafe(32)          # 32 CSPRNG bytes, a non-provider prefix
EXPECTED = hashlib.sha256(VALUE.encode()).hexdigest()
WRONG = hashlib.sha256(b"not the value").hexdigest()
ENCODINGS = (VALUE, base64.b64encode(VALUE.encode()).decode(), base64.urlsafe_b64encode(VALUE.encode()).decode(),
             VALUE.encode().hex(), EXPECTED)                       # K7: the value, its base encodings, its full digest


def probe(env, expected=EXPECTED, name=SLOT):
    argv = P.argv(name, expected, python=sys.executable)
    p = subprocess.run(argv, env=env, capture_output=True, timeout=30)
    return p.returncode, p.stdout, p.stderr, argv


def leaks(*blobs):
    """K7: a non-printing search - match counts only."""
    text = "\n".join(b.decode("utf-8", "replace") if isinstance(b, (bytes, bytearray)) else str(b) for b in blobs)
    return sum(text.count(e) for e in ENCODINGS)


# ── the probe ────────────────────────────────────────────────────────────────────────────────────
rc, out, err, argv = probe({SLOT: VALUE})
C.check("K2/K4: the delivered value matches the trusted expected digest", (rc, P.parse(out, name=SLOT, expected_sha256=EXPECTED)), (0, "match"))
C.check("the line carries the expected digest's 12-hex prefix, nothing else of it",
        json.loads(out)["expected_prefix"], EXPECTED[:12])
C.check("K7: the probe's output, stderr and argv hold no value, encoding or full digest of the delivered value (count 0)",
        leaks(out, err, " ".join(a for a in argv if a != EXPECTED)), 0)
rc, out, err, _ = probe({SLOT: VALUE}, expected=WRONG)
C.check("K4: a deliberately wrong expected digest -> mismatch (the attempt does not count as passed)",
        P.parse(out, name=SLOT, expected_sha256=WRONG), "mismatch")
C.check("K4: ... and still no value or digest of it in the output (count 0)", leaks(out, err), 0)
for label, env in (("unset", {}), ("empty", {SLOT: ""}), ("another slot set", {"OTHER_SLOT": VALUE})):
    rc, out, err, _ = probe(env)
    C.check("K3: %s -> absent" % label, P.parse(out, name=SLOT, expected_sha256=EXPECTED), "absent")
for desc, bad in (("a reserved name", ("PATH", EXPECTED)), ("a lower-case name", ("slot", EXPECTED)),
                  ("a short digest", (SLOT, EXPECTED[:63])), ("an upper-case digest", (SLOT, EXPECTED.upper())),
                  ("a digest with a newline", (SLOT, EXPECTED + "\n"))):
    try:
        P.argv(*bad)
        got = "accepted"
    except ValueError:
        got = "refused"
    C.check("argv refuses %s" % desc, got, "refused")
C.check("the probe runs isolated (-I -S) under the worker image's interpreter",
        P.argv(SLOT, EXPECTED)[:4], [P.WORKER_PYTHON, "-I", "-S", "-c"])
good = json.dumps({"probe": P.SCHEMA, "name": SLOT, "result": "match", "expected_prefix": EXPECTED[:12]})
for desc, text in (("two lines", good + "\n" + good), ("an extra key (a digest)", json.dumps(dict(json.loads(good), sha256=EXPECTED))),
                   ("another name", good.replace(SLOT, "OTHER")), ("another prefix", good.replace(EXPECTED[:12], WRONG[:12])),
                   ("an unknown result", good.replace('"match"', '"maybe"')), ("not JSON", "match"), ("nothing", "")):
    try:
        P.parse(text, name=SLOT, expected_sha256=EXPECTED)
        got = "accepted"
    except ValueError:
        got = "refused"
    C.check("parse refuses %s" % desc, got, "refused")

# ── K3: delivery reaches only the granted attempt's controller and worker ───────────────────────
granted = types.SimpleNamespace(grants=("%s=env:%s" % (SLOT, SLOT),))
ungranted = types.SimpleNamespace(grants=())
vault = {SLOT: VALUE, "OTHER_SLOT": "x"}
C.check("K3: the granted attempt's controller environment holds exactly its slot", RUN._child_environ(granted, vault),
        {"PATH": "/usr/bin:/bin", SLOT: VALUE})
C.check("K3: an ungranted attempt's controller gets nothing from the vault", RUN._child_environ(ungranted, vault), {"PATH": "/usr/bin:/bin"})

# ── the worker side: the bootstrap delivers the grant over stdin; the probe answers match; nothing leaks ────
_spec = importlib.util.spec_from_file_location("wf_boot_i15", os.path.join(REPO, "adapters", "worker-image", "bootstrap.py"))
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)


def boot(payload, expected=EXPECTED):
    r, w = os.pipe()
    os.write(w, payload)
    os.close(w)
    ran = {}

    def execve(path, args, env):
        ran["p"] = subprocess.run(args, env=env, capture_output=True, timeout=30)
    rc = B.run(["--egress-proxy", "--"] + P.argv(SLOT, expected, python=sys.executable), stdin_fd=r, harden=lambda: None,
               execve=execve, prepare_home=lambda env: None)
    return rc, ran.get("p")


rc, p = boot(json.dumps({SLOT: VALUE}).encode())
C.check("K2: through the worker bootstrap (grant over stdin, controlled egress), the probe answers match",
        (rc, P.parse(p.stdout, name=SLOT, expected_sha256=EXPECTED)), (None, "match"))
C.check("K7: the worker's output holds no value, encoding or digest of it (count 0)", leaks(p.stdout, p.stderr), 0)
rc, p = boot(b"{}")
C.check("K3/K8: a worker without the grant (or after revocation) -> absent", P.parse(p.stdout, name=SLOT, expected_sha256=EXPECTED), "absent")
C.done()
