"""The D2 Keychain proof and the leak scans for the real-host window (WF-008B specs/20261211-autonomous-deployment/plan.md
§5.3, §11 outcome 1).

`keychain_report` evaluates the §5.3 table row by row with a synthetic slot (`WELLFORGE_PROOF_TOKEN`). Every host action
is INJECTED: a `runner` (same interface as `secrets.run_bounded`) for the fixed commands, `read_status` for the status
file, `run_case` / `run_hostile` for the host set-ups the operator performs in the authorized window. This module never
decides to run anything privileged on its own; the suite drives it with fakes.

A report, a finding or an error never contains the value: findings carry the source, the form (`raw`, `base64`,
`base64url`, `hex`, `HEX`) and the offset only, and the report is leak-scanned before it is returned.

"Locked" is not a row: locking the System keychain would change system security state, so it is covered by the fake
`security` stderr classes in the suites (plan §5.3).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import stat
import time

from .layout import KEYCHAIN_SERVICE, SECURITY_BIN, SERVICE_LABEL, SYSTEM_KEYCHAIN

PROOF_SLOT = "WELLFORGE_PROOF_TOKEN"
REPORT_SCHEMA = "wellforge-node-proof/1"
PROBE_TIMEOUT = 10.0                       # unauthorized-caller probes (§5.3 row 2)
FAILURE_BOUND_S = 15.0                     # explicit-failure cases (§5.3 row 4)
READY_BOUND_S = 60.0                       # launchd kickstart -> status shows the payload digest (§5.3 row 1)
FAILURE_CASES = ("slot_missing", "acl_excludes_security", "value_over_16k")
MIN_VALUE = 16
_CHUNK = 1 << 20
SUDO = "/usr/bin/sudo"
LAUNCHCTL = "/bin/launchctl"
PS = "/bin/ps"


def synthetic_value():
    """A fresh synthetic proof value (never a real credential)."""
    return "wf-synthetic-" + os.urandom(24).hex()


def sha256_hex(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# ── leak scan ────────────────────────────────────────────────────────────────────────────────────────
def _b64_needles(raw, alphabet):
    """The base64 substrings that occur whatever the value's alignment inside a larger encoded stream: encode with 0, 1
    and 2 leading pad bytes, drop the characters that carry pad bits at either end."""
    out = []
    for k in range(3):
        enc = base64.b64encode(b"\0" * k + raw).rstrip(b"=")
        enc = enc[(0, 2, 3)[k]:]
        if (k + len(raw)) % 3:
            enc = enc[:-1]
        if alphabet == "url":
            enc = enc.translate(bytes.maketrans(b"+/", b"-_"))
        out.append(enc)
    return out


def needles(value):
    """[(form, bytes)] searched by `leak_scan`."""
    if not isinstance(value, str) or len(value) < MIN_VALUE:
        raise ValueError("a leak scan needs a synthetic value of at least %d characters" % MIN_VALUE)
    raw = value.encode("utf-8")
    hx = binascii.hexlify(raw)
    out = [("raw", raw), ("hex", hx), ("HEX", hx.upper())]
    out += [("base64", n) for n in _b64_needles(raw, "std")]
    out += [("base64url", n) for n in _b64_needles(raw, "url") if n not in dict(out).values()]
    return out


def _scan_bytes(source, data, ns, findings, base=0):
    for form, n in ns:
        i = data.find(n)
        while i != -1:
            findings.append({"source": source, "form": form, "offset": base + i})
            i = data.find(n, i + 1)


def _scan_file(path, ns, findings):
    overlap = max(len(n) for _, n in ns) - 1
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError:
        findings.append({"source": path, "form": "unscanned", "offset": None})
        return
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return
        prev, base, seen = b"", 0, set()           # chunks overlap by the longest needle - 1: dedupe by offset
        while True:
            chunk = os.read(fd, _CHUNK)
            if not chunk:
                break
            data, here = prev + chunk, []
            _scan_bytes(path, data, ns, here, base - len(prev))
            for f in here:
                if (f["form"], f["offset"]) not in seen:
                    seen.add((f["form"], f["offset"]))
                    findings.append(f)
            prev = data[-overlap:] if overlap else b""
            base += len(chunk)
    except OSError:
        findings.append({"source": path, "form": "unscanned", "offset": None})
    finally:
        os.close(fd)


def _scan_path(path, ns, findings):
    _scan_bytes(path + " (name)", os.fsencode(path), ns, findings)
    try:
        st = os.lstat(path)
    except OSError:
        findings.append({"source": path, "form": "unscanned", "offset": None})
        return
    if stat.S_ISLNK(st.st_mode):
        try:
            _scan_bytes(path + " (link)", os.fsencode(os.readlink(path)), ns, findings)
        except OSError:
            findings.append({"source": path, "form": "unscanned", "offset": None})
    elif stat.S_ISDIR(st.st_mode):
        def onerror(e):
            findings.append({"source": getattr(e, "filename", path) or path, "form": "unscanned", "offset": None})
        for d, dirs, files in os.walk(path, onerror=onerror, followlinks=False):
            for name in dirs + files:
                p = os.path.join(d, name)
                _scan_bytes(p + " (name)", os.fsencode(name), ns, findings)
                try:
                    lst = os.lstat(p)
                except OSError:
                    continue
                if stat.S_ISLNK(lst.st_mode):
                    try:
                        _scan_bytes(p + " (link)", os.fsencode(os.readlink(p)), ns, findings)
                    except OSError:
                        findings.append({"source": p, "form": "unscanned", "offset": None})
                elif stat.S_ISREG(lst.st_mode):
                    _scan_file(p, ns, findings)
    elif stat.S_ISREG(st.st_mode):
        _scan_file(path, ns, findings)


def leak_scan(value, blobs_or_paths):
    """Findings for `value` and its base64 / base64url / hex forms in each item: bytes (a blob), `(label, bytes|str)`
    (a labelled blob, e.g. a `ps` snapshot) or a path (a file, or a directory walked without following links; names
    and link targets are scanned too). An unreadable item is a finding of form `unscanned` (a scan that could not look
    is not a pass). The value itself is never part of a finding."""
    ns = needles(value)
    findings = []
    for i, item in enumerate(blobs_or_paths):
        if isinstance(item, (bytes, bytearray)):
            _scan_bytes("blob[%d]" % i, bytes(item), ns, findings)
        elif isinstance(item, tuple) and len(item) == 2:
            label, data = item
            _scan_bytes(str(label), data.encode("utf-8", "surrogateescape") if isinstance(data, str) else bytes(data),
                        ns, findings)
        elif isinstance(item, (str, os.PathLike)):
            _scan_path(os.fspath(item), ns, findings)
        else:
            raise TypeError("leak_scan items are bytes, (label, data) or paths")
    return findings


# ── the §5.3 table ──────────────────────────────────────────────────────────────────────────────────
def _row(requirement, ok, **evidence):
    return {"requirement": requirement, "result": "pass" if ok else "fail", "evidence": evidence}


def status_digest(status):
    """The proof slot's digest as the service writes it into the status file (contract with service.py)."""
    proof = status.get("proof") if isinstance(status, dict) else None
    return proof.get("sha256") if isinstance(proof, dict) else None


def probe_argv(user, *, asuser_uid=None):
    """`security -w` for the proof slot as `user`, through `sudo -n` (no TTY, no password prompt); optionally inside the
    user's launchd bootstrap namespace (`launchctl asuser`)."""
    argv = [SUDO, "-n", "-u", user, SECURITY_BIN, "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", PROOF_SLOT,
            "-w", SYSTEM_KEYCHAIN]
    return [LAUNCHCTL, "asuser", str(int(asuser_uid))] + argv if asuser_uid is not None else argv


def kickstart_argv():
    return [LAUNCHCTL, "kickstart", "-k", "system/" + SERVICE_LABEL]


SNAPSHOT_ARGVS = ([PS, "-axww", "-o", "pid,command"], [PS, "-axwwE", "-o", "pid,command"])


def row_no_interaction(runner, read_status, *, value, clock=time.monotonic, sleep=time.sleep, bound=READY_BOUND_S):
    """Row 1: the launchd-run bootstrap delivers the value (the status digest matches) with no prompt, within a bound."""
    start = clock()
    r = runner(kickstart_argv(), input=None, timeout=PROBE_TIMEOUT, max_out=65536)
    want, got = sha256_hex(value), None
    while r.returncode == 0 and clock() - start <= bound:
        got = status_digest(read_status())
        if got == want:
            break
        sleep(1.0)
    elapsed = clock() - start
    return _row("no_gui_tty_or_authorization", r.returncode == 0 and got == want and elapsed <= bound,
                kickstart_exit=r.returncode, digest_matches=got == want, elapsed_s=round(elapsed, 2))


def row_unauthorized(runner, *, value, service_user, operator, operator_uid):
    """Row 2: the same binary, run as the service identity and as the operator (also via `launchctl asuser`), is denied:
    non-zero exit, no value on stdout/stderr, no hang (a hang means a pending prompt)."""
    probes = []
    for label, argv in (("service", probe_argv(service_user)), ("operator", probe_argv(operator)),
                        ("operator_asuser", probe_argv(operator, asuser_uid=operator_uid))):
        r = runner(argv, input=None, timeout=PROBE_TIMEOUT, max_out=65536)
        leaked = leak_scan(value, [("stdout", r.stdout), ("stderr", r.stderr)])
        probes.append({"as": label, "exit": r.returncode, "timed_out": r.timed_out, "leaks": len(leaked),
                       "denied": (not r.timed_out and r.returncode not in (0, None) and not leaked)})
    return _row("unauthorized_caller_denied", all(p["denied"] for p in probes), probes=probes)


def row_no_leak(runner, *, value, paths):
    """Row 3: process listings (with environments) and every given path hold no form of the value."""
    blobs = []
    for argv in SNAPSHOT_ARGVS:
        r = runner(argv, input=None, timeout=PROBE_TIMEOUT, max_out=64 * 1024 * 1024)
        blobs.append((" ".join(argv), r.stdout if r.returncode == 0 else b""))
        if r.returncode != 0:
            blobs.append(("unscanned:" + " ".join(argv), b""))
    found = leak_scan(value, blobs + list(paths))
    unscanned = [b[0] for b in blobs if b[0].startswith("unscanned:")]
    return _row("no_leak", not found and not unscanned, findings=found, snapshots_failed=unscanned,
                scanned_paths=len(paths))


def row_explicit_failure(run_case, *, cases=FAILURE_CASES, bound=FAILURE_BOUND_S):
    """Row 4: each failure case ends in `phase: refused` / `credential_unavailable` within the bound. `run_case(case)`
    performs the operator's set-up and the kickstart, and returns {"status": dict, "elapsed_s": float}."""
    seen = []
    for case in cases:
        out = run_case(case)
        st = out.get("status") or {}
        ok = (st.get("phase") == "refused" and st.get("code") == "credential_unavailable"
              and float(out.get("elapsed_s", bound + 1)) <= bound)
        seen.append({"case": case, "phase": st.get("phase"), "code": st.get("code"),
                     "elapsed_s": out.get("elapsed_s"), "ok": ok})
    return _row("explicit_failure", all(c["ok"] for c in seen), cases=seen)


def row_no_redirection(run_hostile, *, value, planted_value):
    """Row 5: with a hostile HOME/TMPDIR/PATH, a planted user keychain and a DYLD_* variable, the first stage refuses
    DYLD_*; otherwise the System-keychain value or a refusal, never the planted one. `run_hostile()` returns
    {"dyld_refused": bool, "status": dict}."""
    out = run_hostile()
    st = out.get("status") or {}
    got = status_digest(st)
    planted = got is not None and got == sha256_hex(planted_value)
    ok = bool(out.get("dyld_refused")) and not planted and (got == sha256_hex(value) or st.get("phase") == "refused")
    return _row("no_redirection", ok, dyld_refused=bool(out.get("dyld_refused")), planted_value_used=planted,
                phase=st.get("phase"))


def keychain_report(*, value, planted_value, runner, read_status, run_case, run_hostile, service_user, operator,
                    operator_uid, leak_paths, clock=time.monotonic, sleep=time.sleep):
    """The §5.3 table. Pass only when every row passes. If the caller-isolation row fails the macOS reference mechanism
    stops (no plaintext fallback): the report says so."""
    if value == planted_value:
        raise ValueError("the planted value must differ from the proof value")
    rows = [
        row_no_interaction(runner, read_status, value=value, clock=clock, sleep=sleep),
        row_unauthorized(runner, value=value, service_user=service_user, operator=operator, operator_uid=operator_uid),
        row_no_leak(runner, value=value, paths=leak_paths),
        row_explicit_failure(run_case),
        row_no_redirection(run_hostile, value=value, planted_value=planted_value),
    ]
    ok = all(r["result"] == "pass" for r in rows)
    report = {"schema": REPORT_SCHEMA, "slot": PROOF_SLOT, "value_sha256": sha256_hex(value), "rows": rows,
              "result": "pass" if ok else "fail",
              "next": None if ok else ("stop the macOS reference mechanism; brief the root-only file keychain alternative"
                                       if rows[1]["result"] != "pass" else "record the failing rows in evidence.md")}
    if leak_scan(value, [("report", json.dumps(report, sort_keys=True))]):
        raise RuntimeError("the proof report would contain the value")       # defence in depth: never returned
    return report
