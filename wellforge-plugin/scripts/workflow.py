#!/usr/bin/env python3
"""Validate the tier workflow definitions (workflow/0.1) and list the plan rules.

    workflow.py validate [--plugin DIR] [--definitions DIR] [--json]
    workflow.py rules

validate  checks the definition set (config/workflows/{spike,mvp,production}.json) and its
          catalogue (catalogue.json) against the schema, then runs the 35 named plan rules.
          Every rejection reads `<file>: <rule> at <location>: <what is wrong> (expected <value>)`.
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
    "policy-vs-done-gate": "a verdict's policy agrees with where forge-state.py applies its condition",
    "revision-mismatch": "verdicts of parallel stages name the same revision",
    "revision-anchor": "the revision named by evidence is a stage that writes code",
    "role-cannot-write": "a stage that writes is run only by roles that can write",
    "capability-beyond-agent": "a stage grants a role only capabilities its agent file grants",
    "agent-passes-human-gate": "a human gate is recorded by the main loop, never an agent",
    "self-review": "a review or evaluation stage is not run by the role whose work it reviews",
    "excluded-model-tier": "no role is routed to a model tier the definition excludes",
    "floor-missing": "every tier has the security floor as a blocking check",
    "tier-drops": "a higher tier keeps every stage, gate and blocking check of the tier below",
    "mode-below-rule": "no check is weaker than the catalogue's blocking_from tier allows",
    "fix-round-cap": "the fix-round cap and rounds per grant stay within the catalogue limits",
    "debug-attempt-limit": "the debugging attempt limit stays within the catalogue limit",
    "rigor-lowering": "graduation raises the tier; rigor is raise-only",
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
                agents[os.path.splitext(os.path.basename(path))[0]] = agent_capabilities(fm)
        except Exception:  # noqa: BLE001
            self._gone("agents", "agents/*.md frontmatter")
            return
        self.agents = agents


def load_sources(plugin_dir):
    return Sources(plugin_dir)


# ── loading a definition set ───────────────────────────────────────────────────────────────────
class LoadError(Exception):
    """An unreadable or non-JSON file, or a schema this validator cannot use: exit 2."""


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except OSError as exc:
        raise LoadError(f"{path}: cannot read ({exc.strerror or exc})")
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
    if src.gate_conditions is not None and tier_index is not None:
        rows = {c: applies for c, applies, _ in src.gate_conditions}
        for i, v in enumerate(verifs):
            cond = v.get("done_condition")
            if cond not in rows or v["id"] not in d["policy"]:
                continue
            applies = rows[cond]
            want = "blocking" if applies in ("every tier", tier) else "ignored"
            if d["policy"][v["id"]] != want:
                add("policy-vs-done-gate", f"$.policy.{v['id']}",
                    f"policy '{d['policy'][v['id']]}' for '{v['id']}' but forge-state.py applies "
                    f"'{cond}' at {applies}", f"'{want}'")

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


def catalogue_problems(fname, c, src, tier_index):
    """Plan rules that apply to the catalogue itself."""
    out = []

    def add(rule, loc, msg, exp):
        out.append(Problem(fname, rule, loc, msg, exp))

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


def set_problems(defs_ok, all_docs, src, tier_index):
    """Rules over the whole set: tier-set and tier-drops."""
    out = []
    if tier_index is None:
        return out
    tiers = list(src.tiers)
    covered = sorted((d["tier"] for d in all_docs if isinstance(d, dict) and isinstance(d.get("tier"), str)),
                     key=lambda t: (tier_index.get(t, len(tiers)), t))
    if sorted(covered) != sorted(tiers):
        out.append(Problem("definitions", "tier-set", "$",
                           f"definitions cover {', '.join(covered) or 'no tier'}",
                           f"exactly the rigor tiers: {', '.join(tiers)}"))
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


def validate_set(defs, catalogue, sources, schema):
    """(rejections, not_checked). `defs` maps a file name to its document. `not_checked` lists
    {"rule", "missing"} for each rule a missing source kept from running: never a pass."""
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
    problems += set_problems(runnable, list(defs.values()), sources, tier_index)

    problems.sort(key=lambda p: (p.file, RULE_ORDER[p.rule], _natural(p.location), p.message))
    not_checked = []
    for rule in RULE_IDS:
        needs = [k for k in RULE_NEEDS.get(rule, ()) if k in sources.missing]
        if needs:
            what = list(dict.fromkeys(sources.missing[k] for k in needs))
            not_checked.append({"rule": rule, "missing": ", ".join(what)})
    return problems, not_checked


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
        schema, catalogue, defs = load_set(definitions)
        sources = load_sources(plugin)
        problems, not_checked = validate_set(defs, catalogue, sources, schema)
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


def build_parser():
    parser = argparse.ArgumentParser(
        prog="workflow.py", description="Validate the tier workflow definitions (workflow/0.1).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate", help="schema + the 35 plan rules; exit 0/1/2/3")
    v.add_argument("--plugin", default=DEFAULT_PLUGIN, help="plugin directory (default: this plugin)")
    v.add_argument("--definitions", help="definitions directory (default: <plugin>/config/workflows)")
    v.add_argument("--json", action="store_true", help="machine-readable result (workflow-validate/v1)")
    v.set_defaults(func=cmd_validate)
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
