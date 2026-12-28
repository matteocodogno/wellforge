#!/usr/bin/env python3
"""WF-008C integration.md §7.64.5: verify the CI-built adapters/worker-image TEST image before it is staged into a G1 guest.

Run on the host (stdlib only, `python3 -I`) on a downloaded `worker-test-image` artifact directory. Every check is against
an independent source, never the artifact alone:
  - the tar's sha256 and the image Id equal the values the CI job printed in its log (passed in by the operator/driver);
  - the artifact's manifest names the exact candidate commit and that run;
  - the image config's own sha256 IS the image Id (docker save stores the config blob by its digest);
  - the provenance labels equal the candidate's adapters/worker-image/definition.json (read from git at that commit):
    dockerfile sha256, base image digest, and exactly the definition's package names with a version each;
  - linux/arm64, the non-root numeric user, no Entrypoint/Cmd of its own, no credential-like Env;
  - no restricted file in any layer (a Claude Code or other harness binary, credential configuration), and no
    credential-shaped value in any layer.
Prints one `TESTIMAGE PASS|FAIL <check>: <detail>` line per check; exit 0 only when every check passes."""
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile

PREFIX = "org.wellforge.provenance."
# exact harness names (with an optional -<version>), case-sensitive: CI run 51687516826 refused the base image's
# usr/share/zoneinfo/America/Goose_Bay against a case-insensitive `goose*` (§7.64.5)
RESTRICTED = re.compile(r"(^|/)\.([Cc]laude|[Aa]nthropic|codex|gemini)(/|$)"
                        r"|(^|/)(claude|codex|gemini|aider|opencode|goose|cursor-agent|copilot)(-[0-9][^/]*)?$"
                        r"|(^|/)(\.docker/config\.json|\.git-credentials|\.netrc|\.npmrc|\.pypirc)$")
SECRET = re.compile(rb"sk-ant-[A-Za-z0-9_-]{8}|ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{20}|gh[ousr]_[A-Za-z0-9]{36}")
CRED_ENV = re.compile(r"token|secret|password|api_?key|credential", re.IGNORECASE)
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
# QE F4: the two layers adapters/worker-image's Dockerfile adds (its one RUN, its one COPY) may write nothing under
# usr/local/ or opt/ except the bootstrap; any other added path there is refused, whatever its name


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


ADDED_OK = {"opt/wellforge/bootstrap.py"}


def _layer_scan(data, added=False):
    """(restricted names, credential-shaped hit count) of one layer tar (plain or compressed); `added`: a layer of our own."""
    names, hits = [], 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as lt:
        for m in lt:
            rel = m.name.removeprefix("./").lstrip("/").rstrip("/")
            if RESTRICTED.search(rel):
                names.append(m.name)
            elif added and not m.isdir() and (rel.startswith("usr/local/") or rel.startswith("opt/")) and rel not in ADDED_OK:
                names.append(m.name)
            if m.isfile():
                f = lt.extractfile(m)
                if f is not None:
                    hits += len(SECRET.findall(f.read()))
    return names, hits


def check(tar_path, manifest_path, *, expect_sha256, expect_image_id, expect_git, expect_run, definition):
    """Returns a list of (ok, name, detail)."""
    out = []

    def rec(ok, name, detail):
        out.append((bool(ok), name, detail))
        return bool(ok)

    tsha = sha256_file(tar_path)
    rec(SHA_RE.match(expect_sha256 or "") and tsha == expect_sha256, "tar-sha256",
        "the tar is %s; the CI log printed %s" % (tsha, expect_sha256))
    try:
        man = json.load(open(manifest_path))
    except (OSError, ValueError) as e:
        rec(False, "manifest", "unreadable: %s" % e)
        return out
    rec(man.get("tar_sha256") == tsha and man.get("image_id") == expect_image_id, "manifest-identity",
        "manifest tar %s image %s" % (man.get("tar_sha256"), man.get("image_id")))
    rec(man.get("git_sha") == expect_git and str(man.get("run_id")) == str(expect_run), "manifest-candidate",
        "manifest commit %s run %s; expected %s run %s" % (man.get("git_sha"), man.get("run_id"), expect_git, expect_run))
    with tarfile.open(tar_path) as t:
        try:
            dm = json.load(t.extractfile("manifest.json"))
        except (KeyError, ValueError) as e:
            rec(False, "docker-manifest", "no docker save manifest.json: %s" % e)
            return out
        if not (isinstance(dm, list) and len(dm) == 1):
            rec(False, "docker-manifest", "exactly one image expected, got %r" % (len(dm) if isinstance(dm, list) else dm))
            return out
        cfg_bytes = t.extractfile(dm[0]["Config"]).read()
        cid = "sha256:" + hashlib.sha256(cfg_bytes).hexdigest()
        rec(cid == expect_image_id, "config-digest", "the config blob's sha256 is %s; expected image %s" % (cid, expect_image_id))
        cfg = json.loads(cfg_bytes)
        c = cfg.get("config") or {}
        labels = {k: v for k, v in (c.get("Labels") or {}).items() if k.startswith(PREFIX)}
        pk = labels.get(PREFIX + "packages", "")
        pins = pk.split(",") if pk else []
        names = sorted(p.split("=", 1)[0] for p in pins)
        rec(labels.get(PREFIX + "dockerfile-sha256") == definition["dockerfile_sha256"]
            and labels.get(PREFIX + "base-image-digest") == definition["base_image_digest"]
            and names == sorted(definition["packages"]) and all(re.match(r"^[a-z0-9.+-]+=\S+$", p) for p in pins)
            and labels.get(PREFIX + "build-time") and labels.get(PREFIX + "builder-node-id"),
            "provenance-labels", "labels %s; definition dockerfile %s base %s packages %s"
            % (json.dumps(labels, sort_keys=True), definition["dockerfile_sha256"], definition["base_image_digest"], definition["packages"]))
        rec(labels == man.get("labels"), "manifest-labels", "the artifact manifest's labels equal the image's own")
        rec(cfg.get("os") == "linux" and cfg.get("architecture") == "arm64", "platform", "%s/%s" % (cfg.get("os"), cfg.get("architecture")))
        rec(c.get("User") == definition.get("user", "10001:10001"), "user", "User %r" % c.get("User"))
        rec(not c.get("Entrypoint") and (not c.get("Cmd") or c.get("Cmd") == ["python3"]), "no-own-command",
            "Entrypoint %r Cmd %r (the base image's python3 Cmd only)" % (c.get("Entrypoint"), c.get("Cmd")))
        env_bad = [e.split("=", 1)[0] for e in (c.get("Env") or []) if CRED_ENV.search(e.split("=", 1)[0])]
        rec(not env_bad, "env", "credential-like Env names: %s" % (env_bad or "none"))
        hist = [h for h in (cfg.get("history") or []) if not h.get("empty_layer")]
        ours = [h.get("created_by", "") for h in hist[-2:]]
        rec(len(dm[0]["Layers"]) == len(hist) and len(ours) == 2 and "apt-get install" in ours[0] and "bootstrap.py" in ours[1],
            "added-layers", "the last two layers are the Dockerfile's RUN and COPY (%d layers, %d non-empty history entries)"
            % (len(dm[0]["Layers"]), len(hist)))
        restricted, hits = [], 0
        nl = len(dm[0]["Layers"])
        for i, layer in enumerate(dm[0]["Layers"]):
            n, h = _layer_scan(t.extractfile(layer).read(), added=i >= nl - 2)
            restricted += n
            hits += h
        rec(not restricted, "restricted-files", "restricted or unexpected names in layers (harness binaries, credential files, /usr/local/bin beyond the base's python tools): %s" % (restricted[:10] or "none"))
        rec(hits == 0, "credential-values", "credential-shaped values in layers: %d" % hits)
    return out


def definition_at(repo, sha):
    raw = subprocess.run(["git", "-C", repo, "show", "%s:adapters/worker-image/definition.json" % sha],
                         capture_output=True, check=True).stdout
    return json.loads(raw)


def main(argv):
    if len(argv) != 7:
        sys.exit("usage: wf008c-g1-testimage.py <repo> <git sha> <artifact dir> <tar sha256> <image id> <run id>")
    repo, sha, art, tsha, iid, run = argv[1:]
    res = check(os.path.join(art, "worker-test-image.tar"), os.path.join(art, "manifest.json"), expect_sha256=tsha,
                expect_image_id=iid, expect_git=sha, expect_run=run, definition=definition_at(repo, sha))
    for ok, name, detail in res:
        print("TESTIMAGE %s %s: %s" % ("PASS" if ok else "FAIL", name, detail))
    return 0 if res and all(ok for ok, _n, _d in res) and len(res) >= 13 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
