#!/usr/bin/env python3
"""Validate the tier workflow definitions (workflow/0.1) and list the plan rules.

    workflow.py validate [--plugin DIR] [--definitions DIR] [--json]
    workflow.py compile  (<tier> | --all) [--plugin DIR] [--definitions DIR] [--out DIR]
    workflow.py render   (<tier> | --all) [--plugin DIR] [--definitions DIR]
    workflow.py rules

validate  checks the definition set (config/workflows/{spike,mvp,production}.json) and its
          catalogue (catalogue.json) against the schema, then runs the 35 named plan rules.
          Every rejection reads `<file>: <rule> at <location>: <what is wrong> (expected <value>)`.
compile   turns a FULLY validated definition into its execution plan (workflow-plan/0.1, see
          config/workflows/plan-0.1.schema.json): a canonical, deterministic JSON document with
          plan_sha256. It refuses an invalid set (exit 1) and an incompletely validated one
          (exit 3) and writes nothing in either case. It reads no Markdown beyond agent
          frontmatter and it executes, schedules and persists nothing: the only thing it ever
          writes is <tier>.plan.json under --out (or stdout).
render    prints deterministic Markdown of a tier's pipeline for people (stage graph, roles, gates,
          check modes, retry policy, done gate). Its first line states readiness: a completely
          validated set names its execution-ready plan and hash; an incompletely validated one
          (exit 3 from validate) says "NOT execution-ready". It refuses an invalid set (exit 1).
          It is documentation, never an execution plan.
rules     lists the plan rules, one per line.

The plan rules read DATA only: the definitions, the catalogue, the spec-frontmatter schema,
rigor-budgets.yml, model-routing.yml, model-tiers.yml, security-triggers.yml, the frontmatter of
agents/*.md and forge-state.py's GATE_CONDITIONS. They never read a Markdown body: an agent file
is read up to the end of its frontmatter and no further. Comparing definitions with command and
skill prose is the job of the repository's tests, never of this script (AC-6.5).

Exit codes:
  0  valid, and every plan rule was checked
  1  at least one rejection
  2  usage error, an unreadable file, or a schema this validator cannot use
  3  INCOMPLETE: no rejection, but some rules were not checked because a source is absent (pyyaml,
     agents/, model-routing.yml ...). The rules are printed; the run is never reported as success.
     A shipped adapter layer has no agents/, so validate exits 3 there.

Stdlib only (pyyaml for the YAML policy sources, and without it those rules are "not checked").
The schema validator is schema_subset.py, a generated copy of the WF-005 stdlib validator
(scripts/workflow-sync.py). Nothing here executes, schedules or persists anything.
"""
import argparse
import collections
import glob
import hashlib
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    import schema_subset as S  # noqa: E402 - the generated copy sits next to this script
except ImportError as _exc:  # pragma: no cover - a broken install, not a validation result
    sys.exit(f"workflow.py: cannot import schema_subset.py from {HERE} ({_exc})")

DEFAULT_PLUGIN = os.path.dirname(HERE)
SCHEMA_FILE = "workflow-0.1.schema.json"
CATALOGUE_FILE = "catalogue.json"
DEFINITION_VERSION = "workflow/0.1"
CATALOGUE_VERSION = "workflow-catalogue/0.1"

# ── the 35 plan rules: (id, acceptance criterion). One list; the test suite compares it with the
# invalid-fixture directory. The order is the order rejections are reported in.
RULES = (
    ("schema-version", "AC-2.1"),
    ("closed-schema", "AC-2.1"),
    ("required-field", "AC-2.1"),
    ("malformed-value", "AC-2.1"),
    ("duplicate-id", "AC-2.2"),
    ("missing-dependency", "AC-2.2"),
    ("cycle", "AC-2.2"),
    ("unknown-ref", "AC-1.3"),
    ("unknown-role", "AC-1.3"),
    ("unknown-tier", "AC-1.3"),
    ("tier-set", "AC-1.3"),
    ("unknown-artifact", "AC-1.3"),
    ("unknown-status", "AC-1.3"),
    ("unknown-gate-condition", "AC-1.3"),
    ("unknown-budget-key", "AC-1.3"),
    ("unknown-model-tier", "AC-1.3"),
    ("unknown-check", "AC-1.3"),
    ("restated-value", "AC-1.3"),
    ("harness-specific", "AC-1.6"),
    ("policy-missing", "AC-1.4"),
    ("policy-kind", "AC-1.4/3.4"),
    ("policy-vs-done-gate", "AC-1.4"),
    ("revision-mismatch", "AC-1.5"),
    ("revision-anchor", "AC-1.5"),
    ("role-cannot-write", "AC-2.3"),
    ("capability-beyond-agent", "AC-2.3"),
    ("agent-passes-human-gate", "AC-2.3"),
    ("self-review", "AC-2.3"),
    ("excluded-model-tier", "AC-1.2"),
    ("floor-missing", "AC-2.4"),
    ("tier-drops", "AC-2.4"),
    ("mode-below-rule", "AC-2.4"),
    ("fix-round-cap", "AC-2.4"),
    ("debug-attempt-limit", "AC-2.4"),
    ("rigor-lowering", "AC-2.4"),
    ("profile-weakens", "AC-6.4"),
)
RULE_IDS = tuple(r for r, _ in RULES)
RULE_ORDER = {r: i for i, r in enumerate(RULE_IDS)}

DESCRIPTIONS = {
    "schema-version": "the schema version is the one this validator knows; nothing else runs on a file that differs",
    "closed-schema": "no unknown key anywhere",
    "required-field": "every required key is present",
    "malformed-value": "every value has the shape the schema states",
    "duplicate-id": "stage, gate and verification ids are unique",
    "missing-dependency": "every needs/after names a stage or human gate of the definition",
    "cycle": "the stage dependency graph is acyclic",
    "unknown-ref": "reviews, produced_by, evidence revision, shared_by and policy keys name real stages or verifications",
    "unknown-role": "every role is an agent in agents/ or the main loop",
    "unknown-tier": "every tier named is a rigor tier of spec-frontmatter.schema.json",
    "tier-set": "the definitions cover exactly the rigor tiers",
    "unknown-artifact": "an artifact that gets a status has frontmatter in spec-frontmatter.schema.json",
    "unknown-status": "a status set on an artifact is one of that artifact's statuses",
    "unknown-gate-condition": "a done or precondition names a condition of forge-state.py GATE_CONDITIONS",
    "unknown-budget-key": "the budget key exists in rigor-budgets.yml",
    "unknown-model-tier": "an excluded model tier exists in model-routing.yml",
    "unknown-check": "a check verification has an entry in catalogue.json",
    "restated-value": "free text restates no budget, trigger or gate-condition value",
    "harness-specific": "no string names a harness, provider, model or runtime API",
    "policy-missing": "every verification and every catalogue check has a policy",
    "policy-kind": "a policy mode is allowed for the kind (ignored: verdicts; unmodelled: checks)",
    "policy-vs-done-gate": "a verdict's policy agrees with where forge-state.py applies its condition, and a tier carries a verdict verification for each verdict condition it applies",
    "revision-mismatch": "verdicts of parallel stages name the same revision",
    "revision-anchor": "the revision named by evidence is a stage that writes code",
    "role-cannot-write": "a stage that writes is run only by roles that can write",
    "capability-beyond-agent": "a stage grants a role only capabilities its agent file grants",
    "agent-passes-human-gate": "a human gate is recorded by the main loop, never an agent",
    "self-review": "a review or evaluation stage is not run by the role whose work it reviews",
    "excluded-model-tier": "no role is routed to a model tier the definition excludes",
    "floor-missing": "every tier has the security floor as a blocking check",
    "tier-drops": "a higher tier keeps every stage, gate and blocking check of the tier below, and every tier carries the catalogue's human gates",
    "mode-below-rule": "no check is weaker than the catalogue's blocking_from tier allows",
    "fix-round-cap": "the fix-round cap and rounds per grant stay within the catalogue limits",
    "debug-attempt-limit": "the debugging attempt limit stays within the catalogue limit",
    "rigor-lowering": "graduation raises the tier; rigor is raise-only",
    "profile-weakens": "a non-default profile is declared in the catalogue, covers its tiers, and relaxes the default profile's definition of a tier only by an authorized substitution",
}
assert tuple(DESCRIPTIONS) == RULE_IDS

# Capabilities are harness-neutral. The one mapping from the plugin's agent format (frontmatter
# `tools` / `disallowedTools`) to them lives here; it is not part of the schema or of any plan.
TOOL_CAPS = {
    "Read": "read", "Grep": "search", "Glob": "search",
    "Write": "write", "Edit": "write", "MultiEdit": "write", "NotebookEdit": "write",
    "Bash": "execute", "WebFetch": "web", "WebSearch": "web",
}
ALL_CAPS = ("read", "search", "write", "execute", "web")
RUNTIME_API_TOKENS = ("AskUserQuestion", "subagent_type", "CLAUDE_PLUGIN_ROOT", "installed_plugins.json")

# forge-state.py done_gate() reads no verdict at spike (a spike closes on prose, not on a machine-read
# gate), so a spike definition owes the done gate no verdict verification.
DONE_GATE_EXEMPT_TIERS = ("spike",)
FALLBACK_PROFILE = "full"


def default_profile(cat):
    """The catalogue's default execution profile (WF-024); `full` when the catalogue names none."""
    prof = (cat.get("profiles") or {}) if isinstance(cat, dict) else {}
    return prof.get("default") if isinstance(prof.get("default"), str) else FALLBACK_PROFILE


def profile_of(d, cat):
    return d.get("profile") or default_profile(cat)


def applies_to(applies, tier, profile, default):
    """Does a GATE_CONDITIONS row apply to a definition? Rows of the default profile say "every tier"
    or name a tier; a row of another profile names that profile, and only that profile reads it."""
    if profile == default:
        return applies in ("every tier", tier)
    return applies == profile
VERDICT_CONDITION = re.compile(r"\bverdicts?\b")

CHECK_MODES = ("advisory", "blocking", "unmodelled")
VERDICT_MODES = ("advisory", "blocking", "ignored")
PARSE = {"ok": 0, "rejected": 1, "usage": 2, "incomplete": 3}

Problem = collections.namedtuple("Problem", "file rule location message expected")


def format_problem(p):
    return f"{p.file}: {p.rule} at {p.location}: {p.message} (expected {p.expected})"


# ── sources: every canonical value a definition is checked against ────────────────────────────
# A rule needs some sources; a source that is absent makes its rules "not checked" (exit 3).
RULE_NEEDS = {
    "unknown-role": ("agents",),
    "unknown-tier": ("tiers",),
    "tier-set": ("tiers",),
    "unknown-artifact": ("tiers",),
    "unknown-status": ("tiers",),
    "unknown-gate-condition": ("gate-conditions",),
    "unknown-budget-key": ("budgets",),
    "unknown-model-tier": ("routing",),
    "restated-value": ("budgets", "triggers", "gate-conditions"),
    "harness-specific": ("model-tiers",),
    "policy-vs-done-gate": ("gate-conditions", "tiers"),
    "role-cannot-write": ("agents",),
    "capability-beyond-agent": ("agents",),
    "excluded-model-tier": ("routing",),
    "tier-drops": ("tiers",),
    "mode-below-rule": ("tiers",),
    "rigor-lowering": ("tiers",),
}


def _have(src, rule):
    """True when every source `rule` needs is present."""
    return not any(k in src.missing for k in RULE_NEEDS.get(rule, ()))


def _natural(text):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", text)]


def _frontmatter(path):
    """The parsed YAML frontmatter of a Markdown file. Reads up to the closing delimiter only:
    the body is never read, so no rule can depend on it."""
    import yaml
    lines = []
    with open(path, encoding="utf-8") as fh:
        if fh.readline().rstrip("\n") != "---":
            return None
        for line in fh:
            if line.rstrip("\n") == "---":
                break
            lines.append(line)
        else:
            return None
    return yaml.safe_load("".join(lines)) or {}


def agent_capabilities(frontmatter):
    """The capabilities an agent file grants. No `tools` key inherits every tool."""
    tools = frontmatter.get("tools")
    granted = set(tools) if tools else set(TOOL_CAPS)
    granted -= set(frontmatter.get("disallowedTools") or [])
    return frozenset(TOOL_CAPS[t] for t in granted if t in TOOL_CAPS)


def _resolve_ref(schema, root):
    while isinstance(schema, dict) and "$ref" in schema:
        ref = schema["$ref"]
        schema = root if ref == "#" else root["$defs"][ref[len("#/$defs/"):]]
    return schema


class Sources:
    """The canonical data sources, loaded once. `missing` maps a source id to what is absent."""

    def __init__(self, plugin):
        self.plugin = plugin
        self.missing = {}
        self.tiers = None            # rigor tiers in order (spec-frontmatter.schema.json $defs.rigor)
        self.artifact_status = None  # artifact file -> frozenset of statuses
        self.gate_conditions = None  # [(condition, applies_at, why)]
        self.budget_keys = None      # {"tiers.mvp", ...}
        self.wallclock_ceilings = ()
        self.routing = None          # agent -> model tier
        self.model_tier_names = None
        self.harness_tokens = None   # lowercase tokens that name a harness, provider or model
        self.trigger_globs = ()
        self.trigger_words = ()
        self.agents = None           # agent -> frozenset of capabilities
        self.raw = {}                # source id -> {"path", "content", optional "symbol"/"part"}: what compile hashes
        self.budget_values = {}      # "tiers.mvp" -> {...}
        self.budgets_advisory = None
        self.always_at_tier = ()
        self.agent_models = {}       # agent -> model tier (model-routing.yml)
        self._load()

    def _gone(self, key, what):
        self.missing[key] = what

    def _load(self):
        cfg = os.path.join(self.plugin, "config")
        self._load_tiers(cfg)
        self._load_gate_conditions()
        try:
            import yaml  # noqa: F401
        except ImportError:
            for key in ("budgets", "routing", "model-tiers", "triggers", "agents"):
                self._gone(key, "pyyaml")
            return
        self._load_budgets(cfg)
        self._load_routing(cfg)
        self._load_model_tiers(cfg)
        self._load_triggers(cfg)
        self._load_agents()

    def _yaml(self, key, path, what):
        import yaml
        try:
            with open(path, encoding="utf-8") as fh:
                data = yaml.safe_load(fh)
        except (OSError, yaml.YAMLError):
            self._gone(key, what)
            return None
        if not isinstance(data, dict):
            self._gone(key, what)
            return None
        return data

    def _load_tiers(self, cfg):
        path = os.path.join(cfg, "spec-frontmatter.schema.json")
        try:
            with open(path, encoding="utf-8") as fh:
                fm = json.load(fh)
            self.tiers = list(fm["$defs"]["rigor"]["enum"])
            statuses = {}
            for name, art in fm["artifacts"].items():
                prop = (art.get("properties") or {}).get("status")
                if prop is not None:
                    statuses[name] = frozenset(_resolve_ref(prop, fm).get("enum", ()))
                else:
                    statuses[name] = frozenset()
            self.artifact_status = statuses
            self.raw["frontmatter-schema"] = {"path": "config/spec-frontmatter.schema.json", "content": fm}
        except (OSError, ValueError, KeyError, TypeError):
            self.tiers = None
            self._gone("tiers", "config/spec-frontmatter.schema.json")

    def _load_gate_conditions(self):
        path = os.path.join(self.plugin, "scripts", "forge-state.py")
        try:
            spec = importlib.util.spec_from_file_location("wellforge_forge_state", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.gate_conditions = [tuple(row) for row in module.GATE_CONDITIONS]
            self.raw["gate-conditions"] = {"path": "scripts/forge-state.py", "symbol": "GATE_CONDITIONS",
                                           "content": [list(row) for row in self.gate_conditions]}
        except Exception:  # noqa: BLE001 - any failure to load the source means "not checked"
            self.gate_conditions = None
            self._gone("gate-conditions", "scripts/forge-state.py GATE_CONDITIONS")

    def _load_budgets(self, cfg):
        data = self._yaml("budgets", os.path.join(cfg, "rigor-budgets.yml"), "config/rigor-budgets.yml")
        if data is None:
            return
        tiers = data.get("tiers")
        if not isinstance(tiers, dict):
            self._gone("budgets", "config/rigor-budgets.yml")
            return
        self.budget_keys = {f"tiers.{name}" for name in tiers}
        self.budget_values = {f"tiers.{name}": v for name, v in tiers.items() if isinstance(v, dict)}
        self.budgets_advisory = data.get("advisory_only")
        self.raw["rigor-budgets"] = {"path": "config/rigor-budgets.yml", "content": data}
        self.wallclock_ceilings = tuple(sorted({
            v["wallclock_per_batch_minutes"] for v in tiers.values()
            if isinstance(v, dict) and isinstance(v.get("wallclock_per_batch_minutes"), (int, float))}))

    def _load_routing(self, cfg):
        data = self._yaml("routing", os.path.join(cfg, "model-routing.yml"), "config/model-routing.yml")
        if data is None:
            return
        agents = data.get("agents")
        if not isinstance(agents, dict):
            self._gone("routing", "config/model-routing.yml")
            return
        self.routing = {name: v.get("tier") for name, v in agents.items() if isinstance(v, dict)}
        self.raw["model-routing"] = {"path": "config/model-routing.yml", "content": data}
        self.model_tier_names = sorted({t for t in self.routing.values() if t})

    def _load_model_tiers(self, cfg):
        data = self._yaml("model-tiers", os.path.join(cfg, "model-tiers.yml"), "config/model-tiers.yml")
        if data is None:
            return
        tools = data.get("tools")
        if not isinstance(tools, dict):
            self._gone("model-tiers", "config/model-tiers.yml")
            return
        tokens = set()
        for tool, providers in tools.items():
            tokens.add(str(tool))
            for provider, tiers in (providers or {}).items():
                tokens.add(str(provider))
                for model in (tiers or {}).values():
                    tokens.add(str(model))
                    if "/" in str(model):
                        tokens.add(str(model).rsplit("/", 1)[1])
        tokens.update(RUNTIME_API_TOKENS)
        self.harness_tokens = sorted((t for t in tokens if len(t) >= 3), key=lambda t: (-len(t), t))

    def _load_triggers(self, cfg):
        data = self._yaml("triggers", os.path.join(cfg, "security-triggers.yml"), "config/security-triggers.yml")
        if data is None:
            return
        self.trigger_globs = tuple(str(p) for p in data.get("patterns") or [])
        self.trigger_words = tuple(str(p) for p in data.get("path_contains") or [])
        self.always_at_tier = tuple(str(t) for t in data.get("always_at_tier") or [])
        self.raw["security-triggers"] = {"path": "config/security-triggers.yml", "content": data}

    def _load_agents(self):
        folder = os.path.join(self.plugin, "agents")
        files = sorted(glob.glob(os.path.join(folder, "*.md")))
        if not files:
            self._gone("agents", "agents/")
            return
        agents = {}
        try:
            for path in files:
                fm = _frontmatter(path)
                if fm is None:
                    raise ValueError(path)
                name = os.path.splitext(os.path.basename(path))[0]
                agents[name] = agent_capabilities(fm)
                self.raw[f"agent:{name}"] = {
                    "path": f"agents/{name}.md", "part": "frontmatter.tools,disallowedTools",
                    "content": {"tools": fm.get("tools"), "disallowedTools": fm.get("disallowedTools")}}
        except Exception:  # noqa: BLE001
            self._gone("agents", "agents/*.md frontmatter")
            return
        self.agents = agents


def load_sources(plugin_dir):
    return Sources(plugin_dir)


# ── loading a definition set ───────────────────────────────────────────────────────────────────
class LoadError(Exception):
    """An unreadable or non-JSON file, or a schema this validator cannot use: exit 2."""


MAX_JSON_BYTES = 4 * 1024 * 1024   # the real files are tens of KB; anything larger is not a definition


def _read_json(path):
    try:
        if os.path.getsize(path) > MAX_JSON_BYTES:
            raise LoadError(f"{path}: larger than {MAX_JSON_BYTES} bytes, not read")
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except OSError as exc:
        raise LoadError(f"{path}: cannot read ({exc.strerror or exc})")
    except RecursionError:
        raise LoadError(f"{path}: not valid JSON (nested too deeply)")
    except ValueError as exc:
        raise LoadError(f"{path}: not valid JSON ({exc})")


def load_set(definitions_dir):
    """(schema, catalogue, defs) from a definitions directory; defs maps file name -> document."""
    schema = _read_json(os.path.join(definitions_dir, SCHEMA_FILE))
    bad = S.unknown_keywords(schema)
    if bad:
        raise LoadError(f"{SCHEMA_FILE}: keyword(s) not supported by the validator: {', '.join(sorted(bad))}")
    catalogue = _read_json(os.path.join(definitions_dir, CATALOGUE_FILE))
    defs = {}
    for path in sorted(glob.glob(os.path.join(definitions_dir, "*.json"))):
        name = os.path.basename(path)
        if name == CATALOGUE_FILE or name.endswith(".schema.json"):
            continue
        defs[name] = _read_json(path)
    if not defs:
        raise LoadError(f"{definitions_dir}: no workflow definitions found")
    return schema, catalogue, defs


def load_profile(definitions_dir, profile=None):
    """(schema, catalogue, defs, base). For the default profile (or none) `base` is None; for another
    profile `defs` are config/workflows/<profile>/*.json and `base` the default definitions."""
    schema, catalogue, defs = load_set(definitions_dir)
    if not profile or profile == default_profile(catalogue):
        return schema, catalogue, defs, None
    pdir = os.path.join(definitions_dir, profile)
    pdefs = {os.path.basename(p): _read_json(p) for p in sorted(glob.glob(os.path.join(pdir, "*.json")))}
    if not pdefs:
        raise LoadError(f"{pdir}: no workflow definitions found for profile '{profile}'")
    return schema, catalogue, pdefs, defs


def profile_names(definitions_dir):
    """Every non-default profile the catalogue declares (each has its own definitions directory)."""
    cat = _read_json(os.path.join(definitions_dir, CATALOGUE_FILE))
    prof = (cat.get("profiles") or {}) if isinstance(cat, dict) else {}
    return sorted(k for k in prof if k != "default")


# ── shape rules (schema-version, closed-schema, required-field, malformed-value) ────────────────
_PATH_TOKEN = re.compile(r"\.([^.\[\]]+)|\[(\d+)\]")


def _schema_at(schema, root, path):
    """The subschema `path` (as the validator prints it) points at, or None."""
    node = _resolve_ref(schema, root)
    for key, index in _PATH_TOKEN.findall(path[1:] if path.startswith("$") else path):
        if node is None:
            return None
        if key:
            sub = (node.get("properties") or {}).get(key)
            if sub is None and isinstance(node.get("additionalProperties"), dict):
                sub = node["additionalProperties"]
        else:
            sub = node.get("items")
        node = _resolve_ref(sub, root) if sub is not None else None
    return node


def shape_problems(fname, doc, schema, version_key, version, entry):
    """Problems of the first four rules for one document. Second result: whether the plan rules
    can run (they cannot on a file whose version differs or whose values are malformed)."""
    if not isinstance(doc, dict):
        return [Problem(fname, "malformed-value", "$", "expected object, got " + S._type_name(doc),
                        f"a value valid under {version}")], False
    if version_key in doc and doc[version_key] != version:
        return [Problem(fname, "schema-version", f"$.{version_key}",
                        f"unknown schema version {doc[version_key]!r}", repr(version))], False
    out, runnable = [], True
    for text in S.validate(doc, entry, root=schema):
        path, _, message = text.partition(": ")
        unexpected = re.fullmatch(r"unexpected property '(.+)'", message)
        required = re.fullmatch(r"missing required property '(.+)'", message)
        if unexpected:
            sub = _schema_at(entry, schema, path)
            allowed = ", ".join(sorted((sub or {}).get("properties", {}))) or "none"
            out.append(Problem(fname, "closed-schema", f"{path}.{unexpected.group(1)}",
                               f"unknown key '{unexpected.group(1)}'", f"one of: {allowed}"))
        elif required:
            runnable = False
            out.append(Problem(fname, "required-field", path,
                               f"missing required key '{required.group(1)}'", "it present"))
        else:
            runnable = False
            out.append(Problem(fname, "malformed-value", path, message,
                               f"a value valid under {version}"))
    return out, runnable


# ── helpers over one definition ────────────────────────────────────────────────────────────────
def _names(items):
    return ", ".join(sorted(items))


def _nodes(d):
    """[(id, location of its dependency list)] for stages then gates, in declaration order, and
    {id: [dependency ids]} (gates depend on the stage they follow)."""
    order, deps = [], {}
    for i, st in enumerate(d["stages"]):
        order.append((st["id"], f"$.stages[{i}].needs"))
        deps.setdefault(st["id"], list(st["needs"]))
    for i, gate in enumerate(d["human_gates"]):
        order.append((gate["id"], f"$.human_gates[{i}].after"))
        deps.setdefault(gate["id"], [gate["after"]])
    return order, deps


def _reach(deps, start):
    """Every node `start` depends on, directly or not (safe on cyclic graphs)."""
    seen, stack = set(), list(deps.get(start, ()))
    while stack:
        n = stack.pop()
        if n in seen or n not in deps:
            continue
        seen.add(n)
        stack.extend(deps[n])
    return seen


def _walk_strings(obj, path="$"):
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk_strings(v, f"{path}[{i}]")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_strings(v, f"{path}.{k}")


def _free_text(d):
    """(location, text) of every free-text field of a definition: the only places a value could
    be restated, since a structured field has no slot for a budget, a model or a trigger."""
    if isinstance(d.get("summary"), str):
        yield "$.summary", d["summary"]
    for i, st in enumerate(d.get("stages", ())):
        if isinstance(st.get("note"), str):
            yield f"$.stages[{i}].note", st["note"]
    closes = (d.get("done_gate") or {}).get("closes_on")
    if isinstance(closes, str):
        yield "$.done_gate.closes_on", closes
    for i, dec in enumerate(d.get("decisions", ())):
        yield f"$.decisions[{i}].text", dec["text"]


def _catalogue_text(c):
    for i, chk in enumerate(c.get("checks", ())):
        yield f"$.checks[{i}].label", chk["label"]
    for i, gt in enumerate(c.get("goal_types", ())):
        for j, g in enumerate(gt["extra_human_gates"]):
            if isinstance(g.get("when"), str):
                yield f"$.goal_types[{i}].extra_human_gates[{j}].when", g["when"]
    for i, dec in enumerate(c.get("decisions", ())):
        yield f"$.decisions[{i}].text", dec["text"]


def _word_re(token):
    return re.compile(r"(?<![A-Za-z0-9_])" + re.escape(token) + r"(?![A-Za-z0-9_])", re.I)


_CURRENCY = re.compile(r"\$\s?\d[\d.,]*|\b\d+(?:[.,]\d+)?\s?(?:USD|EUR|dollars?|euros?)\b|\b\d+\.\d{2}\b", re.I)


def restated_values(text, src):
    """[(fragment, source)] of every restatement of a canonical value inside `text`."""
    found = []
    for m in _CURRENCY.finditer(text):
        found.append((m.group(0), "rigor-budgets.yml"))
    for n in src.wallclock_ceilings:
        m = re.search(rf"\b{int(n)}\s?(?:min|mins|minutes?)\b", text, re.I)
        if m:
            found.append((m.group(0), "rigor-budgets.yml"))
    low = text.lower()
    for glob_ in src.trigger_globs:
        if glob_.lower() in low:
            found.append((glob_, "security-triggers.yml"))
    quoted = [w for w in src.trigger_words if re.search(rf"""['"`]{re.escape(w)}['"`]""", text, re.I)]
    listed = [w for w in src.trigger_words if _word_re(w).search(text)]
    shown = quoted or (listed if len(listed) >= 3 else [])
    if shown:
        found.append((", ".join(shown), "security-triggers.yml"))
    for cond, applies, why in src.gate_conditions or ():
        if len(why) >= 20 and why.lower() in low:
            found.append((why, "forge-state.py GATE_CONDITIONS"))
    return found


def harness_tokens_in(text, src):
    return sorted({t for t in src.harness_tokens if _word_re(t).search(text)}, key=str.lower)


def _find_cycles(d):
    """Cycles of the needs graph as ([ids], location), each starting at its earliest-declared
    member. One per distinct member set, in declaration order of that member."""
    order, deps = _nodes(d)
    index = {nid: i for i, (nid, _) in enumerate(order)}
    loc = dict(order)
    cycles, seen_sets = [], set()
    color = {}

    def visit(node, stack):
        color[node] = 1
        stack.append(node)
        for nxt in deps.get(node, ()):
            if nxt not in deps:
                continue
            if color.get(nxt) == 1:
                cyc = stack[stack.index(nxt):]
                key = frozenset(cyc)
                if key not in seen_sets:
                    seen_sets.add(key)
                    start = min(cyc, key=lambda n: index[n])
                    k = cyc.index(start)
                    cycles.append((cyc[k:] + cyc[:k], loc[start]))
            elif color.get(nxt) is None:
                visit(nxt, stack)
        stack.pop()
        color[node] = 2

    for nid, _ in order:
        if color.get(nid) is None:
            visit(nid, [])
    return cycles


# ── the plan rules over one definition ──────────────────────────────────────────────────────────
def definition_problems(fname, d, cat, src, tier_index):
    """Every plan-rule problem of one (shape-valid) definition. Rules whose source is absent are
    skipped here and reported as not checked by the caller."""
    out = []

    def add(rule, loc, msg, exp):
        out.append(Problem(fname, rule, loc, msg, exp))

    main_loop = cat.get("main_loop", "main-loop") if isinstance(cat, dict) else "main-loop"
    stages, gates, verifs = d["stages"], d["human_gates"], d["verifications"]
    stage_ids = [s["id"] for s in stages]
    order, deps = _nodes(d)
    all_ids = [n for n, _ in order]
    tier = d["tier"]

    # duplicate-id — stages and gates share one namespace, verifications have their own
    first = {}
    for loc, nid in ([(f"$.stages[{i}].id", s["id"]) for i, s in enumerate(stages)]
                     + [(f"$.human_gates[{i}].id", g["id"]) for i, g in enumerate(gates)]):
        if nid in first:
            add("duplicate-id", loc, f"id '{nid}' is already used at {first[nid]}",
                "unique stage and gate ids")
        else:
            first[nid] = loc
    vfirst = {}
    for i, v in enumerate(verifs):
        if v["id"] in vfirst:
            add("duplicate-id", f"$.verifications[{i}].id",
                f"id '{v['id']}' is already used at {vfirst[v['id']]}", "unique verification ids")
        else:
            vfirst[v["id"]] = f"$.verifications[{i}].id"

    # missing-dependency
    for i, s in enumerate(stages):
        for j, ref in enumerate(s["needs"]):
            if ref not in all_ids:
                add("missing-dependency", f"$.stages[{i}].needs[{j}]",
                    f"'{ref}' is not a stage or human gate in this definition",
                    f"one of: {_names(all_ids)}")
    for i, g in enumerate(gates):
        if g["after"] not in stage_ids:
            add("missing-dependency", f"$.human_gates[{i}].after",
                f"'{g['after']}' is not a stage or human gate in this definition",
                f"one of: {_names(stage_ids)}")

    # cycle
    for members, loc in _find_cycles(d):
        add("cycle", loc, "stage dependencies form a cycle " + " -> ".join(members + [members[0]]),
            "an acyclic stage graph")

    # unknown-ref
    verif_ids = [v["id"] for v in verifs]
    for i, s in enumerate(stages):
        for j, ref in enumerate(s.get("reviews", ())):
            if ref not in stage_ids:
                add("unknown-ref", f"$.stages[{i}].reviews[{j}]",
                    f"'{ref}' is not a stage id", f"one of: {_names(stage_ids)}")
    for i, v in enumerate(verifs):
        if v["produced_by"] != "ci" and v["produced_by"] not in stage_ids:
            add("unknown-ref", f"$.verifications[{i}].produced_by",
                f"'{v['produced_by']}' is not a stage id", f"one of: ci, {_names(stage_ids)}")
        ev = v.get("evidence")
        if ev and ev["revision"] not in stage_ids:
            add("unknown-ref", f"$.verifications[{i}].evidence.revision",
                f"'{ev['revision']}' is not a stage id", f"one of: {_names(stage_ids)}")
    for j, ref in enumerate(d["retry"].get("shared_by", ())):
        if ref not in stage_ids:
            add("unknown-ref", f"$.retry.shared_by[{j}]",
                f"'{ref}' is not a stage id", f"one of: {_names(stage_ids)}")
    for key in d["policy"]:
        if key not in verif_ids:
            add("unknown-ref", f"$.policy.{key}",
                f"'{key}' is not a verification id", f"one of: {_names(verif_ids)}")

    # unknown-role (a human gate's recorder is judged by agent-passes-human-gate)
    if src.agents is not None:
        known = sorted(set(src.agents) | {main_loop})
        for i, s in enumerate(stages):
            for j, role in enumerate(s["roles"]):
                if role not in known:
                    add("unknown-role", f"$.stages[{i}].roles[{j}]",
                        f"'{role}' is not an agent in agents/ or '{main_loop}'",
                        f"one of: {', '.join(known)}")

    # unknown-tier
    if tier_index is not None:
        tiers = ", ".join(src.tiers)
        expected = f"one of: {tiers} — spec-frontmatter.schema.json $defs.rigor"
        if tier not in tier_index:
            add("unknown-tier", "$.tier", f"'{tier}' is not a rigor tier", expected)
        grad = d["graduation"]
        if grad and grad["to"] not in tier_index:
            add("unknown-tier", "$.graduation.to", f"'{grad['to']}' is not a rigor tier", expected)

    # unknown-artifact / unknown-status
    if src.artifact_status is not None:
        keys = _names(src.artifact_status)

        def check_set(sets, loc):
            art, status = sets["artifact"], sets["status"]
            if art not in src.artifact_status:
                add("unknown-artifact", f"{loc}.artifact",
                    f"'{art}' has no frontmatter in spec-frontmatter.schema.json", f"one of: {keys}")
            elif status not in src.artifact_status[art]:
                add("unknown-status", f"{loc}.status", f"'{status}' is not a status of {art}",
                    f"one of: {', '.join(sorted(src.artifact_status[art])) or 'none'}")
        for i, s in enumerate(stages):
            if "sets" in s:
                check_set(s["sets"], f"$.stages[{i}].sets")
        for i, g in enumerate(gates):
            check_set(g["sets"], f"$.human_gates[{i}].sets")
            if g["artifact"] not in src.artifact_status:
                add("unknown-artifact", f"$.human_gates[{i}].artifact",
                    f"'{g['artifact']}' has no frontmatter in spec-frontmatter.schema.json",
                    f"one of: {keys}")

    # unknown-gate-condition
    if src.gate_conditions is not None:
        conds = [c for c, _, _ in src.gate_conditions]
        want = f"one of: {', '.join(conds)}"
        for i, v in enumerate(verifs):
            if "done_condition" in v and v["done_condition"] not in conds:
                add("unknown-gate-condition", f"$.verifications[{i}].done_condition",
                    f"'{v['done_condition']}' is not a done-gate condition", want)
        for i, s in enumerate(stages):
            for j, pre in enumerate(s.get("preconditions", ())):
                if pre["condition"] not in conds:
                    add("unknown-gate-condition", f"$.stages[{i}].preconditions[{j}].condition",
                        f"'{pre['condition']}' is not a done-gate condition", want)

    # unknown-budget-key
    if src.budget_keys is not None and d["budget"] not in src.budget_keys:
        add("unknown-budget-key", "$.budget", f"'{d['budget']}' is not a key in rigor-budgets.yml",
            f"one of: {_names(src.budget_keys)}")

    # unknown-model-tier / excluded-model-tier
    excluded = d.get("excluded_model_tiers", [])
    if src.routing is not None:
        for j, t in enumerate(excluded):
            if t not in src.model_tier_names:
                add("unknown-model-tier", f"$.excluded_model_tiers[{j}]",
                    f"'{t}' is not a model tier in model-routing.yml",
                    f"one of: {', '.join(src.model_tier_names)}")
        for i, s in enumerate(stages):
            for j, role in enumerate(s["roles"]):
                routed = src.routing.get(role)
                if routed in excluded:
                    add("excluded-model-tier", f"$.stages[{i}].roles[{j}]",
                        f"role '{role}' is routed '{routed}' in model-routing.yml and {tier} excludes it",
                        f"a role not routed: {', '.join(excluded)}")

    # unknown-check
    cat_ids = [c["id"] for c in cat.get("checks", ())]
    for i, v in enumerate(verifs):
        if v["kind"] == "check" and v["id"] not in cat_ids:
            add("unknown-check", f"$.verifications[{i}].id",
                f"'{v['id']}' is a check verification with no catalogue entry",
                f"one of: {', '.join(cat_ids)}")

    # restated-value
    if _have(src, "restated-value"):
        for loc, text in _free_text(d):
            for fragment, source in restated_values(text, src):
                add("restated-value", loc, f"'{fragment}' restates {source}",
                    f"a reference to {source}, not its value")

    # harness-specific
    if src.harness_tokens is not None:
        for loc, text in _walk_strings(d):
            for tok in harness_tokens_in(text, src):
                add("harness-specific", loc, f"'{tok}' names a harness, provider, model or runtime API",
                    "harness-neutral roles, stages, artifacts, gates and policies")

    # policy-missing / policy-kind / policy-vs-done-gate
    kind_of = {v["id"]: v["kind"] for v in verifs}
    for i, v in enumerate(verifs):
        if v["id"] not in d["policy"]:
            add("policy-missing", f"$.verifications[{i}]",
                f"verification '{v['id']}' has no policy", f"policy.{v['id']}")
    for cid in cat_ids:
        if cid not in verif_ids:
            add("policy-missing", "$.verifications",
                f"verification '{cid}' has no policy", f"policy.{cid}")
    for key, mode in d["policy"].items():
        kind = kind_of.get(key, "check" if key in cat_ids else None)
        if kind is None:
            continue
        allowed = CHECK_MODES if kind == "check" else VERDICT_MODES
        if mode not in allowed:
            add("policy-kind", f"$.policy.{key}", f"'{mode}' is not a mode for a {kind}",
                f"one of: {', '.join(allowed)}")
    profile, dprof = profile_of(d, cat), default_profile(cat)
    if src.gate_conditions is not None and tier_index is not None:
        rows = {c: applies for c, applies, _ in src.gate_conditions}
        for i, v in enumerate(verifs):
            cond = v.get("done_condition")
            if cond not in rows or v["id"] not in d["policy"]:
                continue
            applies = rows[cond]
            want = "blocking" if applies_to(applies, tier, profile, dprof) else "ignored"
            if d["policy"][v["id"]] != want:
                add("policy-vs-done-gate", f"$.policy.{v['id']}",
                    f"policy '{d['policy'][v['id']]}' for '{v['id']}' but forge-state.py applies "
                    f"'{cond}' at {applies}", f"'{want}'")
        # the other direction: a verdict condition the gate applies at this tier must be carried by a
        # verification, so a tier cannot drop (or leave unlinked) the verdict the gate reads.
        if tier not in DONE_GATE_EXEMPT_TIERS:
            carried = {v.get("done_condition") for v in verifs}
            for cond, applies, _ in src.gate_conditions:
                if VERDICT_CONDITION.search(cond) and applies_to(applies, tier, profile, dprof) and cond not in carried:
                    add("policy-vs-done-gate", "$.verifications",
                        f"forge-state.py applies '{cond}' at {applies} but no verification has that done_condition",
                        f"a verdict verification with done_condition '{cond}'")

    # tier-drops, against the canonical per-tier human gates: a tier that omits a gate is rejected
    # directly, not only by comparison with the tier below.
    canon = (cat.get("tier_human_gates") or {}).get(tier) if isinstance(cat, dict) else None
    if canon is not None and profile != dprof:
        # a gate an authorized substitution replaces is checked by profile-weakens instead
        subs = {x["id"] for x in _substitutions(cat, profile) if x["kind"] == "human-gate"}
        canon = [g for g in canon if g["id"] not in subs]
    if canon is not None:
        have = {g["id"]: g["artifact"] for g in gates}
        for want_g in canon:
            if want_g["id"] not in have:
                add("tier-drops", "$.human_gates",
                    f"tier '{tier}' omits human gate '{want_g['id']}' ({want_g['artifact']}) that catalogue.json "
                    f"tier_human_gates requires",
                    f"{len(canon)} human gate(s): {', '.join(x['id'] for x in canon)}")
            elif have[want_g["id"]] != want_g["artifact"]:
                add("tier-drops", "$.human_gates",
                    f"human gate '{want_g['id']}' gates '{have[want_g['id']]}' but catalogue.json "
                    f"tier_human_gates says '{want_g['artifact']}'", f"artifact '{want_g['artifact']}'")

    # revision-mismatch / revision-anchor
    produced = {v["id"]: v for v in verifs if v["kind"] == "verdict" and v.get("evidence")}
    done_pairs = set()
    ordered = [v for v in verifs if v["id"] in produced]
    for ai, a in enumerate(ordered):
        for b in ordered[ai + 1:]:
            sa, sb = a["produced_by"], b["produced_by"]
            if sa == sb or sa not in deps or sb not in deps:
                continue
            if sa in _reach(deps, sb) or sb in _reach(deps, sa):
                continue
            ra, rb = a["evidence"]["revision"], b["evidence"]["revision"]
            if ra != rb and (a["id"], b["id"]) not in done_pairs:
                done_pairs.add((a["id"], b["id"]))
                j = verifs.index(b)
                add("revision-mismatch", f"$.verifications[{j}].evidence.revision",
                    f"'{a['id']}' and '{b['id']}' run in parallel on different revisions "
                    f"'{ra}' and '{rb}'", "one revision")
    by_id = {s["id"]: s for s in stages}
    for i, v in enumerate(verifs):
        ev = v.get("evidence")
        if ev and ev["revision"] in by_id and "code" not in by_id[ev["revision"]]["writes"]:
            add("revision-anchor", f"$.verifications[{i}].evidence.revision",
                f"evidence revision '{ev['revision']}' is a stage that does not write code",
                "a stage whose writes include 'code'")

    # role-cannot-write / capability-beyond-agent
    def caps_of(role):
        if role == main_loop:
            return frozenset(ALL_CAPS)
        return (src.agents or {}).get(role)

    if src.agents is not None:
        for i, s in enumerate(stages):
            for role in s["roles"]:
                caps = caps_of(role)
                if caps is None:
                    continue
                shown = ", ".join(sorted(caps)) or "none"
                if s["writes"] and "write" not in caps:
                    add("role-cannot-write", f"$.stages[{i}].writes",
                        f"stage '{s['id']}' writes [{', '.join(s['writes'])}] but role '{role}' "
                        f"cannot write (capabilities: {shown})", "a role with the write capability")
                for cap in s.get("capabilities", ()):
                    if cap not in caps:
                        add("capability-beyond-agent", f"$.stages[{i}].capabilities",
                            f"stage '{s['id']}' gives role '{role}' capability '{cap}' that "
                            f"agents/{role}.md does not grant", f"a subset of: {shown}")

    # agent-passes-human-gate
    for i, g in enumerate(gates):
        if g["recorded_by"] != main_loop:
            add("agent-passes-human-gate", f"$.human_gates[{i}].recorded_by",
                f"human gate '{g['id']}' is recorded by agent '{g['recorded_by']}'",
                f"'{main_loop}' — approval is the main loop asking the person")
    for i, s in enumerate(stages):
        if s.get("sets", {}).get("status") == "approved":
            add("agent-passes-human-gate", f"$.stages[{i}].sets",
                f"stage '{s['id']}' sets '{s['sets']['artifact']}' to approved",
                f"'{main_loop}' — approval is the main loop asking the person")

    # self-review
    for i, s in enumerate(stages):
        if s["kind"] not in ("review", "evaluate"):
            continue
        for target in s.get("reviews", ()):
            if target not in by_id:
                continue
            clash = sorted(set(s["roles"]) & set(by_id[target]["roles"]))
            for role in clash:
                add("self-review", f"$.stages[{i}].roles",
                    f"{s['kind']} stage '{s['id']}' is run by '{role}', which authored reviewed "
                    f"stage '{target}'", f"a role not in: {', '.join(by_id[target]['roles'])}")

    # floor-missing
    for chk in cat.get("checks", ()):
        if chk["floor"] and d["policy"].get(chk["id"]) != "blocking":
            loc = f"$.policy.{chk['id']}" if chk["id"] in d["policy"] else "$.policy"
            add("floor-missing", loc,
                f"tier '{tier}' has no blocking security-floor check '{chk['id']}'",
                f"verification '{chk['id']}' with policy 'blocking'")
        elif chk["floor"] and chk["id"] not in verif_ids:
            add("floor-missing", "$.verifications",
                f"tier '{tier}' has no blocking security-floor check '{chk['id']}'",
                f"verification '{chk['id']}' with policy 'blocking'")

    # mode-below-rule
    if tier_index is not None and tier in tier_index:
        for chk in cat.get("checks", ()):
            bf = chk["blocking_from"]
            if chk["floor"] or bf is None or bf not in tier_index:
                continue
            mode = d["policy"].get(chk["id"])
            if profile != dprof and not chk["security"] and any(
                    x["kind"] == "check" and x["id"] == chk["id"] and x.get("mode") == mode
                    for x in _substitutions(cat, profile)):
                continue        # an authorized relaxation of this profile (profile-weakens checks it)
            if tier_index[tier] >= tier_index[bf] and mode in ("advisory", "unmodelled"):
                add("mode-below-rule", f"$.policy.{chk['id']}",
                    f"'{chk['id']}' is {mode} at {tier} but catalogue.json blocks it from {bf}",
                    "'blocking'")

    # fix-round-cap / debug-attempt-limit
    limits = cat.get("limits", {})
    retry = d["retry"]
    if retry["fix_round_cap"] > limits.get("fix_round_cap_max", retry["fix_round_cap"]):
        add("fix-round-cap", "$.retry.fix_round_cap",
            f"fix_round_cap {retry['fix_round_cap']} is above the rule",
            f"at most {limits['fix_round_cap_max']} — catalogue.json limits.fix_round_cap_max")
    ext = retry.get("extension")
    if ext and ext["rounds_per_grant"] > limits.get("rounds_per_extension_max", ext["rounds_per_grant"]):
        add("fix-round-cap", "$.retry.extension.rounds_per_grant",
            f"rounds_per_grant {ext['rounds_per_grant']} is above the rule",
            f"at most {limits['rounds_per_extension_max']} — catalogue.json limits.rounds_per_extension_max")
    if retry["debug_attempt_limit"] > limits.get("debug_attempt_limit_max", retry["debug_attempt_limit"]):
        add("debug-attempt-limit", "$.retry.debug_attempt_limit",
            f"debug_attempt_limit {retry['debug_attempt_limit']} is above the rule",
            f"at most {limits['debug_attempt_limit_max']} — catalogue.json limits.debug_attempt_limit_max")

    # rigor-lowering
    grad = d["graduation"]
    if grad and tier_index is not None and tier in tier_index and grad["to"] in tier_index \
            and tier_index[grad["to"]] <= tier_index[tier]:
        add("rigor-lowering", "$.graduation.to",
            f"graduation to '{grad['to']}' is not above '{tier}'",
            "a higher tier — rigor is raise-only")
    return out


# the rigor rule's human gates, as data: mvp approves the spec, production the spec and the plan
HUMAN_GATE_FLOOR = {
    "mvp": (("spec-approval", "spec.md"),),
    "production": (("spec-approval", "spec.md"), ("plan-approval", "plan.md")),
}


# The two security protections a catalogue edit must not be able to remove, held here (like
# HUMAN_GATE_FLOOR) rather than only in catalogue.json: with them only in the data, a coordinated
# edit of the catalogue and the definitions passes every other rule.
#   * the global floor is the secret scan, and only the secret scan: it must be in the catalogue, flagged
#     `floor`, and blocking from the first tier. `floor-missing` then makes every definition keep it blocking.
#   * the critical-CVE audit is a workflow check, NOT a floor check, blocking from the first tier (spike's
#     local audit, mvp's explicit QE rule, production's gate). `mode-below-rule` then holds every definition to it.
SECURITY_FLOOR_CHECK = "secret-scan"
CVE_AUDIT_CHECK = "cve-audit"
SECURITY_BLOCKING_FROM = "spike"


def security_invariant_problems(c):
    """[(rule, location, message, expected)] where the catalogue weakens the secret scan or the CVE audit."""
    out = []
    checks = list(enumerate(c["checks"]))
    for cid, rule, want_floor in ((SECURITY_FLOOR_CHECK, "floor-missing", True), (CVE_AUDIT_CHECK, "mode-below-rule", None)):
        mine = [(i, chk) for i, chk in checks if chk["id"] == cid]
        if not mine:
            out.append((rule, "$.checks", f"catalogue.json has no check '{cid}'",
                        f"a check '{cid}' blocking from '{SECURITY_BLOCKING_FROM}'"))
        for i, chk in mine:
            if want_floor and not chk["floor"]:
                out.append((rule, f"$.checks[{i}].floor", f"'{cid}' is not in the security floor",
                            "true — the secret scan is the global floor"))
            if chk["blocking_from"] != SECURITY_BLOCKING_FROM:
                out.append((rule, f"$.checks[{i}].blocking_from",
                            f"'{cid}' blocking_from is {chk['blocking_from']!r}, not '{SECURITY_BLOCKING_FROM}'",
                            f"'{SECURITY_BLOCKING_FROM}' — {cid} is not relaxed at any tier"))
    return out


def catalogue_problems(fname, c, src, tier_index):
    """Plan rules that apply to the catalogue itself."""
    out = []

    def add(rule, loc, msg, exp):
        out.append(Problem(fname, rule, loc, msg, exp))

    for rule, loc, msg, exp in security_invariant_problems(c):
        add(rule, loc, msg, exp)

    seen = {}
    for i, chk in enumerate(c["checks"]):
        if chk["id"] in seen:
            add("duplicate-id", f"$.checks[{i}].id",
                f"id '{chk['id']}' is already used at {seen[chk['id']]}", "unique check ids")
        else:
            seen[chk["id"]] = f"$.checks[{i}].id"
        bf = chk["blocking_from"]
        if tier_index is not None and bf is not None and bf not in tier_index:
            add("unknown-tier", f"$.checks[{i}].blocking_from", f"'{bf}' is not a rigor tier",
                f"one of: {', '.join(src.tiers)} — spec-frontmatter.schema.json $defs.rigor")
    # tier-drops, the catalogue's own human gates: an emptied or reduced list would switch off the direct
    # check in definition_problems, so the canon is held to the rigor rule itself and to raise-only.
    thg = c["tier_human_gates"]
    for tier, floor in HUMAN_GATE_FLOOR.items():
        have = {g["id"]: g["artifact"] for g in thg.get(tier, [])}
        for gid, artifact in floor:
            if gid not in have:
                add("tier-drops", f"$.tier_human_gates.{tier}",
                    f"tier '{tier}' lists no human gate '{gid}' ({artifact})",
                    f"at least {', '.join(f'{g} on {a}' for g, a in floor)}")
            elif have[gid] != artifact:
                add("tier-drops", f"$.tier_human_gates.{tier}",
                    f"human gate '{gid}' gates '{have[gid]}'", f"'{gid}' on {artifact}")
    if tier_index is not None:
        ranked = sorted((t for t in thg if t in tier_index), key=lambda t: tier_index[t])
        for low, high in zip(ranked, ranked[1:]):
            have_ids = {g["id"] for g in thg[high]}
            for g in thg[low]:
                if g["id"] not in have_ids:
                    add("tier-drops", f"$.tier_human_gates.{high}",
                        f"drops human gate '{g['id']}' that {low} has",
                        f"every human gate of {low} — rigor is raise-only")
    for i, gt in enumerate(c["goal_types"]):
        for j, g in enumerate(gt["extra_human_gates"]):
            if g["recorded_by"] != c["main_loop"]:
                add("agent-passes-human-gate",
                    f"$.goal_types[{i}].extra_human_gates[{j}].recorded_by",
                    f"human gate '{g['id']}' is recorded by agent '{g['recorded_by']}'",
                    f"'{c['main_loop']}' — approval is the main loop asking the person")
    if _have(src, "restated-value"):
        for loc, text in _catalogue_text(c):
            for fragment, source in restated_values(text, src):
                add("restated-value", loc, f"'{fragment}' restates {source}",
                    f"a reference to {source}, not its value")
    if src.harness_tokens is not None:
        for loc, text in _walk_strings(c):
            for tok in harness_tokens_in(text, src):
                add("harness-specific", loc, f"'{tok}' names a harness, provider, model or runtime API",
                    "harness-neutral roles, stages, artifacts, gates and policies")
    return out


def _substitutions(cat, profile):
    entry = ((cat.get("profiles") or {}).get(profile) if isinstance(cat, dict) else None) or {}
    subs = entry.get("substitutions") if isinstance(entry, dict) else None
    return [x for x in subs or () if isinstance(x, dict) and "id" in x and "kind" in x]


def profile_problems(defs_ok, base_defs, cat, src):
    """profile-weakens: a definition of a non-default profile against the default profile's definition
    of the same tier. Stages are free (that is the point of a profile); guarantees are not: every
    blocking verification and every human gate of the default definition stays, unless the
    catalogue lists an authorized substitution, and a security check is never substituted."""
    out = []
    dprof = default_profile(cat)
    profiles = (cat.get("profiles") or {}) if isinstance(cat, dict) else {}
    sec = {c["id"] for c in cat.get("checks", ()) if c.get("security") or c.get("floor")}
    base_by_tier = {d["tier"]: d for d in (base_defs or {}).values() if isinstance(d, dict)}
    for fname, d in defs_ok:
        prof, tier = profile_of(d, cat), d["tier"]

        def add(loc, msg, exp):
            out.append(Problem(fname, "profile-weakens", loc, msg, exp))
        if prof == dprof:
            add("$.profile", f"definition of the default profile '{dprof}' in a profile set",
                "a definition of a non-default profile")
            continue
        entry = profiles.get(prof)
        if not isinstance(entry, dict):
            add("$.profile", f"profile '{prof}' is not declared in catalogue.json profiles",
                f"one of: {', '.join(k for k in profiles if k != 'default') or 'none declared'}")
            continue
        if tier not in entry.get("tiers", ()):
            add("$.tier", f"profile '{prof}' does not run tier '{tier}'",
                f"one of: {', '.join(entry.get('tiers', ()))}")
        base = base_by_tier.get(tier)
        if base is None:
            add("$.tier", f"no default-profile definition of tier '{tier}' to compare with",
                f"a {dprof} definition of '{tier}'")
            continue
        subs = _substitutions(cat, prof)
        for x in subs:
            if x["id"] in sec:
                add("$.policy." + x["id"], f"catalogue.json substitutes security check '{x['id']}' for profile '{prof}'",
                    "no substitution of a security check")
        mine_v = {v["id"]: v for v in d["verifications"]}
        for key, mode in base["policy"].items():
            if mode != "blocking" or d["policy"].get(key) == "blocking":
                continue
            kind = "verdict" if any(v["id"] == key and v["kind"] == "verdict" for v in base["verifications"]) else "check"
            sub = next((x for x in subs if x["id"] == key and x["kind"] == kind), None)
            if sub is None or key in sec:
                add(f"$.policy.{key}", f"'{key}' blocks in the {dprof} {tier} definition but is "
                    f"{d['policy'].get(key, 'absent')} here, with no authorized substitution",
                    f"'{key}' blocking, or a substitution in catalogue.json profiles.{prof}")
            elif kind == "check" and d["policy"].get(key) != sub.get("mode"):
                add(f"$.policy.{key}", f"'{key}' is {d['policy'].get(key, 'absent')}; the substitution allows "
                    f"'{sub.get('mode')}'", f"'{sub.get('mode')}' or 'blocking'")
            elif kind == "verdict":
                for b in sub.get("by", ()):
                    if b not in mine_v or d["policy"].get(b) != "blocking":
                        add(f"$.policy.{b}", f"'{key}' is substituted by '{b}', which is not a blocking "
                            "verification here", f"verification '{b}' with policy 'blocking'")
        have_g = {g["id"] for g in d["human_gates"]}
        for g in base["human_gates"]:
            if g["id"] in have_g:
                continue
            sub = next((x for x in subs if x["id"] == g["id"] and x["kind"] == "human-gate"), None)
            if sub is None:
                add("$.human_gates", f"drops human gate '{g['id']}' of the {dprof} {tier} definition "
                    "with no authorized substitution", f"'{g['id']}', or a substitution in catalogue.json")
            else:
                for b in sub.get("by", ()):
                    if b not in have_g:
                        add("$.human_gates", f"'{g['id']}' is substituted by '{b}', which this definition "
                            "does not carry", f"human gate '{b}'")
    return out


def set_problems(defs_ok, all_docs, src, tier_index, cat=None):
    """Rules over the whole set: tier-set and tier-drops."""
    out = []
    if tier_index is None:
        return out
    tiers = list(src.tiers)
    docs = [d for d in all_docs if isinstance(d, dict)]
    profs = sorted({profile_of(d, cat) for d in docs})
    if len(profs) > 1:
        out.append(Problem("definitions", "tier-set", "$", f"definitions mix profiles {', '.join(profs)}",
                           "one profile per definition set"))
    prof = profs[0] if profs else default_profile(cat)
    if prof != default_profile(cat):
        entry = ((cat or {}).get("profiles") or {}).get(prof)
        tiers = list(entry.get("tiers", ())) if isinstance(entry, dict) else []
    covered = sorted((d["tier"] for d in docs if isinstance(d.get("tier"), str)),
                     key=lambda t: (tier_index.get(t, len(tiers)), t))
    if sorted(covered) != sorted(tiers):
        what = "the rigor tiers" if prof == default_profile(cat) else f"the tiers of profile '{prof}'"
        out.append(Problem("definitions", "tier-set", "$",
                           f"definitions cover {', '.join(covered) or 'no tier'}",
                           f"exactly {what}: {', '.join(tiers)}"))
    ranked = sorted((x for x in defs_ok if x[1]["tier"] in tier_index), key=lambda x: tier_index[x[1]["tier"]])
    for (_, low), (hname, high) in zip(ranked, ranked[1:]):
        low_t = low["tier"]
        expected = f"every stage, gate and blocking check of {low_t}"
        have_stage = {s["id"] for s in high["stages"]}
        for s in low["stages"]:
            if s["id"] not in have_stage:
                out.append(Problem(hname, "tier-drops", "$.stages",
                                   f"drops stage '{s['id']}' that {low_t} has", expected))
        have_gate = {g["id"] for g in high["human_gates"]}
        for g in low["human_gates"]:
            if g["id"] not in have_gate:
                out.append(Problem(hname, "tier-drops", "$.human_gates",
                                   f"drops human gate '{g['id']}' that {low_t} has", expected))
        for key, mode in low["policy"].items():
            if mode == "blocking" and high["policy"].get(key) != "blocking":
                out.append(Problem(hname, "tier-drops", f"$.policy.{key}",
                                   f"drops blocking check '{key}' that {low_t} has", expected))
    return out


def validate_set(defs, catalogue, sources, schema, base=None):
    """(rejections, not_checked). `defs` maps a file name to its document. `not_checked` lists
    {"rule", "missing"} for each rule a missing source kept from running: never a pass.
    `base`: for a non-default profile set, the default profile's definitions it is checked against."""
    tier_index = ({t: i for i, t in enumerate(sources.tiers)} if sources.tiers is not None else None)
    problems = []
    runnable = []

    cat_ok = False
    cat_entry = {"$ref": "#/$defs/catalogue"}
    shape, cat_ok = shape_problems(CATALOGUE_FILE, catalogue, schema, "catalogue", CATALOGUE_VERSION, cat_entry)
    problems += shape
    if cat_ok:
        problems += catalogue_problems(CATALOGUE_FILE, catalogue, sources, tier_index)

    for fname in sorted(defs):
        shape, ok = shape_problems(fname, defs[fname], schema, "workflow", DEFINITION_VERSION, schema)
        problems += shape
        if ok and cat_ok:
            runnable.append((fname, defs[fname]))
    for fname, d in runnable:
        problems += definition_problems(fname, d, catalogue, sources, tier_index)
    problems += set_problems(runnable, list(defs.values()), sources, tier_index, catalogue if cat_ok else None)
    if base is not None and cat_ok:
        problems += profile_problems(runnable, base, catalogue, sources)
    elif cat_ok and any(profile_of(d, catalogue) != default_profile(catalogue) for _f, d in runnable):
        problems.append(Problem("definitions", "profile-weakens", "$",
                                "a non-default profile validated without the default profile's definitions",
                                "validate a profile set with workflow.py --profile <name>"))

    problems.sort(key=lambda p: (p.file, RULE_ORDER[p.rule], _natural(p.location), p.message))
    not_checked = []
    for rule in RULE_IDS:
        needs = [k for k in RULE_NEEDS.get(rule, ()) if k in sources.missing]
        if needs:
            what = list(dict.fromkeys(sources.missing[k] for k in needs))
            not_checked.append({"rule": rule, "missing": ", ".join(what)})
    return problems, not_checked


# ── compile: a fully validated definition -> its execution plan (workflow-plan/0.1) ─────────────
PLAN_SCHEMA_FILE = "plan-0.1.schema.json"
PLAN_VERSION = "workflow-plan/0.1"
DEFINITION_DIR = "config/workflows"
DONE_STEP_KIND = "close"


class Incomplete(Exception):
    """Validation could not check every rule: no plan is produced (exit 3)."""

    def __init__(self, not_checked):
        super().__init__("refusing to compile: validation incomplete (not checked: "
                         + ", ".join(i["rule"] for i in not_checked)
                         + ") — an execution plan is never produced from a partial check")
        self.not_checked = not_checked


class Invalid(Exception):
    """The set has rejections: no plan is produced (exit 1)."""

    def __init__(self, problems):
        super().__init__(f"{len(problems)} rejection(s)")
        self.problems = problems


def canonical_bytes(obj):
    """The canonical form every hash is taken over: sorted keys, compact separators, UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def content_hash(obj):
    return hashlib.sha256(canonical_bytes(obj)).hexdigest()


def plan_hash(plan_without_hash):
    return content_hash(plan_without_hash)


def plan_bytes(plan):
    """The written form: pretty JSON, sorted keys, two-space indent, LF, one trailing newline."""
    return (json.dumps(plan, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def _dag(d):
    """(order, parallel_groups) of stages and human gates: Kahn with declaration order as the
    tie-break; groups are the steps at one dependency depth (no path between them)."""
    order, deps = _nodes(d)
    ids = [n for n, _ in order]
    placed, out = set(), []
    while len(out) < len(ids):
        ready = [n for n in ids if n not in placed and all(x in placed for x in deps[n])]
        if not ready:  # a cycle: validation rejects it before this is ever reached
            raise Invalid([])
        out.append(ready[0])
        placed.add(ready[0])
    depth = {}
    for n in out:
        depth[n] = 1 + max((depth[x] for x in deps[n]), default=-1)
    groups = []
    for level in sorted(set(depth.values())):
        members = [n for n in out if depth[n] == level]
        if len(members) > 1:
            groups.append(members)
    return out, groups


def _caps(role, src, main_loop):
    if role == main_loop:
        return list(ALL_CAPS)
    return [c for c in ALL_CAPS if c in src.agents[role]]


def compile_tier(tier, defs, catalogue, sources, schema, base=None):
    """The plan (a dict) for `tier`. Raises Invalid / Incomplete when the set is not fully valid:
    a plan is never produced from a rejected or partially checked set."""
    problems, not_checked = validate_set(defs, catalogue, sources, schema, base)
    if problems:
        raise Invalid(problems)
    if not_checked:
        raise Incomplete(not_checked)
    match = [(fname, d) for fname, d in sorted(defs.items()) if d["tier"] == tier]
    if len(match) != 1:
        raise LoadError(f"no single definition for tier '{tier}'")
    fname, d = match[0]
    profile, dprof = profile_of(d, catalogue), default_profile(catalogue)
    main_loop = catalogue["main_loop"]
    cat_by_id = {c["id"]: c for c in catalogue["checks"]}
    order, groups = _dag(d)
    stages = {s["id"]: s for s in d["stages"]}
    gates = {g["id"]: g for g in d["human_gates"]}
    used = {"catalogue": None, "frontmatter-schema": None, "gate-conditions": None, "rigor-budgets": None}
    rows = {c: applies for c, applies, _ in sources.gate_conditions}

    steps = []
    for sid in order:
        if sid in gates:
            g = gates[sid]
            steps.append({"id": sid, "type": "human-gate", "after": [g["after"]], "artifact": g["artifact"],
                          "sets": dict(g["sets"]), "approver": g["asks"], "recorded_by": g["recorded_by"]})
            continue
        s = stages[sid]
        roles = []
        for r in s["roles"]:
            entry = {"role": r, "capabilities": _caps(r, sources, main_loop)}
            if r != main_loop:
                entry["model_tier"] = sources.routing[r]
                used[f"agent:{r}"] = None
                used["model-routing"] = None
            roles.append(entry)
        need = set(s.get("capabilities", ()))
        if s["writes"]:
            need.add("write")
        if s["reads"]:
            need.add("read")
        step = {"id": sid, "type": "stage", "kind": s["kind"], "after": list(s["needs"]), "when": s["when"],
                "roles": roles, "requires_capabilities": [c for c in ALL_CAPS if c in need],
                "reads": list(s["reads"]), "writes": list(s["writes"]),
                "procedure": {"command": s["command"]}}
        if "reviews" in s:
            step["reviews"] = list(s["reviews"])
        if "sets" in s:
            step["sets"] = dict(s["sets"])
        if s["when"] == "trigger-match":
            always = tier in sources.always_at_tier
            step["dispatch"] = {"rule": "every-batch" if always else "on-match",
                                "always_at_tier": always, "source": "security-triggers"}
            used["security-triggers"] = None
        if "preconditions" in s:
            step["preconditions"] = [{"condition": p["condition"], "applies_at": rows[p["condition"]],
                                      "for": p["for"], **({"except": p["except"]} if "except" in p else {})}
                                     for p in s["preconditions"]]
        steps.append(step)

    close = [s["id"] for s in d["stages"] if s["kind"] == DONE_STEP_KIND]
    done_step = close[0] if close else order[-1]
    retry = d["retry"]
    shared = list(retry.get("shared_by", []))
    stage_of = {v["id"]: v for v in d["verifications"]}

    def parallel(a, b):
        sa, sb = stage_of[a]["produced_by"], stage_of[b]["produced_by"]
        if sa == sb or sa not in stages or sb not in stages:
            return False
        _, deps = _nodes(d)
        return sa not in _reach(deps, sb) and sb not in _reach(deps, sa)

    out_gates = []
    for v in d["verifications"]:
        mode = d["policy"][v["id"]]
        by_ci = v["produced_by"] == "ci"
        effect = {"blocks": [], "fails": None, "fix_loop": False, "pass_only": False}
        if mode == "blocking":
            effect["pass_only"] = v["kind"] == "verdict"
            if v["kind"] == "verdict":
                effect["blocks"] = [done_step]
            else:
                effect["fails"] = v["produced_by"]
        if mode in ("blocking", "ignored") and not by_ci and v["produced_by"] in shared:
            effect["fix_loop"] = True
        if mode == "unmodelled":
            effect["assume"] = "nothing"
        gate = {"id": v["id"], "kind": v["kind"], "produced_by": v["produced_by"],
                "outcomes": list(v["outcomes"]), "enforcement": mode, "effect": effect}
        if v["kind"] == "check":
            c = cat_by_id[v["id"]]
            gate["rule"] = {"floor": c["floor"], "security": c["security"], "blocking_from": c["blocking_from"]}
        if "done_condition" in v:
            gate["done_condition"] = {"condition": v["done_condition"], "applies_at": rows[v["done_condition"]]}
        if "evidence" in v:
            ev = v["evidence"]
            gate["evidence"] = {
                "revision_from": ev["revision"],
                "same_revision_as": [o["id"] for o in d["verifications"]
                                     if o["id"] != v["id"] and o.get("evidence")
                                     and o["evidence"]["revision"] == ev["revision"] and parallel(v["id"], o["id"])],
                "invalidated_by": list(ev["invalidated_by"])}
        out_gates.append(gate)

    machine = d["done_gate"]["machine_checked"]
    applicable = [c for c, applies, _ in sources.gate_conditions if applies_to(applies, tier, profile, dprof)]
    done_gate = {"step": done_step, "machine_checked": machine,
                 "conditions": ([{"condition": c, "applies_at": rows[c]} for c, _, _ in sources.gate_conditions
                                 if c in applicable] if machine else []),
                 "not_read": [c for c, _, _ in sources.gate_conditions if not machine or c not in applicable]}
    if "closes_on" in d["done_gate"]:
        done_gate["closes_on"] = d["done_gate"]["closes_on"]

    limits = {"fix_round_cap": retry["fix_round_cap"], "scope": retry["scope"], "shared_by": shared,
              "debug_attempt_limit": retry["debug_attempt_limit"]}
    for key in ("extension", "escalation_exits"):
        if key in retry:
            limits[key] = copy_json(retry[key])

    values = sources.budget_values[d["budget"]]
    try:
        budget = {"key": d["budget"], "source": "rigor-budgets", "advisory_only": bool(sources.budgets_advisory),
                  "values": {"cost_per_feature_usd": f"{float(values['cost_per_feature_usd']):.2f}",
                             "cost_per_run_usd": f"{float(values['cost_per_run_usd']):.2f}",
                             "wallclock_per_batch_minutes": int(values["wallclock_per_batch_minutes"])}}
    except (KeyError, TypeError, ValueError) as exc:
        raise LoadError(f"rigor-budgets.yml {d['budget']}: cannot resolve the budget values ({exc})")

    grad = d["graduation"]
    plan_sources = [{"id": "catalogue", "path": f"{DEFINITION_DIR}/{CATALOGUE_FILE}", "sha256": content_hash(catalogue)}]
    for sid in sorted(used):
        if sid == "catalogue":
            continue
        raw = sources.raw[sid]
        entry = {"id": sid, "path": raw["path"], "sha256": content_hash(raw["content"])}
        for key in ("symbol", "part"):
            if key in raw:
                entry[key] = raw[key]
        plan_sources.append(entry)
    plan_sources.sort(key=lambda e: e["id"])

    plan = {
        "plan": PLAN_VERSION,
        "tier": tier,
        "definition": {"schema": DEFINITION_VERSION,
                       "path": f"{DEFINITION_DIR}/{fname}" if profile == dprof else f"{DEFINITION_DIR}/{profile}/{fname}",
                       "sha256": content_hash(d)},
        "validation": {"complete": True, "rules": len(RULES), "validator": "workflow.py"},
        "sources": plan_sources,
        "steps": steps,
        "dag": {"order": order, "parallel_groups": groups},
        "gates": out_gates,
        "done_gate": done_gate,
        "limits": limits,
        "budget": budget,
        "excluded_model_tiers": list(d.get("excluded_model_tiers", [])),
        "graduation": ({"to": grad["to"], "procedure": {"command": grad["command"]}} if grad else None),
        "decisions": [x["id"] for x in d["decisions"]],
    }
    if profile != dprof:
        plan = {"plan": plan["plan"], "tier": tier, "profile": profile, **{k: v for k, v in plan.items() if k not in ("plan", "tier")}}
    plan["plan_sha256"] = plan_hash(plan)
    return plan


def copy_json(value):
    return json.loads(json.dumps(value))


# ── rendering: Markdown for people (never an execution plan) ───────────────────────────────────
# `render` is deterministic: no clock, no environment; stages in dependency order (Kahn, declaration
# order as the tie-break), parallel stages joined with the parallel sign. It states its readiness
# on the first line: only a completely validated set has an execution-ready plan (AC-6.4).
PAR = "\u2225"   # parallel
GATE = "\u25c6"  # human gate
ARROW = "\u2192"


def _cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def _code(items):
    return ", ".join(f"`{i}`" for i in items) if items else "none"


def _md_table(header, rows):
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return out


def _ordered(d):
    """Dependency order with the parallel groups folded: ['a', ['b', 'c'], 'd']."""
    order, groups = _dag(d)
    first = {}
    for g in groups:
        first[g[0]] = g
    skip = {m for g in groups for m in g[1:]}
    out = []
    for n in order:
        if n in skip:
            continue
        out.append(first.get(n, n))
    return out


def _graph_line(d):
    gates = {g["id"] for g in d["human_gates"]}

    def name(n):
        return f"{GATE} {n}" if n in gates else n

    parts = []
    for n in _ordered(d):
        parts.append(f"({f' {PAR} '.join(name(m) for m in n)})" if isinstance(n, list) else name(n))
    return f" {ARROW} ".join(parts)


def _check_label(catalogue, cid):
    c = next(x for x in catalogue["checks"] if x["id"] == cid)
    return f"{cid} (floor)" if c["floor"] else cid


def modes_at(d, catalogue):
    """{mode: [check ids]} for the catalogue checks of one definition, in catalogue order."""
    out = {m: [] for m in CHECK_MODES}
    for c in catalogue["checks"]:
        out[d["policy"][c["id"]]].append(c["id"])
    return out


def verdict_modes(d):
    return [(v["id"], d["policy"][v["id"]]) for v in d["verifications"] if v["kind"] == "verdict"]


def render_tier(tier, defs, catalogue, sources, not_checked, plan_sha=None):
    """The Markdown pipeline of `tier`. `not_checked` is validate_set's list; `plan_sha` is the
    compiled plan's hash when validation was complete."""
    d = next(x for _f, x in sorted(defs.items()) if x["tier"] == tier)
    prof = d.get("profile")
    plan_rel = f"{prof}/{tier}" if prof else tier
    if not_checked:
        first = ("validation: INCOMPLETE (not checked: " + ", ".join(i["rule"] for i in not_checked)
                 + ") \u2014 NOT execution-ready")
    else:
        first = (f"validation: complete \u2014 execution-ready plan: compiled/{plan_rel}.plan.json "
                 f"sha256:{plan_sha}")
    lines = [first, "", f"# {(prof + ' ') if prof else ''}{tier} pipeline ({d['workflow']})", "", d["summary"], ""]
    lines.append(f"- Entry commands: {_code(d['entry_commands'])}")
    lines.append(f"- Budget key: `{d['budget']}` (rigor-budgets.yml"
                 + ("; advisory only)" if sources.budgets_advisory else ")"))
    if d.get("excluded_model_tiers"):
        lines.append(f"- Excluded model tiers: {_code(d['excluded_model_tiers'])}")
    lines += ["", "## Stage graph", "", f"{_graph_line(d)}", "", f"`{GATE}` is a human gate; `{PAR}` joins stages that run in parallel.", ""]
    stages = {s["id"]: s for s in d["stages"]}
    gates = {g["id"]: g for g in d["human_gates"]}
    order, _groups = _dag(d)
    rows = []
    for n in order:
        if n in gates:
            g = gates[n]
            rows.append([f"{GATE} {n}", "human-gate", f"{g['recorded_by']} asks {g['asks']}", f"`{g['after']}`",
                         "always", "", f"`{g['artifact']}` -> {g['sets'].get('status', '')}"])
            continue
        s = stages[n]
        rows.append([n, s["kind"], _code(s["roles"]), _code(s["needs"]), s["when"], _code(s["reads"]), _code(s["writes"])])
    lines += _md_table(["Step", "Kind", "Role", "Needs", "When", "Reads", "Writes"], rows)
    lines += ["", "## Human gates", ""]
    if d["human_gates"]:
        lines += [f"- {GATE} `{g['id']}` after `{g['after']}`: `{g['artifact']}` becomes `{g['sets'].get('status', '')}`; "
                  f"asked by {g['recorded_by']} of the {g['asks']}" for g in d["human_gates"]]
    else:
        lines.append("None: the human reviews the result.")
    lines += ["", "## Checks", ""]
    cat = {c["id"]: c for c in catalogue["checks"]}
    rows = []
    for c in catalogue["checks"]:
        mode = d["policy"][c["id"]]
        rows.append([c["id"], mode, "yes" if c["floor"] else "no", "yes" if c["security"] else "no",
                     c["blocking_from"] or "none", "assumes nothing" if mode == "unmodelled" else ""])
    lines += _md_table(["Check", "Mode", "Floor", "Security", "Blocking from", "Note"], rows)
    lines += ["", "## Verdicts", ""]
    vrows = []
    for v in d["verifications"]:
        if v["kind"] != "verdict":
            continue
        ev = v.get("evidence", {})
        vrows.append([v["id"], d["policy"][v["id"]], f"`{v['produced_by']}`", v.get("done_condition", ""),
                      f"revision of `{ev['revision']}`" if ev else ""])
    lines += _md_table(["Verdict", "Enforcement", "Produced by", "Done condition", "Evidence"], vrows) if vrows else ["None."]
    r = d["retry"]
    lines += ["", "## Retry policy", "",
              f"- Fix-round cap: {r['fix_round_cap']} per {r['scope']}"
              + (f", shared by {_code(r['shared_by'])}" if r.get("shared_by") else ""),
              f"- Debugging attempt limit: {r['debug_attempt_limit']}"]
    if "extension" in r:
        e = r["extension"]
        lines.append(f"- Extension: granted by {e['granted_by']}, {e['rounds_per_grant']} round per grant, "
                     f"recorded in `{e['recorded_in']}`")
    if "escalation_exits" in r:
        lines.append(f"- Escalation exits: {_code(r['escalation_exits'])}")
    g = d["done_gate"]
    lines += ["", "## Done gate", "",
              f"- Command: `{g['command']}`; " + ("machine-checked by forge-state.py" if g["machine_checked"]
                                                  else "not machine-checked"
                                                  + (f"; closes on {g['closes_on']}" if g.get("closes_on") else ""))]
    if d["graduation"]:
        lines.append(f"- Graduates to `{d['graduation']['to']}` with `{d['graduation']['command']}`")
    lines += ["", "## Decisions", ""] + [f"- {x['id']}: {x['text']}" for x in d["decisions"]]
    return "\n".join(lines) + "\n"


def _stage_roles(d):
    out = []
    for s in d["stages"]:
        for r in s["roles"]:
            if r not in out:
                out.append(r)
    return out


def render_tier_table(defs, catalogue, sources):
    """The tier table of the rigor-tiers skill (Markdown lines), generated from the definitions."""
    ds = {d["tier"]: d for d in defs.values()}
    tiers = [t for t in ("spike", "mvp", "production") if t in ds]
    rows = []
    rows.append(["Pipeline"] + [f" {ARROW} ".join(
        (f"({f' {PAR} '.join(n)})" if isinstance(n, list) else n) for n in _ordered(ds[t])) for t in tiers])
    rows.append(["Roles"] + [_code(_stage_roles(ds[t])) for t in tiers])
    rows.append(["Human gates"] + [
        (f"{len(ds[t]['human_gates'])}" + (": " + ", ".join(g['id'] for g in ds[t]["human_gates"]) if ds[t]["human_gates"] else " (the human reviews the result)"))
        for t in tiers])
    arts = []
    for t in tiers:
        names = []
        for s in ds[t]["stages"]:
            for w in s["writes"]:
                if w.endswith(".md") and w not in names:
                    names.append(w)
        arts.append(_code(names))
    rows.append(["Artifacts"] + arts)
    for label, mode in (("Blocking checks", "blocking"), ("Advisory checks", "advisory"), ("Unmodelled checks", "unmodelled")):
        rows.append([label] + [_code(modes_at(ds[t], catalogue)[mode]) for t in tiers])

    def security(t):
        d = ds[t]
        st = next((s for s in d["stages"] if s["id"] == "security-review"), None)
        if st is None:
            return "none"
        always = t in sources.always_at_tier
        v = dict(verdict_modes(d)).get("security")
        base = "every batch" if always else "on a trigger match"
        return base + {"blocking": "; the verdict blocks the done gate",
                       "ignored": "; the done gate ignores the verdict (WF-010)"}.get(v, "")

    rows.append(["Security review"] + [security(t) for t in tiers])
    rows.append(["Eval (LM-judge)"] + [
        ("official eval; the verdict blocks the done gate" if dict(verdict_modes(ds[t])).get("eval") == "blocking" else "off")
        for t in tiers])
    rows.append(["Fix rounds"] + [
        (f"{ds[t]['retry']['fix_round_cap']} per {ds[t]['retry']['scope']}, debugging limit {ds[t]['retry']['debug_attempt_limit']}"
         if ds[t]["retry"]["fix_round_cap"] else f"none, debugging limit {ds[t]['retry']['debug_attempt_limit']}") for t in tiers])
    rows.append(["Done gate"] + [
        ("machine-checked (`forge-state.py`)" if ds[t]["done_gate"]["machine_checked"]
         else f"prose: closes on {ds[t]['done_gate'].get('closes_on', 'the brief')}") for t in tiers])
    rows.append(["Budget key"] + [f"`{ds[t]['budget']}`" for t in tiers])
    out = _md_table(["", *[f"`{t}`" for t in tiers]], rows)
    extra = [(g["id"], [x["id"] for x in g["extra_human_gates"]]) for g in catalogue["goal_types"] if g["extra_human_gates"]]
    out += ["", "Goal types add human gates the tier does not count: "
            + "; ".join(f"`{gid}` +{len(ids)} (`{ids[0]}`)" for gid, ids in extra) + "."]
    return "\n".join(out)


def render_check_table(defs, catalogue, sources):
    """The 'Tier behaviour' table of the quality-gates skill (Markdown lines)."""
    ds = {d["tier"]: d for d in defs.values()}
    rows = []
    for t in [x for x in ("spike", "mvp", "production") if x in ds]:
        d = ds[t]
        m = modes_at(d, catalogue)
        vm = verdict_modes(d)
        fmt = lambda ids: ", ".join(_check_label(catalogue, i) for i in ids) or "\u2014"
        verdicts = ", ".join(f"{i} ({mode})" for i, mode in vm if mode != "advisory") or "\u2014"
        rows.append([f"`{t}`", fmt(m["blocking"]), fmt(m["advisory"]), fmt(m["unmodelled"]), verdicts])
    out = _md_table(["Tier", "Blocking", "Advisory", "Unmodelled", "Verdicts"], rows)
    out += ["", "`unmodelled` means no source states a mode, or the check is not run at that tier; it is never "
            "read as advisory. The open gaps are recorded for WF-010 in `docs/plans/PLAN.md`."]
    return "\n".join(out)



# ── CLI ────────────────────────────────────────────────────────────────────────────────────────
def cmd_rules(_args):
    width = max(len(r) for r in RULE_IDS)
    for rule, ac in RULES:
        print(f"{rule:<{width}}  {ac:<10}  {DESCRIPTIONS[rule]}")
    print(f"\n{len(RULES)} plan rules")
    return PARSE["ok"]


def cmd_validate(args):
    plugin = os.path.abspath(args.plugin)
    definitions = os.path.abspath(args.definitions or os.path.join(plugin, "config", "workflows"))
    try:
        schema, catalogue, defs, base = load_profile(definitions, args.profile)
        sources = load_sources(plugin)
        problems, not_checked = validate_set(defs, catalogue, sources, schema, base)
    except (LoadError, S.SchemaError) as exc:
        print(f"workflow.py: {exc}", file=sys.stderr)
        return PARSE["usage"]
    code = PARSE["rejected"] if problems else (PARSE["incomplete"] if not_checked else PARSE["ok"])
    if args.json:
        print(json.dumps({
            "schema": "workflow-validate/v1", "ok": code == 0, "complete": not not_checked,
            "rejections": [p._asdict() for p in problems],
            "not_checked": not_checked}, indent=2, sort_keys=True))
        return code
    for p in problems:
        print(format_problem(p))
    if problems:
        print(f"\n{len(problems)} rejection(s) in {len({p.file for p in problems})} file(s)")
    if not_checked:
        print(("\n" if problems else "") + f"INCOMPLETE (exit 3): {len(not_checked)} rule(s) not checked "
              "because a source is absent; this is not a result to rely on")
        for item in not_checked:
            print(f"  not checked: {item['rule']} (missing: {item['missing']})")
    if code == 0:
        print(f"ok: {len(defs)} definition(s) and the catalogue satisfy all {len(RULES)} plan rules")
    return code


def cmd_compile(args):
    plugin = os.path.abspath(args.plugin)
    definitions = os.path.abspath(args.definitions or os.path.join(plugin, "config", "workflows"))
    if args.all == bool(args.tier):
        print("workflow.py: compile needs exactly one of <tier> or --all", file=sys.stderr)
        return PARSE["usage"]
    if args.all and not args.out:
        print("workflow.py: compile --all needs --out DIR (one file per tier)", file=sys.stderr)
        return PARSE["usage"]
    try:
        schema, catalogue, defs, base = load_profile(definitions, args.profile)
        sources = load_sources(plugin)
        plan_schema = _read_json(os.path.join(definitions, PLAN_SCHEMA_FILE))
        bad = S.unknown_keywords(plan_schema)
        if bad:
            raise LoadError(f"{PLAN_SCHEMA_FILE}: keyword(s) not supported by the validator: {', '.join(sorted(bad))}")
        tiers = sorted(d["tier"] for d in defs.values() if isinstance(d, dict) and isinstance(d.get("tier"), str))
        wanted = tiers if args.all else [args.tier]
        # Everything is compiled and checked BEFORE anything is written: a refusal writes nothing.
        results = []
        for tier in wanted:
            plan = compile_tier(tier, defs, catalogue, sources, schema, base)
            own = S.validate(plan, plan_schema)
            if own:
                raise LoadError(f"internal error: the {tier} plan does not validate against "
                                f"{PLAN_SCHEMA_FILE}: {own[0]}")
            results.append((tier, plan_bytes(plan)))
    except Invalid as exc:
        for p in exc.problems:
            print(format_problem(p))
        print(f"\nrefusing to compile: {len(exc.problems)} rejection(s) (exit 1) — nothing written")
        return PARSE["rejected"]
    except Incomplete as exc:
        print(str(exc))
        for item in exc.not_checked:
            print(f"  not checked: {item['rule']} (missing: {item['missing']})")
        return PARSE["incomplete"]
    except (LoadError, S.SchemaError, KeyError) as exc:
        print(f"workflow.py: {exc}", file=sys.stderr)
        return PARSE["usage"]
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        for tier, data in results:
            with open(os.path.join(args.out, f"{tier}.plan.json"), "wb") as fh:
                fh.write(data)
            print(f"wrote {os.path.join(args.out, tier + '.plan.json')}", file=sys.stderr)
    else:
        sys.stdout.write(results[0][1].decode("utf-8"))
    return PARSE["ok"]


def cmd_render(args):
    plugin = os.path.abspath(args.plugin)
    definitions = os.path.abspath(args.definitions or os.path.join(plugin, "config", "workflows"))
    if args.all == bool(args.tier):
        print("workflow.py: render needs exactly one of <tier> or --all", file=sys.stderr)
        return PARSE["usage"]
    try:
        schema, catalogue, defs, base = load_profile(definitions, args.profile)
        sources = load_sources(plugin)
        problems, not_checked = validate_set(defs, catalogue, sources, schema, base)
        if problems:
            for p in problems:
                print(format_problem(p))
            print(f"\nrefusing to render: {len(problems)} rejection(s) (exit 1)")
            return PARSE["rejected"]
        tiers = sorted(d["tier"] for d in defs.values())
        wanted = tiers if args.all else [args.tier]
        if any(t not in tiers for t in wanted):
            print(f"workflow.py: no definition for tier '{args.tier}'", file=sys.stderr)
            return PARSE["usage"]
        out = []
        for tier in wanted:
            sha = None if not_checked else compile_tier(tier, defs, catalogue, sources, schema, base)["plan_sha256"]
            out.append(render_tier(tier, defs, catalogue, sources, not_checked, sha))
    except (LoadError, S.SchemaError) as exc:
        print(f"workflow.py: {exc}", file=sys.stderr)
        return PARSE["usage"]
    sys.stdout.write("\n---\n\n".join(out))
    return PARSE["ok"]


def build_parser():
    parser = argparse.ArgumentParser(
        prog="workflow.py", description="Validate the tier workflow definitions (workflow/0.1).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate", help="schema + the 35 plan rules; exit 0/1/2/3")
    v.add_argument("--plugin", default=DEFAULT_PLUGIN, help="plugin directory (default: this plugin)")
    v.add_argument("--definitions", help="definitions directory (default: <plugin>/config/workflows)")
    v.add_argument("--profile", help="a non-default execution profile: its definitions in <definitions>/<profile>/")
    v.add_argument("--json", action="store_true", help="machine-readable result (workflow-validate/v1)")
    v.set_defaults(func=cmd_validate)
    c = sub.add_parser("compile", help="compile a fully validated definition into its execution plan")
    c.add_argument("tier", nargs="?", help="a tier to compile (prints the plan, or writes it under --out)")
    c.add_argument("--all", action="store_true", help="compile every tier (needs --out)")
    c.add_argument("--plugin", default=DEFAULT_PLUGIN, help="plugin directory (default: this plugin)")
    c.add_argument("--definitions", help="definitions directory (default: <plugin>/config/workflows)")
    c.add_argument("--profile", help="a non-default execution profile: its definitions in <definitions>/<profile>/")
    c.add_argument("--out", help="write <tier>.plan.json files here instead of stdout")
    c.set_defaults(func=cmd_compile)
    n = sub.add_parser("render", help="deterministic Markdown of a tier's pipeline (not an execution plan)")
    n.add_argument("tier", nargs="?", help="a tier to render")
    n.add_argument("--all", action="store_true", help="render every tier")
    n.add_argument("--plugin", default=DEFAULT_PLUGIN, help="plugin directory (default: this plugin)")
    n.add_argument("--definitions", help="definitions directory (default: <plugin>/config/workflows)")
    n.add_argument("--profile", help="a non-default execution profile: its definitions in <definitions>/<profile>/")
    n.set_defaults(func=cmd_render)
    r = sub.add_parser("rules", help="list the plan rules")
    r.set_defaults(func=cmd_rules)
    return parser


def main(argv=None):
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else PARSE["usage"]
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
