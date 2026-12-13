#!/usr/bin/env python3
"""Build and publish the WF-008C images to private GHCR (integration.md §5.3, P-DIST option a).

Run ONLY by `.github/workflows/images-publish.yml` on a native linux/arm64 runner, with the job-scoped GITHUB_TOKEN already
used for `docker login` on stdin by the workflow. This script never reads, prints or stores a registry credential.

For each image in IMAGES:
1. the definition pins its Dockerfile (sha256) and its base (digest); the package names are resolved to the versions the
   pinned base's apt offers at build time (`apt-cache policy`, inside the pinned base on linux/arm64);
2. `docker buildx build --platform linux/arm64 --provenance=mode=max --sbom=true --push`, labelled with the WellForge
   provenance build args and `org.opencontainers.image.revision` = the exact commit;
3. the pushed index's linux/arm64 PLATFORM manifest digest is selected (attestation manifests are not platforms);
4. the image is pulled back by that platform digest; its Id, architecture, user and WellForge provenance labels are checked;
5. a record is written to the publication file: repository, index digest, platform manifest digest, image Id, revision,
   run id, the provenance labels. Tags are navigation only: nothing downstream may resolve one for trust.

A gate-runtime image (definition `gate_runtime: true`: worker-claude, history-verifier; amendment I13-P1) is built from a
STAGED context: the image directory, the native gate runtime closure staged from this checkout's plugin
(`forgesched/gateruntime.py`: `gate/` and `gate-runtime.manifest.json`) and `gate-check.py`. The closure digest computed here
is passed as `WF_GATE_RUNTIME_SHA256`; the Dockerfile re-verifies every copied file, the interpreter and the wheel against it
(build fails otherwise) and labels it; it is checked on the pulled image and recorded in the publication pin, where
`forge-node image pull` and the runner compare it with their own.

`--plan` prints the commands without running anything (the unit test uses it). Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGIN_DIR = os.path.join(REPO_ROOT, "wellforge-plugin")
sys.path.insert(0, os.path.join(PLUGIN_DIR, "scripts"))
from forgesched import gateruntime  # noqa: E402  - standard library only
PLATFORM = "linux/arm64"
# name -> (build context, extra build args source, required user)
IMAGES = {
    "worker-claude": ("adapters/worker-image-claude", "harness", "10001:10001"),
    "egress-enforcement": ("adapters/egress-image", None, "10002:10002"),
    "history-verifier": ("adapters/history-verifier-image", None, "10001:10001"),
}
_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_OWNER = re.compile(r"^[a-z0-9][a-z0-9-]{0,38}$")
PREFIX = "org.wellforge.provenance."


def load_definition(ctx):
    with open(os.path.join(REPO_ROOT, ctx, "definition.json"), "rb") as f:
        d = json.loads(f.read())
    with open(os.path.join(REPO_ROOT, ctx, "Dockerfile"), "rb") as f:
        sha = hashlib.sha256(f.read()).hexdigest()
    if d.get("schema") != 1 or d.get("dockerfile_sha256") != sha:
        raise SystemExit("%s: definition.json does not pin its Dockerfile (%s)" % (ctx, sha))
    if not _DIGEST.match(d.get("base_image_digest", "")):
        raise SystemExit("%s: the base image is not pinned by digest" % ctx)
    return d


def gate_context(ctx, workdir, name):
    """The staged build context of a gate-runtime image and its closure digest (module docstring)."""
    dest = os.path.join(workdir, "%s.context" % name)
    if os.path.exists(dest):
        shutil.rmtree(dest)
    shutil.copytree(os.path.join(REPO_ROOT, ctx), dest, symlinks=True)
    digest = gateruntime.stage(PLUGIN_DIR, dest)
    shutil.copy2(os.path.join(REPO_ROOT, "adapters", "images", "gate-check.py"), os.path.join(dest, "gate-check.py"))
    if digest != gateruntime.digest(PLUGIN_DIR):
        raise SystemExit("%s: the staged gate runtime closure is not the checkout's" % name)
    return dest, digest


def harness_args(ctx):
    with open(os.path.join(REPO_ROOT, ctx, "harness.lock.json"), "rb") as f:
        lock = json.loads(f.read())
    if lock["closure"]["dependencies"] or lock["closure"]["optionalDependencies"] or lock["closure"]["scripts"]:
        raise SystemExit("harness.lock.json: the locked closure must have no dependencies and no scripts")
    if not re.match(r"^[0-9a-f]{128}$", lock["sha512_hex"]) or not re.match(r"^\d+\.\d+\.\d+$", lock["version"]):
        raise SystemExit("harness.lock.json: malformed version or digest")
    return {"WF_HARNESS_VERSION": lock["version"], "WF_HARNESS_TARBALL_SHA512": lock["sha512_hex"]}


def run(argv, plan, capture=True):
    if plan:
        print("+ " + " ".join(argv))
        return ""
    p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=capture, text=True, timeout=3600)
    if p.returncode != 0:
        raise SystemExit("command failed (rc %d): %s\n%s" % (p.returncode, " ".join(argv[:4]), (p.stderr or "")[-2000:]))
    return p.stdout


def resolve_pins(defn, plan):
    base = "%s@%s" % (defn["base_image"], defn["base_image_digest"])
    out = run(["docker", "run", "--rm", "--platform", PLATFORM, "--network", "bridge", "--user", "0", "--entrypoint", "sh", base,
               "-c", "apt-get update -qq >/dev/null 2>&1; apt-cache policy " + " ".join(defn["packages"])], plan)
    if plan:
        return ["%s=<resolved>" % p for p in defn["packages"]]
    pins, cur = [], None
    for line in out.splitlines():
        m = re.match(r"^(\S+):$", line)
        if m:
            cur = m.group(1)
        m = re.match(r"^\s+Candidate: (\S+)$", line)
        if m and cur in defn["packages"] and m.group(1) != "(none)":
            pins.append("%s=%s" % (cur, m.group(1)))
    if sorted(p.split("=", 1)[0] for p in pins) != sorted(defn["packages"]):
        raise SystemExit("cannot resolve the package pins for %s" % defn["packages"])
    return sorted(pins)


def platform_digest(index_raw):
    """The one linux/arm64 image manifest in a pushed index (attestation manifests carry platform unknown/unknown)."""
    idx = json.loads(index_raw)
    found = [m["digest"] for m in idx.get("manifests", [])
             if (m.get("platform") or {}).get("os") == "linux" and (m.get("platform") or {}).get("architecture") == "arm64"
             and not (m.get("annotations") or {}).get("vnd.docker.reference.type")]
    if len(found) != 1 or not _DIGEST.match(found[0]):
        raise SystemExit("the pushed index does not hold exactly one linux/arm64 image manifest: %r" % found)
    return found[0]


def publish(name, owner, repo, revision, run_id, plan, workdir):
    ctx, extra, user = IMAGES[name]
    defn = load_definition(ctx)
    pins = resolve_pins(defn, plan)
    build_time = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    prov = {"dockerfile_sha256": defn["dockerfile_sha256"], "base_image_digest": defn["base_image_digest"],
            "packages": ",".join(pins), "build_time": build_time, "builder_node_id": "gha-%s" % run_id}
    args = {"WF_DOCKERFILE_SHA256": prov["dockerfile_sha256"], "WF_BASE_IMAGE_DIGEST": prov["base_image_digest"],
            "WF_PACKAGES": prov["packages"], "WF_BUILD_TIME": build_time, "WF_BUILDER_NODE_ID": prov["builder_node_id"]}
    if extra == "harness":
        args.update(harness_args(ctx))
    context = os.path.join(REPO_ROOT, ctx)
    if defn.get("gate_runtime") is True:
        context, gate = gate_context(ctx, workdir, name)
        prov["gate_runtime_sha256"] = gate
        args["WF_GATE_RUNTIME_SHA256"] = gate
    ref = "ghcr.io/%s/wellforge-%s" % (owner, name)
    meta = os.path.join(workdir, "%s.metadata.json" % name)
    argv = ["docker", "buildx", "build", "--platform", PLATFORM, "--provenance=mode=max", "--sbom=true", "--push",
            "--metadata-file", meta, "--tag", "%s:%s" % (ref, revision),
            "--label", "org.opencontainers.image.revision=%s" % revision,
            "--label", "org.opencontainers.image.source=https://github.com/%s" % repo]
    for k in sorted(args):
        argv += ["--build-arg", "%s=%s" % (k, args[k])]
    run(argv + [context], plan)
    if plan:
        return {"image": name, "repository": ref}
    with open(meta, "rb") as f:
        index = json.loads(f.read())["containerimage.digest"]
    pdig = platform_digest(run(["docker", "buildx", "imagetools", "inspect", "--raw", "%s@%s" % (ref, index)], plan))
    run(["docker", "pull", "--platform", PLATFORM, "%s@%s" % (ref, pdig)], plan)
    info = json.loads(run(["docker", "image", "inspect", "%s@%s" % (ref, pdig)], plan))[0]
    labels = info["Config"].get("Labels") or {}
    want = {PREFIX + k.replace("_", "-"): v for k, v in prov.items()}
    got = {k: v for k, v in labels.items() if k.startswith(PREFIX)}
    if got != want or labels.get("org.opencontainers.image.revision") != revision:
        raise SystemExit("%s: the pulled image's provenance labels differ from the build's" % name)
    if info.get("Architecture") != "arm64" or info.get("Os") != "linux" or info["Config"].get("User") != user:
        raise SystemExit("%s: platform or user mismatch" % name)
    return {"image": name, "repository": ref, "index_digest": index, "platform": PLATFORM, "manifest_digest": pdig,
            "image_id": info["Id"], "revision": revision, "run_id": run_id, "user": user,
            "provenance": dict(prov, packages=pins), "tag_is_navigation_only": "%s:%s" % (ref, revision),
            # exactly the node's publication pin (forgenode.images.check_published): definition.json "published" and,
            # for the enforcement image, forgeworker.egress.ENFORCEMENT_IMAGE["published"]
            "pin": dict({"repository": ref, "platform": PLATFORM, "manifest_digest": pdig, "image_id": info["Id"]},
                        **({"gate_runtime_sha256": prov["gate_runtime_sha256"]} if "gate_runtime_sha256" in prov else {}))}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--owner", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--revision", required=True)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--image", action="append", choices=sorted(IMAGES))
    ap.add_argument("--plan", action="store_true")
    a = ap.parse_args(argv)
    if not _SHA.match(a.revision) or not _OWNER.match(a.owner) or not re.match(r"^\d+$", a.run_id):
        raise SystemExit("revision is a full commit sha, owner a GitHub login, run id a number")
    workdir = os.path.dirname(os.path.abspath(a.out))
    records = [publish(n, a.owner, a.repo, a.revision, a.run_id, a.plan, workdir) for n in (a.image or sorted(IMAGES))]
    out = {"schema": "wellforge.image-publication/v1", "revision": a.revision, "run_id": a.run_id, "platform": PLATFORM,
           "images": records}
    with open(a.out, "w") as f:
        f.write(json.dumps(out, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
