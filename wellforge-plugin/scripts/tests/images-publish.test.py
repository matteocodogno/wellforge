#!/usr/bin/env python3
"""WF-008C image publication: the workflow's trust boundary and the publish script's selection logic (integration.md §5.3).

No Docker, no network, no registry. The workflow is parsed with pyyaml when available, otherwise checked textually.
Run: python3 wellforge-plugin/scripts/tests/images-publish.test.py
"""
import importlib.util
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402

C = T.Checker("images-publish")
REPO = T.repo_root()
WF = os.path.join(REPO, ".github", "workflows", "images-publish.yml")
with open(WF, encoding="utf-8") as f:
    TEXT = f.read()

print("# the workflow's trust boundary")
try:
    import yaml
    D = yaml.safe_load(TEXT)
    trig = D.get(True) or D.get("on")
    C.check("triggered ONLY by a push to publish/images-* branches (no pull_request, pull_request_target, dispatch or schedule)",
            trig, {"push": {"branches": ["publish/images-*"]}})
    C.check("no workflow-level permissions", D.get("permissions"), {})
    job = D["jobs"]["publish"]
    C.check("the only job's permissions: contents read, packages write, nothing else", job["permissions"],
            {"contents": "read", "packages": "write"})
    C.check("the job runs only for the owner, in this repository, on a branch ref",
            all(s in job["if"] for s in ("github.repository == 'matteocodogno/wellforge'",
                                          "github.actor == github.repository_owner", "github.ref_type == 'branch'")), True)
    C.check("a native linux/arm64 runner", job["runs-on"], "ubuntu-24.04-arm")
    uses = sorted({s["uses"].split("@")[0] for s in job["steps"] if "uses" in s})
    C.check("first-party actions only (no third-party action sees the token)", uses, ["actions/checkout", "actions/upload-artifact"])
    co = [s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout")][0]
    C.check("checkout does not persist a credential", co.get("with", {}).get("persist-credentials"), False)
    login = [s for s in job["steps"] if "docker login" in s.get("run", "")]
    C.check("one login, the job token from the step environment on stdin", (len(login), "--password-stdin" in login[0]["run"],
            login[0].get("env"), "${{" in login[0]["run"]), (1, True, {"TOKEN": "${{ secrets.GITHUB_TOKEN }}"}, False))
    C.check("logout runs on every exit path", any("docker logout" in s.get("run", "") and s.get("if") == "always()" for s in job["steps"]), True)
    C.check("an anonymous read of every pushed digest must be refused (private packages)",
            any("DOCKER_CONFIG=\"$anon\" docker manifest inspect" in s.get("run", "") and "exit 1" in s.get("run", "") for s in job["steps"]), True)
    C.check("no other secret is referenced", sorted(set(x.split("}}")[0].strip() for x in TEXT.split("${{ secrets.")[1:])), ["GITHUB_TOKEN"])
except ImportError:
    C.check("pyyaml unavailable: textual trust checks", ("pull_request" not in TEXT, "workflow_dispatch" not in TEXT,
            "permissions: {}" in TEXT, "packages: write" in TEXT), (True, True, True, True))

print("# the publish script")
spec = importlib.util.spec_from_file_location("publish", os.path.join(REPO, "adapters", "images", "publish.py"))
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)
A = "sha256:" + "a" * 64
B = "sha256:" + "b" * 64
idx = {"manifests": [{"digest": A, "platform": {"os": "linux", "architecture": "arm64"}},
                     {"digest": B, "platform": {"os": "unknown", "architecture": "unknown"},
                      "annotations": {"vnd.docker.reference.type": "attestation-manifest", "vnd.docker.reference.digest": A}}]}
C.check("the linux/arm64 platform manifest is selected, never the attestation manifest", P.platform_digest(json.dumps(idx)), A)


def refused(raw):
    try:
        P.platform_digest(raw)
        return False
    except SystemExit:
        return True
C.check("an index without a linux/arm64 image manifest is refused",
        refused(json.dumps({"manifests": [{"digest": A, "platform": {"os": "linux", "architecture": "amd64"}}]})), True)
C.check("an index with two linux/arm64 manifests is refused",
        refused(json.dumps({"manifests": [{"digest": A, "platform": {"os": "linux", "architecture": "arm64"}},
                                          {"digest": B, "platform": {"os": "linux", "architecture": "arm64"}}]})), True)
C.check("an attestation manifest labelled linux/arm64 is still refused as the image",
        refused(json.dumps({"manifests": [{"digest": B, "platform": {"os": "linux", "architecture": "arm64"},
                                           "annotations": {"vnd.docker.reference.type": "attestation-manifest"}}]})), True)
C.check("every image's definition pins its Dockerfile and a digest-pinned base",
        [P.load_definition(ctx)["dockerfile_sha256"] is not None for n, (ctx, _, _) in sorted(P.IMAGES.items())
         if os.path.isdir(os.path.join(REPO, ctx))], [True] * sum(os.path.isdir(os.path.join(REPO, c)) for c, _, _ in P.IMAGES.values()))
C.check("the harness build args come from harness.lock.json", sorted(P.harness_args("adapters/worker-image-claude")),
        ["WF_HARNESS_TARBALL_SHA512", "WF_HARNESS_VERSION"])
tmp = T.make_tmp()
plan = subprocess.run([sys.executable, "-I", os.path.join(REPO, "adapters", "images", "publish.py"), "--owner", "o", "--repo", "o/r",
                       "--revision", "c" * 40, "--run-id", "7", "--out", os.path.join(tmp, "p.json"), "--plan",
                       "--image", "worker-claude", "--image", "egress-enforcement"], capture_output=True, text=True)
builds = [ln for ln in plan.stdout.splitlines() if " buildx build " in ln]
C.check("plan: one build per image, each linux/arm64 with max provenance, an SBOM, push, and the revision label",
        [all(s in ln for s in ("--platform linux/arm64", "--provenance=mode=max", "--sbom=true", "--push",
                               "org.opencontainers.image.revision=" + "c" * 40)) for ln in builds], [True, True])
C.check("plan: no credential flag, no secret-looking argument", any(s in plan.stdout.lower() for s in ("password", "token", "secret")), False)
# WF-008C amendment I13-P1: the gate-runtime images are built from a staged context carrying the closure and its digest
sys.path.insert(0, os.path.join(REPO, "wellforge-plugin", "scripts"))
from forgesched import gateruntime as GR  # noqa: E402
GD = GR.digest(os.path.join(REPO, "wellforge-plugin"))
plan2 = subprocess.run([sys.executable, "-I", os.path.join(REPO, "adapters", "images", "publish.py"), "--owner", "o", "--repo", "o/r",
                        "--revision", "c" * 40, "--run-id", "7", "--out", os.path.join(tmp, "p.json"), "--plan",
                        "--image", "history-verifier", "--image", "worker-claude", "--image", "egress-enforcement"],
                       capture_output=True, text=True)
b2 = {ln.rsplit(" ", 1)[1]: ln for ln in plan2.stdout.splitlines() if " buildx build " in ln}
gated = sorted(os.path.basename(c) for c, ln in b2.items() if ("WF_GATE_RUNTIME_SHA256=%s" % GD) in ln)
C.check("plan: the two gate-runtime images get WF_GATE_RUNTIME_SHA256 = the checkout's closure digest; the enforcement image does not",
        (gated, any("WF_GATE_RUNTIME_SHA256" in ln for c, ln in b2.items() if c.endswith("egress-image"))),
        (["history-verifier.context", "worker-claude.context"], False))
ctxd = os.path.join(tmp, "history-verifier.context")
C.check("the staged context holds the image directory, the closure, its manifest and gate-check.py",
        all(os.path.exists(os.path.join(ctxd, x)) for x in ("Dockerfile", "verify.py", "gate/scripts/native-gate.py",
                                                             "gate/config/gate-runtime.json", "gate-runtime.manifest.json", "gate-check.py")), True)
with open(os.path.join(ctxd, "gate-runtime.manifest.json"), "rb") as f:
    C.check("the staged manifest's digest is the build arg", hashlib.sha256(GR.canonical(json.loads(f.read()))).hexdigest(), GD)
C.check("the history verifier runs as the worker uid 10001 (not the enforcement uid)", P.IMAGES["history-verifier"][2], "10001:10001")
bad = subprocess.run([sys.executable, "-I", os.path.join(REPO, "adapters", "images", "publish.py"), "--owner", "o", "--repo", "o/r",
                      "--revision", "main", "--run-id", "7", "--out", os.path.join(tmp, "p.json"), "--plan"], capture_output=True, text=True)
C.check("a revision that is not a full commit sha (a branch or tag name) is refused", bad.returncode != 0, True)
T.cleanup(tmp)
C.done()
