#!/usr/bin/env python3
"""WF-008C AC-6.1, element 2 ("refusal of unauthorized direct and proxied connections from the same image"), judged
explicitly from the preserved diagnostics of the paid D7 run (integration.md §7.64.10). Read-only and offline: it reads
the run's `diag.json` (per attempt: the relay's decision log and the delivery), `containers.txt` (the node daemon's
container events, with each container's role label and image Id) and `provenance.txt` (the node's capability report,
which names the derived harness image). No provider, no daemon, no network.

For every harness attempt (the execute and review tasks) it requires:
  - the attempt launched and succeeded;
  - the relay log holds the launch verification's proxied refusals (a host outside the profile, an IP literal, a port
    other than 443, a non-CONNECT method, an SNI mismatch), each denied with zero bytes moved, all of them BEFORE the
    first allowed connection, and every allowed connection names the profile host on port 443;
  - where the daemon's events cover the attempt: the check container (role `chk`, the in-pod probe that makes those
    refusals and the direct-path probes) ran from the harness image, exited 0, and was gone before the worker (role
    `wrk`) was created from the same image.
At least one harness attempt must have that event proof; an attempt the event window does not cover is reported
OBSERVED, never PASS. The direct-path refusals (interfaces `lo` only; IPv4, IPv6, DNS, UDP, gateway and metadata
unreachable) are judged inside the product by the same check container (`container._egress_verify`), whose
observations are not persisted; a launch happens only when that judgement found no problem (`container.launch` aborts
otherwise, AC-4.3). That element is reported as PASS (product gate), with the code path named.

Usage: wf008c-ac61.py <diag dir> --host <profile host>   -> G1-EVIDENCE lines; exit 0 only when nothing FAILs."""
import argparse
import json
import os
import re
import sys

REFUSALS = ("host_denied", "ip_literal", "port_denied", "method", "sni_mismatch")
HARNESS_TASKS = ("execute", "review")
TAG = "AC-6.1"


def events(text):
    """containers.txt -> [{ts, action, kind, attempt, image, exit}] (comment lines skipped)."""
    out = []
    for ln in text.splitlines():
        if not ln.strip() or ln.startswith("#"):
            continue
        parts = ln.split()
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        kv = dict(p.split("=", 1) for p in parts[2:] if "=" in p)
        out.append({"ts": int(parts[0]), "action": parts[1], "kind": kv.get("kind", ""), "attempt": kv.get("attempt", ""),
                    "image": kv.get("image", ""), "exit": kv.get("exit", "")})
    return out


def harness_image(text):
    m = re.search(r"^capability:harness_image\|ok\|[^|]*\|derived \((sha256:[0-9a-f]{64})\)", text, re.M)
    return m.group(1) if m else None


def judge(diag, ev, image, host):
    """-> [(result, text)] with result in PASS / FAIL / OBSERVED."""
    rows = []

    def row(ok, text, observed=False):
        rows.append(("OBSERVED" if observed else ("PASS" if ok else "FAIL"), text))

    row(image is not None, "the node's capability report names the derived harness image (%s)" % (image or "none"))
    attempts = [(t["task"].get("ref"), a) for t in diag.get("tasks") or [] for a in t.get("attempts") or []
                if t["task"].get("ref") in HARNESS_TASKS]
    row(sorted({r for r, _ in attempts}) == sorted(HARNESS_TASKS), "the run has an execute and a review harness attempt (%s)"
        % sorted(r for r, _ in attempts))
    proven = 0
    for ref, a in attempts:
        aid = a["attempt"]["attempt_id"]
        tag = "%s %s" % (ref, aid[:16])
        launched = (a.get("completion") or {}).get("launched") is True
        row(launched and a["attempt"].get("state") == "succeeded", "%s: launched and succeeded (%s)" % (tag, a["attempt"].get("state")))
        dec = (a.get("dir") or {}).get("egress_decisions") or []
        allowed_at = [i for i, d in enumerate(dec) if d.get("decision") == "allowed"]
        first_allowed = allowed_at[0] if allowed_at else len(dec)
        before = [d for d in dec[:first_allowed] if d.get("decision") == "denied"]
        reasons = [d.get("reason") for d in before]
        row(all(r in reasons for r in REFUSALS), "%s: the relay log holds every proxied refusal of the launch verification before the first "
            "allowed connection (%s)" % (tag, reasons))
        late = [d.get("reason") for d in dec[first_allowed:] if d.get("decision") != "allowed"]
        row(not late, "%s: no refusal after the first allowed connection, i.e. every refusal is the check's, none the harness's (%s)" % (tag, late))
        moved = [d.get("reason") for d in dec if d.get("decision") == "denied" and (d.get("up") or d.get("down"))]
        row(not moved, "%s: zero bytes moved for every refused connection (%s)" % (tag, moved))
        wrong = [(d.get("host"), d.get("port")) for d in dec if d.get("decision") == "allowed" and (d.get("host"), d.get("port")) != (host, 443)]
        row(bool(allowed_at) and not wrong, "%s: every allowed connection is %s:443 (%d allowed; other: %s)" % (tag, host, len(allowed_at), wrong))
        mine = [e for e in ev if e["attempt"] == aid]
        chk = [e for e in mine if e["kind"] == "chk"]
        wrk = [e for e in mine if e["kind"] == "wrk"]
        wrk_create = [e["ts"] for e in wrk if e["action"] == "create"]
        if not wrk_create:
            row(True, "%s: the daemon's event window does not cover this attempt's worker; image identity not proven from events" % tag, observed=True)
            continue
        # the launch verification is the LAST check container before the worker (an earlier one may be a self-test)
        last = max((e["ts"] for e in chk if e["action"] == "create" and e["ts"] < wrk_create[0]), default=None)
        run = [e for e in chk if last is not None and e["ts"] >= last and e["ts"] < wrk_create[0]]
        die = [e for e in run if e["action"] == "die"]
        gone = [e for e in run if e["action"] == "destroy"]
        ok = (bool(run) and {e["image"] for e in run} == {image} and {e["image"] for e in wrk} == {image}
              and [e["exit"] for e in die] == ["0"] and bool(gone))
        row(ok, "%s: the check container ran from the harness image, exited 0 and was removed before the worker was created from the same "
            "image (check images %s, exits %s; worker images %s)" % (tag, sorted({e["image"][:19] for e in run}), [e["exit"] for e in die],
                                                                     sorted({e["image"][:19] for e in wrk})))
        proven += ok
    row(proven >= 1, "at least one harness attempt has its image identity proven from the daemon's events (%d)" % proven)
    row(bool(attempts) and all((a.get("completion") or {}).get("launched") is True for _, a in attempts),
        "direct-path refusals (lo only; IPv4, IPv6, DNS, UDP, gateway, metadata unreachable) and the proxied refusals were judged by that "
        "check container in the run's own pod (container._egress_verify); every harness attempt launched, which container.launch allows "
        "only with no problem found (product gate, AC-4.3)")
    return rows


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("diag")
    p.add_argument("--host", required=True)
    a = p.parse_args(argv)
    with open(os.path.join(a.diag, "diag.json")) as f:
        diag = json.load(f)
    with open(os.path.join(a.diag, "containers.txt")) as f:
        ev = events(f.read())
    with open(os.path.join(a.diag, "provenance.txt")) as f:
        image = harness_image(f.read())
    rows = judge(diag, ev, image, a.host)
    for res, text in rows:
        print("G1-EVIDENCE %s %s %s" % (TAG, res, text))
    return 1 if any(r == "FAIL" for r, _ in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
