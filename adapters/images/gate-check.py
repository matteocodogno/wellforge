#!/usr/bin/env python3
"""Build-time check of the native gate runtime closure (WF-008C amendment I13-P1). Run by the worker-claude and the
history-verifier Dockerfiles, as root, right after the closure is copied and PyYAML is installed:

    python3 -I gate-check.py <manifest.json> <expected gate_runtime_sha256>

It recomputes, INSIDE the image, what the publication workflow computed from the checkout (forgesched/gateruntime.py):
the interpreter's sha256, the PyYAML wheel's sha256 (passed by the Dockerfile after it verified the download), and the
sha256 of every file under /opt/wellforge/gate. The build fails unless the files are exactly the manifest's (no extra, no
missing, no symlink), each equals its digest, the pins equal the closure's own config/gate-runtime.json, and the digest of
the manifest equals the build argument that is also recorded as the `gate_runtime_sha256` provenance label. Then it makes the
closure root-owned and read-only. Standard library only.
"""
import hashlib
import json
import os
import sys

ROOT = "/opt/wellforge/gate"


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fail(msg):
    print("gate-check: " + msg, file=sys.stderr)
    sys.exit(1)


def main(manifest_path, expected, wheel_sha):
    with open(manifest_path, "rb") as f:
        raw = f.read()
    man = json.loads(raw.decode("ascii"))
    canon = json.dumps(man, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if hashlib.sha256(canon).hexdigest() != expected:
        fail("the manifest's digest is not WF_GATE_RUNTIME_SHA256")
    with open(os.path.join(ROOT, "config", "gate-runtime.json"), "rb") as f:
        pins = json.loads(f.read().decode("utf-8"))
    if man["interpreter"] != {"path": pins["interpreter"]["path"], "sha256": pins["interpreter"]["sha256"]}:
        fail("the manifest's interpreter is not the closure's pin")
    if man["pyyaml_wheel"] != {"name": pins["pyyaml_wheel"]["name"], "sha256": pins["pyyaml_wheel"]["sha256"]}:
        fail("the manifest's wheel is not the closure's pin")
    if sha(man["interpreter"]["path"]) != man["interpreter"]["sha256"]:
        fail("the interpreter is not the pinned one")
    if wheel_sha != man["pyyaml_wheel"]["sha256"]:
        fail("the installed wheel is not the pinned one")
    found = {}
    for d, subdirs, files in os.walk(ROOT):
        for n in subdirs + files:
            p = os.path.join(d, n)
            if os.path.islink(p):
                fail("a symlink in the closure: " + p)
        for n in files:
            p = os.path.join(d, n)
            found[os.path.relpath(p, ROOT)] = sha(p)
    if found != man["files"]:
        extra = sorted(set(found) - set(man["files"]))
        missing = sorted(set(man["files"]) - set(found))
        changed = sorted(k for k in set(found) & set(man["files"]) if found[k] != man["files"][k])
        fail("the closure differs from the manifest: extra %s missing %s changed %s" % (extra[:5], missing[:5], changed[:5]))
    import yaml  # noqa: F401  - the pinned PyYAML resolves under -I
    for d, subdirs, files in os.walk(ROOT):
        for n in subdirs + files + [""]:
            p = os.path.join(d, n) if n else d
            os.chown(p, 0, 0)
            os.chmod(p, 0o555 if os.path.isdir(p) else 0o444)
    print("gate-check: %d file(s), digest %s" % (len(found), expected))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        fail("usage: gate-check.py <manifest.json> <gate_runtime_sha256> <wheel sha256>")
    main(sys.argv[1], sys.argv[2], sys.argv[3])
