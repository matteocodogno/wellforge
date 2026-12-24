#!/usr/bin/env python3
"""Tests for wf008c-g1-testimage.py (integration.md §7.64.5): a synthetic `docker save` tar that passes, then one negative
control per check, each of which must turn exactly that check (at least) to FAIL. Stdlib only."""
import hashlib
import importlib.util
import io
import json
import os
import sys
import tarfile
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("ti", os.path.join(HERE, "wf008c-g1-testimage.py"))
TI = importlib.util.module_from_spec(spec)
spec.loader.exec_module(TI)

DEFN = {"dockerfile_sha256": "a" * 64, "base_image_digest": "sha256:" + "b" * 64, "packages": ["ca-certificates", "git"],
        "user": "10001:10001"}
FAILS = []


def layer(files):
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w") as t:
        for name, data in files:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
    return b.getvalue()


def build(d, *, labels=None, arch="arm64", user="10001:10001", env=None, cmd=("python3",), entry=None, files=None,
          extra_images=False, history=None, base_files=None):
    lab = {"org.wellforge.provenance.dockerfile-sha256": DEFN["dockerfile_sha256"],
           "org.wellforge.provenance.base-image-digest": DEFN["base_image_digest"],
           "org.wellforge.provenance.packages": "ca-certificates=20230311,git=1:2.39.5-0+deb12u2",
           "org.wellforge.provenance.build-time": "2026-12-24T18:00:00Z",
           "org.wellforge.provenance.builder-node-id": "ci-test-image-1"}
    if labels is not None:
        lab = labels
    hist = history if history is not None else [{"created_by": "ADD rootfs"}, {"created_by": "LABEL x", "empty_layer": True},
                                                 {"created_by": "RUN |5 /bin/sh -c set -eux; apt-get install -y git"},
                                                 {"created_by": "COPY bootstrap.py /opt/wellforge/bootstrap.py"}]
    cfg = {"os": "linux", "architecture": arch, "history": hist, "config": {"User": user, "Env": env or ["PATH=/usr/bin", "LANG=C.UTF-8"],
           "Cmd": list(cmd) if cmd else None, "Entrypoint": entry, "Labels": dict(lab, **{"other": "x"})}}
    cb = json.dumps(cfg).encode()
    cid = hashlib.sha256(cb).hexdigest()
    l0 = layer(base_files or [("usr/local/bin/python3.12", b"\x7fELF"), ("usr/local/bin/pip3", b"#!")])
    l1 = layer([("usr/bin/git", b"\x7fELF")])
    l2 = layer(files or [("opt/wellforge/bootstrap.py", b"print('hi')\n")])
    blobs = [(("blobs/sha256/" + hashlib.sha256(x).hexdigest()), x) for x in (l0, l1, l2)]
    man = [{"Config": "blobs/sha256/" + cid, "RepoTags": ["wf-g1-test-worker:abc"], "Layers": [n for n, _x in blobs]}]
    if extra_images:
        man.append(dict(man[0]))
    tp = os.path.join(d, "worker-test-image.tar")
    with tarfile.open(tp, "w") as t:
        for name, data in [("blobs/sha256/" + cid, cb)] + blobs + [("manifest.json", json.dumps(man).encode())]:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
    tsha = TI.sha256_file(tp)
    mp = os.path.join(d, "manifest.json")
    json.dump({"git_sha": "c" * 40, "run_id": "42", "image_id": "sha256:" + cid, "tar_sha256": tsha,
               "labels": lab}, open(mp, "w"))
    return tp, mp, tsha, "sha256:" + cid


def run(name, mutate=None, expect_fail=None, **kw):
    with tempfile.TemporaryDirectory() as d:
        tp, mp, tsha, iid = build(d, **kw)
        args = dict(expect_sha256=tsha, expect_image_id=iid, expect_git="c" * 40, expect_run="42", definition=dict(DEFN))
        if mutate:
            mutate(args, mp)
        res = TI.check(tp, mp, **args)
        failed = {n for ok, n, _d in res if not ok}
        if expect_fail is None:
            ok = not failed and len(res) >= 13
        else:
            ok = expect_fail in failed
        print("%s %s%s" % ("ok  " if ok else "FAIL", name, "" if ok else "  (failed: %s)" % sorted(failed)))
        if not ok:
            FAILS.append(name)


def edit_manifest(**chg):
    def f(_a, mp):
        m = json.load(open(mp))
        m.update(chg)
        json.dump(m, open(mp, "w"))
    return f


run("a correct CI test image passes every check")
run("negative: the CI log's tar sha256 differs", lambda a, _m: a.update(expect_sha256="d" * 64), "tar-sha256")
run("negative: the CI log's image id differs", lambda a, _m: a.update(expect_image_id="sha256:" + "e" * 64), "config-digest")
run("negative: the manifest names another commit", lambda a, _m: a.update(expect_git="f" * 40), "manifest-candidate")
run("negative: the manifest names another run", lambda a, _m: a.update(expect_run="43"), "manifest-candidate")
run("negative: the manifest's tar digest is not the tar's", edit_manifest(tar_sha256="0" * 64), "manifest-identity")
run("negative: the manifest's labels differ from the image's", edit_manifest(labels={}), "manifest-labels")
run("negative: another Dockerfile (worker-image-gate, the §7.64.4 refusal)",
    lambda a, _m: a["definition"].update(dockerfile_sha256="9" * 64), "provenance-labels")
run("negative: another base digest", lambda a, _m: a["definition"].update(base_image_digest="sha256:" + "8" * 64), "provenance-labels")
run("negative: an extra package in the definition", lambda a, _m: a["definition"].update(packages=["ca-certificates", "curl", "git"]),
    "provenance-labels")
run("negative: a package without a version",
    labels={"org.wellforge.provenance.dockerfile-sha256": "a" * 64, "org.wellforge.provenance.base-image-digest": "sha256:" + "b" * 64,
            "org.wellforge.provenance.packages": "ca-certificates,git", "org.wellforge.provenance.build-time": "t",
            "org.wellforge.provenance.builder-node-id": "n"}, expect_fail="provenance-labels")
run("negative: amd64", arch="amd64", expect_fail="platform")
run("negative: root user", user="0", expect_fail="user")
run("negative: an Entrypoint of its own", entry=["/bin/sh"], expect_fail="no-own-command")
run("negative: a credential-like Env name", env=["PATH=/usr/bin", "GH_TOKEN=x"], expect_fail="env")
run("negative: a Claude Code binary in a layer", files=[("usr/local/bin/claude", b"\x7fELF")], expect_fail="restricted-files")
run("the base image's own /usr/local and /opt content passes", base_files=[("usr/local/bin/python3.12", b"\x7fELF"),
    ("usr/local/bin/anything-the-base-ships", b"#!"), ("opt/base/x", b"x")])
run("timezone and other base names that only contain a harness word pass", base_files=[("usr/share/zoneinfo/America/Goose_Bay", b"TZif"),
    ("usr/lib/python3.12/site-packages/claude_notes.txt", b"x"), ("usr/share/doc/geminid/README", b"x")])
run("negative: a versioned claude binary", files=[("opt/wellforge/bootstrap.py", b"x"), ("usr/bin/claude-2.1.0", b"\x7fELF")],
    expect_fail="restricted-files")
run("negative: a goose binary", base_files=[("usr/bin/goose", b"\x7fELF")], expect_fail="restricted-files")
run("negative: a codex binary", files=[("usr/bin/codex", b"\x7fELF")], expect_fail="restricted-files")
run("negative: a codex binary in a base layer", base_files=[("usr/bin/codex", b"\x7fELF")], expect_fail="restricted-files")
run("negative: a .gemini directory", files=[("home/x/.gemini/settings.json", b"{}")], expect_fail="restricted-files")
run("negative: an added binary in /usr/local/bin", files=[("opt/wellforge/bootstrap.py", b"x"), ("usr/local/bin/node", b"\x7fELF")],
    expect_fail="restricted-files")
run("negative: an added file under /opt besides the bootstrap", files=[("opt/wellforge/bootstrap.py", b"x"), ("opt/wellforge/run", b"x")],
    expect_fail="restricted-files")
run("negative: the history does not end with the Dockerfile's RUN and COPY", history=[{"created_by": "ADD rootfs"},
    {"created_by": "RUN curl x | sh"}, {"created_by": "COPY bootstrap.py /opt/wellforge/bootstrap.py"}], expect_fail="added-layers")
run("negative: more layers than history entries", history=[{"created_by": "RUN apt-get install git"},
    {"created_by": "COPY bootstrap.py /opt/wellforge/bootstrap.py"}], expect_fail="added-layers")
run("negative: a ./.netrc entry (prefix handling)", files=[("opt/wellforge/bootstrap.py", b"x"), ("./.netrc", b"machine x")], expect_fail="restricted-files")
run("negative: a ./.claude/ entry (prefix handling)", files=[("./.claude/settings.json", b"{}")], expect_fail="restricted-files")
run("negative: a .claude directory in a layer", files=[("root/.claude/settings.json", b"{}")], expect_fail="restricted-files")
run("negative: a docker client config in a layer", files=[("root/.docker/config.json", b"{}")], expect_fail="restricted-files")
run("negative: a credential-shaped value in a layer", files=[("etc/x", b"ghp_" + b"A" * 36)], expect_fail="credential-values")
run("negative: two images in one tar", extra_images=True, expect_fail="docker-manifest")

print("wf008c-g1-testimage: %d failure(s)" % len(FAILS))
sys.exit(1 if FAILS else 0)
