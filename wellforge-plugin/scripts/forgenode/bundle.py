"""`stage`: the deterministic release bundle (plan §3, reviews B1 and B2). Standard library only; Python >= 3.9.

    <out>/python/      the python-build-standalone tree      <out>/lima/   Lima (darwin only)
    <out>/wellforge/   forge-node.py, forge-worker.py, forge-run.py, forge-sched.py, forgenode/, forgeworker/, forgerun/, forgesched/,
                       forge-state.py, native-gate.py, run-report.py, security-triggers.py, workflow.py, schema_subset.py,
                       config/node/, the image definitions (worker-image/, worker-image-gate/, worker-image-claude/,
                       egress-image/, history-verifier-image/ definition.json), worker-image-claude/Dockerfile
    <out>/.claude-plugin/plugin.json, <out>/config/, <out>/scripts/
                       the plugin-root files the control plane reads (PLUGIN_DIR is the release root): the gate-runtime
                       closure of config/gate-runtime.json at its plugin-relative paths and config/workflows/ (the
                       compiled workflow plans and the plan schema) (WF-008C G-C)
    <out>/wellforge/adapters/  runtime/<HARNESS_PACKAGE>/ (the WF-009 claude-code execution adapter: the package's binding
                       and the module directory its declaration names, never fake/ or conformance/) and contract/ (its
                       schemas and declaration), at the repository layout its contract binding resolves, rooted at wellforge/
    <out>/wellforge/yaml/  the pure-Python PyYAML package, from the wheel config/gate-runtime.json pins
    <out>/release.json <out>/SHA256SUMS ("<hex>  ./<path>", every regular file but itself, sorted bytewise)

The bundle digest is sha256(SHA256SUMS). Nothing hashed carries a time, an owner or a mode, so the same commit, the same
artifacts and the same platform give the same digest on any machine: that is what lets the operator compare a local
stage with the CI digest for the commit (B2). release.json is itself listed in SHA256SUMS, so it cannot contain the
digest; the release id (`<wellforge_version>-<first 12 hex of the digest>`) is returned, not stored.

Only git-tracked, committed source files are staged: a modified or untracked file under a staged path is refused, so a
bundle always names the commit it came from. The bundle holds regular files and directories only (B1), with canonical
modes: directories 0755, files 0644, executables 0755 (the named entry points, plus every artifact file the pinned
upstream tarball marks executable).
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile

from . import manifest as M
from .config import _RELEASE
from .errors import NodeError
from .layout import PLATFORMS, RELEASE_SCHEMA

SUMS = "SHA256SUMS"
RELEASE = "release.json"
MANIFEST = "wellforge-plugin/config/node/artifacts.json"
PLUGIN_JSON = "wellforge-plugin/.claude-plugin/plugin.json"
MIGRATIONS = "wellforge-plugin/scripts/forgerun/migrations.py"
GATE_RUNTIME = "wellforge-plugin/config/gate-runtime.json"
PLUGIN = "wellforge-plugin"

# ── WF-008C G-C: what the installed node reads at runtime, and where (the evidence for SOURCES) ──────────────────────
# On a node the release root R holds wellforge/ (S, the scripts dir: every `_SCRIPTS` / `HERE` below), so the plugin
# dir the code computes (`dirname(_SCRIPTS)`, `HERE/..`) is R itself, NOT wellforge/. Each read, file:line at dda62c7:
#   S/forge-state.py           forgesched/request.py:127 (forge_state: submit assessment), native-gate.py:62
#   S/native-gate.py           forgesched/supervisor.py:90 (runner-side gate argv :633, record-review :1423)
#   S/run-report.py            forge-state.py:42, native-gate.py:133, forgerun/importer.py:46
#   S/security-triggers.py     forge-state.py:1204 (native_assessment -> _security_triggers)
#   S/workflow.py              forgerun/store.py:66 (read_plan_snapshot, the compiled-plan validator)
#   S/schema_subset.py         workflow.py:54-56 (imported from workflow.py's own dir)
#   S/forge-worker.py          forgeworker/run.py:70, forgesched/recovery.py:47           (already staged)
#   S/forgesched/wsinit.py, S/forgeworker/helpers/provision.py, S/forgeworker/backends/{probe_script,egress_relay}.py,
#   S/forgeworker/support.py   supervisor.py:89, workspace.py:60, backends/container.py:44,72, forgenode/scope.py:22
#                              (inside already-staged packages)
#   R/config/workflows/**: the compiled plans of every profile and rigor a submit can name
#                              forgesched/request.py:75-76,463 (PLUGIN_DIR = dirname(_SCRIPTS); PROFILES x RIGORS). The
#                              whole directory ships: request.py is the one plugin script that may name a compiled plan
#                              (workflow-compat.test.py, AC-4.1/AC-6.6), so this module never does.
#   R/config/workflows/plan-0.1.schema.json   forgerun/store.py:83 (dirname(_SCRIPTS)/config/workflows/<PLAN_SCHEMA_FILE>)
#   R/config/workflows/catalogue.json         forge-state.py:1287,1318 (catalogue_profiles, native_obligations)
#   R/config/workflows/native/<tier>.json     forge-state.py:1314
#   R/config/risk-policy.yml                  forge-state.py:1186, forgesched/supervisor.py:1592 (_policy_version)
#   R/config/evidence-policy.yml              forge-state.py:916
#   R/config/eval-rubric.yml                  forge-state.py:950
#   R/config/security-triggers.yml            security-triggers.py:34
#   R/config/spec-frontmatter.schema.json     forge-state.py:49
#   R/config/verification-commands.yml        native-gate.py:82
#   R/config/gates/**                         native-gate.py:255,297
#   R/.claude-plugin/plugin.json              forge-state.py:940, forgerun/store.py:38-39 (S/../.claude-plugin)
#   R/config/gate-runtime.json + every file it lists, at its plugin-relative path (so R/scripts/forge-state.py,
#   R/scripts/native-gate.py, R/scripts/run-report.py, R/scripts/security-triggers.py too)
#                              forgesched/gateruntime.py:31,41-63 via supervisor.py:1512 (GR.digest(PLUGIN_DIR)): the
#                              control plane's gate-runtime digest must equal the pinned image's, so the closure must be
#                              byte-identical at the SAME plugin-relative paths. The four scripts are therefore shipped
#                              twice: S/<name> (loaded by path from _SCRIPTS) and R/scripts/<name> (digested only).
#   S/adapters/runtime/<HARNESS_PACKAGE>/*.py (top level) and the directory of the declaration's implementation.path
#   (claude_code/)             forgesched/config.py:362-372,381,395 and forgenode/wiring.py (import_dir
#                              <release_root>/adapters/runtime, release_root = S; module <pkg>.claude_code.adapter;
#                              contract_module <pkg>.execution). Derived from
#                              ADAPTER_DECLARATION (`adapter_sources`), which must be a real execution module of
#                              HARNESS_PACKAGE outside its test-double directories. This module is the ONE plugin file the
#                              harness-runtime.test.py guard (`fake_is_never_offered_to_users`) lets name the package,
#                              by the one exact token in HARNESS_PACKAGE (`_HARNESS_ADMITTED`), and only to ship the claude-code adapter; fake/ and conformance/ are never staged, installed or
#                              verified clean (`runtime_forbidden`).
#   S/adapters/contract/{harness-declaration.schema.json,runtime.schema.json,versions.json}
#   S/adapters/contract/declarations/claude-code.execution.json
#                              <HARNESS_PACKAGE>/contract.py:21-23,47,51,55 (ROOT = contract.py/../../.., which is S
#                              when the package sits at S/adapters/runtime/: the same root wiring.py imports from),
#                              claude_code/adapter.py:67,190 (DECLARATION_PATH), execution.py:370 (validate_wire)
#   S/yaml/*.py (PyYAML, pure Python, no C extension)
#                              forge-state.py:66-69 (read_frontmatter: without it submit refuses spec_unreadable), :1185
#                              (_risk_policy), security-triggers.py:27, native-gate.py:81,114 (record-review's
#                              find_feature). The node runs python-build-standalone under -I -S (forgenode/services.py:
#                              97,107,161), so its site-packages is never read: S is on sys.path in the service (forge-node.py
#                              :193, every forgesched module's _SCRIPTS insert), and the runner-side record-review subprocess
#                              puts S first itself (forgesched/supervisor.py `gate_script_argv`). Extracted at stage from the
#                              wheel config/gate-runtime.json `pyyaml_wheel` pins (url + sha256 read from there, never
#                              restated): the same wheel the gate-runtime image installs.
# Not shipped, never read on the node path: run-report.py's rigor-budgets.yml/model-pricing.yml (CLI defaults only,
# run-report.py:287,583), the workflow sources (mvp/production/spike.json, workflow-0.1.schema.json: the compiler's),
# the fake/conformance harness packages (test doubles an autonomous node refuses) and the prompt declarations.
# config/workflows/ ships as a whole directory and every file in it is digested in SHA256SUMS: forgesched/request.py is
# the one plugin script that may name a compiled plan (workflow-compat.test.py, AC-4.1/AC-6.6), so this module names the
# directory, never a plan file; forgenode-bundle.test.py proves every plan request.py names loads from the release.
#
# (repo path, bundle path, required). forge-node.py is staged once it exists (it lands with T8). The gate-runtime closure
# is added by `gate_runtime_sources` from config/gate-runtime.json itself, so it can never drift from the pin.
SOURCES = (
    ("wellforge-plugin/scripts/forge-node.py", "wellforge/forge-node.py", False),
    ("wellforge-plugin/scripts/forge-worker.py", "wellforge/forge-worker.py", True),
    ("wellforge-plugin/scripts/forge-run.py", "wellforge/forge-run.py", True),
    ("wellforge-plugin/scripts/forge-sched.py", "wellforge/forge-sched.py", True),     # the operators' client (T12)
    ("wellforge-plugin/scripts/forgenode", "wellforge/forgenode", True),
    ("wellforge-plugin/scripts/forgeworker", "wellforge/forgeworker", True),
    ("wellforge-plugin/scripts/forgerun", "wellforge/forgerun", True),
    ("wellforge-plugin/scripts/forgesched", "wellforge/forgesched", True),       # the scheduler target (T12)
    ("wellforge-plugin/config/node", "wellforge/config/node", True),
    ("adapters/worker-image/definition.json", "wellforge/worker-image/definition.json", True),
    # WF-008C I4: the definitions `forge-node image pull --kind` verifies against (the history verifier's lands with T9a)
    ("adapters/worker-image-gate/definition.json", "wellforge/worker-image-gate/definition.json", True),   # the published worker (§7.6)
    ("adapters/worker-image-claude/definition.json", "wellforge/worker-image-claude/definition.json", True),
    # WF-008C §7.7: the pinned Dockerfile `forge-node image derive-harness` builds on the node (never the binary)
    ("adapters/worker-image-claude/Dockerfile", "wellforge/worker-image-claude/Dockerfile", True),
    ("adapters/egress-image/definition.json", "wellforge/egress-image/definition.json", True),
    ("adapters/history-verifier-image/definition.json", "wellforge/history-verifier-image/definition.json", False),
    # WF-008C G-C: loaded by path from the scripts dir (see the inventory above)
    ("wellforge-plugin/scripts/forge-state.py", "wellforge/forge-state.py", True),
    ("wellforge-plugin/scripts/native-gate.py", "wellforge/native-gate.py", True),
    ("wellforge-plugin/scripts/run-report.py", "wellforge/run-report.py", True),
    ("wellforge-plugin/scripts/security-triggers.py", "wellforge/security-triggers.py", True),
    ("wellforge-plugin/scripts/workflow.py", "wellforge/workflow.py", True),
    ("wellforge-plugin/scripts/schema_subset.py", "wellforge/schema_subset.py", True),
    # WF-008C G-C: read from the plugin dir, which on a node is the release root
    ("wellforge-plugin/config/workflows", "config/workflows", True),
    # WF-008C G-C: the claude-code execution adapter's contract (its code: `adapter_sources`, from the declaration)
    ("adapters/contract/harness-declaration.schema.json", "wellforge/adapters/contract/harness-declaration.schema.json", True),
    ("adapters/contract/runtime.schema.json", "wellforge/adapters/contract/runtime.schema.json", True),
    ("adapters/contract/versions.json", "wellforge/adapters/contract/versions.json", True),
    ("adapters/contract/declarations/claude-code.execution.json",
     "wellforge/adapters/contract/declarations/claude-code.execution.json", True),
)
# WF-008C G-C: the files the installed control plane cannot run without, named exactly (bundle paths). `stage` refuses
# a bundle that lacks one, `install` refuses it before any step and `verify` reports it (`runtime_missing`). With the
# gate-runtime closure (checked against the bundle's own config/gate-runtime.json) this is the runtime inventory above.
RUNTIME_FILES = (
    ".claude-plugin/plugin.json",
    "config/gate-runtime.json",
    "config/risk-policy.yml",
    "config/workflows/catalogue.json",
    "config/workflows/plan-0.1.schema.json",
    "wellforge/adapters/contract/declarations/claude-code.execution.json",
    "wellforge/adapters/contract/harness-declaration.schema.json",
    "wellforge/adapters/contract/runtime.schema.json",
    "wellforge/forge-sched.py",
    "wellforge/forge-state.py",
    "wellforge/forge-worker.py",
    "wellforge/forgesched/request.py",
    "wellforge/forgesched/supervisor.py",
    "wellforge/forgesched/wsinit.py",
    "wellforge/native-gate.py",
    "wellforge/run-report.py",
    "wellforge/schema_subset.py",
    "wellforge/security-triggers.py",
    "wellforge/workflow.py",
)
GATE_PINS = "config/gate-runtime.json"          # the bundle path of the gate-runtime pin
ADAPTER_DECLARATION = "adapters/contract/declarations/claude-code.execution.json"   # repo path
# The adapter trees ship under the scripts dir at their repository layout: contract.py's ROOT (three levels above the
# package) is then S, the release root forgenode/wiring.py builds import_dir (S/adapters/runtime) from.
ADAPTERS_AT = "wellforge/"
ADAPTER_DECLARATION_AT = ADAPTERS_AT + ADAPTER_DECLARATION                       # bundle (and release) path
ADAPTER_ROOT = "adapters/runtime/"
# The ONE harness token this module may contain, exactly once (harness-runtime.test.py `_HARNESS_ADMITTED`): every other
# reference to the package below is derived from it, so no comment or string here names a harness module or test double.
HARNESS_PACKAGE = "wellforge_harness"
HARNESS_TEST_DOUBLE_DIRS = ("fake", "conformance")  # never staged, never installed: `runtime_forbidden`
YAML_DIR = "wellforge/yaml"                          # on sys.path wherever the scripts dir is (see the inventory above)
# PyYAML's modules: yaml/__init__.py imports every one of them (cyaml.py is shipped too and fails over to pure Python)
YAML_MODULES = ("__init__", "composer", "constructor", "cyaml", "dumper", "emitter", "error", "events", "loader", "nodes",
                "parser", "reader", "representer", "resolver", "scanner", "serializer", "tokens")
# the package files every execution adapter loads besides its own module (contract binding, LaunchContext, errors)
ADAPTER_PACKAGE_FILES = ("__init__.py", "contract.py", "errors.py", "execution.py", "interface.py", "schema.py")
# Invoked by their real names (B1: `python3` is a copy, never the entry point). A missing one refuses the stage.
EXECUTABLES = {
    "python": ("python/bin/python3.13",),
    "lima": ("lima/bin/limactl",),
    "wellforge": ("wellforge/forge-node.py", "wellforge/forge-worker.py", "wellforge/forge-run.py"),
}
_SCHEMA_VERSION = re.compile(r"^SCHEMA_VERSION\s*=\s*([0-9]+)\s*$", re.M)
_COMMIT = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_SAFE_PATH = re.compile(r"^[A-Za-z0-9._+@=,~-][A-Za-z0-9._+@=,~ /-]*$")
MAX_SOURCE = 4 * 1024 * 1024


def _bundle_error(message, **detail):
    return NodeError("bundle_unverified", message, "commit or revert the named files, then stage again", detail)


def excluded(rel):
    """Never staged: interpreter caches and anything that changes Python's import path."""
    base = rel.rsplit("/", 1)[-1]
    return ("__pycache__" in rel.split("/") or base.endswith((".pyc", ".pth")) or base == "pyvenv.cfg")


# ── git ──────────────────────────────────────────────────────────────────────────────────────────────

def _git(repo_root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}   # GIT_DIR etc. must not redirect us
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        p = subprocess.run(["git", "-C", repo_root] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=env, check=False)
    except OSError as e:
        raise _bundle_error("cannot run git: %s" % e.strerror)
    if p.returncode != 0:
        raise _bundle_error("git %s failed" % args[0], stderr=p.stderr.decode("utf-8", "replace")[-500:])
    return p.stdout


def _require_clean(repo_root, paths):
    out = _git(repo_root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none",
               "--", *paths)
    dirty = sorted(e[3:].decode("utf-8", "replace") for e in out.split(b"\0") if e[3:])
    if dirty:
        raise _bundle_error("modified or untracked files under the staged sources", files=dirty[:50], count=len(dirty))


def _tracked(repo_root, paths):
    """[(repo path, git mode)] of tracked files under `paths`."""
    out = []
    for entry in _git(repo_root, "ls-files", "-z", "-s", "--", *paths).split(b"\0"):
        if not entry:
            continue
        meta, path = entry.split(b"\t", 1)
        out.append((path.decode("utf-8"), meta.split(b" ", 1)[0].decode()))
    return out


# ── bundle content ───────────────────────────────────────────────────────────────────────────────────

def _read_regular(path, limit):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as e:
        raise _bundle_error("cannot read %s: %s" % (path, e.strerror))
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise _bundle_error("not a regular file: %s" % path)
        data = f.read(limit + 1)
    if len(data) > limit:
        raise _bundle_error("larger than %d bytes: %s" % (limit, path))
    return data


def _copy_sources(repo_root, tree, sources=SOURCES):
    present, written = [], {}
    for src, dst, required in sources:
        files = _tracked(repo_root, [src])
        if not files:
            if required:
                raise _bundle_error("a required source is not tracked: %s" % src)
            continue
        present.append(src)
        for path, mode in files:
            if mode not in ("100644", "100755"):
                raise _bundle_error("only regular files are staged (git mode %s): %s" % (mode, path))
            if excluded(path):
                continue
            rel = dst + path[len(src):]
            if rel in written:
                if written[rel] != path:
                    raise _bundle_error("two sources stage the same bundle path", path=rel, sources=[written[rel], path])
                continue
            written[rel] = path
            out = os.path.join(tree, rel)
            os.makedirs(os.path.dirname(out), mode=0o700, exist_ok=True)
            with open(out, "xb") as f:
                f.write(_read_regular(os.path.join(repo_root, path), MAX_SOURCE))
    return sorted(set(present))


# ── WF-008C G-C: the gate-runtime closure and the runtime inventory ─────────────────────────────────

def _glob_segment(pat, name):
    if not any(c in pat for c in "*?["):
        return pat == name
    if name.startswith(".") and not pat.startswith("."):
        return False                                    # as glob: a wildcard never matches a hidden name
    return fnmatch.fnmatchcase(name, pat)


def glob_match(pattern, path):
    """`glob.glob(pattern, recursive=True)` semantics for one '/'-separated relative file path (`**`: zero or more
    non-hidden segments), so a closure pattern selects from a file list exactly what `gateruntime.files` globs."""
    def match(p, n):
        if not p:
            return not n
        if p[0] == "**":
            return match(p[1:], n) or (bool(n) and not n[0].startswith(".") and match(p, n[1:]))
        return bool(n) and _glob_segment(p[0], n[0]) and match(p[1:], n[1:])
    return match(pattern.split("/"), path.split("/"))


def _closure_patterns(raw):
    """The plugin-relative file patterns of a gate-runtime pin (bytes). ValueError when it is not one."""
    try:
        pins = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("gate-runtime.json is not JSON") from None
    pats = pins.get("files") if isinstance(pins, dict) else None
    if not isinstance(pats, list) or not pats or not all(isinstance(p, str) and p for p in pats):
        raise ValueError("gate-runtime.json lists no files")
    for p in pats:
        if p.startswith("/") or ".." in p.split("/"):
            raise ValueError("gate-runtime.json: %s is not plugin-relative" % p)
    return pats


def gate_runtime_sources(repo_root):
    """[(repo path, bundle path, True)] of the gate-runtime closure: every tracked plugin file a pattern of
    config/gate-runtime.json selects, at its plugin-relative path under the release root (forgesched/gateruntime.py
    digests PLUGIN_DIR, which on a node is the release root). A pattern that selects nothing refuses the stage."""
    try:
        pats = _closure_patterns(_read_regular(os.path.join(repo_root, GATE_RUNTIME), MAX_SOURCE))
    except ValueError as e:
        raise _bundle_error(str(e), path=GATE_RUNTIME)
    rels = [p[len(PLUGIN) + 1:] for p, _m in _tracked(repo_root, [PLUGIN])]
    out = set()
    for pat in pats:
        hits = [r for r in rels if glob_match(pat, r) and not excluded(r)]
        if not hits:
            raise _bundle_error("a gate-runtime pattern matches no tracked plugin file: %s" % pat, path=GATE_RUNTIME)
        out.update(hits)
    return tuple((PLUGIN + "/" + r, r, True) for r in sorted(out))


def adapter_layout(raw):
    """(package dir, module dir, module path) of the execution adapter a declaration (bytes) names in `implementation.path`, e.g.
    ("adapters/runtime/<package>", "adapters/runtime/<package>/<module dir>"). ValueError unless it is a real (not test
    double) execution declaration whose module lives in a package directly under adapters/runtime/."""
    try:
        d = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("the adapter declaration is not JSON") from None
    impl = (d.get("implementation") or {}) if isinstance(d, dict) else {}
    path = impl.get("path") if isinstance(impl, dict) else None
    if d.get("kind") != "execution" or d.get("test_double") is not False or impl.get("kind") != "module":
        raise ValueError("the adapter declaration is not a real execution module")
    parts = path.split("/") if isinstance(path, str) else []
    if (not path.startswith(ADAPTER_ROOT) or not path.endswith(".py") or len(parts) < 5 or ".." in parts
            or not all(_SAFE_PATH.match(x) for x in parts)):
        raise ValueError("the adapter declaration's implementation.path is not a module under %s<package>/" % ADAPTER_ROOT)
    if parts[2] != HARNESS_PACKAGE or parts[3] in HARNESS_TEST_DOUBLE_DIRS:
        raise ValueError("the adapter declaration's implementation.path is not a real module of %s" % HARNESS_PACKAGE)
    return "/".join(parts[:3]), "/".join(parts[:-1]), path


def adapter_sources(repo_root):
    """[(repo path, bundle path, True)] of the execution adapter: its package's top-level binding files and its own module
    directory, both derived from ADAPTER_DECLARATION (never the package's test doubles or conformance suites)."""
    try:
        pkg, mod, _path = adapter_layout(_read_regular(os.path.join(repo_root, ADAPTER_DECLARATION), MAX_SOURCE))
    except ValueError as e:
        raise _bundle_error(str(e), path=ADAPTER_DECLARATION)
    return (tuple((pkg + "/" + f, ADAPTERS_AT + pkg + "/" + f, True) for f in ADAPTER_PACKAGE_FILES)
            + ((mod, ADAPTERS_AT + mod, True),))


def runtime_forbidden(paths):
    """The paths a bundle or release must never carry: the harness's test doubles and conformance suites (an autonomous
    node refuses a test double by name; it is not even shipped). `[]` is clean."""
    root = ADAPTER_ROOT.strip("/").split("/") + [HARNESS_PACKAGE]
    out = []
    for p in sorted(paths):
        parts = p.split("/")
        # wherever the harness package sits (wellforge/adapters/runtime/ in a bundle, or any other prefix)
        for i in range(len(parts) - len(root)):
            if parts[i:i + len(root)] == root and any(x in HARNESS_TEST_DOUBLE_DIRS for x in parts[i + len(root):-1]):
                out.append(p)
                break
    return out


def wheel_pin(repo_root):
    """{name, url, sha256} of the PyYAML wheel config/gate-runtime.json pins (`pyyaml_wheel`), read, never restated."""
    try:
        pins = json.loads(_read_regular(os.path.join(repo_root, GATE_RUNTIME), MAX_SOURCE).decode("utf-8"))
        w = pins["pyyaml_wheel"]
        pin = {k: w[k] for k in ("name", "url", "sha256")}
    except (UnicodeDecodeError, ValueError, KeyError, TypeError):
        raise _bundle_error("config/gate-runtime.json pins no pyyaml_wheel {name, url, sha256}", path=GATE_RUNTIME)
    if not all(isinstance(v, str) for v in pin.values()):
        raise _bundle_error("config/gate-runtime.json pyyaml_wheel is malformed", path=GATE_RUNTIME)
    return pin


def runtime_missing(paths, read_pins, read_declaration=None):
    """What a bundle (or an installed release) lacks of the runtime inventory: the `RUNTIME_FILES` not in `paths` (its
    SHA256SUMS path column), every pattern of its own config/gate-runtime.json (`read_pins()` -> bytes) that selects
    none of `paths`, and the adapter package and module its own ADAPTER_DECLARATION_AT (`read_declaration()`) names.
    `[]` is complete."""
    paths = set(paths)
    missing = [f for f in RUNTIME_FILES if f not in paths]
    missing.extend(f for f in ("%s/%s.py" % (YAML_DIR, m) for m in YAML_MODULES) if f not in paths)
    if ADAPTER_DECLARATION_AT in paths and read_declaration is not None:
        try:
            pkg, mod, path = adapter_layout(read_declaration())
        except (OSError, NodeError, ValueError) as e:
            missing.append("%s (%s)" % (ADAPTER_DECLARATION_AT, getattr(e, "message", None) or e))
        else:
            want = [ADAPTERS_AT + x for x in ["%s/%s" % (pkg, f) for f in ADAPTER_PACKAGE_FILES]
                    + [mod + "/__init__.py", path]]
            missing.extend(f for f in want if f not in paths)
    if GATE_PINS in paths:
        try:
            pats = _closure_patterns(read_pins())
        except (OSError, NodeError, ValueError) as e:
            missing.append("%s (%s)" % (GATE_PINS, getattr(e, "message", None) or e))
        else:
            missing.extend("%s (gate-runtime closure)" % p for p in pats if not any(glob_match(p, x) for x in paths))
    return missing


def _drop_excluded(tree, top):
    for dirpath, dirnames, filenames in os.walk(os.path.join(tree, top)):
        for d in list(dirnames):
            if d == "__pycache__":
                shutil.rmtree(os.path.join(dirpath, d))
                dirnames.remove(d)
        for f in filenames:
            if excluded(f):
                os.unlink(os.path.join(dirpath, f))


def _inventory(tree):
    """Sorted (bytewise) relative paths of every regular file; refuses anything but files and directories."""
    files = []
    for dirpath, dirnames, filenames in os.walk(tree):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            rel = os.path.relpath(p, tree).replace(os.sep, "/")
            if not _SAFE_PATH.match(rel) or "//" in rel:
                raise _bundle_error("a bundle path is not representable in SHA256SUMS", path=rel)
            if stat.S_ISREG(st.st_mode):
                files.append(rel)
            elif not stat.S_ISDIR(st.st_mode):
                raise _bundle_error("the bundle may hold only regular files and directories (B1)", path=rel)
    return sorted(files, key=lambda r: r.encode("utf-8"))


def _canonical_modes(tree, executables):
    os.chmod(tree, 0o755)
    for dirpath, dirnames, filenames in os.walk(tree):
        for d in dirnames:
            os.chmod(os.path.join(dirpath, d), 0o755)
        for f in filenames:
            p = os.path.join(dirpath, f)
            rel = os.path.relpath(p, tree).replace(os.sep, "/")
            os.chmod(p, 0o755 if rel in executables else 0o644)


def sha256_file(path):
    h = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        for b in iter(lambda: f.read(M.CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def sums_text(tree):
    """The SHA256SUMS bytes for `tree` (every regular file but SHA256SUMS itself)."""
    lines = ["%s  ./%s\n" % (sha256_file(os.path.join(tree, rel)), rel) for rel in _inventory(tree) if rel != SUMS]
    return "".join(lines).encode("utf-8")


def digest_of(bundle_dir):
    """sha256 of the bundle's SHA256SUMS: THE bundle digest."""
    return hashlib.sha256(_read_regular(os.path.join(bundle_dir, SUMS), 64 * 1024 * 1024)).hexdigest()


def release_id(wellforge_version, digest):
    rid = "%s-%s" % (wellforge_version, digest[:12])
    if not _RELEASE.match(rid):
        raise _bundle_error("release id %r is not well formed" % rid)
    return rid


# ── release.json inputs read from the source tree, never by importing it ────────────────────────────

def _wellforge_version(repo_root):
    try:
        v = json.loads(_read_regular(os.path.join(repo_root, PLUGIN_JSON), 64 * 1024).decode("utf-8")).get("version")
    except (ValueError, AttributeError):
        v = None
    if not isinstance(v, str) or not re.match(r"^[0-9]+\.[0-9]+\.[0-9]+$", v):
        raise _bundle_error("plugin.json has no X.Y.Z version")
    return v


def _store_schema_version(repo_root):
    found = _SCHEMA_VERSION.findall(_read_regular(os.path.join(repo_root, MIGRATIONS), MAX_SOURCE).decode("utf-8"))
    if len(found) != 1:
        raise _bundle_error("forgerun/migrations.py must assign SCHEMA_VERSION exactly once", found=len(found))
    return int(found[0])


def _write_json(path, doc):
    with open(path, "x", encoding="utf-8") as f:
        f.write(json.dumps(doc, indent=2, sort_keys=True) + "\n")


# ── stage ────────────────────────────────────────────────────────────────────────────────────────────

def stage(out_dir, *, platform, arch, repo_root, cache_dir, fetch=M.fetch, fetch_wheel=M.fetch_pinned):
    """Build the bundle at `out_dir` (which must not exist). Returns {out, digest, release_id, files}.
    `fetch(artifact, cache_dir) -> path` and `fetch_wheel(name, url, sha256, cache_dir) -> path` are the test seams; their
    results are re-verified against the pins regardless."""
    if platform not in PLATFORMS:
        raise NodeError("unsupported_platform", "platform %r is not supported" % (platform,), "stage for darwin or linux")
    repo_root = os.path.realpath(repo_root)
    out_dir = os.path.abspath(out_dir)
    if os.path.lexists(out_dir):
        raise _bundle_error("the output directory already exists", out=out_dir)
    arts = M.select(M.load(os.path.join(repo_root, MANIFEST)), platform, arch)
    _require_clean(repo_root, [s for s, _, _ in SOURCES] + [PLUGIN_JSON, GATE_RUNTIME, ADAPTER_DECLARATION])
    gate = gate_runtime_sources(repo_root) + adapter_sources(repo_root)
    wheel = wheel_pin(repo_root)
    _require_clean(repo_root, [s for s, _, _ in gate])
    commit = _git(repo_root, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    if not _COMMIT.match(commit):
        raise _bundle_error("HEAD is not a commit id", head=commit[:80])
    version, store_version = _wellforge_version(repo_root), _store_schema_version(repo_root)

    tree = tempfile.mkdtemp(prefix=".stage-", dir=os.path.dirname(out_dir))
    try:
        for top in sorted(arts):
            a = arts[top]
            path = fetch(a, cache_dir)
            M.verify_file(path, a)
            M.extract(path, os.path.join(tree, top), a.strip_components)
            _drop_excluded(tree, top)
        sources = _copy_sources(repo_root, tree, SOURCES + gate)
        wpath = fetch_wheel(wheel["name"], wheel["url"], wheel["sha256"], cache_dir)
        M.verify_pinned(wpath, wheel["name"], wheel["sha256"])
        M.extract_wheel_package(wpath, os.path.join(tree, YAML_DIR), "yaml")
        forbidden = runtime_forbidden(_inventory(tree))
        if forbidden:
            raise _bundle_error("the bundle would ship the harness's test doubles", forbidden=forbidden[:50])
        missing = runtime_missing(_inventory(tree), lambda: _read_regular(os.path.join(tree, GATE_PINS), MAX_SOURCE),
                                  lambda: _read_regular(os.path.join(tree, ADAPTER_DECLARATION_AT), MAX_SOURCE))
        if missing:
            raise _bundle_error("the bundle lacks files the installed node reads at runtime", missing=missing)
        executables = []
        for top in sorted(EXECUTABLES):
            for rel in EXECUTABLES[top]:
                p = os.path.join(tree, rel)
                if top != "wellforge" and top not in arts:
                    continue
                if not os.path.isfile(p) or os.path.islink(p):
                    if top == "wellforge" and rel == "wellforge/forge-node.py":
                        continue                            # optional until T8
                    raise _bundle_error("executable missing from the bundle: %s" % rel)
                executables.append(rel)
        # Upstream executables keep their x bit (Lima's helpers and the guest agents, Python's own scripts): taking it away
        # would break a tool at the first boot on the real host. Deterministic: the bit comes from the pinned tarball.
        for top in sorted(arts):
            for dirpath, _dirs, files in os.walk(os.path.join(tree, top)):
                for fn in files:
                    fp = os.path.join(dirpath, fn)
                    if not os.path.islink(fp) and os.lstat(fp).st_mode & 0o111:
                        rel = os.path.relpath(fp, tree)
                        if rel not in executables:
                            executables.append(rel)
        executables.sort()
        _write_json(os.path.join(tree, RELEASE), {
            "schema": RELEASE_SCHEMA,
            "wellforge_version": version,
            "wellforge_commit": commit,
            "platform": platform,
            "arch": arch,
            "artifacts": [{"name": arts[t].name, "version": arts[t].version, "url": arts[t].url,
                           "size": arts[t].size, "sha256": arts[t].sha256, "extract_to": t} for t in sorted(arts)],
            "sources": sources,
            "executables": executables,
            "python_version": arts["python"].version,
            "lima_version": arts["lima"].version if "lima" in arts else None,
            "store_schema_version": store_version,
            "pyyaml_wheel": dict(wheel, extracted_to=YAML_DIR),
        })
        _canonical_modes(tree, set(executables))
        sums = sums_text(tree)
        with open(os.path.join(tree, SUMS), "xb") as f:
            f.write(sums)
        os.chmod(os.path.join(tree, SUMS), 0o644)
        files = len(_inventory(tree))
        digest = hashlib.sha256(sums).hexdigest()
        rid = release_id(version, digest)
        os.rename(tree, out_dir)
    except BaseException:
        shutil.rmtree(tree, ignore_errors=True)
        raise
    return {"out": out_dir, "digest": digest, "release_id": rid, "files": files}
