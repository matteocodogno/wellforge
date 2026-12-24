#!/usr/bin/env python3
"""The suites window's `reuse` phase (WF-008C integration.md §7.64.5, QE F1): reuse of the §7.64.4 evidence requires the
reference commit to re-stage to the recorded digest and the candidate's bundle to equal it except wellforge_commit.
Functional: the release.json comparison (extracted from the phase) on equal, commit-only and other differences.
Static: the phase's guards, then one mutant per guard must be caught.
Run: python3 scripts/tests/wf008c-g1-reuse.test.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PB = os.path.join(HERE, "..", "..", "specs", "20261211-controlled-egress", "g1", "g1-phases-b.sh")
HOST = os.path.join(HERE, "..", "..", "specs", "20261211-controlled-egress", "g1", "g1-host.sh")
FAILS = []
REF, CAND = "8d914695fb82f26f010357e86a475fdee206f6da", "2" * 40


def check(desc, ok):
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        FAILS.append(desc)


def phase(text):
    return text[text.index("phase_reuse() {"):text.index("# ── end phase_reuse")]


def reldiff_script(text):
    m = re.search(r"RELDIFF=\"\$\(/usr/bin/python3 -I -c '(.*?)' \\\n", phase(text), re.S)
    return m.group(1)


def reldiff(script, a, b):
    with tempfile.TemporaryDirectory() as d:
        pa, pb = os.path.join(d, "a.json"), os.path.join(d, "b.json")
        json.dump(a, open(pa, "w")), json.dump(b, open(pb, "w"))
        return subprocess.run([sys.executable, "-I", "-c", script, pa, pb, REF, CAND], capture_output=True, text=True).stdout.strip()


def judge(text):
    p = phase(text)
    r = {}
    r["ref_pinned"] = "REUSE_REF_SHA=8d914695fb82f26f010357e86a475fdee206f6da" in text and \
        "REUSE_REF_DIGEST=1413ce103ee048aeabb6e3b78c83c7472074fdd2e2bd4afc8e5ae7a1b3356fca" in text
    r["ref_digest_required"] = '[ "$RD" = "$REUSE_REF_DIGEST" ] || {' in p and 'rdie "reference re-stage differs"' in p
    r["ancestor"] = 'merge-base --is-ancestor "$REUSE_REF_SHA" "$SHA" || rdie' in p
    r["only_release_excluded"] = p.count("grep -v '  \\./release\\.json$'") == 2 and 'diff -rq --no-dereference -x release.json -x SHA256SUMS "$T/bundle" "$G1/bundle"' in p
    r["counts"] = '[ "$NREF" != "$NCAND" ]' in p
    r["all_conditions"] = '[ -n "$SUMDIFF" ] || [ -n "$TREEDIFF" ] || [ -n "$RELDIFF" ]' in p and \
        'rdie "the product changed' in p
    r["cleanup"] = 'rdie() { rm -rf "$T"; die reuse "$@"; }' in p and not re.search(r"^\s*trap ", p, re.M)
    r["window_only"] = '[ "$WMODE" = suites ] || die reuse' in p
    r["first_post_phase"] = '[ "$WINDOW" != suites ] || { PRE_PHASES=(stage reuse prereq install k1 catalogue predoctor); POST_PHASES=(register suites final summary); }' in open(HOST).read()
    r["before_install"] = '! done_p install || die reuse' in p
    return r


def main():
    text = open(PB).read()
    s = reldiff_script(text)
    base = {"schema": 1, "wellforge_version": "2.83.0", "platform": "linux", "arch": "arm64", "sources": ["a", "b"]}
    check("release.json equal except wellforge_commit: no difference", reldiff(s, dict(base, wellforge_commit=REF), dict(base, wellforge_commit=CAND)) == "")
    check("NEGATIVE: another field differs", "fields differ: ['sources']" in reldiff(s, dict(base, wellforge_commit=REF), dict(base, wellforge_commit=CAND, sources=["a"])))
    check("NEGATIVE: the reference release.json names another commit", "wellforge_commit" in reldiff(s, dict(base, wellforge_commit=CAND), dict(base, wellforge_commit=CAND)))
    check("NEGATIVE: the candidate release.json names another commit", "wellforge_commit" in reldiff(s, dict(base, wellforge_commit=REF), dict(base, wellforge_commit=REF)))
    check("NEGATIVE: an added field", "fields differ" in reldiff(s, dict(base, wellforge_commit=REF), dict(base, wellforge_commit=CAND, extra=1)))
    r = judge(text)
    for k, desc in (("ref_pinned", "the reference commit and its §7.64.4 digest are pinned"),
                    ("ref_digest_required", "the reference re-stage must reproduce the §7.64.4 digest"),
                    ("ancestor", "the reference must be an ancestor of the candidate"),
                    ("only_release_excluded", "only ./release.json is left out of the SHA256SUMS and tree comparisons"),
                    ("counts", "the file counts must be equal"),
                    ("all_conditions", "any difference voids the reuse and stops the window"),
                    ("window_only", "a suites window only"),
                    ("cleanup", "the scratch re-stage is removed on failure without replacing the global EXIT trap"),
                    ("first_post_phase", "reuse runs right after stage, before install (the guard), in a suites window"),
                    ("before_install", "reuse refuses once install has run")):
        check(desc, r[k])

    def mut(desc, old, new, key, src=text):
        assert old in src, desc
        m = src.replace(old, new, 1)
        check("NEGATIVE mutant caught: %s" % desc, not judge(m)[key])
    mut("reference digest not required", '[ "$RD" = "$REUSE_REF_DIGEST" ] || {', '[ x = x ] || {', "ref_digest_required")
    mut("another reference digest", "REUSE_REF_DIGEST=1413ce10", "REUSE_REF_DIGEST=0413ce10", "ref_pinned")
    mut("no ancestry check", 'merge-base --is-ancestor "$REUSE_REF_SHA" "$SHA" || rdie', 'true || rdie', "ancestor")
    mut("more files excluded from the tree diff", "-x release.json -x SHA256SUMS", "-x release.json -x SHA256SUMS -x python", "only_release_excluded")
    mut("no before-install guard", '! done_p install || die reuse', 'true || die reuse', "before_install")
    mut("a phase-local EXIT trap", '  rdie() {', '  trap "rm -rf x" EXIT\n  rdie() {', "cleanup")
    mut("count check dropped", '[ "$NREF" != "$NCAND" ]', 'false', "counts")
    mut("a tree difference tolerated", '[ -n "$TREEDIFF" ] || ', '', "all_conditions")
    print("wf008c-g1-reuse: %d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
