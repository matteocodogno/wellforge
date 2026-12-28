#!/usr/bin/env python3
"""The G1 `suites` phase under the installed egress guard (WF-008C integration.md §7.64.4/§7.64.5, operator decisions
2026-12-24).

The two fixture-controller suites (x-egress, g-crash) must run on the CI-built adapters/worker-image TEST image, staged
only in a suites window, re-checked in the guest by sha256 and Id against the separately pushed expected values, for this
candidate, loaded through the suite's prebuilt-image mode (whose images.verify checks provenance against definition.json),
with the pinned published enforcement image; then removed from the node's daemon by its Id while the pinned worker image
remains. Never a fresh apt build, never the node's pinned (worker-image-gate) image, never a guard exception.
The host side: `testimage` verifies against the CI log values with wf008c-g1-testimage.py, and push re-checks on arrival.
NEGATIVE CONTROLS: one mutant per guarantee must fail its check.
Run: python3 scripts/tests/wf008c-g1-suites.test.py
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
G1 = os.path.join(HERE, "..", "..", "specs", "20261211-controlled-egress", "g1")
GUEST = os.path.join(G1, "g1-guest.sh")
HOST = os.path.join(G1, "g1-host.sh")
SUITE = os.path.join(HERE, "..", "..", "wellforge-plugin", "scripts", "tests", "forgeworker-docker.test.py")
WF = os.path.join(HERE, "..", "..", ".github", "workflows", "test-image.yml")
FAILS = []


def check(desc, ok):
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        FAILS.append(desc)


def judge(text):
    blk = text[text.index('  if [ "$PHASE" = suites ]; then'):text.index("    SCEN=6-H1-H7;")]
    r = {}
    runs = re.findall(r"svc_run (x-egress|g-crash) ([^\n]*\n[^\n]*)", blk)
    r["both_test_image"] = len(runs) == 2 and all('"${PIN_ENV[@]}"' in a for _n, a in runs)
    r["pin_env"] = 'PIN_ENV=("WF_DOCKER_IMAGE_TAR=$WTAR" "WF_DOCKER_IMAGE_TAG=$TI_ID" WF_DOCKER_EGRESS_IMAGE=published)' in blk
    r["suites_window_only"] = '[ "$WMODE" = suites ] || die' in blk and blk.index('[ "$WMODE" = suites ]') < blk.index("svc_run")
    r["needs_reuse"] = "    need reuse\n" in blk and blk.index("need reuse") < blk.index("svc_run")
    r["sha_checked"] = '[ "$(sha256sum "$TIN" | cut -c1-64)" = "$TI_SHA" ] || die' in blk and \
        blk.index('sha256sum "$TIN"') < blk.index("install -m 0644")
    r["candidate_checked"] = '[ "$TI_GIT" = "$(cat "$G1/state/sha")" ] || die' in blk
    r["not_pinned"] = '"$TI_ID" != "$WID"' in blk and "wfdocker image save" not in blk
    r["tar_removed"] = blk.count('rm -f "$WTAR"') == 2 and blk.rindex('rm -f "$WTAR"') > blk.index("svc_run g-crash")
    r["source_checked"] = 'grep -q "loaded from worker-test-image.tar"' in blk and "for x in x-egress g-crash" in blk
    r["test_image_removed"] = 'wfdocker image rm -f "$TI_ID"' in blk and "is still on the node's daemon" in blk
    r["pin_survives"] = blk.rindex('"$WID" 2>/dev/null)" = "$WID"') > blk.index("svc_run g-crash") and "is gone after the suites" in blk
    r["no_exception"] = not re.search(r"\bnft\b|resolv\.conf|--dns|apt-get|docker[^\n]*build|egress-guard (stop|disable)|"
                                      r"systemctl (stop|restart) wellforge-egress", blk)
    return r


def judge_host(text):
    r = {}
    ti = text[text.index("testimage)\n"):text.index("create)\n")]
    r["host_verifier"] = 'wf008c-g1-testimage.py" "$REPO" "$G1_SHA" "$ART" "$G1_TEST_IMAGE_SHA256" "$G1_TEST_IMAGE_ID" "$G1_TEST_IMAGE_RUN"' in ti \
        and '[ "$rc" = 0 ] || die' in ti and ti.index('[ "$rc" = 0 ]') < ti.index("install -m 0600")
    r["host_ci_values_required"] = "G1_TEST_IMAGE_SHA256 G1_TEST_IMAGE_ID G1_TEST_IMAGE_RUN" in ti and "is required" in ti
    r["host_run_checked"] = '[ "$R_SHA" = "$G1_SHA" ] && [ "$R_WF" = test-image ] && [ "$R_CONC" = success ] && [ "$R_EV" = push ]' in ti \
        and "differs from the values given" in ti and ti.index("gh run view") < ti.index("gh run download") < ti.index("wf008c-g1-testimage.py")
    push = text[text.index("push)\n"):text.index("guest)\n")]
    r["push_rechecks"] = 'test-image.tar arrived as' in push and 'the kept test image changed since testimage' in push \
        and 'was verified for $TI_GIT, not the staged' in push
    r["window"] = "suites) WALL_S=10800; OPERATOR_LATEST_S=4200 ;;" in text and \
        '[ "$WINDOW" != suites ] || { PRE_PHASES=(stage reuse prereq install k1 catalogue predoctor); POST_PHASES=(register suites final summary); }' in text
    return r


def main():
    text = open(GUEST).read()
    r = judge(text)
    check("both fixture-controller suites run with the CI test-image environment", r["both_test_image"])
    check("the environment: the staged tar, the test image id as its tag, the published enforcement image", r["pin_env"])
    check("only a suites window runs them (the test image is staged only there)", r["suites_window_only"])
    check("the suites refuse to run unless the reuse proof passed", r["needs_reuse"])
    check("the staged tar's sha256 is re-checked in the guest before use", r["sha_checked"])
    check("the test image must be for this candidate", r["candidate_checked"])
    check("never the node's pinned (worker-image-gate) image", r["not_pinned"])
    check("the tar copy is removed after the suites", r["tar_removed"])
    check("each suite must report the CI test image as its source", r["source_checked"])
    check("the test image is removed from the node's daemon by its Id afterwards", r["test_image_removed"])
    check("the pinned worker image is checked to still be on the daemon after the suites", r["pin_survives"])
    check("no guard, resolver or network exception, no apt and no build in the phase", r["no_exception"])
    host = open(HOST).read()
    h = judge_host(host)
    check("host testimage runs the independent verifier and refuses on failure before keeping the tar", h["host_verifier"])
    check("host testimage requires the CI log's TEST-IMAGE values", h["host_ci_values_required"])
    check("host testimage checks the run (workflow, push, head sha, success) and its own log line before downloading", h["host_run_checked"])
    check("push re-checks the kept tar, its candidate and its arrival digest", h["push_rechecks"])
    check("the suites window: 3 h, reuse after stage, post phases register suites final summary", h["window"])
    suite = open(SUITE).read()
    lp = suite[suite.index("def load_prebuilt("):suite.index("def provision_image(")]
    check("the suite's prebuilt mode loads the tar and rebuilds provenance from the image's own labels (no network)",
          "/images/load" in lp and "PROVENANCE_PREFIX" in lp and "apt" not in lp)
    wf = open(WF).read()
    check("the CI workflow builds adapters/worker-image for linux/arm64 and uploads only a short-lived artifact (no registry push)",
          "runs-on: ubuntu-24.04-arm" in wf and "D=adapters/worker-image" in wf and "retention-days: 1" in wf
          and not re.search(r"docker (push|login)|ghcr\.io|packages: write", wf))
    check("the CI workflow refuses a restricted file or a credential-shaped value before saving",
          wf.index("restricted file in the test image") < wf.index("docker save") and
          wf.index("credential-shaped value in the test image") < wf.index("docker save"))

    blk_start = text.index('  if [ "$PHASE" = suites ]; then')

    def mut(desc, old, new, key, src=None, j=judge):
        base = src if src is not None else text
        start = 0 if src is not None else blk_start
        assert old in base[start:], desc
        m = base[:start] + base[start:].replace(old, new, 1)
        check("NEGATIVE mutant caught: %s" % desc, not j(m)[key])
    mut("g-crash without the test image", '"${DOCKER_ENV[@]}" "${PIN_ENV[@]}" "WF_DOCKER_LABEL=WF-008C G1 protected guest, installed node rootless dockerd" \\\n      WF_ONLY=G',
        '"${DOCKER_ENV[@]}" "WF_DOCKER_LABEL=WF-008C G1 protected guest, installed node rootless dockerd" \\\n      WF_ONLY=G', "both_test_image")
    mut("the pinned image as the tag", '"WF_DOCKER_IMAGE_TAG=$TI_ID"', '"WF_DOCKER_IMAGE_TAG=$WID"', "pin_env")
    mut("any window", '[ "$WMODE" = suites ] || die', 'true || die', "suites_window_only")
    mut("no reuse requirement", "    need reuse\n", "", "needs_reuse")
    mut("no sha256 re-check", '[ "$(sha256sum "$TIN" | cut -c1-64)" = "$TI_SHA" ] || die', 'true || die', "sha_checked")
    mut("no candidate check", '[ "$TI_GIT" = "$(cat "$G1/state/sha")" ] || die', 'true || die', "candidate_checked")
    mut("the pinned image allowed", '"$TI_ID" != "$WID"', '"$TI_ID" != x', "not_pinned")
    mut("tar left behind", '    rm -f "$WTAR"\n    for x in', '    for x in', "tar_removed")
    mut("no source check", 'grep -q "loaded from worker-test-image.tar"', 'true', "source_checked")
    mut("test image left on the daemon", 'wfdocker image rm -f "$TI_ID"', 'true', "test_image_removed")
    mut("no survival check", 'is gone after the suites', 'x', "pin_survives")
    mut("a guard exception", 'install -m 0644 -o 0 -g 0 "$TIN" "$WTAR"\n',
        'install -m 0644 -o 0 -g 0 "$TIN" "$WTAR"\n    systemctl stop wellforge-egress-guard.service\n', "no_exception")
    mut("a rebuild on the node", 'install -m 0644 -o 0 -g 0 "$TIN" "$WTAR"\n',
        'install -m 0644 -o 0 -g 0 "$TIN" "$WTAR"\n    wfdocker build -t x adapters/worker-image\n', "no_exception")
    mut("host keeps the tar despite a failed verification", '[ "$rc" = 0 ] || die', 'true || die', "host_verifier", host, judge_host)
    mut("host accepts a run of another commit", '[ "$R_SHA" = "$G1_SHA" ]', '[ x = x ]', "host_run_checked", host, judge_host)
    mut("push without the arrival check", 'test-image.tar arrived as', 'x', "push_rechecks", host, judge_host)
    print("wf008c-g1-suites: %d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
