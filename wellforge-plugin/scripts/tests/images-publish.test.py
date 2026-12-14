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

def textual_trust(text):
    """The pyyaml-free checks, on the workflow's CODE only: every `#` comment (full-line or trailing) is removed first, so prose
    that names a forbidden trigger cannot fail the check and a real trigger cannot hide behind one."""
    code = "\n".join(ln.split(" #", 1)[0] for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    return ("pull_request" not in code, "workflow_dispatch" not in code, "schedule:" not in code,
            "permissions: {}" in code, "packages: write" in code)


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
    # integration.md §7.6: the visibility pre-flight runs before ANY build, after the login it needs
    runs = [s.get("run", "") for s in job["steps"]]
    pre = [i for i, r in enumerate(runs) if "publish.py --preflight" in r]
    first_build = min(i for i, r in enumerate(runs) if "buildx build" in r or ("publish.py" in r and "--preflight" not in r))
    login_i = [i for i, r in enumerate(runs) if "docker login" in r][0]
    C.check("a pre-flight step (publish.py --preflight) runs after the login and before any build or push step",
            (len(pre), bool(pre) and login_i < pre[0] < first_build), (1, True))
    C.check("the pre-flight step builds nothing itself", [r for r in runs if "--preflight" in r and ("--revision" in r or "buildx build" in r)], [])
    C.check("no step writes an org.opencontainers.image.source label (no repository link label)",
            [r for r in runs if "org.opencontainers.image.source" in r or "image.source" in r], [])
    C.check("no harness image is named by the workflow", ("worker-claude" in TEXT, "worker-image-claude" in TEXT), (False, False))
except ImportError:
    C.check("pyyaml unavailable: textual trust checks (on the workflow's code, comments stripped)",
            textual_trust(TEXT), (True, True, True, True, True))

# The textual fallback judges code, never prose: a comment that NAMES a forbidden trigger is not one, and a real trigger
# line still fails it (negative regression for the comment-blind fallback that misread the trigger note, CI 49183563608).
C.check("textual fallback: a comment naming pull_request is not a trigger",
        textual_trust("# no pull_request trigger here\non:\n  push:\n    branches: [publish/images-*]\npermissions: {}\n"
                      "jobs:\n  publish:\n    permissions:\n      packages: write\n")[0], True)
for bad in ("on:\n  pull_request:\n", "on: [push, pull_request_target]\n", "on:\n  workflow_dispatch:\n",
            "on:\n  schedule:\n    - cron: '0 0 * * *'\n", "on: pull_request # a note\n"):
    C.check("textual fallback: a real trigger is refused: %r" % bad, all(textual_trust(bad)), False)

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
        [P.load_definition(ctx)["dockerfile_sha256"] is not None for n, (ctx, _) in sorted(P.IMAGES.items())], [True] * len(P.IMAGES))


def exits(fn):
    try:
        fn()
        return None
    except SystemExit as e:
        return str(e)


# integration.md §7.6: the published set, the package names, no harness
C.check("exactly the worker, egress and history-verifier images are publishable", sorted(P.IMAGES), ["egress", "history-verifier", "worker"])
C.check("the packages are ghcr.io/<owner>/wellforge-wf008c-<name>", [P.repository("o", n) for n in sorted(P.IMAGES)],
        ["ghcr.io/o/wellforge-wf008c-egress", "ghcr.io/o/wellforge-wf008c-history-verifier", "ghcr.io/o/wellforge-wf008c-worker"])
C.check("the published worker is the harness-free gate-runtime worker", P.IMAGES["worker"], ("adapters/worker-image-gate", "10001:10001"))
C.check("worker-claude is not publishable", ("worker-claude" in P.IMAGES, any("claude" in c for c, _ in P.IMAGES.values())), (False, False))
C.check("no publishable context carries harness.lock.json or a harness label",
        [n for n, (c, _) in sorted(P.IMAGES.items()) if exits(lambda c=c: P.refuse_harness(c)) is not None], [])
C.check("a context carrying harness.lock.json (worker-image-claude) is refused by refuse_harness",
        "carries a harness" in (exits(lambda: P.refuse_harness("adapters/worker-image-claude")) or ""), True)
C.check("an unknown image name or a non-login owner gets no repository",
        (exits(lambda: P.repository("o", "worker-claude")) is not None, exits(lambda: P.repository("O/x", "worker")) is not None), (True, True))
_saved = dict(P.IMAGES)
P.IMAGES["worker"] = ("adapters/worker-image-claude", "10001:10001")       # a harness context smuggled into the set
try:
    C.check("publish() refuses a harness context before it reads a definition or runs anything",
            "carries a harness" in (exits(lambda: P.publish("worker", "o", "c" * 40, "7", True, T.make_tmp())) or ""), True)
    C.check("the pre-flight refuses a harness context before any registry request",
            "carries a harness" in (exits(lambda: P.preflight(["worker"], "o", True)) or ""), True)
finally:
    P.IMAGES.clear()
    P.IMAGES.update(_saved)
cli_claude = subprocess.run([sys.executable, "-I", os.path.join(REPO, "adapters", "images", "publish.py"), "--owner", "o",
                             "--revision", "c" * 40, "--run-id", "7", "--out", os.path.join(T.make_tmp(), "p.json"), "--plan",
                             "--image", "worker-claude"], capture_output=True, text=True)
C.check("the CLI refuses --image worker-claude", (cli_claude.returncode != 0, " buildx build " in cli_claude.stdout), (True, False))

print("# the visibility pre-flight (stubbed runner and token probe: no Docker, no network)")
MANIFEST = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json"})


def stubbed(auth=(0, MANIFEST, ""), anon=(1, "", "ERROR: failed to authorize: 401 Unauthorized"), token=403, names=None):
    calls = []

    def execute(argv, env=None):
        anonymous = env is not None and "DOCKER_CONFIG" in env
        if anonymous:
            calls.append(("anon", argv[-1], os.listdir(env["DOCKER_CONFIG"])))
            return anon
        calls.append(("auth", argv[-1]))
        return auth

    def token_status(ref):
        calls.append(("token", ref))
        return token
    real = (P.execute, P.anonymous_token_status)
    P.execute, P.anonymous_token_status = execute, token_status
    try:
        return exits(lambda: P.preflight(names or sorted(P.IMAGES), "o", False)), calls
    finally:
        P.execute, P.anonymous_token_status = real


err, calls = stubbed()
C.check("pre-flight passes when every package is readable with the token and refused anonymously", err, None)
C.check("pre-flight: per package, authenticated read, anonymous token request, anonymous read (empty DOCKER_CONFIG), in that order",
        calls[:3], [("auth", "ghcr.io/o/wellforge-wf008c-egress:bootstrap"), ("token", "ghcr.io/o/wellforge-wf008c-egress"),
                    ("anon", "ghcr.io/o/wellforge-wf008c-egress:bootstrap", [])])
C.check("pre-flight covers every package", sorted({c[1].split(":")[0] for c in calls}),
        ["ghcr.io/o/wellforge-wf008c-egress", "ghcr.io/o/wellforge-wf008c-history-verifier", "ghcr.io/o/wellforge-wf008c-worker"])
for desc, kw, want in (
        ("a STUBBED anonymous read that succeeds (public package) is refused", {"anon": (0, MANIFEST, "")}, "PUBLIC"),
        ("an anonymous token request that succeeds (HTTP 200) is refused", {"token": 200}, "anonymous token request"),
        ("an anonymous token request with no answer is refused (visibility cannot be established)", {"token": None}, "anonymous token request"),
        ("an anonymous token answer other than 401/403 (404) is refused", {"token": 404}, "anonymous token request"),
        ("a missing package (the authenticated read fails) is refused: a push would create it", {"auth": (1, "", "ERROR: not found")}, "not readable"),
        ("an authenticated read that returns no manifest is refused", {"auth": (0, "not json", "")}, "did not return a manifest"),
        ("an anonymous read that fails for a non-authorization reason (network) is refused", {"anon": (1, "", "dial tcp: i/o timeout")}, "visibility cannot be established"),
        ("an anonymous read that could not run is refused", {"anon": (None, "", "OSError")}, "visibility cannot be established")):
    err, _c = stubbed(**kw)
    C.check("pre-flight: " + desc, want in (err or ""), True)
err, calls = stubbed(anon=(0, MANIFEST, ""), names=["worker", "egress"])
C.check("pre-flight stops at the first failing package (nothing after it is probed)", sorted({c[1].split(":")[0] for c in calls}),
        ["ghcr.io/o/wellforge-wf008c-worker"])
_real_publish, published = P.publish, []
P.publish = lambda *a, **k: published.append(a) or {}
try:
    err, _c = stubbed(anon=(0, MANIFEST, ""))
    real = (P.execute, P.anonymous_token_status)
    P.execute = lambda argv, env=None: (0, MANIFEST, "") if env is None else (0, MANIFEST, "")
    P.anonymous_token_status = lambda ref: 403
    try:
        e2 = exits(lambda: P.main(["--owner", "o", "--revision", "c" * 40, "--run-id", "7", "--out", os.path.join(T.make_tmp(), "p.json")]))
    finally:
        P.execute, P.anonymous_token_status = real
    C.check("a publication whose pre-flight sees an anonymous success builds and pushes nothing", ("PUBLIC" in (e2 or ""), published), (True, []))
finally:
    P.publish = _real_publish

tmp = T.make_tmp()
pf = subprocess.run([sys.executable, "-I", os.path.join(REPO, "adapters", "images", "publish.py"), "--preflight", "--owner", "o", "--plan"],
                    capture_output=True, text=True)
C.check("--preflight --plan: reads every bootstrap tag, builds and pushes nothing",
        (pf.returncode, sum("imagetools inspect --raw" in ln and ":bootstrap" in ln and "DOCKER_CONFIG" not in ln for ln in pf.stdout.splitlines()),
         " buildx build " in pf.stdout, "--push" in pf.stdout), (0, 3, False, False))
plan = subprocess.run([sys.executable, "-I", os.path.join(REPO, "adapters", "images", "publish.py"), "--owner", "o",
                       "--revision", "c" * 40, "--run-id", "7", "--out", os.path.join(tmp, "p.json"), "--plan",
                       "--image", "worker", "--image", "egress"], capture_output=True, text=True)
lines = plan.stdout.splitlines()
builds = [ln for ln in lines if " buildx build " in ln]
C.check("plan: the pre-flight's reads come before the first build",
        max(i for i, ln in enumerate(lines) if ":bootstrap" in ln) < min(i for i, ln in enumerate(lines) if " buildx build " in ln), True)
C.check("plan: no build carries an org.opencontainers.image.source label", [ln for ln in builds if "org.opencontainers.image.source" in ln], [])
C.check("plan: the builds push to the wellforge-wf008c-* packages only",
        sorted(ln.split("--tag ", 1)[1].split(":", 1)[0] for ln in builds), ["ghcr.io/o/wellforge-wf008c-egress", "ghcr.io/o/wellforge-wf008c-worker"])
C.check("plan: one build per image, each linux/arm64 with max provenance, an SBOM, push, and the revision label",
        [all(s in ln for s in ("--platform linux/arm64", "--provenance=mode=max", "--sbom=true", "--push",
                               "org.opencontainers.image.revision=" + "c" * 40)) for ln in builds], [True, True])
C.check("plan: no credential flag, no secret-looking argument (the only 'token' is the ANONYMOUS registry token probe, with no credential)",
        ([ln for ln in plan.stdout.lower().splitlines() if any(s in ln for s in ("password", "secret", "token"))
          and not ln.startswith("+ anonymous token request: https://ghcr.io/token?scope=repository:")],
         any("token" in ln.lower() for ln in builds)), ([], False))
# WF-008C amendment I13-P1: the gate-runtime images are built from a staged context carrying the closure and its digest
sys.path.insert(0, os.path.join(REPO, "wellforge-plugin", "scripts"))
from forgesched import gateruntime as GR  # noqa: E402
GD = GR.digest(os.path.join(REPO, "wellforge-plugin"))
plan2 = subprocess.run([sys.executable, "-I", os.path.join(REPO, "adapters", "images", "publish.py"), "--owner", "o",
                        "--revision", "c" * 40, "--run-id", "7", "--out", os.path.join(tmp, "p.json"), "--plan",
                        "--image", "history-verifier", "--image", "worker", "--image", "egress"],
                       capture_output=True, text=True)
b2 = {ln.rsplit(" ", 1)[1]: ln for ln in plan2.stdout.splitlines() if " buildx build " in ln}
gated = sorted(os.path.basename(c) for c, ln in b2.items() if ("WF_GATE_RUNTIME_SHA256=%s" % GD) in ln)
C.check("plan: the two gate-runtime images get WF_GATE_RUNTIME_SHA256 = the checkout's closure digest; the enforcement image does not",
        (gated, any("WF_GATE_RUNTIME_SHA256" in ln for c, ln in b2.items() if c.endswith("egress-image"))),
        (["history-verifier.context", "worker.context"], False))
wctx = os.path.join(tmp, "worker.context")
C.check("the published worker's staged context: the worker files, the closure, its manifest, gate-check.py, and no harness",
        (all(os.path.exists(os.path.join(wctx, x)) for x in ("Dockerfile", "bootstrap.py", "gate/scripts/native-gate.py",
                                                              "gate-runtime.manifest.json", "gate-check.py")),
         os.path.exists(os.path.join(wctx, "harness.lock.json"))), (True, False))
ctxd = os.path.join(tmp, "history-verifier.context")
C.check("the staged context holds the image directory, the closure, its manifest and gate-check.py",
        all(os.path.exists(os.path.join(ctxd, x)) for x in ("Dockerfile", "verify.py", "gate/scripts/native-gate.py",
                                                             "gate/config/gate-runtime.json", "gate-runtime.manifest.json", "gate-check.py")), True)
with open(os.path.join(ctxd, "gate-runtime.manifest.json"), "rb") as f:
    C.check("the staged manifest's digest is the build arg", hashlib.sha256(GR.canonical(json.loads(f.read()))).hexdigest(), GD)
C.check("the history verifier runs as the worker uid 10001 (not the enforcement uid)", P.IMAGES["history-verifier"][1], "10001:10001")
bad = subprocess.run([sys.executable, "-I", os.path.join(REPO, "adapters", "images", "publish.py"), "--owner", "o",
                      "--revision", "main", "--run-id", "7", "--out", os.path.join(tmp, "p.json"), "--plan"], capture_output=True, text=True)
C.check("a revision that is not a full commit sha (a branch or tag name) is refused", bad.returncode != 0, True)
T.cleanup(tmp)
C.done()
