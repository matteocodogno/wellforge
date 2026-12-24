#!/usr/bin/env python3
"""The G1 `suites` phase under the installed egress guard (WF-008C integration.md §7.64.4, operator decision 2026-12-24).

The two fixture-controller suites (x-egress, g-crash) must run on the PINNED worker image, exported from the node's
daemon as root and loaded through the suite's prebuilt-image mode, with the pinned published enforcement image; never a
fresh apt build (the guard drops the service identity's non-global resolver by design) and never a guard exception.
Static checks of the driver text, and of the suite's prebuilt path (provenance from the image's own labels).
NEGATIVE CONTROLS: mutants (a suite without the pinned image; the tar left behind; no check that the pinned image
survived; no check of the reported source; a resolver or guard change) must each fail a check.
Run: python3 scripts/tests/wf008c-g1-suites.test.py
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
GUEST = os.path.join(HERE, "..", "..", "specs", "20261211-controlled-egress", "g1", "g1-guest.sh")
SUITE = os.path.join(HERE, "..", "..", "wellforge-plugin", "scripts", "tests", "forgeworker-docker.test.py")
FAILS = []


def check(desc, ok):
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        FAILS.append(desc)


def judge(text):
    blk = text[text.index('  if [ "$PHASE" = suites ]; then'):text.index("    SCEN=6-H1-H7;")]
    r = {}
    runs = re.findall(r"svc_run (x-egress|g-crash) ([^\n]*\n[^\n]*)", blk)
    r["both_pinned"] = len(runs) == 2 and all('"${PIN_ENV[@]}"' in a for _n, a in runs)
    r["pin_env"] = ('PIN_ENV=("WF_DOCKER_IMAGE_TAR=$WTAR" "WF_DOCKER_IMAGE_TAG=$WID" WF_DOCKER_EGRESS_IMAGE=published)' in blk)
    r["exported_by_id"] = 'wfdocker image save -o "$WTAR" "$WID"' in blk and "^sha256:[0-9a-f]{64}$" in blk \
        and blk.index("wfdocker image inspect") < blk.index("wfdocker image save")
    r["tar_removed"] = blk.count('rm -f "$WTAR"') == 2 and blk.rindex('rm -f "$WTAR"') > blk.index("svc_run g-crash")
    r["pin_survives"] = blk.rindex("wfdocker image inspect") > blk.index("svc_run g-crash") and "is gone after the suites" in blk
    r["source_checked"] = 'grep -q "loaded from worker-image-pinned.tar"' in blk and "for x in x-egress g-crash" in blk
    r["no_exception"] = not re.search(r"\bnft\b|resolv\.conf|--dns|apt-get|egress-guard (stop|disable)|systemctl (stop|restart) wellforge-egress", blk)
    return r


def main():
    text = open(GUEST).read()
    r = judge(text)
    check("both fixture-controller suites run with the pinned image environment", r["both_pinned"])
    check("the pinned environment: the exported tar, the image id as its tag, the published enforcement image", r["pin_env"])
    check("the image is exported by its recorded sha256 id, after checking it is on the node's daemon", r["exported_by_id"])
    check("the exported tar is removed after the suites", r["tar_removed"])
    check("the pinned image is checked to still be on the daemon after the suites", r["pin_survives"])
    check("each suite must report the pinned tar as its image source", r["source_checked"])
    check("no guard, resolver or network exception and no apt in the phase", r["no_exception"])
    suite = open(SUITE).read()
    lp = suite[suite.index("def load_prebuilt("):suite.index("def provision_image(")]
    check("the suite's prebuilt mode loads the tar and rebuilds provenance from the image's own labels (no network)",
          "/images/load" in lp and "PROVENANCE_PREFIX" in lp and "apt" not in lp)
    blk_start = text.index('  if [ "$PHASE" = suites ]; then')

    def mut(desc, old, new, key):
        assert old in text[blk_start:], desc
        m = text[:blk_start] + text[blk_start:].replace(old, new, 1)
        check("NEGATIVE mutant caught: %s" % desc, not judge(m)[key])
    mut("g-crash without the pinned image", '"${DOCKER_ENV[@]}" "${PIN_ENV[@]}" "WF_DOCKER_LABEL=WF-008C G1 protected guest, installed node rootless dockerd" \\\n      WF_ONLY=G',
        '"${DOCKER_ENV[@]}" "WF_DOCKER_LABEL=WF-008C G1 protected guest, installed node rootless dockerd" \\\n      WF_ONLY=G', "both_pinned")
    mut("tar left behind", '    rm -f "$WTAR"\n    [ "$(wfdocker', '    [ "$(wfdocker', "tar_removed")
    mut("no survival check", 'is gone after the suites', 'x', "pin_survives")
    mut("no source check", 'grep -q "loaded from worker-image-pinned.tar"', 'true', "source_checked")
    mut("a guard exception", '    chmod 0644 "$WTAR"\n', '    chmod 0644 "$WTAR"\n    systemctl stop wellforge-egress-guard.service\n', "no_exception")
    print("wf008c-g1-suites: %d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
