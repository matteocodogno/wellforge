"""The native gate runtime closure (WF-008C I13-P1; specs/20261211-controlled-egress/integration.md §4.1).

On an isolated (container) backend the native gate runs in a fresh WF-008A gate container of the pinned worker image, from a
root-owned, read-only copy of `native-gate.py` and every plugin file it loads, under `/opt/wellforge/gate` with the plugin's own
layout, run by the base image's interpreter with a hash-pinned PyYAML wheel. `config/gate-runtime.json` pins that closure.

`digest(plugin_dir)` is THE gate-runtime digest: sha256 over the canonical JSON of the interpreter pin, the wheel pin and
{plugin-relative path: sha256} of every file of the closure. Three things must agree before a gate attempt is admitted
(amendment I13-P1): the `gate_runtime_sha256` provenance field of the pinned image (written by the publication workflow from
the checkout, verified by the image's own build against the copied files, carried in the node's protected provenance record
and verified by WF-008A against the image's labels), this digest computed from the runner's OWN plugin, and the pinned image Id.
A digest the image reports about itself is never enough.

`stage(plugin_dir, dest)` copies the closure into `dest` (the publication workflow's build context). Standard library only.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil

MANIFEST = os.path.join("config", "gate-runtime.json")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
MAX_FILES = 400


def load_pins(plugin_dir):
    with open(os.path.join(plugin_dir, MANIFEST), "rb") as f:
        pins = json.loads(f.read().decode("utf-8"))
    if pins.get("schema") != 1 or pins.get("root") != "/opt/wellforge/gate":
        raise ValueError("gate-runtime.json: unknown schema or root")
    for k in ("interpreter", "pyyaml_wheel"):
        if not isinstance(pins.get(k), dict) or not _HEX64.match(str(pins[k].get("sha256", ""))):
            raise ValueError("gate-runtime.json: %s is not pinned by sha256" % k)
    return pins


def files(plugin_dir, pins=None):
    """The closure's plugin-relative paths, sorted. Every pattern must match; nothing outside the plugin, no symlink."""
    pins = pins or load_pins(plugin_dir)
    root = os.path.realpath(plugin_dir)
    out = set()
    for pat in pins["files"]:
        if pat.startswith("/") or ".." in pat.split("/"):
            raise ValueError("gate-runtime.json: %s is not plugin-relative" % pat)
        hits = [p for p in glob.glob(os.path.join(root, pat), recursive=True) if os.path.isfile(p) or os.path.islink(p)]
        if not hits:
            raise ValueError("gate-runtime.json: %s matches no file" % pat)
        for p in hits:
            if os.path.islink(p):
                raise ValueError("gate-runtime.json: %s is a symlink" % p)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            if rel.startswith("../") or "/__pycache__/" in "/" + rel or rel.endswith(".pyc"):
                continue
            out.add(rel)
    if len(out) > MAX_FILES:
        raise ValueError("gate-runtime closure is unexpectedly large")
    return sorted(out)


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest(plugin_dir):
    pins = load_pins(plugin_dir)
    return {"interpreter": {"path": pins["interpreter"]["path"], "sha256": pins["interpreter"]["sha256"]},
            "pyyaml_wheel": {"name": pins["pyyaml_wheel"]["name"], "sha256": pins["pyyaml_wheel"]["sha256"]},
            "files": {rel: _sha(os.path.join(plugin_dir, rel)) for rel in files(plugin_dir, pins)}}


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def digest_of(man):
    return hashlib.sha256(canonical(man)).hexdigest()


def digest(plugin_dir):
    return digest_of(manifest(plugin_dir))


def stage(plugin_dir, dest):
    """Copy the closure into `dest/gate/<rel>` and write `dest/gate-runtime.manifest.json` (the manifest the image build
    re-computes and checks). Returns the digest."""
    man = manifest(plugin_dir)
    for rel in man["files"]:
        target = os.path.join(dest, "gate", rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(os.path.join(plugin_dir, rel), target)
    with open(os.path.join(dest, "gate-runtime.manifest.json"), "wb") as f:
        f.write(canonical(man))
    return digest_of(man)


# The gate's argv on an isolated backend: the pinned interpreter, isolated mode, the in-image copy.
def gate_argv(procedure, feature, plugin_dir):
    pins = load_pins(plugin_dir)
    return [pins["interpreter"]["path"], "-I", pins["root"] + "/scripts/native-gate.py", procedure, "--feature", feature,
            "--root", "."]
