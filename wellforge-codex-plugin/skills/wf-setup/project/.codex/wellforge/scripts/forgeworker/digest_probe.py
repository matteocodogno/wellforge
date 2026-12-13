"""WF-008C I15 / AC-6.2: the in-worker digest probe (integration.md §2.3 step 6a, K2-K4).

A fixed, stdlib-only program run INSIDE the granted worker as the attempt's command, under the image's own interpreter
(`python3 -I -S -c <PROBE>`): no file in the image changes. It reads the ONE named credential from its environment, hashes it,
and compares the digest - in constant time - with the expected digest passed as a non-secret argument (the trusted expected
evidence comes from the root-owned evidence file, never from the worker). It prints exactly one JSON line:

    {"probe": "wf-digest/1", "name": NAME, "result": "match" | "mismatch" | "absent", "expected_prefix": <first 12 hex>}

It never prints the delivered value, its digest or any prefix of either; `absent` covers an unset or empty variable (the
check K3 runs in every container that must NOT hold the value). The host side builds the argv (`argv`) and reads the line back
strictly (`parse`)."""
import json
import re

from . import credentials

SCHEMA = "wf-digest/1"
RESULTS = ("match", "mismatch", "absent")
PREFIX = 12
WORKER_PYTHON = "/usr/local/bin/python3"     # the worker image's interpreter (the bootstrap's own)
_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")

# One line per statement; no import beyond the standard library; nothing but the verdict reaches stdout.
PROBE = (
    "import hashlib, hmac, json, os, sys\n"
    "name, expected = sys.argv[1], sys.argv[2]\n"
    "value = os.environ.get(name, '')\n"
    "if not value:\n"
    "    result = 'absent'\n"
    "else:\n"
    "    got = hashlib.sha256(value.encode('utf-8')).hexdigest()\n"
    "    result = 'match' if hmac.compare_digest(got, expected) else 'mismatch'\n"
    "    del got\n"
    "del value\n"
    "sys.stdout.write(json.dumps({'probe': %r, 'name': name, 'result': result, 'expected_prefix': expected[:%d]},"
    " sort_keys=True) + '\\n')\n" % (SCHEMA, PREFIX))


def argv(name, expected_sha256, *, python=WORKER_PYTHON):
    """The probe's argv for grant `name` against `expected_sha256` (64 lowercase hex). Neither is a secret."""
    why = credentials.name_problem(name) if isinstance(name, str) else "malformed_name"
    if why:
        raise ValueError("the probed name is not a grantable credential name (%s)" % why)
    if not isinstance(expected_sha256, str) or not _HEX64.match(expected_sha256):
        raise ValueError("the expected digest is 64 lowercase hex characters")
    return [python, "-I", "-S", "-c", PROBE, name, expected_sha256]


def parse(output, *, name, expected_sha256):
    """The probe's output -> its result. Strict: exactly one line, exactly the schema's keys, the name and expected prefix
    asked for; anything else (a value, a digest, more lines) is refused - the evidence must be secret-safe."""
    if isinstance(output, (bytes, bytearray)):
        output = bytes(output).decode("utf-8", "strict")
    lines = [ln for ln in output.split("\n") if ln != ""]
    if len(lines) != 1:
        raise ValueError("the probe prints exactly one line")
    try:
        rec = json.loads(lines[0])
    except ValueError:
        raise ValueError("the probe's line is not JSON") from None
    if not isinstance(rec, dict) or set(rec) != {"probe", "name", "result", "expected_prefix"}:
        raise ValueError("the probe's line has exactly probe, name, result, expected_prefix")
    if rec["probe"] != SCHEMA or rec["name"] != name or rec["result"] not in RESULTS \
            or rec["expected_prefix"] != expected_sha256[:PREFIX]:
        raise ValueError("the probe's line does not answer this probe")
    return rec["result"]
