#!/usr/bin/env python3
"""The WF-008C published image pins, for the integration CI job `wf008c-arm64-integration` (CI only; not shipped).

Prints one line per pinned image, `<repository>@<platform manifest digest> <image Id> <name>`, for the job to pull by digest
and compare Ids. The pins are the committed ones, never a tag or a registry answer:
  worker            adapters/worker-image-gate/definition.json `published` (the harness-free published worker)
  history-verifier  forgesched.historyverify.HISTORY_VERIFIER_IMAGE (and definition.json `published`, which must equal it)
  egress            forgeworker.egress.ENFORCEMENT_IMAGE["published"] (and definition.json `published`, if any, equal)
A gate-runtime image's pinned closure digest must also be this checkout's (forgesched.gateruntime). Every pin names a
`ghcr.io/<owner>/wellforge-wf008c-<name>` package (integration.md §7.6). The harness image (worker-image-claude) is never
pulled from a registry: a `published` pin in its definition is itself a failure, and its base must be exactly the published
worker's pin (repository, platform-manifest digest), the image `forge-node image derive-harness` derives from (§7.7).

Exit 1, naming every problem, when any pin is missing, malformed or disagrees: the job then fails before it logs in.
Run: python3 -I scripts/tests/wf008c-pinned-images.py
"""
import json
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO_ROOT, "wellforge-plugin", "scripts"))
from forgenode import images as NI  # noqa: E402
from forgenode.errors import NodeError  # noqa: E402
from forgesched import gateruntime as GR  # noqa: E402
from forgesched import historyverify as HV  # noqa: E402
from forgeworker import egress as EG  # noqa: E402

KEYS = ("repository", "platform", "manifest_digest", "image_id", "gate_runtime_sha256")
DIGEST = GR.digest(os.path.join(REPO_ROOT, "wellforge-plugin"))


def definition_pin(name):
    try:
        return NI.definition_published(os.path.join(REPO_ROOT, "adapters", name, "definition.json"))
    except NodeError as e:
        raise ValueError("adapters/%s/definition.json: %s" % (name, e.message))


def main():
    out, problems = [], []

    def check(name, pin, gate):
        try:
            if pin is None:
                raise ValueError("not published")
            NI.check_published(pin)
        except (ValueError, NodeError) as e:
            problems.append("%s: %s" % (name, getattr(e, "message", e)))
            return
        if pin["platform"] != "linux/arm64":
            problems.append("%s: pinned platform %s, this job is linux/arm64" % (name, pin["platform"]))
        if gate and pin.get("gate_runtime_sha256") != DIGEST:
            problems.append("%s: pinned gate runtime %s, this checkout's is %s" % (name, pin.get("gate_runtime_sha256"), DIGEST))
        if not (pin["repository"].startswith("ghcr.io/") and pin["repository"].rsplit("/", 1)[1] == "wellforge-wf008c-" + name):
            problems.append("%s: pinned repository %s is not ghcr.io/<owner>/wellforge-wf008c-%s" % (name, pin["repository"], name))
        out.append("%s@%s %s %s" % (pin["repository"], pin["manifest_digest"], pin["image_id"], name))

    wpin = None
    try:
        wpin = definition_pin("worker-image-gate")
        check("worker", wpin, True)
    except ValueError as e:
        problems.append(str(e))
    with open(os.path.join(REPO_ROOT, "adapters", "worker-image-claude", "definition.json"), "rb") as f:
        cdef = json.loads(f.read())
    if "published" in cdef:
        problems.append("worker-claude: its definition carries a publication pin; the harness image is never published")
    if wpin is not None and (cdef.get("base_image"), cdef.get("base_image_digest")) != (wpin["repository"], wpin["manifest_digest"]):
        problems.append("worker-claude: its base (%s@%s) is not the published worker's pin; derive-harness derives from exactly "
                        "that pin (integration.md §7.7)" % (cdef.get("base_image"), cdef.get("base_image_digest")))
    lib = {k: HV.HISTORY_VERIFIER_IMAGE.get(k) for k in KEYS}
    lib = None if lib.get("image_id") is None else lib
    try:
        dpin = definition_pin("history-verifier-image")
        if dpin != lib:
            problems.append("history-verifier: definition.json `published` %s differs from the library pin %s"
                            % (json.dumps(dpin), json.dumps(lib)))
    except ValueError as e:
        problems.append(str(e))
    check("history-verifier", lib, True)
    epin = EG.ENFORCEMENT_IMAGE.get("published")
    try:
        edef = definition_pin("egress-image")
        if edef is not None and edef != epin:
            problems.append("egress: definition.json `published` differs from ENFORCEMENT_IMAGE['published']")
    except ValueError as e:
        problems.append(str(e))
    check("egress", epin, False)
    if problems:
        for p in problems:
            print("FAIL: pinned image: %s" % p, file=sys.stderr)
        return 1
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
