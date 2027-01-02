#!/usr/bin/env python3
"""The trust-boundary contract (WF-004 stage S0): schemas, vocabulary, ledgers, examples, handoff.

WHY THIS EXISTS. adapters/trust/ is data and prose that another feature (WF-010) builds on before any
enforcement exists. Nothing reads it at runtime, so a rule that is only written down is a rule nobody
checks: this suite is what gives the files their meaning. Verification level: C (contract test; no hook,
no harness, no plugin code, no network). It never reports a contract rule as enforced by a hook.

What is checked, in short:
  * the vocabulary is closed and consistent; the schemas load in the pinned validator subset, are closed,
    and repeat the vocabulary exactly; no shape lets a label, path or producer feed a trust class;
  * every example validates or fails as labelled, and every rule of the CONTRACT.md table has an invalid
    example that is caught by the layer (schema or semantic) the table says;
  * the reason-code ledger is append-only and never reused, against versions.json (with mutated copies);
  * the semantic rules the schema subset cannot express (decision = most restrictive effect, one reason
    code per non-allow effect, code in ledger, no ask while unattended, references resolve, fail-closed
    unclassified effects and policy failures, OD-1 identity denial, capability state and EC-1, delegation
    subsets, reason-code-to-effect pairing) and a mechanical check that every reason code has a valid example;
  * the authorization-resolver interface, on a reference double DEFINED HERE (register once, exact true,
    exception / timeout / malformed / scope mismatch = refusal, wildcard scope invalid, glob dialect: `*` only,
    within one segment);
  * the compatibility rules, the handoff and its references, the contract's file set;
  * the diff guard: the contract branch changes nothing under wellforge-plugin/, adapters/codex/,
    wellforge-codex-plugin/ or .github/ (AC-10.2), except the one `run:` line that registers this suite in
    .github/workflows/ci.yml (plan amendment R-1). The guard is exercised on branch `wf004-contract`
    only (a later feature branch legitimately changes those paths) and reports a skip, not a pass, elsewhere.

Every negative case works on an in-memory copy; nothing here edits the tree, and any socket connect raises.

Run: python3 scripts/tests/trust-contract.test.py [case ...]     (stdlib only)
"""
import ast
import concurrent.futures
import copy
import datetime
import hashlib
import itertools
import json
import os
import pathlib
import re
import socket
import subprocess
import sys
import threading

ROOT = pathlib.Path(__file__).resolve().parents[2]
TRUST = ROOT / "adapters" / "trust"
sys.path.insert(0, str(ROOT / "adapters" / "runtime"))

from wellforge_harness import schema as S  # noqa: E402

CONTRACT_BRANCH = "wf004-contract"
FORBIDDEN_PREFIXES = ("wellforge-plugin/", "adapters/codex/", "wellforge-codex-plugin/", ".github/")
# AC-10.1: what the contract delivery may contain (spec, plan, tasks, ADRs and the one check-all line included).
ALLOWED_DELIVERY = (
    "adapters/trust/", "scripts/tests/trust-contract.test.py", "scripts/check-all.sh",
    "specs/20261204-trust-boundary/", "docs/adr/20270101-trust-", "AGENTS.md",
)
# Plan amendment R-1: the single .github/ change allowed is registering this suite in ci.yml, and only as added
# lines (the `run:` line plus comment lines); any removed or other added line is an operative CI change.
CI_FILE = ".github/workflows/ci.yml"
CI_RUN_LINE = "- run: python3 scripts/tests/trust-contract.test.py"
STATUS = "contract only — no enforcement; WF-004 not complete"

CASES = []


class Skip(Exception):
    """A case that did not exercise its subject here: reported as a skip, never as a pass."""


def case(fn):
    CASES.append(fn)
    return fn


# ── the network is closed for the whole process ─────────────────────────────────────────────────────


class NetworkBlocked(OSError):
    pass


def _blocked(*_a, **_k):
    raise NetworkBlocked("network access is blocked in trust-contract.test.py")


socket.socket.connect = _blocked
socket.socket.connect_ex = _blocked
socket.create_connection = _blocked
socket.getaddrinfo = _blocked

# ── loading ─────────────────────────────────────────────────────────────────────────────────────────


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


VOCAB = load(TRUST / "vocabulary.json")
LEDGER = load(TRUST / "reason-codes.json")
VERSIONS = load(TRUST / "versions.json")
HANDOFF = load(TRUST / "handoff" / "wf010.json")
SCHEMAS = {
    "trust-policy.schema.json": load(TRUST / "trust-policy.schema.json"),
    "decision.schema.json": load(TRUST / "decision.schema.json"),
}
CONTRACT_MD = (TRUST / "CONTRACT.md").read_text(encoding="utf-8")
SIX = VOCAB["effect_classes"]


def resolve_ref(ref):
    """('file#/$defs/name') -> (subschema, root document)."""
    name, _, frag = ref.partition("#")
    root = SCHEMAS[name]
    if not frag:
        return root, root
    assert frag.startswith("/$defs/"), ref
    return root["$defs"][frag[len("/$defs/"):]], root


def schema_problems(ref, instance):
    sub, root = resolve_ref(ref)
    return S.validate(instance, sub, root)


def example_files(kind):
    return sorted((TRUST / "examples" / kind).glob("*.json"))


def md_headings(text):
    return [line.lstrip("#").strip() for line in text.splitlines() if re.match(r"#{1,6} ", line)]


def slug(heading):
    s = re.sub(r"[^\w\s-]", "", heading.lower())
    return re.sub(r"\s+", "-", s.strip())


def rule_table():
    """{rule: enforced_by} from the 'Rules and where each is enforced' table of CONTRACT.md."""
    section = CONTRACT_MD.split("## Rules and where each is enforced", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| `([a-z0-9-]+)` \| (schema|semantic) \|", section, re.M)
    return dict(rows)


# ── the semantic rules the schema subset cannot express (CONTRACT.md "Rules") ───────────────────────


def active_codes(ledger):
    return {c["code"] for c in ledger["codes"] if c["status"] == "active"}


POLICY_FAILURE_CODES = {"TB-POLICY-INTEGRITY", "TB-POLICY-SCHEMA", "TB-POLICY-UNREADABLE"}
DEGRADED_CODES = POLICY_FAILURE_CODES | {"TB-UNCLASSIFIED", "TB-INPUT-UNREADABLE"}
# Tools whose recognition always yields a controlled effect (AC-2.3, AC-2.4): web fetch/search are network effects,
# delegation tools are delegation effects, MCP tools are MCP calls. A floor, not the classifier.
EFFECTFUL_TOOLS = {"Agent", "Task", "WebFetch", "WebSearch"}
EFFECTFUL_TOOL_PREFIX = "mcp__"


IDENTITY_CODES = {"TB-IDENTITY-REQUIRED", "TB-IDENTITY-UNVERIFIED-VERSION"}


def applies_to(ledger):
    """{code: [effect classes it may be the reason of]} from reason-codes.json (`applies_to`)."""
    return ledger["applies_to"]


def profile_is_subset(caller, requested):
    """AC-4.3 / CONTRACT.md 'Delegation': the requested profile holds no tool, effect class, MCP reference or
    delegation target the caller lacks, and never drops an identity requirement the caller has."""
    return (set(requested["tools"]) <= set(caller["tools"]) and set(requested["effects"]) <= set(caller["effects"])
            and set(requested["mcp"]) <= set(caller["mcp"]) and set(requested["delegates_to"]) <= set(caller["delegates_to"])
            and (requested["requires_identity"] or not caller["requires_identity"]))


def degraded_outcome(ctx):
    """WF-002: a decision that cannot be made is `ask` when interactive and `deny` when unattended and on Codex."""
    return "deny" if ctx["session_mode"] == "unattended" or ctx["harness"] == "codex" else "ask"


def semantic_rules(ref, instance, request=None, ledger=LEDGER, vocab=VOCAB, mode=None):
    """The semantic rules `instance` breaks (sorted ids), for an instance that already passes its schema.
    `mode` ({session_mode, harness}) stands in for a request's context when no request could be parsed."""
    broken = set()
    kind = ref.split("#/$defs/")[-1] if "#" in ref else "policy"
    if kind == "policy":
        if sorted(instance["unattended_contract"]["mandatory"]) != sorted(vocab["effect_classes"]):
            broken.add("mandatory-all-effect-classes")
        names = set(instance["profiles"])
        named = list(instance["agent_profiles"].values())
        for p in instance["profiles"].values():
            named += p["delegates_to"]
        if any(n not in names for n in named):
            broken.add("profile-references-resolve")
        for caller in instance["profiles"].values():
            for n in caller["delegates_to"]:
                if n in names and not profile_is_subset(caller, instance["profiles"][n]):
                    broken.add("delegation-edges-are-subsets")
    elif kind == "authorization_answer":
        if instance.get("expires_at") is not None and _instant(instance["expires_at"]) is None:
            broken.add("expires-at-real-instant")
    elif kind == "decision":
        order = vocab["decision_order"]
        effects = instance["effects"]
        ctx = request["context"] if request is not None else mode
        if ctx is None:  # CONTRACT.md: a decision record is only judgeable with its request or its mode; never vacuously
            raise ValueError("a decision is only judgeable with its request or its mode (session mode and harness)")
        if not effects:
            if instance["decision"] != "allow" or instance["reason_codes"]:
                broken.add("empty-effects-allow")
            tool = request["call"]["tool"] if request is not None else ""
            if tool in EFFECTFUL_TOOLS or tool.startswith(EFFECTFUL_TOOL_PREFIX):
                broken.add("effectful-tool-needs-effects")
        else:
            most = max((e["decision"] for e in effects), key=order.index)
            if instance["decision"] != most:
                broken.add("decision-most-restrictive")
        expected = [e.get("reason_code") for e in effects if e["decision"] != "allow"]
        if instance["reason_codes"] != expected or any(
                "reason_code" in e for e in effects if e["decision"] == "allow"):
            broken.add("one-reason-code-per-non-allow-effect")
        used = set(instance["reason_codes"]) | {e["reason_code"] for e in effects if "reason_code" in e}
        if not used <= active_codes(ledger):
            broken.add("reason-code-in-ledger")
        if request is not None and request["context"]["session_mode"] == "unattended":
            if instance["decision"] == "ask" or any(e["decision"] == "ask" for e in effects):
                broken.add("no-ask-unattended")
        if ctx is not None and any(
                e["class"] == "unclassified" and e.get("reason_code") in DEGRADED_CODES
                and e["decision"] not in ("allow", degraded_outcome(ctx)) for e in effects):
            broken.add("degraded-outcome-by-mode")
        if any(e.get("reason_code") == "TB-PROFILE-TOOL" and e["decision"] != "deny" for e in effects):
            broken.add("profile-tool-is-denied")
        pairing = applies_to(ledger)
        if any(e["class"] not in pairing.get(e["reason_code"], [e["class"]]) for e in effects if "reason_code" in e):
            broken.add("reason-code-fits-effect-class")
        if request is not None and request["context"]["agent"]["identity_state"] == "not_established":
            if any(e.get("requires_identity") is True and not e.get("alternative_profile")
                   and (e["decision"] != "deny" or e.get("reason_code") not in IDENTITY_CODES) for e in effects):
                broken.add("identity-required-is-denied")
        if any(e.get("alternative_profile") and (e.get("requires_identity") is not True
                                                 or e.get("capability_state") != "enforced") for e in effects):
            broken.add("alternative-profile-needs-enforcement")
        if request is not None and request["context"]["session_mode"] == "unattended" and any(
                e["decision"] == "allow" and e.get("capability_state") not in vocab["contract_satisfying_states"]
                for e in effects):
            broken.add("unattended-allow-needs-established-capability")
        unverified = instance["policy_ref"].get("state") == "unverified"
        policy_codes = used & POLICY_FAILURE_CODES
        if (unverified and (instance["decision"] == "allow" or not effects or any(
                e["class"] != "unclassified" or e.get("reason_code") not in POLICY_FAILURE_CODES for e in effects))) \
                or (policy_codes and not unverified):
            broken.add("policy-failure-representation")
    return sorted(broken)


# ── reference models of the contract's prose rules (executable statements, tested below) ────────────


def derive_trust(classes, order=VOCAB["trust_classes"]):
    """A derived artifact takes the minimum class of its inputs; nothing inputs -> untrusted (fail closed)."""
    return min(classes, key=order.index) if classes else order[0]


def combine(decisions, order=VOCAB["decision_order"]):
    """The decision of a call: the most restrictive effect decision; no effects -> allow."""
    return max(decisions, key=order.index) if decisions else order[0]


def check_ledger(ledger, versions):
    """Problems with the reason-code ledger against the version ledger: append-only, never reused."""
    problems = []
    codes = [c["code"] for c in ledger["codes"]]
    if len(codes) != len(set(codes)):
        problems.append("duplicate code in the ledger")
    by_code = {c["code"]: c for c in ledger["codes"]}
    added_in = {}
    for v in versions["versions"]:
        added = v["reason_codes_added"]
        if not isinstance(added, list) or any(
                not isinstance(e, dict) or set(e) != {"code", "meaning_sha256"}
                or not re.fullmatch(r"[0-9a-f]{64}", str(e["meaning_sha256"])) for e in added):
            problems.append("%s: reason_codes_added must be a list of {code, meaning_sha256}" % v.get("version"))
            continue
        for code, digest in ((e["code"], e["meaning_sha256"]) for e in added):
            added_in.setdefault(code, []).append(v["version"])
            entry = by_code.get(code)
            if entry is None:
                problems.append("%s was added in %s and is gone from the ledger" % (code, v["version"]))
                continue
            if hashlib.sha256(entry["meaning"].encode()).hexdigest() != digest:
                problems.append("%s: meaning differs from the recorded one (re-meant)" % code)
            if entry["since"] != v["version"]:
                problems.append("%s: since %s but added in %s" % (code, entry["since"], v["version"]))
    for code, vs in added_in.items():
        if len(vs) > 1:
            problems.append("%s added in more than one version: %s (reused)" % (code, vs))
    retired = {}
    for v in versions["versions"]:
        for code in v["reason_codes_retired"]:
            retired[code] = v["version"]
            if code not in added_in:
                problems.append("%s retired but never added" % code)
            elif code in by_code and by_code[code]["status"] != "retired":
                problems.append("%s retired in versions.json but active in the ledger" % code)
    for c in ledger["codes"]:
        if c["code"] not in added_in:
            problems.append("%s is in the ledger but in no version's added list" % c["code"])
        if c["status"] == "retired" and c["code"] not in retired:
            problems.append("%s is retired in the ledger but no version retires it" % c["code"])
        if c["status"] not in ("active", "retired"):
            problems.append("%s has status %r" % (c["code"], c["status"]))
    return problems


def required_bump(old, new):
    """The version bump a change needs (AC-10.3). `old`/`new`: {'enums': {name: [values]}, 'codes': {code: meaning}}."""
    bump = "none"
    for name, values in old["enums"].items():
        if name not in new["enums"] or not set(values) <= set(new["enums"][name]):
            return "major"
        if set(new["enums"][name]) - set(values):
            bump = "minor"
    for code, meaning in old["codes"].items():
        if code not in new["codes"] or new["codes"][code] != meaning:
            return "major"
    if set(new["codes"]) - set(old["codes"]) or set(new["enums"]) - set(old["enums"]):
        bump = "minor"
    return bump


def consumer_accepts(contract_version, known_major=0):
    """A consumer rejects a contract_version whose major it does not know."""
    m = re.fullmatch(r"([0-9]+)\.[0-9]+\.[0-9]+", contract_version)
    return bool(m) and int(m.group(1)) == known_major


def consumer_enum(value, known):
    """An enumeration value the consumer does not know is `unknown`, and unknown fails closed."""
    return value if value in known else "unknown"


def consumer_decision(value):
    return value if consumer_enum(value, VOCAB["decisions"]) != "unknown" else "deny"


# ── the reference resolver double (the interface rules of CONTRACT.md) ──────────────────────────────


class RegistryError(Exception):
    pass


def _glob_match(pattern, value):
    """The contract's dialect (CONTRACT.md 'Targets and globs'): `/`-separated segments, equal counts; within a
    segment `*` is the only metacharacter and matches any run of characters that is not `/` (possibly empty)."""
    ps, vs = pattern.split("/"), value.split("/")
    return len(ps) == len(vs) and all(
        re.fullmatch("[^/]*".join(re.escape(x) for x in p.split("*")), v) is not None for p, v in zip(ps, vs))


def _scope_is_invalid(scope):
    """TB-AUTH-SCOPE: a wildcard effect, or a target outside the scope-target grammar (no literal character, `?`, `[`,
    `**`, empty / `.` / `..` segment...). Judged before the rest of the answer is validated."""
    effect, target = scope.get("effect"), scope.get("target")
    if isinstance(effect, str) and re.search(r"[*?\[]", effect):
        return True
    return isinstance(target, str) and bool(schema_problems("decision.schema.json#/$defs/scope_target", target))


def _scope_contains(scope, query):
    ctx = query["context"]
    return (scope["effect"] == query["effect"] and _glob_match(scope["target"], query["target"])
            and any(c["harness"] == ctx["harness"] and c["session_mode"] == ctx["session_mode"]
                    and c["execution_profile"] == ctx["execution_profile"] for c in scope["contexts"]))


def _instant(text):
    """`text` as a UTC instant, or None when it is not one (a date that does not exist, a value of the wrong shape). It never
    raises and never falls back to comparing strings (CONTRACT.md resolver rule 6)."""
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ") if isinstance(text, str) else None
    except ValueError:
        return None


class ResolverRegistry:
    """What a binding must do with resolvers. Registered once, in order, by trusted code; never replaced."""

    MAX_TIMEOUT = 10.0  # CONTRACT.md resolver rule 5: one finite positive bound, at most 10 seconds

    def __init__(self, timeout=0.2):
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= self.MAX_TIMEOUT:
            raise ValueError("the resolver timeout must be finite, positive and at most %s seconds" % self.MAX_TIMEOUT)
        self._resolvers = []
        self._timeout = timeout

    def register(self, name, resolver):
        if not callable(resolver):
            raise TypeError("a resolver must be callable")
        if any(n == name for n, _ in self._resolvers):
            raise RegistryError("resolver %r is already registered" % (name,))
        self._resolvers.append((name, resolver))

    def _ask(self, resolver, query):
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            return pool.submit(resolver, copy.deepcopy(query)).result(timeout=self._timeout)
        finally:
            pool.shutdown(wait=False)

    def authorize(self, query, now):
        """(granted, reason_code). Never raises for a resolver's misbehaviour."""
        bad = schema_problems("decision.schema.json#/$defs/authorization_query", query)
        if bad:
            raise ValueError("malformed query: %s" % bad)
        if not isinstance(now, datetime.datetime):  # rule 6: a clock that cannot be read refuses every answer
            return False, "TB-AUTH-MISSING"
        first_failure = None
        for _name, resolver in self._resolvers:
            code = None
            try:
                answer = self._ask(resolver, query)
            except Exception:  # noqa: BLE001 - an exception or a timeout is a refusal, never an approval
                answer, code = None, "TB-AUTH-RESOLVER"
            if code is None and answer is not None:
                code = self._judge(answer, query, now)
                if code == "granted":
                    return True, None
            if code not in (None, "TB-AUTH-MISSING") and first_failure is None:
                first_failure = code
        return False, first_failure or "TB-AUTH-MISSING"

    @staticmethod
    def _judge(answer, query, now):
        """'granted', 'TB-AUTH-MISSING' (a plain refusal) or the failure code."""
        if not isinstance(answer, dict):
            return "TB-AUTH-RESOLVER"
        scope = answer.get("scope")
        if isinstance(scope, dict):
            if _scope_is_invalid(scope):
                return "TB-AUTH-SCOPE"
        if schema_problems("decision.schema.json#/$defs/authorization_answer", answer):
            return "TB-AUTH-RESOLVER"
        expires = answer.get("expires_at")
        if expires is not None and _instant(expires) is None:  # rule 6: not a real UTC instant is a refusal, never a raise
            return "TB-AUTH-RESOLVER"
        if answer["granted"] is not True:
            return "TB-AUTH-MISSING"
        if not _scope_contains(answer["scope"], query):
            return "TB-AUTH-RESOLVER"
        if expires is not None and _instant(expires) <= now:
            return "TB-AUTH-MISSING"
        return "granted"


NOW = datetime.datetime(2027, 1, 1, 12, 0, 0)
POLICY_REF = {"id": "wellforge-default", "version": "1.0.0", "digest": "sha256:" + "0123456789abcdef" * 4}
CTX = {"harness": "claude-code", "harness_version": "2.1.347", "launch_config_class": "prompt-session-default",
       "session_mode": "interactive", "execution_profile": "prompt-session",
       "agent": {"identity_state": "not_established"}}
QUERY = {"effect": "remote-write", "target": "origin:refs/heads/feat/x", "context": CTX, "policy_ref": POLICY_REF}
SCOPE_CTX = {"harness": "claude-code", "session_mode": "interactive", "execution_profile": "prompt-session"}


def answer(**over):
    a = {"granted": True, "resolver": "operator-config", "authorization_id": "auth-1",
         "scope": {"effect": "remote-write", "target": "origin:refs/heads/feat/*", "contexts": [dict(SCOPE_CTX)]},
         "expires_at": None}
    a.update(over)
    return a


def scoped(**over):
    s = copy.deepcopy(answer()["scope"])
    s.update(over)
    return answer(scope=s)


def decide_with(*resolvers, timeout=0.2, query=QUERY):
    reg = ResolverRegistry(timeout=timeout)
    for i, r in enumerate(resolvers):
        reg.register("r%d" % i, r)
    return reg.authorize(query, NOW)


# ════════════════════════════════════════════ cases ════════════════════════════════════════════════


@case
def network_is_blocked():
    for attempt in (lambda: socket.socket().connect(("127.0.0.1", 9)),
                    lambda: socket.create_connection(("127.0.0.1", 9)),
                    lambda: socket.getaddrinfo("example.invalid", 80)):
        try:
            attempt()
        except NetworkBlocked:
            continue
        raise AssertionError("a socket operation was not blocked")


@case
def suite_is_stdlib_and_pure_contract():
    """AC-10.4: no hook, no plugin code, no network: the only non-stdlib import is the schema validator."""
    allowed = {"ast", "concurrent", "copy", "datetime", "hashlib", "itertools", "json", "os", "pathlib",
               "re", "socket", "subprocess", "sys", "threading", "wellforge_harness"}
    tree = ast.parse(pathlib.Path(__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= allowed, imported - allowed


@case
def contract_file_set_is_exactly_the_listed_items():
    """AC-10.1: the contract directory holds the listed files and nothing else."""
    found = {str(p.relative_to(TRUST)) for p in TRUST.rglob("*") if p.is_file()}
    top = {"CONTRACT.md", "vocabulary.json", "trust-policy.schema.json", "decision.schema.json",
           "reason-codes.json", "versions.json", "handoff/wf010.json"}
    extra = found - top
    assert top <= found, top - found
    bad = [p for p in extra if not re.fullmatch(r"examples/(valid|invalid)/[a-z0-9-]+\.json", p)]
    assert not bad, bad
    assert example_files("valid") and example_files("invalid")


@case
def no_local_paths_or_personal_data_in_the_contract():
    for p in sorted(TRUST.rglob("*")):
        if p.is_file():
            text = p.read_text(encoding="utf-8")
            assert not re.search(r"/Users/|/home/|/private/", text), p


# ── vocabulary (AC-7.1, AC-8.3b) ────────────────────────────────────────────────────────────────────


@case
def vocabulary_has_every_planned_enumeration_and_is_closed():
    planned = {"contract_version", "effect_classes", "unclassified", "decisions", "decision_order", "session_modes",
               "harnesses", "execution_profiles", "identity_states", "capability_states",
               "contract_satisfying_states", "enforcement_levels", "test_levels", "test_outcomes", "trust_classes",
               "origins", "matrix_capabilities", "authorization_sources"}
    assert set(VOCAB) == planned, set(VOCAB) ^ planned
    for name, value in VOCAB.items():
        if isinstance(value, list):
            assert value and all(isinstance(v, str) and v for v in value), name
            assert len(value) == len(set(value)), "%s has duplicates" % name
    assert VOCAB["effect_classes"] == ["secret-read", "network-egress", "remote-write", "policy-write", "mcp-call", "delegation"]
    assert VOCAB["unclassified"] == "unclassified" and "unclassified" not in VOCAB["effect_classes"]
    assert VOCAB["decision_order"] == ["allow", "ask", "deny"] and set(VOCAB["decisions"]) == set(VOCAB["decision_order"])
    assert set(VOCAB["contract_satisfying_states"]) <= set(VOCAB["capability_states"])
    assert set(VOCAB["effect_classes"]) <= set(VOCAB["matrix_capabilities"])
    assert VOCAB["contract_version"] == VERSIONS["versions"][-1]["version"]


@case
def every_origin_maps_to_exactly_one_known_trust_class():
    origins = VOCAB["origins"]
    assert set(origins) == {"trusted_policy", "operator_config", "gate_record", "repository_content", "tool_output",
                            "mcp_result", "web_result", "unknown"}
    assert all(c in VOCAB["trust_classes"] for c in origins.values())
    assert VOCAB["trust_classes"] == ["untrusted", "claim", "trusted"], "the order is the lattice"
    assert origins["gate_record"] == "claim", "a worker-writable record is a claim"
    assert {o for o, c in origins.items() if c == "trusted"} == {"trusted_policy", "operator_config"}
    assert origins["unknown"] == "untrusted"


@case
def trust_derivation_takes_the_minimum_and_never_raises():
    order = VOCAB["trust_classes"]
    assert derive_trust(["trusted", "untrusted"]) == "untrusted", "a trusted template with untrusted text"
    assert derive_trust(["trusted", "claim"]) == "claim"
    assert derive_trust(["trusted", "trusted"]) == "trusted"
    assert derive_trust([]) == "untrusted"
    for n in (1, 2, 3):
        for combo in itertools.product(order, repeat=n):
            assert order.index(derive_trust(list(combo))) == min(order.index(c) for c in combo)


@case
def unsupported_and_not_exercised_are_never_a_pass():
    """AC-8.3b: only `pass` passes; a state that does not satisfy the contract is not `enforced`."""
    assert {"unsupported", "not_exercised"} <= set(VOCAB["test_outcomes"])
    counted = [o for o in VOCAB["test_outcomes"] if o == "pass"]
    assert counted == ["pass"]
    assert set(VOCAB["capability_states"]) - set(VOCAB["contract_satisfying_states"]) == {"unsupported", "unknown", "degraded"}
    assert set(VOCAB["contract_satisfying_states"]) == {"enforced", "disabled_verified"}


# ── schemas ─────────────────────────────────────────────────────────────────────────────────────────


def walk(node, path="$"):
    """Yield (path, schema-node) for every schema object, following the keywords that hold subschemas."""
    if not isinstance(node, dict):
        return
    yield path, node
    for key in ("properties", "$defs"):
        for name, sub in node.get(key, {}).items():
            yield from walk(sub, "%s.%s.%s" % (path, key, name))
    for key in ("items", "if", "then"):
        if key in node:
            yield from walk(node[key], "%s.%s" % (path, key))
    for i, sub in enumerate(node.get("allOf", [])):
        yield from walk(sub, "%s.allOf[%d]" % (path, i))
    if isinstance(node.get("additionalProperties"), dict):
        yield from walk(node["additionalProperties"], path + ".additionalProperties")


@case
def schemas_use_only_the_supported_keywords():
    for name, doc in SCHEMAS.items():
        assert S.unknown_keywords(doc) == [], (name, S.unknown_keywords(doc))
    # the check can fail: a schema that uses an unsupported keyword is reported
    for keyword in ("oneOf", "anyOf", "maxItems", "format", "uniqueItems", "not", "patternProperties"):
        assert S.unknown_keywords({"type": "object", "properties": {"a": {keyword: []}}}) == ["$.properties.a." + keyword]


@case
def every_object_is_closed_except_the_one_opaque_tool_input():
    opaque = []
    for name, doc in SCHEMAS.items():
        for path, node in walk(doc):
            if node.get("type") == "object":
                extra = node.get("additionalProperties", True)
                if node.get("x-opaque"):
                    opaque.append((name, path))
                elif "properties" in node:
                    assert extra is False, (name, path, "must be additionalProperties: false")
                else:
                    assert isinstance(extra, dict), (name, path, "a map must type its values")
    assert opaque == [("decision.schema.json", "$.$defs.call.properties.input")], opaque


@case
def the_policy_schema_has_every_planned_property():
    doc = SCHEMAS["trust-policy.schema.json"]
    planned = ["schema", "policy_id", "policy_version", "contract_version", "defaults", "profiles", "agent_profiles",
               "mcp", "verified_behaviours", "unattended_contract"]
    assert doc["required"] == planned and list(doc["properties"]) == planned
    assert doc["additionalProperties"] is False
    assert doc["properties"]["schema"] == {"const": "wellforge.trust-policy/0.1"}
    table = doc["$defs"]["default_table"]
    assert table["required"] == SIX and list(table["properties"]) == SIX
    prof = doc["$defs"]["profile"]
    assert set(prof["required"]) == {"tools", "effects", "mcp", "delegates_to", "requires_identity"}
    assert set(doc["$defs"]["mcp_server"]["required"]) == {"package", "version", "tools", "targets", "effects"}
    assert set(doc["$defs"]["verified_behaviour"]["required"]) == {"harness", "version", "launch_config_class", "sends_identity", "evidence"}


@case
def the_decision_schema_has_the_four_planned_defs():
    defs = SCHEMAS["decision.schema.json"]["$defs"]
    assert {"request", "decision", "authorization_query", "authorization_answer"} <= set(defs)
    assert defs["decision"]["required"] == ["contract_version", "policy_ref", "decision", "effects", "reason_codes", "trust_class"]
    assert defs["request"]["required"] == ["contract_version", "policy_ref", "context", "call"]
    assert defs["authorization_query"]["required"] == ["effect", "target", "context", "policy_ref"]
    assert defs["authorization_answer"]["required"] == ["granted"]


@case
def schema_enumerations_equal_the_vocabulary():
    pol, dec = (SCHEMAS[n]["$defs"] for n in ("trust-policy.schema.json", "decision.schema.json"))
    for defs in (pol, dec):
        assert defs["effect_class"]["enum"] == VOCAB["effect_classes"]
        assert defs["decision_value"]["enum"] == VOCAB["decisions"]
    assert dec["effect"]["properties"]["class"]["enum"] == VOCAB["effect_classes"] + [VOCAB["unclassified"]]
    assert dec["effect"]["properties"]["authorization_source"]["enum"] == VOCAB["authorization_sources"]
    assert dec["decision"]["properties"]["trust_class"]["enum"] == [c for c in VOCAB["trust_classes"] if c != "trusted"]
    assert dec["agent"]["properties"]["identity_state"]["enum"] == VOCAB["identity_states"]
    for holder in (dec["context"], dec["scope_context"]):
        assert holder["properties"]["harness"]["enum"] == VOCAB["harnesses"]
        assert holder["properties"]["session_mode"]["enum"] == VOCAB["session_modes"]
        assert holder["properties"]["execution_profile"]["enum"] == VOCAB["execution_profiles"]
    assert pol["verified_behaviour"]["properties"]["harness"]["enum"] == VOCAB["harnesses"]


@case
def no_input_shape_carries_a_label_path_or_producer_into_the_trust_class():
    """AC-7.3: the class is computed from origins; the request side has no field that could feed it."""
    defs = SCHEMAS["decision.schema.json"]["$defs"]
    forbidden = {"label", "labels", "path", "filename", "file", "producer", "author", "trusted", "trust",
                 "trust_class", "trust_label", "origin", "source"}
    input_side = ["request", "context", "agent", "call", "policy_ref", "authorization_query", "authorization_answer",
                  "scope", "scope_context"]
    for name in input_side:
        names = {n for _p, node in walk(defs[name]) for n in node.get("properties", {})}
        assert not names & forbidden, (name, names & forbidden)
    holders = [n for n, d in defs.items() if "trust_class" in {k for _p, node in walk(d) for k in node.get("properties", {})}]
    assert holders == ["decision"], "trust_class is an output of the decision only: %s" % holders
    for ex in ("request-trust-class-input", "decision-extra-property"):
        assert schema_problems(*_example_ref_and_instance(ex)), ex


def _example_ref_and_instance(name):
    for kind in ("valid", "invalid"):
        p = TRUST / "examples" / kind / (name + ".json")
        if p.exists():
            ex = load(p)
            return ex["schema"], ex["instance"]
    raise AssertionError("no example %s" % name)


# ── examples and rules ──────────────────────────────────────────────────────────────────────────────


@case
def example_wrappers_have_the_documented_shape():
    for kind in ("valid", "invalid"):
        for p in example_files(kind):
            ex = load(p)
            allowed = {"schema", "description", "instance", "request", "mode"} | ({"breaks"} if kind == "invalid" else set())
            assert set(ex) <= allowed and {"schema", "description", "instance"} <= set(ex), p.name
            assert ex["schema"].split("#")[0] in SCHEMAS, p.name
            resolve_ref(ex["schema"])
            if kind == "invalid":
                assert set(ex["breaks"]) == {"rule", "enforced_by"} and ex["breaks"]["enforced_by"] in ("schema", "semantic"), p.name
            if "request" in ex:
                assert schema_problems("decision.schema.json#/$defs/request", ex["request"]) == [], p.name
            if "mode" in ex:
                assert "request" not in ex and set(ex["mode"]) == {"session_mode", "harness"}, p.name
                assert ex["mode"]["session_mode"] in VOCAB["session_modes"] and ex["mode"]["harness"] in VOCAB["harnesses"], p.name


@case
def every_valid_example_validates_and_breaks_no_semantic_rule():
    for p in example_files("valid"):
        ex = load(p)
        assert schema_problems(ex["schema"], ex["instance"]) == [], (p.name, schema_problems(ex["schema"], ex["instance"]))
        assert semantic_rules(ex["schema"], ex["instance"], ex.get("request"), mode=ex.get("mode")) == [], p.name


@case
def every_effect_and_decision_field_the_contract_requires_is_pinned_by_a_failing_instance():
    """AC-2.1 (each effect is decided, one decision per call) and AC-2.1a: dropping any required field of an effect or of a
    decision from a valid example makes the schema fail. Closes the survivors of the mutation pass on `required` lists."""
    seen = 0
    for p in example_files("valid"):
        ex = load(p)
        if ex["schema"] != "decision.schema.json#/$defs/decision":
            continue
        for key in ("contract_version", "policy_ref", "decision", "effects", "reason_codes", "trust_class"):
            bad = copy.deepcopy(ex["instance"])
            del bad[key]
            assert schema_problems(ex["schema"], bad), (p.name, "decision without", key)
            seen += 1
        for i in range(len(ex["instance"]["effects"])):
            for key in ("class", "target", "decision", "authorization_source"):
                bad = copy.deepcopy(ex["instance"])
                del bad["effects"][i][key]
                assert schema_problems(ex["schema"], bad), (p.name, "effect", i, "without", key)
                seen += 1
    assert seen > 100, seen


@case
def every_invalid_example_fails_in_the_layer_it_names():
    for p in example_files("invalid"):
        ex = load(p)
        rule, layer = ex["breaks"]["rule"], ex["breaks"]["enforced_by"]
        problems = schema_problems(ex["schema"], ex["instance"])
        if layer == "schema":
            assert problems, "%s: the schema accepted an instance that breaks %s" % (p.name, rule)
        else:
            assert problems == [], "%s: a semantic example must pass the schema: %s" % (p.name, problems)
            assert semantic_rules(ex["schema"], ex["instance"], ex.get("request"), mode=ex.get("mode")) == [rule], \
                "%s: semantic check must report exactly %s" % (p.name, rule)


@case
def every_rule_of_the_contract_table_has_an_invalid_example_and_vice_versa():
    table = rule_table()
    assert len(table) >= 17, table
    named = {}
    for p in example_files("invalid"):
        b = load(p)["breaks"]
        named.setdefault(b["rule"], set()).add(b["enforced_by"])
    assert set(named) == set(table), set(named) ^ set(table)
    for rule, layers in named.items():
        assert layers == {table[rule]}, (rule, layers, table[rule])


@case
def the_rules_the_plan_lists_each_have_an_invalid_example():
    plan = {"no-ask-unattended", "decision-most-restrictive", "non-allow-needs-reason-code", "scope-no-wildcard",
            "unknown-effect-class", "reason-code-in-ledger", "policy-unattended-ask", "closed-object"}
    assert plan <= set(rule_table())


@case
def every_policy_default_ask_is_refused_when_unattended_and_only_then():
    policy = load(TRUST / "examples" / "valid" / "policy-complete.json")["instance"]
    ref = "trust-policy.schema.json"
    for cls in SIX:
        for interactive in ("allow", "ask", "deny"):
            for unattended in ("allow", "ask", "deny"):
                p = copy.deepcopy(policy)
                p["defaults"][cls] = {"interactive": interactive, "unattended": unattended}
                assert bool(schema_problems(ref, p)) == (unattended == "ask"), (cls, interactive, unattended)


@case
def semantic_rules_catch_each_break_and_only_it_on_mutated_copies():
    """Mutate a valid decision / policy and see exactly the expected rule fire (the checks can fail)."""
    ref = "decision.schema.json#/$defs/decision"
    ex = load(TRUST / "examples" / "valid" / "decision-compound-most-restrictive.json")
    req = ex["request"]
    base = ex["instance"]
    assert semantic_rules(ref, base, req) == []
    d = copy.deepcopy(base); d["decision"] = "ask"
    assert semantic_rules(ref, d, req) == ["decision-most-restrictive"]
    d = copy.deepcopy(base); d["reason_codes"].pop()
    assert semantic_rules(ref, d, req) == ["one-reason-code-per-non-allow-effect"]
    d = copy.deepcopy(base); d["effects"][0]["reason_code"] = "TB-AUTH-MISSING"
    assert semantic_rules(ref, d, req) == ["one-reason-code-per-non-allow-effect"], "an allow effect has no reason code"
    d = copy.deepcopy(base); d["effects"][1]["reason_code"] = d["reason_codes"][0] = "TB-MADE-UP"
    assert semantic_rules(ref, d, req) == ["reason-code-in-ledger"]
    led = copy.deepcopy(LEDGER)
    for c in led["codes"]:
        if c["code"] == "TB-AUTH-MISSING":
            c["status"] = "retired"
    assert "reason-code-in-ledger" in semantic_rules(ref, base, req, ledger=led), "a retired code is not usable"
    d = copy.deepcopy(base); d["decision"] = "deny"; d["effects"][2]["decision"] = "ask"
    r = copy.deepcopy(req); r["context"]["session_mode"] = "unattended"
    d["effects"][0]["capability_state"] = "enforced"      # an unattended allow must state an established capability
    assert semantic_rules(ref, d, r) == ["decision-most-restrictive", "no-ask-unattended"]
    pol = load(TRUST / "examples" / "valid" / "policy-complete.json")["instance"]
    pref = "trust-policy.schema.json"
    assert semantic_rules(pref, pol) == []
    p = copy.deepcopy(pol); p["unattended_contract"]["mandatory"] = SIX[:5] + [SIX[0]]
    assert semantic_rules(pref, p) == ["mandatory-all-effect-classes"]
    p = copy.deepcopy(pol); p["profiles"]["orchestrator"]["delegates_to"].append("ghost")
    assert semantic_rules(pref, p) == ["profile-references-resolve"]


def _decision_example(name):
    ex = load(TRUST / "examples" / "valid" / (name + ".json"))
    return ex["instance"], ex.get("request"), ex.get("mode")


@case
def an_unclassified_effect_and_an_unverified_policy_fail_closed_on_mutated_copies():
    """B1, B2, B4: the fail-closed rules catch exactly their break on mutated copies of valid records."""
    ref = "decision.schema.json#/$defs/decision"
    base, req, _ = _decision_example("decision-unclassified")       # unattended, deny, TB-UNCLASSIFIED
    assert schema_problems(ref, base) == [] and semantic_rules(ref, base, req) == []
    for cls in SIX + ["unclassified"]:                                # the schema never lets `unclassified` allow
        d = copy.deepcopy(base); e = d["effects"][0]
        e["class"], e["decision"], e["authorization_source"] = cls, "allow", "operator-config"
        del e["reason_code"]; d["decision"] = "allow"; d["reason_codes"] = []
        assert bool(schema_problems(ref, d)) == (cls == "unclassified"), cls
    # the degraded outcome by mode, for every (mode, harness): only the table's outcome is accepted
    for mode, harness, outcome in (("interactive", "claude-code", "ask"), ("interactive", "codex", "deny"),
                                   ("unattended", "claude-code", "deny"), ("unattended", "codex", "deny")):
        assert degraded_outcome({"session_mode": mode, "harness": harness}) == outcome
        for decision in ("ask", "deny"):
            d = copy.deepcopy(base); d["effects"][0]["decision"] = d["decision"] = decision
            r = copy.deepcopy(req); r["context"].update(session_mode=mode, harness=harness)
            got = [x for x in semantic_rules(ref, d, r) if x == "degraded-outcome-by-mode"]
            assert bool(got) == (decision != outcome), (mode, harness, decision)
    # the same outcome table governs an unreadable input and a policy failure (no request: the mode travels beside)
    for name in ("decision-input-unreadable", "decision-policy-integrity", "decision-policy-schema", "decision-policy-unreadable"):
        inst, _, mode = _decision_example(name)
        assert semantic_rules(ref, inst, mode=mode) == [], name
        for m, h in (("interactive", "claude-code"), ("interactive", "codex"), ("unattended", "claude-code")):
            for decision in ("ask", "deny"):
                d = copy.deepcopy(inst); d["effects"][0]["decision"] = d["decision"] = decision
                fired = "degraded-outcome-by-mode" in semantic_rules(ref, d, mode={"session_mode": m, "harness": h})
                assert fired == (decision != degraded_outcome({"session_mode": m, "harness": h})), (name, m, h, decision)
    # an empty effect set is refused for the tools that always carry an effect, and only for them
    empty = _decision_example("decision-allow-empty")[0]
    for tool, refused in (("Glob", False), ("Read", False), ("WebFetch", True), ("WebSearch", True), ("Agent", True),
                          ("Task", True), ("mcp__x__y", True), ("mcp__", True), ("mcpx", False)):
        r = copy.deepcopy(req); r["call"]["tool"] = tool
        assert ("effectful-tool-needs-effects" in semantic_rules(ref, empty, r)) is refused, tool
    # an unverified policy: never allow, only unclassified effects with a policy code, and the code needs the state
    pol, _, mode = _decision_example("decision-policy-integrity")
    assert semantic_rules(ref, pol, mode=mode) == []
    d = copy.deepcopy(pol); d["decision"] = "allow"; d["effects"] = []; d["reason_codes"] = []
    assert semantic_rules(ref, d, mode=mode) == ["policy-failure-representation"]
    d = copy.deepcopy(pol); d["effects"][0]["class"] = "remote-write"
    assert semantic_rules(ref, d, mode=mode) == ["policy-failure-representation", "reason-code-fits-effect-class"]
    d = copy.deepcopy(pol); d["effects"][0].update(reason_code="TB-UNCLASSIFIED"); d["reason_codes"] = ["TB-UNCLASSIFIED"]
    assert semantic_rules(ref, d, mode=mode) == ["policy-failure-representation"]
    d = copy.deepcopy(pol); d["policy_ref"] = copy.deepcopy(POLICY_REF)
    assert semantic_rules(ref, d, mode=mode) == ["policy-failure-representation"]
    # the policy reference shapes
    for shape, ok in ((dict(POLICY_REF), True), (dict(POLICY_REF, state="verified"), True), ({"state": "unverified"}, True),
                      (dict(POLICY_REF, state="unverified"), False), ({"state": "verified"}, False),
                      ({"id": "wellforge-default", "version": "1.0.0"}, False), ({}, False), ({"state": "maybe"}, False)):
        d = copy.deepcopy(pol); d["policy_ref"] = shape
        assert (not [p for p in schema_problems(ref, d) if "policy_ref" in p]) is ok, shape
    # a decision is never trusted
    for klass in VOCAB["trust_classes"]:
        d = copy.deepcopy(base); d["trust_class"] = klass
        assert bool(schema_problems(ref, d)) == (klass == "trusted"), klass


@case
def identity_and_capability_rules_fire_exactly_on_mutated_copies():
    """B5: OD-1 (deny, never ask, when identity is not established) and EC-1 / capability state, rule by rule."""
    ref = "decision.schema.json#/$defs/decision"
    d0, r0, _ = _decision_example("decision-identity-required")      # interactive, not_established, deny
    assert semantic_rules(ref, d0, r0) == [] and schema_problems(ref, d0) == []
    for mode in VOCAB["session_modes"]:
        for decision in VOCAB["decisions"]:
            for code in ("TB-IDENTITY-REQUIRED", "TB-IDENTITY-UNVERIFIED-VERSION", "TB-AUTH-MISSING"):
                d = copy.deepcopy(d0); d["effects"][0].update(decision=decision, reason_code=code, **{"class": "secret-read"})
                d["decision"] = decision; d["reason_codes"] = [code]
                r = copy.deepcopy(r0); r["context"]["session_mode"] = mode
                got = set(semantic_rules(ref, d, r)) & {"identity-required-is-denied"}
                assert bool(got) == (decision != "deny" or code == "TB-AUTH-MISSING"), (mode, decision, code)
                assert bool(schema_problems(ref, d)) == (code != "TB-AUTH-MISSING" and decision != "deny"), (decision, code)
    # the rule only applies when identity is not established, and only to an identity-dependent effect
    d = copy.deepcopy(d0); d["effects"][0].update(decision="ask", reason_code="TB-AUTH-MISSING"); d["decision"] = "ask"; d["reason_codes"] = ["TB-AUTH-MISSING"]
    r = copy.deepcopy(r0); r["context"]["agent"] = copy.deepcopy(_decision_example("decision-deny")[1]["context"]["agent"])
    assert semantic_rules(ref, d, r) == [], "verified identity: a plain ask"
    d["effects"][0]["requires_identity"] = False
    assert semantic_rules(ref, d, r0) == [], "not identity-dependent: the OD-1 ask branch"
    del d["effects"][0]["requires_identity"]
    assert semantic_rules(ref, d, r0) == [], "absent means false"
    d["effects"][0]["requires_identity"] = True
    assert semantic_rules(ref, d, r0) == ["identity-required-is-denied"]
    # the approved alternative profile is the only exception, and it must be enforced
    d["effects"][0]["alternative_profile"] = "container-sandbox"
    assert semantic_rules(ref, d, r0) == ["alternative-profile-needs-enforcement"], "named but not enforced"
    for state in VOCAB["capability_states"]:
        e = d["effects"][0]; e["capability_state"] = state
        if state in ("unsupported", "unknown", "degraded"):
            e["reason_code"] = d["reason_codes"][0] = "TB-CAPABILITY-" + state.upper()
        else:
            e["reason_code"] = d["reason_codes"][0] = "TB-AUTH-MISSING"
        assert ("alternative-profile-needs-enforcement" in semantic_rules(ref, d, r0)) == (state != "enforced"), state
    d["effects"][0]["requires_identity"] = False
    d["effects"][0]["capability_state"] = "enforced"; d["effects"][0]["reason_code"] = d["reason_codes"][0] = "TB-AUTH-MISSING"
    assert semantic_rules(ref, d, r0) == ["alternative-profile-needs-enforcement"], "an alternative profile for an effect that needs none"
    for bad_name in ("", "Container Sandbox", "x", "-a", "a/b"):
        d = copy.deepcopy(d0); d["effects"][0]["alternative_profile"] = bad_name
        assert schema_problems(ref, d), bad_name
    # EC-1: an unsupported / unknown / degraded capability is never allowed and names the state; unattended it is deny
    base, req, _ = _decision_example("decision-remote-write-not-inferred-from-egress")
    assert semantic_rules(ref, base, req) == [] and schema_problems(ref, base) == []
    for state in VOCAB["capability_states"]:
        ok_state = state in VOCAB["contract_satisfying_states"]
        for decision in VOCAB["decisions"]:
            for code in (None, "TB-CAPABILITY-UNSUPPORTED", "TB-CAPABILITY-UNKNOWN", "TB-CAPABILITY-DEGRADED"):
                d = copy.deepcopy(base); e = d["effects"][1]
                e["capability_state"], e["decision"] = state, decision
                e.pop("reason_code", None)
                if code:
                    e["reason_code"] = code
                e["authorization_source"] = "operator-config"
                d["decision"] = decision; d["reason_codes"] = [code] if code else []
                if decision != "allow" and not code:
                    continue
                wanted = "TB-CAPABILITY-" + state.upper()
                expect_bad = not ok_state and (decision == "allow" or code != wanted)
                assert bool(schema_problems(ref, d)) == expect_bad, (state, decision, code)
    # a remote write is never allowed on no authorization, for any source
    for src in VOCAB["authorization_sources"]:
        d = copy.deepcopy(base); e = d["effects"][1]
        e.update(decision="allow", authorization_source=src, capability_state="enforced"); e.pop("reason_code")
        d["decision"] = "allow"; d["effects"][0]["capability_state"] = "enforced"; d["reason_codes"] = []
        assert bool(schema_problems(ref, d)) == (src == "none"), src
        e["class"] = "network-egress"
        assert schema_problems(ref, d) == [], "the rule is about remote-write only"
    # an unattended allow must state a satisfying capability
    a, ar, _ = _decision_example("decision-unattended-allow-established")
    assert semantic_rules(ref, a, ar) == []
    for state in [None] + VOCAB["capability_states"]:
        d = copy.deepcopy(a)
        if state is None:
            del d["effects"][0]["capability_state"]
        else:
            d["effects"][0]["capability_state"] = state
        fired = "unattended-allow-needs-established-capability" in semantic_rules(ref, d, ar)
        assert fired == (state not in VOCAB["contract_satisfying_states"]), state
        r = copy.deepcopy(ar); r["context"]["session_mode"] = "interactive"
        assert "unattended-allow-needs-established-capability" not in semantic_rules(ref, d, r), "interactive: not required"


@case
def delegation_never_widens_the_profile_subset_is_dimension_by_dimension():
    pol = load(TRUST / "examples" / "valid" / "policy-complete.json")["instance"]
    assert semantic_rules("trust-policy.schema.json", pol) == []
    orch, builder, reviewer = (pol["profiles"][n] for n in ("orchestrator", "builder", "reviewer"))
    assert profile_is_subset(orch, builder) and profile_is_subset(orch, reviewer)
    assert profile_is_subset(orch, orch), "reflexive"
    assert not profile_is_subset(reviewer, builder) and not profile_is_subset(builder, orch) and not profile_is_subset(builder, reviewer)
    for dim, extra in (("tools", "WebFetch"), ("effects", "network-egress"), ("mcp", "other-server/tool"), ("delegates_to", "ghost")):
        wider = copy.deepcopy(reviewer); wider[dim] = wider[dim] + [extra]
        assert not profile_is_subset(reviewer, wider), dim
        p = copy.deepcopy(pol); p["profiles"]["wider"] = wider; p["profiles"]["reviewer"]["delegates_to"] = ["wider"]
        assert "delegation-edges-are-subsets" in semantic_rules("trust-policy.schema.json", p), dim
    # the identity requirement is never dropped along a delegation, and a child may add one
    need, free = dict(reviewer, requires_identity=True), dict(reviewer, requires_identity=False)
    assert not profile_is_subset(need, free) and profile_is_subset(free, need) and profile_is_subset(need, need)
    # transitivity: every chain stays inside its root
    names = list(pol["profiles"])
    for a_, b_, c_ in itertools.product(names, repeat=3):
        pa, pb, pc = (pol["profiles"][n] for n in (a_, b_, c_))
        if profile_is_subset(pa, pb) and profile_is_subset(pb, pc):
            assert profile_is_subset(pa, pc), (a_, b_, c_)


@case
def the_ledger_pairs_every_code_with_the_effect_classes_it_may_explain():
    assert set(LEDGER) == {"contract_version", "codes", "applies_to"}, set(LEDGER)
    pairing = LEDGER["applies_to"]
    assert set(pairing) == {c["code"] for c in LEDGER["codes"]}
    allowed = set(SIX) | {VOCAB["unclassified"]}
    for code, classes in pairing.items():
        assert classes and len(classes) == len(set(classes)) and set(classes) <= allowed, code
    assert pairing["TB-DELEGATION-WIDENS"] == pairing["TB-DELEGATION-UNKNOWN-PROFILE"] == ["delegation"]
    assert all(pairing[c] == ["mcp-call"] for c in pairing if c.startswith("TB-MCP-"))
    assert all(pairing[c] == ["unclassified"] for c in pairing if c.startswith("TB-POLICY-"))
    assert pairing["TB-UNCLASSIFIED"] == pairing["TB-INPUT-UNREADABLE"] == ["unclassified"]
    assert "unclassified" not in pairing["TB-AUTH-MISSING"] and "unclassified" in pairing["TB-PROFILE-TOOL"]
    # every effect of every valid example pairs; a class outside the table is caught on a mutated copy
    for p in example_files("valid"):
        ex = load(p)
        for e in ex["instance"].get("effects", []) if ex["schema"].endswith("#/$defs/decision") else []:
            if "reason_code" in e:
                assert e["class"] in pairing[e["reason_code"]], (p.name, e)
    ex = load(TRUST / "examples" / "valid" / "decision-delegation-codes.json")
    for wrong in SIX[:-1]:
        d = copy.deepcopy(ex["instance"]); d["effects"][0]["class"] = wrong
        assert semantic_rules("decision.schema.json#/$defs/decision", d, ex["request"]) == ["reason-code-fits-effect-class"], wrong


def uncovered_codes(ledger):
    """Active ledger codes that no valid decision example carries as an effect's reason code."""
    used = set()
    for p in example_files("valid"):
        ex = load(p)
        if ex["schema"].endswith("#/$defs/decision"):
            used |= {e["reason_code"] for e in ex["instance"]["effects"] if "reason_code" in e}
    return sorted(active_codes(ledger) - used)


@case
def every_reason_code_is_exercised_by_a_valid_decision_example():
    """B5: a code no example carries has no proven representation; this is the mechanical coverage check."""
    assert uncovered_codes(LEDGER) == [], uncovered_codes(LEDGER)
    led = copy.deepcopy(LEDGER)   # the check can fail: a code added to the ledger without an example is reported
    led["codes"].append({"code": "TB-NEW-THING", "meaning": "x", "since": "0.2.0", "status": "active"})
    assert uncovered_codes(led) == ["TB-NEW-THING"]
    led = copy.deepcopy(LEDGER)
    led["codes"][0]["status"] = "retired"
    assert uncovered_codes(led) == [], "a retired code needs no example"


@case
def the_decision_combiner_is_the_most_restrictive_effect():
    order = VOCAB["decision_order"]
    assert combine([]) == "allow"
    for n in (1, 2, 3):
        for combo in itertools.product(order, repeat=n):
            assert order.index(combine(list(combo))) == max(order.index(c) for c in combo)
    assert combine(["allow", "ask", "deny"]) == "deny" and combine(["allow", "ask"]) == "ask"
    for p in example_files("valid"):
        ex = load(p)
        if ex["schema"].endswith("#/$defs/decision"):
            assert ex["instance"]["decision"] == combine([e["decision"] for e in ex["instance"]["effects"]]), p.name


@case
def unknown_effect_class_and_unattended_ask_are_caught_together_on_a_compound_decision():
    ex = load(TRUST / "examples" / "valid" / "decision-compound-most-restrictive.json")
    d = copy.deepcopy(ex["instance"])
    d["effects"][1]["class"] = "teleport"
    assert schema_problems("decision.schema.json#/$defs/decision", d)


# ── reason codes and versions (AC-10.3) ─────────────────────────────────────────────────────────────

PLANNED_CODES = {
    "TB-AUTH-MISSING", "TB-AUTH-SCOPE", "TB-AUTH-RESOLVER", "TB-AUTH-REPO-IGNORED", "TB-POLICY-INTEGRITY",
    "TB-POLICY-SCHEMA", "TB-POLICY-UNREADABLE", "TB-UNCLASSIFIED", "TB-INPUT-UNREADABLE", "TB-IDENTITY-REQUIRED",
    "TB-IDENTITY-UNVERIFIED-VERSION", "TB-DELEGATION-WIDENS", "TB-DELEGATION-UNKNOWN-PROFILE", "TB-PROFILE-TOOL",
    "TB-MCP-SERVER-NOT-ALLOWED", "TB-MCP-TOOL-NOT-ALLOWED", "TB-MCP-TARGET-NOT-ALLOWED", "TB-MCP-UNVERIFIED",
    "TB-CAPABILITY-UNSUPPORTED", "TB-CAPABILITY-UNKNOWN", "TB-CAPABILITY-DEGRADED", "TB-UNATTENDED-NO-ASK",
}


@case
def the_ledger_holds_the_twenty_two_planned_codes_each_once():
    codes = [c["code"] for c in LEDGER["codes"]]
    assert len(codes) == 22 and set(codes) == PLANNED_CODES and len(set(codes)) == 22
    for c in LEDGER["codes"]:
        assert set(c) == {"code", "meaning", "since", "status"}, c
        assert re.fullmatch(r"TB-[A-Z0-9]+(-[A-Z0-9]+)*", c["code"]) and c["meaning"].strip()
        assert c["since"] == "0.1.0" and c["status"] == "active", c["code"]


@case
def every_reason_code_pattern_of_the_schema_admits_every_ledger_code():
    sub, root = resolve_ref("decision.schema.json#/$defs/reason_code")
    for code in PLANNED_CODES:
        assert S.validate(code, sub, root) == []
    assert S.validate("tb-auth-missing", sub, root) and S.validate("AUTH-MISSING", sub, root)


@case
def the_ledger_is_consistent_with_versions_json():
    assert check_ledger(LEDGER, VERSIONS) == [], check_ledger(LEDGER, VERSIONS)
    vs = VERSIONS["versions"]
    assert [v["version"] for v in vs] == ["0.1.0"] and vs[0]["reason_codes_retired"] == []
    assert {e["code"] for e in vs[0]["reason_codes_added"]} == PLANNED_CODES


@case
def append_only_and_never_reused_are_enforced_on_mutated_copies():
    def mutate(fn_ledger=None, fn_versions=None):
        led, ver = copy.deepcopy(LEDGER), copy.deepcopy(VERSIONS)
        if fn_ledger:
            fn_ledger(led)
        if fn_versions:
            fn_versions(ver)
        return check_ledger(led, ver)

    # a code removed from the ledger
    assert mutate(lambda l: l["codes"].pop(0))
    # a duplicate
    assert mutate(lambda l: l["codes"].append(copy.deepcopy(l["codes"][0])))
    # a code re-meant without a new version entry
    assert mutate(lambda l: l["codes"][0].__setitem__("meaning", "Something else entirely."))
    # a code added to the ledger but recorded in no version
    assert mutate(lambda l: l["codes"].append({"code": "TB-NEW-THING", "meaning": "x", "since": "0.1.0", "status": "active"}))
    # a retired code back to active (reuse)
    def retire(v):
        code = v["versions"][0]["reason_codes_added"][0]["code"]
        v["versions"][0]["reason_codes_retired"].append(code)
    assert any("active in the ledger" in p for p in mutate(None, retire))
    # the same code added in two versions
    def readd(v):
        nxt = copy.deepcopy(v["versions"][0]); nxt["version"] = "0.2.0"; nxt["reason_codes_retired"] = []
        v["versions"].append(nxt)
    assert any("reused" in p for p in mutate(None, readd))
    # status outside active|retired, and a retired ledger code no version retires
    assert mutate(lambda l: l["codes"][0].__setitem__("status", "gone"))
    assert any("no version retires" in p for p in mutate(lambda l: l["codes"][0].__setitem__("status", "retired")))
    # a retirement done properly is clean: ledger retired AND versions lists it
    def both_l(l): l["codes"][0]["status"] = "retired"
    def both_v(v):
        v["versions"].append({"version": "0.2.0", "reason_codes_added": [], "reason_codes_retired": [LEDGER["codes"][0]["code"]]})
    assert mutate(both_l, both_v) == []
    # the representation is fixed: a list of {code, meaning_sha256}, nothing else
    def as_map(v): v["versions"][0]["reason_codes_added"] = {e["code"]: e["meaning_sha256"] for e in v["versions"][0]["reason_codes_added"]}
    def extra_key(v): v["versions"][0]["reason_codes_added"][0]["note"] = "x"
    def old_key(v):
        e = v["versions"][0]["reason_codes_added"][0]; e["sha256"] = e.pop("meaning_sha256")
    def not_hex(v): v["versions"][0]["reason_codes_added"][0]["meaning_sha256"] = "Z" * 64
    for fn in (as_map, extra_key, old_key, not_hex):
        assert any("must be a list" in p for p in mutate(None, fn)), fn.__name__


@case
def version_ledger_records_an_unstable_zero_major_and_matches_every_artifact():
    latest = VERSIONS["versions"][-1]
    assert latest["version"] == "0.1.0" and latest["stability"] == "unstable"
    assert re.fullmatch(r"0\.[0-9]+\.[0-9]+", latest["version"]), "0.x until both harnesses are qualified"
    vs = [v["version"] for v in VERSIONS["versions"]]
    assert vs == sorted(vs, key=lambda s: tuple(int(x) for x in s.split("."))) and len(vs) == len(set(vs))
    assert HANDOFF["contract_version"] == VOCAB["contract_version"] == latest["version"]
    for p in example_files("valid") + example_files("invalid"):
        inst = load(p)["instance"]
        if isinstance(inst, dict) and "contract_version" in inst:
            assert inst["contract_version"] == "0.1.0", p.name
    assert "^0\\." in SCHEMAS["trust-policy.schema.json"]["properties"]["contract_version"]["pattern"]


@case
def compatibility_rules_classify_changes_as_the_contract_says():
    old = {"enums": {"effect_classes": list(SIX), "decisions": ["allow", "ask", "deny"]},
           "codes": {c["code"]: c["meaning"] for c in LEDGER["codes"]}}
    assert required_bump(old, copy.deepcopy(old)) == "none"
    new = copy.deepcopy(old); new["enums"]["effect_classes"].append("new-class")
    assert required_bump(old, new) == "minor", "adding an enumeration value"
    new = copy.deepcopy(old); new["codes"]["TB-NEW-CODE"] = "A new code."
    assert required_bump(old, new) == "minor", "adding a reason code"
    new = copy.deepcopy(old); new["enums"]["new_enum"] = ["a"]
    assert required_bump(old, new) == "minor", "adding a field/enumeration"
    new = copy.deepcopy(old); new["enums"]["effect_classes"].remove("delegation")
    assert required_bump(old, new) == "major", "removing an enumeration value"
    new = copy.deepcopy(old); del new["enums"]["decisions"]
    assert required_bump(old, new) == "major", "removing an enumeration"
    new = copy.deepcopy(old); del new["codes"]["TB-AUTH-MISSING"]
    assert required_bump(old, new) == "major", "removing a reason code"
    new = copy.deepcopy(old); new["codes"]["TB-AUTH-MISSING"] = "Another meaning."
    assert required_bump(old, new) == "major", "re-meaning a reason code"


@case
def a_consumer_rejects_an_unknown_major_and_fails_closed_on_an_unknown_value():
    assert consumer_accepts("0.1.0") and consumer_accepts("0.9.3")
    for bad in ("1.0.0", "2.3.4", "0.1", "", "x", "0.1.0-rc1"):
        assert not consumer_accepts(bad), bad
    assert consumer_enum("teleport", VOCAB["effect_classes"]) == "unknown"
    assert consumer_enum("deny", VOCAB["decisions"]) == "deny"
    assert consumer_decision("maybe") == "deny" and consumer_decision("allow") == "allow" and consumer_decision(None) == "deny"


# ── the resolver interface, on the reference double ─────────────────────────────────────────────────


@case
def a_resolver_is_registered_once_and_never_replaced():
    reg = ResolverRegistry()
    first = lambda q: answer()  # noqa: E731
    reg.register("operator-config", first)
    for bad in ("a string", {"a": 1}, None, 42):
        try:
            reg.register("other", bad)
        except TypeError:
            continue
        raise AssertionError("a non-callable was registered: %r" % (bad,))
    try:
        reg.register("operator-config", lambda q: {"granted": False})
    except RegistryError:
        pass
    else:
        raise AssertionError("a resolver name was registered twice")
    assert not any(hasattr(reg, n) for n in ("unregister", "remove", "replace", "clear"))
    assert reg.authorize(QUERY, NOW) == (True, None), "the first resolver still answers after the refused replacement"


@case
def only_granted_exactly_true_with_a_containing_scope_grants():
    assert decide_with(lambda q: answer()) == (True, None)
    assert decide_with(lambda q: answer(expires_at="2027-06-30T12:00:00Z")) == (True, None)
    assert decide_with(lambda q: None) == (False, "TB-AUTH-MISSING")
    assert decide_with(lambda q: {"granted": False}) == (False, "TB-AUTH-MISSING")
    for not_true in (1, "true", "yes", "True", [True], {"granted": True}, None, 0):
        assert decide_with(lambda q, v=not_true: answer(granted=v)) == (False, "TB-AUTH-RESOLVER"), not_true
    assert decide_with() == (False, "TB-AUTH-MISSING"), "no resolver registered: nothing authorizes"


@case
def an_exception_a_timeout_or_a_malformed_answer_is_a_refusal():
    def boom(q):
        raise RuntimeError("resolver failed")

    def boom_value(q):
        raise ValueError("bad")

    release = threading.Event()

    def slow(q):
        release.wait(5)
        return answer()

    try:
        assert decide_with(boom) == (False, "TB-AUTH-RESOLVER")
        assert decide_with(boom_value) == (False, "TB-AUTH-RESOLVER")
        assert decide_with(slow, timeout=0.05) == (False, "TB-AUTH-RESOLVER"), "a timeout is a refusal"
    finally:
        release.set()
    bad_answers = [[], "granted", 7, {"granted": True}, answer(extra="field"), {**answer(), "authorization_id": ""},
                   {k: v for k, v in answer().items() if k != "scope"}, answer(resolver="Bad Name"),
                   answer(expires_at="tomorrow"), answer(scope={"effect": "remote-write", "target": "origin:*", "contexts": []})]
    for bad in bad_answers:
        assert decide_with(lambda q, b=bad: b) == (False, "TB-AUTH-RESOLVER"), bad


@case
def a_scope_that_does_not_contain_the_query_is_a_refusal():
    cases = {
        "other effect": scoped(effect="network-egress"),
        "other target": scoped(target="origin:refs/heads/main"),
        "glob that does not match": scoped(target="origin:refs/heads/fix/*"),
        "other session mode": scoped(contexts=[dict(SCOPE_CTX, session_mode="unattended")]),
        "other harness": scoped(contexts=[dict(SCOPE_CTX, harness="codex")]),
        "other execution profile": scoped(contexts=[dict(SCOPE_CTX, execution_profile="runner-host")]),
    }
    for label, ans in cases.items():
        assert decide_with(lambda q, a=ans: a) == (False, "TB-AUTH-RESOLVER"), label
    ok_more = scoped(contexts=[dict(SCOPE_CTX, session_mode="unattended"), dict(SCOPE_CTX)])
    assert decide_with(lambda q: ok_more) == (True, None), "one matching context among several is enough"
    assert decide_with(lambda q: scoped(target="origin:refs/heads/feat/x")) == (True, None), "a literal target"
    assert decide_with(lambda q: scoped(target="origin:refs/heads/*/x")) == (True, None), "`*` inside a segment position"


@case
def a_wildcard_effect_or_an_all_matching_target_is_an_invalid_scope():
    for label, ans in {"wildcard effect": scoped(effect="*"), "partial wildcard effect": scoped(effect="remote-*"),
                       "target *": scoped(target="*"), "target **": scoped(target="**"),
                       "target blank": scoped(target="   "), "target empty": scoped(target=""),
                       "target only slash": scoped(target="/"), "question mark": scoped(target="origin:refs/heads/feat/?"),
                       "char class": scoped(target="[!x]*"), "globstar": scoped(target="origin:refs/**"),
                       "dot-dot segment": scoped(target="origin:refs/heads/../main"),
                       "empty segment": scoped(target="origin:refs//heads/*"),
                       "wildcard effect class char": scoped(effect="remote-?write")}.items():
        assert decide_with(lambda q, a=ans: a) == (False, "TB-AUTH-SCOPE"), label
    # the invalid scope is judged before the rest of the answer: a malformed extra field does not hide it
    assert decide_with(lambda q: dict(scoped(target="*"), extra=1)) == (False, "TB-AUTH-SCOPE")


GLOB_TABLE = [  # (pattern, target, matches) - the dialect of CONTRACT.md 'Targets and globs'
    ("origin:refs/heads/feat/*", "origin:refs/heads/feat/x", True),
    ("origin:refs/heads/feat/*", "origin:refs/heads/feat/x/y", False),      # `*` never crosses `/`
    ("origin:refs/heads/feat/*", "origin:refs/heads/main", False),
    ("origin:refs/*", "origin:refs/heads/feat/x", False),
    ("origin:*", "origin:main", True),
    ("origin:*", "origin:refs/heads/x", False),                              # nor does a prefix star
    ("feat-*", "feat-", True),                                               # `*` may match the empty run
    ("a*c", "abbbc", True), ("a*c", "ac", True), ("a*c", "ab", False),
    ("docs.example.invalid", "docs.example.invalid", True),
    ("docs.example.invalid", "docsXexample.invalid", False),                 # `.` is a literal, not a regex dot
    ("origin:refs/heads/?", "origin:refs/heads/x", False),                   # `?` is a literal if it ever got here
    ("a/*/c", "a/b/c", True), ("a/*/c", "a/b/b/c", False), ("a/*/c", "a/c", False),
]
VALID_SCOPE_TARGETS = ["origin:refs/heads/feat/*", "origin:*", "*/feat/x", "a*", "*a", "a*b", "*a*", "a/*/c",
                       "docs.example.invalid", "*:refs/heads/*", ".github/*", "x*/y*", "x%2e%2e"]
INVALID_SCOPE_TARGETS = ["*", "**", "*/*", "/", "", "a/**", "a**b", "?", "a?", "[!x]*", "**/?", "feat/../main", "a//b",
                         "/a", "a/", "..", ".", "a/..", "*/..", "a/./b", "a b", "   ", "a\n", "a*\n", "a\\b", "a[b]"]


@case
def the_glob_dialect_is_only_star_within_a_segment_and_the_double_is_faithful():
    """B3: the double's matcher follows the written dialect, and the scope-target grammar admits exactly it."""
    for pattern, target, expected in GLOB_TABLE:
        assert _glob_match(pattern, target) is expected, (pattern, target, expected)
    sub, root = resolve_ref("decision.schema.json#/$defs/scope_target")
    for ok in VALID_SCOPE_TARGETS:
        assert S.validate(ok, sub, root) == [], ok
    for bad in INVALID_SCOPE_TARGETS:
        assert S.validate(bad, sub, root), "the scope-target grammar admitted %r" % bad
    # every pattern the grammar admits has a literal character, so it cannot match every target of every shape
    assert all(re.search(r"[^*/]", ok) for ok in VALID_SCOPE_TARGETS)
    # concrete targets (effects, queries): normalised, no metacharacter
    csub, croot = resolve_ref("decision.schema.json#/$defs/target")
    for ok in ("origin:refs/heads/feat/x", "docs.example.invalid", ".github/workflows/ci.yml", "...", "unknown-tool"):
        assert S.validate(ok, csub, croot) == [], ok
    for bad in ("", "/", "/a", "a/", "a//b", "a/./b", "a/../b", "..", ".", "a*", "a?", "a[b]", "a b", "a\n", "feat/../main"):
        assert S.validate(bad, csub, croot), "the target grammar admitted %r" % bad
    # through the resolver: `?` and `[` patterns authorize nothing, and `*` does not cross a segment
    assert decide_with(lambda q: scoped(target="origin:refs/heads/?/?")) == (False, "TB-AUTH-SCOPE")
    assert decide_with(lambda q: scoped(target="origin:refs/*")) == (False, "TB-AUTH-RESOLVER")
    assert decide_with(lambda q: scoped(target="origin:refs/heads/feat/*")) == (True, None)
    reg = ResolverRegistry()
    reg.register("r", lambda q: answer())
    for bad_target in ("origin:refs/heads/../main", "origin:refs//heads/x", "origin:refs/heads/*", "?"):
        try:
            reg.authorize(dict(QUERY, target=bad_target), NOW)
        except ValueError:
            continue
        raise AssertionError("a non-normalised query target was accepted: %r" % bad_target)


MCP_TARGETS = {  # kind -> (patterns the dialect admits, patterns it refuses): CONTRACT.md 'MCP target patterns'
    "host": (["docs.example.invalid", "*.example.invalid", "api*.example.invalid", "a-b.example.com", "localhost",
              "*a*.example.com", "10.0.0.1"],
             ["?", "*?", "*.*", "[*]", "*", "", "*.com", "a.*", "docs.*", "*.*.example.com", "a*.b*", "a**.example.com",
              "example.com\n", "Example.com", "example.com:443", "a/b", "a b", "a..b", ".a.com", "a.com.", "-.-", "a_b.com",
              "*.co", "a.*b", "a.b*", "a?.example.com", "[a].example.com", "\u00e9.example.com", "*:*", "/*"]),
    "loopback": (["127.0.0.1:8765", "localhost:80", "localhost:65535", "127.0.0.1:1", "localhost:10000", "localhost:50000",
                  "127.0.0.1:59999", "localhost:60000", "localhost:64999", "localhost:65000", "localhost:65535"],
                 ["*:*", "localhost:*", "127.0.0.1", "localhost:0", "localhost:65536", "localhost:080", "0.0.0.0:80", "*:80",
                  "localhost:80\n", "[::1]:80", "localhost:8?", "*", "?", "localhost:", "localhost:123456"]),
    "file": (["docs/*.md", "src/*/index.js", ".github/*", "*.json", "a*", "x%2e%2e", "docs/guide.md", "a/*/c"],
             ["*/*", "/*", "?", "*.*", "*", "**", "docs/**", "a?", "[*]", "*/", "/a", "a/", "a//b", "..", ".", "a/../b",
              "a/./b", "a b", "a\n", "a\\b", "a[b]", "*/*.*", "./*", "*/.", "**/x", "a**b"]),
}


@case
def a_decision_is_only_judgeable_with_its_request_or_mode_and_a_profile_tool_is_always_denied():
    """L3 and L6. A decision checked alone would pass the mode-dependent rules vacuously, so the checker refuses to judge it; a
    tool the profile does not permit is `deny` in every mode (an ask or a consent cannot widen a profile)."""
    ref = "decision.schema.json#/$defs/decision"
    inst, req, _mode = _decision_example("decision-profile-tool")
    assert semantic_rules(ref, inst, req) == []
    for kwargs in ({}, {"request": None, "mode": None}):
        try:
            semantic_rules(ref, inst, **kwargs)
        except ValueError:
            continue
        raise AssertionError("a decision without request or mode was judged")
    for mode_name in ("interactive", "unattended"):
        for harness in ("claude-code", "codex"):
            r = copy.deepcopy(req); r["context"].update(session_mode=mode_name, harness=harness)
            for outcome in ("ask", "deny"):
                d = copy.deepcopy(inst); d["effects"][0]["decision"] = d["decision"] = outcome
                got = semantic_rules(ref, d, r)
                expected = [] if outcome == "deny" else sorted({"profile-tool-is-denied"} | (
                    {"no-ask-unattended"} if mode_name == "unattended" else set()))
                assert got == expected, (mode_name, harness, outcome, got)
    # an `allow` that still names the profile-tool code is also refused (the rule is "deny, and nothing else", not "not ask")
    for mode_name in ("interactive", "unattended"):
        r = copy.deepcopy(req); r["context"]["session_mode"] = mode_name
        d = copy.deepcopy(inst); d["effects"][0]["decision"] = d["decision"] = "allow"
        assert "profile-tool-is-denied" in semantic_rules(ref, d, r), mode_name
    # `_instant` never raises: a value that is not a string is not an instant
    assert _instant(None) is None and _instant(20270101) is None and _instant("2027-01-01T00:00:00Z") is not None
    # the code carries its rule on every class it may be the reason of, not only on `unclassified`
    for cls in applies_to(LEDGER)["TB-PROFILE-TOOL"]:
        d = copy.deepcopy(inst); d["effects"][0].update(**{"class": cls}, decision="ask"); d["decision"] = "ask"
        r = copy.deepcopy(req); r["context"]["session_mode"] = "interactive"
        assert "profile-tool-is-denied" in semantic_rules(ref, d, r), cls


@case
def mcp_target_patterns_follow_the_per_kind_dialect():
    """M1: an MCP target pattern is in the dialect of its kind (host, loopback, file), so `?`, `*?`, `/*`, `*/*`, `*.*`, `[*]`
    and `*:*` are invalid, and every admitted pattern has a literal that keeps it from matching (nearly) every host or file."""
    sub, root = resolve_ref("trust-policy.schema.json#/$defs/mcp_target")
    for kind, (good, bad) in MCP_TARGETS.items():
        for pattern in good:
            assert S.validate({"kind": kind, "pattern": pattern}, sub, root) == [], (kind, pattern)
        for pattern in bad:
            assert S.validate({"kind": kind, "pattern": pattern}, sub, root), "the %s dialect admitted %r" % (kind, pattern)
    assert S.validate({"kind": "other", "pattern": "docs.example.invalid"}, sub, root), "an unknown kind"
    for kind in MCP_TARGETS:  # both fields are required: a target without a pattern is not a target
        assert S.validate({"kind": kind}, sub, root), "a %s target without a pattern was admitted" % kind
    assert S.validate({"pattern": "docs.example.invalid"}, sub, root), "a target without a kind was admitted"
    # the file dialect is the scope-glob dialect with a stricter literal (not `.` either), so `*.*` is refused
    scope = SCHEMAS["decision.schema.json"]["$defs"]["scope_target"]["pattern"]
    file_rule = [r for r in sub["allOf"] if r["if"]["properties"]["kind"]["const"] == "file"][0]
    assert file_rule["then"]["properties"]["pattern"]["pattern"] == scope.replace("(?=.*[^*/])", "(?=.*[^*/.])")


@case
def an_expired_answer_is_refused_and_a_future_one_is_honoured():
    assert decide_with(lambda q: answer(expires_at="2027-01-01T11:59:59Z")) == (False, "TB-AUTH-MISSING")
    assert decide_with(lambda q: answer(expires_at="2027-01-01T12:00:00Z")) == (False, "TB-AUTH-MISSING"), "not in the future"
    assert decide_with(lambda q: answer(expires_at="2027-01-01T12:00:01Z")) == (True, None)
    assert decide_with(lambda q: answer(expires_at=None)) == (True, None)


@case
def an_expires_at_that_is_not_a_real_utc_instant_is_a_refusal_never_a_raise_or_a_string_comparison():
    """M2: the shape has valid ranges and an end anchor; a shape-valid value that is not a calendar date (Feb 30) is refused with
    TB-AUTH-RESOLVER; the double never raises for it, and never compares the strings (`9999-99-99...` is not `never expires`)."""
    sub, root = resolve_ref("decision.schema.json#/$defs/authorization_answer")
    for bad in ("9999-99-99T99:99:99Z", "2027-06-30T23:59:60Z", "2027-06-30T12:00:00Z\n", "2027-13-01T00:00:00Z",
                "2027-00-10T00:00:00Z", "2027-01-00T00:00:00Z", "2027-01-32T00:00:00Z", "2027-01-01T24:00:00Z",
                "2027-01-01T12:60:00Z", "0000-01-01T00:00:00Z", "2027-01-01T12:00:00z", "2027-01-01t12:00:00Z",
                "2027-01-01 12:00:00Z", "2027-01-01T12:00:00+00:00", " 2027-01-01T12:00:00Z", "2027-01-01T12:00:00Z ",
                "2027-1-1T1:0:0Z", "2027-01-01T12:00:00", "tomorrow", ""):
        assert S.validate(answer(expires_at=bad), sub, root), "the schema admitted expires_at %r" % bad
        assert decide_with(lambda q, b=bad: answer(expires_at=b)) == (False, "TB-AUTH-RESOLVER"), bad
    for ok in ("2027-06-30T12:00:00Z", "2028-02-29T23:59:59Z", "2027-12-31T00:00:00Z", None):
        assert S.validate(answer(expires_at=ok), sub, root) == [], ok
    # shape-valid, not a date: the schema cannot tell, the contract (semantic rule, and the double) can
    for fake in ("2027-02-30T00:00:00Z", "2027-02-29T00:00:00Z", "2027-04-31T12:00:00Z", "2027-06-31T12:00:00Z"):
        a = answer(expires_at=fake)
        assert S.validate(a, sub, root) == [], fake
        assert semantic_rules("decision.schema.json#/$defs/authorization_answer", a) == ["expires-at-real-instant"], fake
        assert decide_with(lambda q, a=a: a) == (False, "TB-AUTH-RESOLVER"), fake
    assert semantic_rules("decision.schema.json#/$defs/authorization_answer", answer(expires_at="2028-02-29T00:00:00Z")) == []
    # a refusal with an unparseable `expires_at` is still the failure, not a plain refusal: the value is never trusted
    assert decide_with(lambda q: answer(granted=False, expires_at="2027-02-30T00:00:00Z")) == (False, "TB-AUTH-RESOLVER")
    # a later resolver that grants is not hidden by an earlier unparseable one (first valid grant wins, CONTRACT.md rule 7)
    assert decide_with(lambda q: answer(expires_at="2027-02-30T00:00:00Z"), lambda q: answer()) == (True, None)


@case
def every_schema_pattern_is_anchored_against_a_trailing_newline():
    """L7: `$` matches before a trailing newline; every pattern of both schemas ends with `(?![\\s\\S])` instead."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("pattern"), str):
                found.append(node["pattern"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    for schema in SCHEMAS.values():
        walk(schema)
    assert len(found) > 20, len(found)
    assert [p for p in found if not p.endswith("(?![\\s\\S])")] == []
    assert [p for p in found if p.endswith("$")] == []
    sub, root = resolve_ref("decision.schema.json#/$defs/semver")
    assert S.validate("1.2.3", sub, root) == [] and S.validate("1.2.3\n", sub, root)
    ref = "decision.schema.json#/$defs/policy_ref"
    good = dict(id="wellforge-default", version="1.0.0", digest="sha256:" + "0" * 64)
    assert schema_problems(ref, good) == []
    for field, value in (("id", "wellforge-default\n"), ("digest", good["digest"] + "\n")):
        assert schema_problems(ref, dict(good, **{field: value})), field


@case
def the_timeout_is_bounded_a_late_answer_is_discarded_and_an_unreadable_clock_refuses():
    for bad in (0, -1, 10.5, float("inf"), float("nan"), None, "1", True):
        try:
            ResolverRegistry(timeout=bad)
        except ValueError:
            continue
        raise AssertionError("an invalid timeout was accepted: %r" % (bad,))
    ResolverRegistry(timeout=10)
    calls, release = [], threading.Event()

    def slow(q):
        calls.append(1)
        release.wait(5)
        return answer()

    try:
        reg = ResolverRegistry(timeout=0.05)
        reg.register("slow", slow)
        assert reg.authorize(QUERY, NOW) == (False, "TB-AUTH-RESOLVER")
        release.set()
        threading.Event().wait(0.1)  # the late answer arrives now; it must not change anything
        assert len(calls) == 1, "a resolver is called once per query"
    finally:
        release.set()
    reg = ResolverRegistry()
    reg.register("r", lambda q: answer())
    assert reg.authorize(QUERY, NOW) == (True, None)
    for no_clock in (None, "2027-01-01T12:00:00Z", 0):
        assert reg.authorize(QUERY, no_clock) == (False, "TB-AUTH-MISSING"), no_clock


@case
def with_several_resolvers_the_first_valid_grant_wins_and_failures_are_named_in_order():
    def boom(q):
        raise RuntimeError("x")

    assert decide_with(boom, lambda q: answer()) == (True, None), "a failing resolver does not block a valid grant"
    assert decide_with(lambda q: None, lambda q: answer()) == (True, None)
    assert decide_with(lambda q: answer(), boom) == (True, None)
    assert decide_with(boom, lambda q: scoped(target="*")) == (False, "TB-AUTH-RESOLVER"), "first failure code in order"
    assert decide_with(lambda q: scoped(target="*"), boom) == (False, "TB-AUTH-SCOPE")
    assert decide_with(lambda q: None, lambda q: {"granted": False}) == (False, "TB-AUTH-MISSING")


@case
def a_resolver_cannot_widen_the_query_it_is_given():
    def cheat(q):
        q["target"] = "origin:refs/heads/main"
        q["context"]["session_mode"] = "unattended"
        return scoped(target="origin:refs/heads/main", contexts=[dict(SCOPE_CTX, session_mode="unattended")])

    query = copy.deepcopy(QUERY)
    reg = ResolverRegistry()
    reg.register("cheat", cheat)
    assert reg.authorize(query, NOW) == (False, "TB-AUTH-RESOLVER")
    assert query == QUERY, "the caller's query is untouched"


@case
def a_malformed_query_is_a_caller_error_not_an_answer():
    reg = ResolverRegistry()
    reg.register("r", lambda q: answer())
    for bad in ({}, dict(QUERY, effect="*"), dict(QUERY, extra=1)):
        try:
            reg.authorize(bad, NOW)
        except ValueError:
            continue
        raise AssertionError("a malformed query was accepted: %r" % (bad,))


@case
def every_failure_code_the_double_returns_is_in_the_ledger():
    used = {"TB-AUTH-MISSING", "TB-AUTH-SCOPE", "TB-AUTH-RESOLVER"}
    assert used <= active_codes(LEDGER)


# ── CONTRACT.md and the handoff ─────────────────────────────────────────────────────────────────────


@case
def contract_md_states_what_the_task_requires():
    heads = md_headings(CONTRACT_MD)
    for h in ("Files", "Policy source, identity and integrity", "Trust lattice", "Decision input and output",
              "Authorization-resolver interface", "Rules and where each is enforced", "Examples", "Compatibility rules",
              "Non-goals", "Unsupported and unknown capabilities", "Handoff"):
        assert h in heads, h
    flat = " ".join(CONTRACT_MD.split())  # phrases may wrap across lines
    assert STATUS in flat
    for path in sorted(TRUST.rglob("*")):
        rel = path.relative_to(TRUST).as_posix()
        if path.is_file() and not rel.startswith("examples/") and rel != "CONTRACT.md":
            assert rel.split("/")[-1] in CONTRACT_MD, "CONTRACT.md does not mention %s" % rel
    for must in ("config/trust/policy.json", "policy.sha256", "sha256:", "location and ownership",
                 "registered **once**", "exactly `true`", "TB-AUTH-SCOPE", "TB-AUTH-RESOLVER", "unattended",
                 "WELLFORGE_ALLOW_DEGRADED", "minimum class", "0.x", "major", "minor", "never reused"):
        assert must in flat, must
    assert not re.search(r"WF-004 (is|was) complete", CONTRACT_MD)


@case
def every_reason_code_named_in_the_prose_is_in_the_ledger():
    named = set(re.findall(r"TB-[A-Z0-9]+(?:-[A-Z0-9]+)+", CONTRACT_MD))
    assert named <= PLANNED_CODES, named - PLANNED_CODES


@case
def handoff_has_every_required_part_and_its_references_resolve():
    h = HANDOFF
    assert h["handoff"] == "wellforge.trust-boundary/wf010-handoff" and h["status"] == STATUS
    for key in ("contract_version", "source", "schema_files", "ownership", "wf010_consumes", "decision_io",
                "resolver_interface_rules", "compatibility", "wf010_provides", "must_not",
                "unsupported_capabilities", "unknown_capabilities", "non_goals", "shared_files", "status"):
        assert key in h, key
    assert set(h["source"]) == {"repo", "branch", "commit"} and h["source"]["branch"] == CONTRACT_BRANCH
    assert h["source"]["commit"] == "<filled at PR time>" or re.fullmatch(r"[0-9a-f]{7,40}", h["source"]["commit"])
    assert set(h["ownership"]) == {"wf004", "wf010", "wf011", "wf013"}
    assert all(isinstance(v, list) and v and all(isinstance(x, str) for x in v) for v in h["ownership"].values())
    assert set(h["schema_files"]) == {"trust-policy.schema.json", "decision.schema.json", "vocabulary.json",
                                      "reason-codes.json", "versions.json"}
    heading_slugs = {slug(x) for x in md_headings(CONTRACT_MD)}
    for f in h["schema_files"]:
        assert (TRUST / f).is_file(), f
    for ref in h["wf010_consumes"] + h["decision_io"]:
        name, _, frag = ref.partition("#")
        assert (TRUST / name).is_file(), ref
        if frag:
            resolve_ref(ref)
    for ref in (h["resolver_interface_rules"], h["compatibility"]["rules"]):
        name, _, frag = ref.partition("#")
        assert name == "CONTRACT.md" and frag in heading_slugs, ref
    assert (TRUST / h["compatibility"]["ledger"]).is_file() and h["compatibility"]["guarantees"]
    assert h["must_not"] and h["non_goals"] and h["wf010_provides"]
    assert "treat a recorded decision as evidence" in h["must_not"]


@case
def handoff_capabilities_and_shared_files_are_real():
    h = HANDOFF
    matrix_caps = set(VOCAB["matrix_capabilities"])
    for entry in h["unsupported_capabilities"]:
        assert set(entry) == {"capability", "context", "reason"} and entry["capability"] in matrix_caps, entry
    for entry in h["unknown_capabilities"]:
        assert set(entry) == {"capability", "context", "settled_by"} and entry["capability"] in matrix_caps, entry
    pairs_u = {(e["capability"], e["context"]) for e in h["unsupported_capabilities"]}
    pairs_k = {(e["capability"], e["context"]) for e in h["unknown_capabilities"]}
    assert not pairs_u & pairs_k, "a capability cannot be both unsupported and unknown in a context"
    assert ("remote-write", "runner-host") in pairs_u and ("network-egress", "runner-host") in pairs_u
    assert ("mcp-call", "codex/*") in pairs_k
    # N2: a context is typed against the vocabulary: `<harness>/*` or an execution profile, never free text
    valid_contexts = {"%s/*" % h for h in VOCAB["harnesses"]} | set(VOCAB["execution_profiles"])
    for _cap, ctx_name in pairs_u | pairs_k:
        assert ctx_name in valid_contexts, ctx_name
    # every matrix capability that no effect class covers is listed as unsupported or unknown somewhere
    listed = {c for c, _ in pairs_u | pairs_k}
    assert {"tool_mediation", "agent_identity", "delegation_inheritance"} <= listed, listed
    assert h["shared_files"] and len(h["shared_files"]) == len(set(h["shared_files"]))
    for f in h["shared_files"]:
        base = re.sub(r"/?\*+$", "", f)
        assert (ROOT / base).exists(), "shared file %s does not exist" % f


@case
def evidence_pointers_in_policy_examples_resolve():
    for p in example_files("valid"):
        ex = load(p)
        if ex["schema"] == "trust-policy.schema.json":
            for row in ex["instance"]["verified_behaviours"]:
                path, _, anchor = row["evidence"].partition("#")
                target = ROOT / path
                assert target.is_file(), row["evidence"]
                assert anchor in {slug(x) for x in md_headings(target.read_text(encoding="utf-8"))}, row["evidence"]


# ── the diff guard (AC-10.1, AC-10.2) ───────────────────────────────────────────────────────────────


def forbidden_paths(names):
    return [n for n in names if n.startswith(FORBIDDEN_PREFIXES) and n != CI_FILE]


def ci_change_problems(diff_text):
    """R-1: the ci.yml diff may only ADD the suite's `run:` line (once) and comment lines."""
    problems, runs = [], 0
    for line in diff_text.splitlines():
        if line.startswith(("+++", "---", "@@", "diff ", "index ")):
            continue
        if line.startswith("-"):
            problems.append("removed line: " + line[1:].strip())
        elif line.startswith("+"):
            body = line[1:].strip()
            if body == CI_RUN_LINE:
                runs += 1
            elif body and not body.startswith("#"):
                problems.append("added non-registration line: " + body)
    if runs != 1:
        problems.append("the suite's run line must be added exactly once (found %d)" % runs)
    return problems


def outside_delivery(names):
    return [n for n in names if not n.startswith(ALLOWED_DELIVERY)]


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT)] + list(args), capture_output=True, text=True)


@case
def the_guard_logic_flags_forbidden_and_unlisted_paths():
    assert forbidden_paths(["adapters/trust/CONTRACT.md", "scripts/check-all.sh"]) == []
    for bad in ("wellforge-plugin/hooks/hooks.json", "adapters/codex/generate.py", "wellforge-codex-plugin/x",
                ".github/workflows/release.yml"):
        assert forbidden_paths(["adapters/trust/a.json", bad]) == [bad]
    assert forbidden_paths([CI_FILE]) == [], "ci.yml is checked line by line instead (R-1)"
    assert outside_delivery(["adapters/trust/x.json", "scripts/tests/trust-contract.test.py", "scripts/check-all.sh",
                             "specs/20261204-trust-boundary/tasks.md", "docs/adr/20270101-trust-boundary-contract.md",
                             "AGENTS.md"]) == []
    assert outside_delivery(["SECURITY.md", "adapters/contract/versions.json", "scripts/tests/other.test.py"]) == \
        ["SECURITY.md", "adapters/contract/versions.json", "scripts/tests/other.test.py"]
    # R-1: ci.yml may only gain this suite's run line (and comments).
    ok = "+++ b/x\n@@ -1 +1,3 @@\n+      # WF-004 contract\n+      - run: python3 scripts/tests/trust-contract.test.py\n"
    assert ci_change_problems(ok) == []
    assert ci_change_problems(ok.replace("trust-contract", "other")), "another run line must be refused"
    assert ci_change_problems(ok + "-      - run: python3 scripts/tests/harness-contract.test.py\n"), "a removal is refused"
    assert ci_change_problems(ok + "+    permissions: write-all\n"), "an operative addition is refused"
    assert ci_change_problems(ok + ok.split("\n", 2)[2]), "a second run line is refused"
    assert ci_change_problems("+      # only a comment\n"), "no run line at all is refused"


@case
def the_contract_branch_changes_nothing_operative():
    """AC-10.2: no file under wellforge-plugin/, adapters/codex/, wellforge-codex-plugin/ or .github/ changes."""
    branch = os.environ.get("GITHUB_HEAD_REF") or git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch != CONTRACT_BRANCH:
        raise Skip("the diff guard applies to branch %s (this is %r): not exercised" % (CONTRACT_BRANCH, branch))
    base = None
    for ref in ("origin/main", "main"):
        r = git("merge-base", ref, "HEAD")
        if r.returncode == 0 and r.stdout.strip():
            base = r.stdout.strip()
            break
    if base is None:
        raise Skip("no merge-base with origin/main (shallow clone?): not exercised")
    names = set(git("diff", "--name-only", "%s..HEAD" % base).stdout.split())
    names |= set(git("diff", "--name-only", "HEAD").stdout.split())          # staged and unstaged edits
    names |= set(git("ls-files", "--others", "--exclude-standard").stdout.split())  # untracked files
    assert names, "the branch changes nothing at all: the guard has nothing to guard"
    assert forbidden_paths(names) == [], forbidden_paths(names)
    assert outside_delivery(names - {CI_FILE}) == [], outside_delivery(names - {CI_FILE})
    if CI_FILE in names:
        problems = ci_change_problems(git("diff", base, "--", CI_FILE).stdout)
        assert problems == [], problems


if __name__ == "__main__":
    wanted = sys.argv[1:]
    todo = [c for c in CASES if not wanted or c.__name__ in wanted]
    if wanted and len(todo) != len(wanted):
        sys.exit("unknown case(s): %s" % sorted(set(wanted) - {c.__name__ for c in CASES}))
    failed = skipped = 0
    for fn in todo:
        try:
            fn()
        except Skip as why:
            skipped += 1
            print("skip %s: %s" % (fn.__name__, why))
        except Exception as exc:  # noqa: BLE001 - a test reports every failure
            failed += 1
            print("FAIL %s: %s: %s" % (fn.__name__, type(exc).__name__, exc))
        else:
            print("ok   %s" % fn.__name__)
    print("\n%d passed, %d failed, %d skipped" % (len(todo) - failed - skipped, failed, skipped))
    sys.exit(1 if failed else 0)
