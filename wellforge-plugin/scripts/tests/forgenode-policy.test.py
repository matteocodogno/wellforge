#!/usr/bin/env python3
"""The cloud-execution pin (WF-008B T7; AC-10, AC-9; plan §8, §9).

1. Static scan: no code path in `forgenode/*.py`, `forge-node.py` or `config/node/**` sets a network policy of
   `unrestricted`/`allowlist` or any egress switch. The scanner itself is tested on fixtures, so an injected
   `network_policy = "unrestricted"` fails it. WF-008C T8 amends it deliberately with an explicit capability boundary
   (`ADMITTED_MODULE`, `ADMITTED`): the node may name controlled egress in exactly the listed places, never set a
   network policy or mode; negative regressions prove everything else is still refused.
2. `config.validate` refuses any extra key (a network policy, an egress switch, ...), at every level.
3. Import graph: nothing in forgeworker/, forgerun/, hooks/ or the other plugin scripts imports forgenode (AST).
4. `doctor` always reports `cloud_connected: unavailable (WF-008C)`, whatever the host state.
"""
import ast
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import config as CF  # noqa: E402
from forgenode import doctor as D  # noqa: E402
from forgenode import layout as L  # noqa: E402

C = T.Checker("forgenode-policy")
SCRIPTS = os.path.dirname(HERE)
PLUGIN = os.path.dirname(SCRIPTS)
TMP = T.make_tmp()

# ── 1. the static scanner ────────────────────────────────────────────────────────────────────────────
# A capability value, or a name that switches network access. Matched in identifiers and in string constants.
VALUE = re.compile(r"\b(unrestricted|allowlist)\b", re.I)
# WF-008C T8: the separators also cover `-` (a CLI flag `--network-policy` was not matched before).
NAME = re.compile(r"network[_-]?policy|egress|network[_-]?mode|allow[_-]?network|internet[_-]?access", re.I)
SAFE_VALUES = ("none",)                     # the only network policy forgenode may ever name (WF-008A `none`)
DENY_NAME = re.compile(r"^_?(REFUSED|DENIED|FORBIDDEN)_")   # module-level denylists: listing a value there refuses it


def _docstrings(tree):
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body:
            b = n.body[0]
            if isinstance(b, ast.Expr) and isinstance(getattr(b, "value", None), ast.Constant) and isinstance(b.value.value, str):
                out.add(id(b.value))
    return out


def _subtree(node):
    return {id(x) for x in ast.walk(node)}


def _allowed_nodes(tree):
    """Nodes in a justified refusal/denylist context:
    - the test of an `if` whose body starts with `raise` (the value is compared in order to refuse it);
    - a `raise` statement (its message names what is refused; an exception sets nothing);
    - the value of a module-level `REFUSED_*`/`DENIED_*`/`FORBIDDEN_*` assignment (a denylist);
    - a network-policy name assigned/passed/keyed with exactly the safe value `none`."""
    ok = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.If) and n.body and isinstance(n.body[0], ast.Raise):
            ok |= _subtree(n.test)
        elif isinstance(n, ast.Raise):
            ok |= _subtree(n)
        elif isinstance(n, ast.Assign) and all(isinstance(t, ast.Name) and DENY_NAME.match(t.id) for t in n.targets):
            ok |= _subtree(n)
        if isinstance(n, ast.keyword) and n.arg and NAME.search(n.arg) and _is_safe(n.value):
            ok |= _subtree(n)
        elif isinstance(n, ast.Assign) and _is_safe(n.value) and all(_name_of(t) and NAME.search(_name_of(t)) for t in n.targets):
            ok |= _subtree(n)
        elif isinstance(n, ast.Dict):
            for k, v in zip(n.keys, n.values):
                if isinstance(k, ast.Constant) and isinstance(k.value, str) and NAME.search(k.value) and _is_safe(v):
                    ok |= _subtree(k) | _subtree(v)
    return ok


def _is_safe(v):
    return isinstance(v, ast.Constant) and v.value in SAFE_VALUES


def _name_of(n):
    return n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute) else None


# ── WF-008C T8: the explicit capability boundary (integration.md I1, I3, I4, A1; deliberate amendment) ─────────────
# The node may NAME the controlled-egress capability: place and read its root-owned catalogue, report its readiness in
# doctor, provision its enforcement image, write one-shot attempt authorizations. It may never SET a network policy,
# a network mode or an unrestricted capability. So exactly two things are admitted, and nothing else changes:
#   1. one module, forgenode/egress.py, may use names whose only match is `egress` (never network_policy, network_mode,
#      allow_network, internet_access, and never a VALUE such as unrestricted/allowlist);
#   2. in the other files, exactly the listed identifiers and string constants, compared whole.
# Every admitted token must still occur in the tree (a stale admission fails), and import aliases are scanned too
# (`from . import egress` outside the admitted files is a finding). Never widen this by pattern.
ADMITTED_MODULE = "forgenode/egress.py"
# WF-008C D1 amendment (2026-12-22): the guest-local egress guard is the second admitted module. It ENFORCES the relay's
# forbidden address ranges in the kernel for the service identity; it never sets a network policy, mode or switch (the
# VALUE scan still applies to it, as to egress.py, and NAME's other words are still refused there).
ADMITTED_MODULES = (ADMITTED_MODULE, "forgenode/egressguard.py")
GUARD_UNITS = {"wellforge-egress-guard.service", "wellforge-egress-guard-check.timer", "egress_guard_unit", "egress_guard_timer"}
ADMITTED = {
    "forgenode/layout.py": {"egress_catalogue", "/egress.json", "egress_guard_unit", "egress_guard_check_unit",
                            "egress_guard_timer", "/etc/systemd/system/wellforge-egress-guard.service",
                            "/etc/systemd/system/wellforge-egress-guard-check.service",
                            "/etc/systemd/system/wellforge-egress-guard-check.timer"},
    "forgenode/authorizations.py": {"egress_profile"},
    "forgenode/cli.py": {"egress", "egress_catalogue", "egress_profile", "egress-guard", "_egress_guard", "egressguard",
                         "egress_guard"},
    "forgenode/doctor.py": {"egress", "_egress_check", "egress_pin", "egress_guard_unverified", "egress_guard", "_egress_guard",
                            "egressguard", 
                            "run as root: systemctl restart wellforge-egress-guard.service, then forge-node doctor",
                            # §7.60: the durable fail-closed finding and its remedy (recover, never a restart)
                            "egress_guard_failed_closed",
                            "the guard failed closed and stays so (WF-008C §7.60): find the cause in the guard's journal, "
                            "then run as root: forge-node egress-guard recover, then forge-node doctor"},
    "forgenode/errors.py": {"egress_guard_unverified", "egress_guard_failed_closed"},
    "forgenode/install.py": GUARD_UNITS | {"remove_egress_guard", "_do_remove_egress_guard", "egressguard"},
    "forgenode/service.py": {"egress_guard", "egressguard", "_check_egress_guard", "egress_guard_unverified",
                             "%s -> see forge-node doctor (egress_guard)"},
    "forgenode/services.py": {"egressguard", "egress-guard", "WellForge egress guard (WF-008C)",
                              "WellForge egress guard check (WF-008C)", "WellForge egress guard check timer (WF-008C)",
                              "egress_guard_unit", "egress_guard_check_unit", "egress_guard_timer"},
    "forgenode/bundle.py": {"adapters/egress-image/definition.json", "wellforge/egress-image/definition.json"},
    "forgenode/images.py": {"egress", "egress-image/definition.json"},
    # WF-008C G-A: the production wiring hands the egress module's capability probe to the scheduler under WF-009's own
    # keyword (`configure(egress=...)`) and names the synthetic acceptance adapter's `egress_probe` setting; it never
    # sets a policy or a mode (forgesched decides the network per attempt, WF-008A enforces it)
    "forgenode/wiring.py": {"egress", "egress_mod", "egress_probe"},
}


def _admitted_key(label):
    for key in list(ADMITTED) + list(ADMITTED_MODULES):
        if label == key or label.endswith("/" + key):
            return key
    return None


def _admitted(label, token):
    """True when this whole token is inside the explicit boundary for this file."""
    key = _admitted_key(label)
    if key is None or VALUE.search(token):
        return False
    if key in ADMITTED_MODULES:
        return not NAME.search(re.sub(r"egress", "", token, flags=re.I))
    return token in ADMITTED[key]


def _raw_python(text, label):
    """[(line, kind, token)] of every capability-looking token outside a justified context, import aliases included."""
    tree = ast.parse(text, label)
    skip, ok = _docstrings(tree), _allowed_nodes(tree)
    found = []
    for n in ast.walk(tree):
        if id(n) in ok or id(n) in skip:
            continue
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            if VALUE.search(n.value) or NAME.search(n.value):
                found.append((n.lineno, "string", n.value))
            continue
        if isinstance(n, ast.ImportFrom) and n.module:
            for part in n.module.split("."):
                if NAME.search(part) or VALUE.search(part):
                    found.append((n.lineno, "import", part))
            continue
        idents = ([n.name, n.asname] if isinstance(n, ast.alias) else
                  [n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute) else
                   n.arg if isinstance(n, (ast.keyword, ast.arg)) else
                   n.name if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else None])
        for ident in idents:
            for part in (ident or "").split("."):
                if part and (NAME.search(part) or VALUE.search(part)):
                    found.append((getattr(n, "lineno", 0), "name", part))
    return found


def scan_python(text, label, used=None):
    found = []
    for line, kind, token in _raw_python(text, label):
        if _admitted(label, token):
            if used is not None:
                used.add((_admitted_key(label), token))
            continue
        found.append("%s:%d %s %r" % (label, line, kind, token[:60]))
    return found


def scan_data(text, label):
    """config/node/**: JSON is walked (keys and string values); anything else is scanned line by line, comments removed."""
    found = []
    if label.endswith(".json"):
        def walk(v, where):
            if isinstance(v, dict):
                for k, x in v.items():
                    if NAME.search(k) or VALUE.search(k):
                        found.append("%s: key %s" % (label, where + "/" + k))
                    walk(x, where + "/" + k)
            elif isinstance(v, list):
                for i, x in enumerate(v):
                    walk(x, "%s[%d]" % (where, i))
            elif isinstance(v, str) and (VALUE.search(v) or NAME.search(v)):
                found.append("%s: value at %s" % (label, where))
        walk(json.loads(text), "")
        return found
    for i, line in enumerate(text.splitlines(), 1):
        code = re.sub(r"(^|\s)#.*$", "", line)
        if VALUE.search(code) or NAME.search(code):
            found.append("%s:%d %s" % (label, i, code.strip()[:80]))
    return found


def scan_tree(used=None):
    found, scanned = [], []
    pkg = os.path.join(SCRIPTS, "forgenode")
    files = [os.path.join(pkg, n) for n in sorted(os.listdir(pkg)) if n.endswith(".py")]
    cli = os.path.join(SCRIPTS, "forge-node.py")
    if os.path.exists(cli):
        files.append(cli)
    for p in files:
        with open(p, encoding="utf-8") as f:
            found += scan_python(f.read(), os.path.relpath(p, PLUGIN), used)
        scanned.append(p)
    cfg = os.path.join(PLUGIN, "config", "node")
    for d, _, names in os.walk(cfg):
        for n in sorted(names):
            p = os.path.join(d, n)
            with open(p, encoding="utf-8", errors="replace") as f:
                found += scan_data(f.read(), os.path.relpath(p, PLUGIN))
            scanned.append(p)
    return found, scanned


# the scanner on fixtures: every injected capability is found, every justified context is not
BAD = {
    "assign": 'network_policy = "unrestricted"\n',
    "keyword": 'run(task, network_policy="allowlist")\n',
    "attribute": 'req.network_policy = "unrestricted"\n',
    "dict key": 'cfg = {"network_policy": "unrestricted"}\n',
    "egress switch": 'cfg = {"egress": True}\n',
    "egress attr": 'node.egress_enabled = 1\n',
    "egress function": 'def enable_egress():\n    pass\n',
    "value alone": 'POLICY = "unrestricted"\n',
    "compare without refusal": 'if p == "unrestricted":\n    enable()\n',
    "set before a raise": 'req.network_policy = "unrestricted"\nraise NodeError("x", "y")\n',
    "network mode": 'spec["NetworkMode"] = "bridge"\n',
}
for desc, src in BAD.items():
    C.true("scanner finds an injected capability (%s)" % desc, scan_python(src, "fixture.py"))
GOOD = {
    "docstring": '"""Never `unrestricted`, never egress (AC-10)."""\n',
    "comment": '# network_policy = "unrestricted" is refused by WF-008A\nx = 1\n',
    "refusal": 'if req.network_policy in ("unrestricted", "allowlist"):\n    raise NodeError("config_invalid", "no egress")\n',
    "denylist": 'REFUSED_POLICIES = ("unrestricted", "allowlist")\n',
    "the safe value": 'run(task, network_policy="none")\nnetwork_policy = "none"\nd = {"network_policy": "none"}\n',
}
for desc, src in GOOD.items():
    C.check("scanner allows a justified context (%s)" % desc, scan_python(src, "fixture.py"), [])
C.true("data scanner finds a JSON key", scan_data('{"vm": {"network_policy": "none"}}', "x.json"))
C.true("data scanner finds a JSON value", scan_data('{"mode": "unrestricted"}', "x.json"))
C.true("data scanner finds a YAML key", scan_data("networks:\n  egress: allow\n", "x.yaml"))
C.check("data scanner ignores YAML comments", scan_data("# no egress here\nmounts: []\n", "x.yaml"), [])

# an injected file in a copy of the package fails the pin (the done-when of T7)
inj = os.path.join(TMP, "injected.py")
with open(inj, "w") as f:
    f.write('"""A module."""\nfrom .errors import NodeError\n\n\ndef configure(rec):\n    rec["x"] = 1\n    network_policy = "unrestricted"\n    return network_policy\n')
with open(inj, encoding="utf-8") as f:
    C.true("the pin fails on an injected `network_policy = \"unrestricted\"`", scan_python(f.read(), "forgenode/injected.py"))

# ── WF-008C T8: the amended boundary admits only what it names (negative regressions) ──────────────────────────
STILL_REFUSED = {
    # the admitted module may name egress, never set a policy, a mode or a value
    ("forgenode/egress.py", "policy assignment"): 'network_policy = "unrestricted"\n',
    ("forgenode/egress.py", "policy keyword"): 'run(task, network_policy="controlled-egress")\n',
    ("forgenode/egress.py", "network mode"): 'spec["NetworkMode"] = "bridge"\n',
    ("forgenode/egress.py", "allowlist value"): 'POLICY = "allowlist"\n',
    ("forgenode/egress.py", "egress plus a policy name"): 'egress_network_policy = 1\n',
    ("forgenode/egress.py", "internet switch"): 'allow_internet_access = True\n',
    ("forgenode/egress.py", "allow_network switch"): 'egress_allow_network = True\n',
    # an admitted file admits only its exact tokens
    ("forgenode/layout.py", "another egress name"): 'egress_enabled = True\n',
    ("forgenode/layout.py", "another egress string"): 'path = "/etc/egress-override.json"\n',
    ("forgenode/doctor.py", "an egress switch key"): 'cfg = {"egress_on": True}\n',
    ("forgenode/cli.py", "a policy argument"): 's.add_argument("--network-policy")\n',
    ("forgenode/cli.py", "an egress flag"): 's.add_argument("--allow-egress")\n',
    ("forgenode/images.py", "another egress image path"): 'p = "egress-image/Dockerfile"\n',
    ("forgenode/bundle.py", "an egress source outside the pair"): 'S = ("adapters/egress-image/Dockerfile", "x", True)\n',
    ("forgenode/authorizations.py", "an egress switch"): 'rec["egress_enabled"] = True\n',
    ("forgenode/wiring.py", "an egress switch"): 'egress_enabled = True\n',
    ("forgenode/wiring.py", "a policy in the container config"): 'c["network_policy"] = "unrestricted"\n',
    ("forgenode/wiring.py", "a network mode in the container config"): 'c["network_mode"] = "bridge"\n',
    ("forgenode/wiring.py", "an allowlist value"): 'c["egress"] = "allowlist"\n',
    ("forgenode/wiring.py", "another egress name"): 'egress_profile = "default"\n',
    ("forgenode/wiring.py", "an egress alias other than the admitted one"): 'from . import egress as egress_policy\n',
    # files outside the boundary admit nothing
    ("forgenode/service.py", "importing the node egress module"): 'from . import egress as EG\n',
    ("forgenode/service.py", "importing the WF-008A egress module"): 'from forgeworker import egress\n',
    ("forgenode/service.py", "importing from it"): 'from forgeworker.egress import resolve\n',
    ("forgenode/config.py", "naming the network policy value"): 'POL = "controlled-egress"\n',
    ("forgenode/config.py", "a target"): 'TARGETS = ("none", "scheduler", "egress")\n',
    ("forgenode/install.py", "the catalogue property"): 'p = layout.egress_catalogue\n',
    ("forgenode/egress2.py", "a second egress module"): 'def egress_check():\n    pass\n',
    ("forgenode/egress_extra.py", "a lookalike module name"): 'egress = 1\n',
}
for (label, desc), src in STILL_REFUSED.items():
    C.true("amended boundary still refuses %s in %s" % (desc, label), scan_python(src, "scripts/" + label))
STILL_ADMITTED = {
    ("forgenode/egress.py", "its own names"): 'def check(layout):\n    return layout.egress_catalogue, "controlled-egress"\n',
    ("forgenode/layout.py", "the catalogue property"): 'def egress_catalogue(self):\n    return self.etc_dir + "/egress.json"\n',
    ("forgenode/doctor.py", "the check"): 'from . import egress as EG\nchecks.append(_guard("egress", lambda: _egress_check(1)))\n',
    ("forgenode/wiring.py", "the probe handed to the scheduler"):
        'from . import egress as egress_mod\nkw = {"egress": egress_mod.capability_probe(1)}\nk = "egress_probe"\n',
    ("forgenode/bundle.py", "the definition pair"): 'S = ("adapters/egress-image/definition.json", "wellforge/egress-image/definition.json", True)\n',
}
for (label, desc), src in STILL_ADMITTED.items():
    C.check("amended boundary admits %s in %s" % (desc, label), scan_python(src, "scripts/" + label), [])
C.true("the boundary is exact strings, never a pattern (no regex, no wildcard among the admitted tokens)",
       all(isinstance(t, str) and not re.search(r"[*?\[\]^$\\]", t) for v in ADMITTED.values() for t in v))
C.check("a fixture outside forgenode is never admitted", scan_python('x = "egress_catalogue"\n', "fixture.py") != [], True)

# the real tree
used = set()
found, scanned = scan_tree(used)
C.check("forgenode, forge-node.py and config/node set no network capability (AC-10)", found, [])
C.check("WF-008C: every admitted token is still used (no stale admission)",
        sorted((k, t) for k, v in ADMITTED.items() for t in v if (k, t) not in used), [])
C.true("WF-008C: the admitted module exists and was scanned",
       any(p.endswith(os.path.join("forgenode", "egress.py")) for p in scanned))
C.true("the scan covers the package (doctor, config, layout)",
       {"doctor.py", "config.py", "layout.py"} <= {os.path.basename(p) for p in scanned})

# ── 2. config.validate refuses any extra key, at every level ─────────────────────────────────────────
for key, val in [("network_policy", "unrestricted"), ("network_policy", "none"), ("egress", True), ("allowlist", ["x"]),
                 ("network", {"mode": "unrestricted"}), ("cloud_connected", True), ("capabilities", ["net"])]:
    C.raises("top-level %s refused" % key, "config_invalid", lambda k=key, v=val: CF.validate(T.sample_config(**{k: v})))
base = T.sample_config()
for section in ("service", "ops", "operator", "runtime"):
    rec = T.sample_config()
    rec[section] = dict(base[section], egress=True)
    C.raises("%s.egress refused" % section, "config_invalid", lambda r=rec: CF.validate(r))
rec = T.sample_config(credentials=[{"name": "ANTHROPIC_API_KEY", "purpose": "harness:claude-code", "network_policy": "unrestricted"}])
C.raises("slot with a network policy refused", "config_invalid", lambda: CF.validate(rec))
for target in ("unrestricted", "allowlist", "cloud"):
    C.raises("target %s refused" % target, "config_invalid", lambda t=target: CF.validate(T.sample_config(target=t)))

# ── 3. import graph: nothing outside forgenode imports it (AC-9) ─────────────────────────────────────
MOD = re.compile(r"^forgenode(\.|$)")


def imports_forgenode(text, label):
    tree = ast.parse(text, label)
    hits = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            hits += ["%s:%d import %s" % (label, n.lineno, a.name) for a in n.names if MOD.match(a.name)]
        elif isinstance(n, ast.ImportFrom):
            if n.module and MOD.match(n.module):
                hits.append("%s:%d from %s" % (label, n.lineno, n.module))
            elif any(MOD.match(a.name) for a in n.names):
                hits.append("%s:%d from %s import forgenode" % (label, n.lineno, "." * n.level + (n.module or "")))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and MOD.match(n.value):
            hits.append("%s:%d dynamic %r" % (label, n.lineno, n.value))      # importlib / __import__ by name
    return hits


for desc, src in {"import": "import forgenode\n", "import sub": "import forgenode.config as c\n",
                  "from": "from forgenode import doctor\n", "from sub": "from forgenode.layout import Layout\n",
                  "relative": "from .. import forgenode\n", "dynamic": "importlib.import_module('forgenode.service')\n",
                  "__import__": "__import__('forgenode')\n"}.items():
    C.true("import scanner finds %s" % desc, imports_forgenode(src, "fixture.py"))
C.check("import scanner ignores forgeworker", imports_forgenode("from forgeworker import node\nimport forgerun\n", "f.py"), [])


def outside_files():
    """Every .py of the plugin except forgenode itself, its CLI and its own suites; plus every hook file."""
    out = []
    for top in (SCRIPTS, os.path.join(PLUGIN, "hooks")):
        for d, dirs, names in os.walk(top):
            dirs[:] = [x for x in dirs if x not in ("forgenode", "__pycache__")]
            for n in names:
                if n == "forge-node.py" or n.startswith(("forgenode-", "forgenode_")):
                    continue
                out.append(os.path.join(d, n))
    return sorted(out)


hits, n_py, n_hook = [], 0, 0
for p in outside_files():
    rel = os.path.relpath(p, PLUGIN)
    if p.endswith(".py"):
        n_py += 1
        with open(p, encoding="utf-8") as f:
            hits += imports_forgenode(f.read(), rel)
    elif rel.startswith("hooks" + os.sep):
        n_hook += 1
        with open(p, encoding="utf-8", errors="replace") as f:
            if re.search(r"forgenode|forge-node\.py", f.read()):
                hits.append("%s mentions forgenode" % rel)
C.check("no forgeworker/forgerun/hook/plugin-script module imports forgenode (AC-9)", hits, [])
C.true("the import scan covers forgeworker, forgerun and the hooks",
       n_py > 50 and n_hook > 5 and any("forgeworker" in p for p in outside_files())
       and any("forgerun" + os.sep in p for p in outside_files()))

# ── 4. doctor always reports cloud_connected unavailable (AC-10) ─────────────────────────────────────
C.check("the constant", L.CLOUD_CONNECTED, "unavailable (WF-008C)")


def boom(argv):
    raise OSError(5, "no service manager")


for platform in ("darwin", "linux"):
    empty = os.path.join(TMP, "empty-" + platform)
    os.mkdir(empty, 0o700)
    for desc, runner in (("nothing installed", lambda argv: (1, "", "")), ("runner broken", boom)):
        r = D.run(L.Layout(platform, root=empty), runner=runner, owners=(0, os.geteuid()), now=0)
        C.check("%s %s: cloud_connected" % (platform, desc), r["cloud_connected"], L.CLOUD_CONNECTED)
        C.true("%s %s: rendered" % (platform, desc), "cloud_connected: unavailable (WF-008C)" in D.render(r))
        C.check("%s %s: not ok" % (platform, desc), r["ok"], False)
C.check("doctor names no other cloud state",
        [n.value for n in ast.walk(ast.parse(open(D.__file__, encoding="utf-8").read()))
         if isinstance(n, ast.Constant) and isinstance(n.value, str) and re.search(r"cloud.?connected\b.*\b(on|true|yes|available)\b", n.value, re.I)],
        [])

T.cleanup(TMP)
C.done()
