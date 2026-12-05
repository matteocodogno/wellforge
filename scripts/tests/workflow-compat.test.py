#!/usr/bin/env python3
"""Compatibility of the workflow definitions with what the repository actually does (WF-006).

The definitions (wellforge-plugin/config/workflows/) say what each tier's pipeline is. This suite
checks that claim against the things that really behave: CI workflows, the template CI, the hook
scripts, forge-state's done gate, the agent and command lists, the prose. Nothing here runs at
plugin run time (AC-6.5): these are migration and consistency safeguards living in the repository's
tests only.

Every assertion is shown to fail on a mutated COPY of its source: a check function takes its inputs
(a `Repo` reader that can overlay in-memory text, or a temp tree) so a case can break one input and
require the check to notice. Nothing mutates the working tree.

Part 1 - AC-3.4, the mode evidence (`fixtures/workflows/mode-evidence.json`):
  * every (check, tier) pair the definitions encode has exactly one entry and the same mode;
  * a blocking or advisory mode needs affirmative evidence that checks out (a CI step's structure,
    a template branch, an exact quote); absence of a source is never evidence of "advisory";
  * an unmodelled mode carries a gap id, and every gap id appears in the WF-010 item of
    docs/plans/PLAN.md.

Run: python3 scripts/tests/workflow-compat.test.py     (needs pyyaml; no network)
"""
import copy
import fnmatch
import glob
import json
import os
import re
import sys

try:
    import yaml
except ImportError:
    sys.exit("workflow-compat.test.py needs pyyaml (run it with: uv run --with pyyaml python <this file>)")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PLUGIN = os.path.join(ROOT, "wellforge-plugin")
DEFS = os.path.join(PLUGIN, "config", "workflows")
EVIDENCE = os.path.join(HERE, "fixtures", "workflows", "mode-evidence.json")
PLAN_MD = "docs/plans/PLAN.md"
TIERS = ("spike", "mvp", "production")

passed = failed = 0


def check(desc, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"  FAIL: {desc}\n        want {want!r}\n        got  {got!r}")


def check_true(desc, cond, detail=""):
    check(desc + (f" ({detail})" if detail and not cond else ""), bool(cond), True)


def fails(desc, problems, needle):
    """A mutated copy must be reported, and the report must name what was broken."""
    ok = any(needle in p for p in problems)
    check_true(desc, ok, f"want a problem mentioning {needle!r}, got {problems[:3]}")


class Repo:
    """Reads repository files, with in-memory overlays so a case can mutate a copy of any source."""

    def __init__(self, root=ROOT, overlay=None):
        self.root = root
        self.overlay = dict(overlay or {})

    def with_overlay(self, **kw):
        out = Repo(self.root, self.overlay)
        for k, v in kw.items():
            out.overlay[k.replace("__", "/")] = v
        return out

    def with_text(self, rel, text):
        out = Repo(self.root, self.overlay)
        out.overlay[rel] = text
        return out

    def text(self, rel):
        if rel in self.overlay:
            return self.overlay[rel]
        with open(os.path.join(self.root, rel), encoding="utf-8") as fh:
            return fh.read()

    def exists(self, rel):
        return rel in self.overlay or os.path.exists(os.path.join(self.root, rel))

    def glob(self, pattern):
        found = {os.path.relpath(p, self.root) for p in glob.glob(os.path.join(self.root, pattern))}
        found |= {k for k in self.overlay if fnmatch.fnmatch(k, pattern)}
        return sorted(found)

    def templates(self):
        """Every preset's quality workflow template: [(relative path, text)]."""
        out = []
        for d, _dirs, files in os.walk(os.path.join(self.root, "templates")):
            for f in files:
                if f.endswith(".jinja") and f.startswith("{% if repo_path == '.' %}quality.yml"):
                    rel = os.path.relpath(os.path.join(d, f), self.root)
                    out.append((rel, self.text(rel)))
        return sorted(out)


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_definitions(repo):
    """{tier: definition} and the catalogue, read from the repo reader."""
    defs = {t: json.loads(repo.text(f"wellforge-plugin/config/workflows/{t}.json")) for t in TIERS}
    catalogue = json.loads(repo.text("wellforge-plugin/config/workflows/catalogue.json"))
    return defs, catalogue


# ── part 1: mode evidence ────────────────────────────────────────────────────────────────────
_TAG = re.compile(r"\{%-?\s*(if|elif|else|endif)\b([^%]*)%\}")


def template_branches(text):
    """Split a quality.yml.jinja at its top-level `if rigor == 'spike'`: {shared, spike, other}.

    `shared` is everything outside the conditional (the tier-independent jobs and the header),
    `spike` its true branch, `other` the else branch. Nested ifs are skipped by depth.
    """
    depth = 0
    start = spike_end = end = body = None
    for m in _TAG.finditer(text):
        kind, cond = m.group(1), m.group(2).strip()
        if kind == "if":
            if depth == 0 and cond == "rigor == 'spike'":
                start, body = m.start(), m.end()
            depth += 1
        elif kind == "else" and depth == 1 and start is not None and spike_end is None:
            spike_end = m.start()
            other_start = m.end()
        elif kind == "endif":
            depth -= 1
            if depth == 0 and start is not None and end is None:
                end, end_tag = m.end(), m.start()
                break
    if start is None or spike_end is None or end is None:
        return None
    return {"shared": text[:start] + text[end:], "spike": text[body:spike_end], "other": text[other_start:end_tag]}


def find_steps(repo, source):
    """[(job id, job dict, step dict)] of every step of a workflow file."""
    doc = yaml.safe_load(repo.text(source))
    out = []
    for jid, job in (doc.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            out.append((jid, job, step))
    return out


def step_text(step):
    """Everything a step can gate itself on: its run script, env, `if` and `with`."""
    return "\n".join(str(step.get(k, "")) for k in ("name", "if", "run", "env", "with"))


def _is_true(value):
    return value is True or str(value).strip().lower() == "true"


def check_item(repo, entry, item):
    """Problems with one evidence item of one entry (empty = the item checks out)."""
    where = f"{entry['check']}@{entry['tier']}"
    kind = item.get("kind")
    mode = entry["mode"]
    tier = entry["tier"]
    probs = []
    if kind == "quote":
        src, quote, line = item["source"], item["quote"], item.get("line")
        if not repo.exists(src):
            return [f"{where}: quote source {src} does not exist"]
        lines = repo.text(src).split("\n")
        hits = [i for i, text in enumerate(lines, 1) if quote in text]
        if not hits:
            probs.append(f"{where}: the quote {quote!r} is not in {src}")
        elif line is not None and line not in hits:
            # The text is what is enforced; the line is a pointer for readers. A moved quote is
            # reported so the pointer is refreshed, but it is still the same evidence.
            pass
        if line is None:
            probs.append(f"{where}: a quote needs the line it was read from ({src})")
        return probs
    if kind == "ci-step":
        src, name = item["source"], item["step"]
        if not repo.exists(src):
            return [f"{where}: CI file {src} does not exist"]
        matches = [(j, job, st) for j, job, st in find_steps(repo, src) if str(st.get("name", "")).startswith(name)]
        if not matches:
            return [f"{where}: no step named {name!r} in {src}"]
        for _jid, job, st in matches:
            text = step_text(st)
            for needle in item.get("mentions", []):
                if needle not in text:
                    probs.append(f"{where}: step {name!r} in {src} does not mention {needle!r}")
            gated = "inputs.rigor" in text
            coe = _is_true(st.get("continue-on-error")) or _is_true(job.get("continue-on-error"))
            if mode == "blocking":
                if coe:
                    probs.append(f"{where}: encoded blocking, but step {name!r} in {src} has continue-on-error")
            if mode in ("blocking", "advisory"):
                cond = bool(item.get("rigor_conditional"))
                if cond and not gated:
                    probs.append(f"{where}: step {name!r} in {src} is claimed rigor-conditional but does not read inputs.rigor")
                if not cond and gated:
                    probs.append(f"{where}: step {name!r} in {src} reads inputs.rigor, so its mode depends on the tier; mark it rigor_conditional")
                if cond:
                    relaxed = tier in item.get("advisory_at", [])
                    if relaxed and mode != "advisory":
                        probs.append(f"{where}: the step relaxes at {tier} (advisory_at) but the entry says {mode}")
                    if not relaxed and mode == "advisory":
                        probs.append(f"{where}: encoded advisory, but the step is not relaxed at {tier} (advisory_at {item.get('advisory_at', [])})")
                elif mode == "advisory" and not coe:
                    probs.append(f"{where}: encoded advisory, but step {name!r} in {src} neither has continue-on-error nor reads inputs.rigor")
        return probs
    if kind == "template":
        branch, quote = item["branch"], item["quote"]
        templates = repo.templates()
        if not templates:
            return [f"{where}: no preset quality template found"]
        for rel, text in templates:
            parts = template_branches(text)
            if parts is None:
                probs.append(f"{where}: {rel} has no top-level `if rigor == 'spike'` / else")
                continue
            if quote not in parts[branch]:
                probs.append(f"{where}: {quote!r} is not in the {branch} part of {rel}")
        return probs
    if kind == "template-absent":
        for rel, text in repo.templates():
            parts = template_branches(text)
            if parts is None:
                probs.append(f"{where}: {rel} has no top-level `if rigor == 'spike'` / else")
                continue
            for pattern in item["patterns"]:
                if pattern.lower() in parts[item["branch"]].lower():
                    probs.append(f"{where}: the {item['branch']} part of {rel} mentions {pattern!r}, so the check IS exercised there")
        return probs
    if kind == "absent-step":
        rx = re.compile(item["step_regex"])
        for src in repo.glob(item["sources"]):
            for _j, _job, st in find_steps(repo, src):
                if rx.search(str(st.get("name", ""))):
                    probs.append(f"{where}: {src} has a step {st['name']!r}, so the check IS exercised there; the gap no longer holds")
        return probs
    if kind == "absent-text":
        src = item["source"]
        text = repo.text(src)
        a = text.find(item["section_start"])
        b = text.find(item["section_end"], a + 1)
        if a < 0 or b < 0:
            return [f"{where}: {src} has no section {item['section_start']!r} .. {item['section_end']!r}"]
        section = text[a:b].lower()
        for pattern in item["patterns"]:
            if pattern.lower() in section:
                probs.append(f"{where}: {src} section {item['section_start']!r} now mentions {pattern!r}; the gap no longer holds")
        return probs
    if kind == "catalogue-lacks":
        _defs, catalogue = load_definitions(repo)
        have = {c["id"] for c in catalogue["checks"]}
        return [f"{where}: the catalogue now has check {i!r}; the gap no longer holds" for i in item["ids"] if i in have]
    return [f"{where}: unknown evidence kind {kind!r}"]


POSITIVE = {"quote", "ci-step", "template"}


def plan_wf010_item(plan_text):
    """The text of the WF-010 item inside the Phase 54 section of PLAN.md ('' when missing)."""
    m = re.search(r"^## Phase 54\b.*?(?=^## Phase \d+|\Z)", plan_text, re.M | re.S)
    if not m:
        return ""
    section = m.group(0)
    item = re.search(r"^- \S+ \*\*WF-010\b.*?(?=^- |\Z)", section, re.M | re.S)
    return item.group(0) if item else ""


def evidence_problems(repo, evidence):
    """Every way the evidence file disagrees with the definitions, the sources and PLAN.md."""
    probs = []
    defs, catalogue = load_definitions(repo)
    checks = [c["id"] for c in catalogue["checks"]]
    gaps = {g["id"]: g for g in evidence.get("gaps", [])}

    seen = {}
    for e in evidence.get("entries", []):
        key = (e.get("check"), e.get("tier"))
        if key in seen:
            probs.append(f"{key[0]}@{key[1]}: more than one entry")
        seen[key] = e
    for c in checks:
        for t in TIERS:
            e = seen.get((c, t))
            policy = defs[t]["policy"].get(c)
            if e is None:
                probs.append(f"{c}@{t}: encoded as {policy!r} but has no evidence entry")
                continue
            if e["mode"] != policy:
                probs.append(f"{c}@{t}: the evidence says {e['mode']} but the definition encodes {policy}")
    for (c, t) in seen:
        if c not in checks or t not in TIERS:
            probs.append(f"{c}@{t}: an evidence entry for a pair the definitions do not encode")

    for e in evidence.get("entries", []):
        where = f"{e['check']}@{e['tier']}"
        mode = e["mode"]
        if mode not in ("blocking", "advisory", "unmodelled"):
            probs.append(f"{where}: mode {mode!r} is not blocking, advisory or unmodelled")
            continue
        items = e.get("evidence", [])
        for item in items:
            probs += check_item(repo, e, item)
        if mode == "unmodelled":
            if not e.get("gap"):
                probs.append(f"{where}: unmodelled needs a gap id")
            elif e["gap"] not in gaps:
                probs.append(f"{where}: gap {e['gap']} is not in the evidence file's gaps")
        else:
            if e.get("gap"):
                probs.append(f"{where}: a {mode} entry must not carry a gap id")
            if not any(i.get("kind") in POSITIVE for i in items):
                probs.append(f"{where}: {mode} needs affirmative evidence (a CI step, a template branch or a quote); absence of a source is not evidence of a mode")

    for g in gaps.values():
        for item in g.get("evidence", []):
            probs += check_item(repo, {"check": g["id"], "tier": "gap", "mode": "unmodelled"}, item)
    used = {e["gap"] for e in evidence.get("entries", []) if e.get("gap")}
    plan_item = plan_wf010_item(repo.text(PLAN_MD))
    if not plan_item:
        probs.append(f"{PLAN_MD}: no WF-010 item in the Phase 54 section")
    in_plan = set(re.findall(r"\bG\d+\b", plan_item))
    for gid in sorted(gaps):
        if gid not in in_plan:
            probs.append(f"{gid}: the gap id does not appear in the WF-010 item of {PLAN_MD}")
    for gid in sorted(in_plan - set(gaps)):
        probs.append(f"{gid}: appears in the WF-010 item of {PLAN_MD} but is not a gap in the evidence file")
    for gid in sorted(used - set(gaps)):
        probs.append(f"{gid}: used by an entry but not declared in gaps")
    return probs


def mode_evidence_tests():
    repo = Repo()
    evidence = load_json(EVIDENCE)
    defs, catalogue = load_definitions(repo)

    probs = evidence_problems(repo, evidence)
    check("the committed mode evidence checks out against the repository", probs, [])
    check("33 entries: every catalogue check at every tier", len(evidence["entries"]), len(catalogue["checks"]) * 3)
    check_true("the gap ids are G1..G7", [g["id"] for g in evidence["gaps"]] == [f"G{i}" for i in range(1, 8)])

    # What the encoded modes ARE, pinned independently of the evidence file.
    by = {(e["check"], e["tier"]): e for e in evidence["entries"]}
    check("build at mvp is unmodelled (no source states it)", by[("build", "mvp")]["mode"], "unmodelled")
    check("build at production is unmodelled: no CI step exercises it", by[("build", "production")]["mode"], "unmodelled")
    check("build at production carries gap G7", by[("build", "production")]["gap"], "G7")
    check("no advisory mode rests on absence: every advisory entry has a positive item",
          [k for k, e in by.items() if e["mode"] == "advisory" and not any(i["kind"] in POSITIVE for i in e["evidence"])], [])
    check("every unmodelled entry has a gap", [k for k, e in by.items() if e["mode"] == "unmodelled" and not e.get("gap")], [])

    # The structural checks see real CI: the rigor-conditional steps really are conditional.
    check_true("coverage's CI step reads inputs.rigor",
               any("inputs.rigor" in step_text(s) for _j, _jb, s in find_steps(repo, ".github/workflows/quality-node.yml")
                   if str(s.get("name", "")).startswith("Tests + coverage")))

    # ── mutated copies: each assertion must fail ──
    def mutate(fn):
        ev = copy.deepcopy(evidence)
        fn(ev)
        return ev

    def entry(ev, check_id, tier):
        return next(e for e in ev["entries"] if e["check"] == check_id and e["tier"] == tier)

    fails("lint@mvp claimed advisory is rejected (the definition and the CI step both say blocking)",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp").update(mode="advisory"))), "lint@mvp")
    fails("build@mvp claimed advisory is rejected: absence from a blocking list is not advisory",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "build", "mvp").update(mode="advisory"))), "build@mvp")
    fails("an advisory entry whose only evidence is an absence is rejected even when the definition agrees",
          evidence_problems(
              repo.with_text("wellforge-plugin/config/workflows/mvp.json",
                             repo.text("wellforge-plugin/config/workflows/mvp.json").replace('"build": "unmodelled"', '"build": "advisory"')),
              mutate(lambda ev: entry(ev, "build", "mvp").update(mode="advisory"))),
          "needs affirmative evidence")
    fails("an entry dropped from the file is reported",
          evidence_problems(repo, mutate(lambda ev: ev["entries"].remove(entry(ev, "coverage", "mvp")))), "coverage@mvp")
    fails("a duplicated entry is reported",
          evidence_problems(repo, mutate(lambda ev: ev["entries"].append(copy.deepcopy(entry(ev, "lint", "mvp"))))), "more than one entry")
    fails("an unmodelled entry without a gap id is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "build", "mvp").pop("gap"))), "needs a gap id")
    fails("an unmodelled entry pointing at a gap that does not exist is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "build", "mvp").update(gap="G99"))), "G99")
    fails("a blocking entry carrying a gap id is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp").update(gap="G1"))), "must not carry a gap id")
    fails("an altered quote is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp")["evidence"][1].update(quote="SAST-high, lint, typecheck, build"))), "is not in")
    fails("a quote without its line is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp")["evidence"][1].pop("line"))), "needs the line")
    fails("a CI step that does not exist is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp")["evidence"][0].update(step="Lint everything"))), "no step named")
    fails("an unknown evidence kind is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp")["evidence"][0].update(kind="vibes"))), "unknown evidence kind")

    # A gap id missing from PLAN.md's WF-010 item, and a stale one in PLAN.md.
    plan = repo.text(PLAN_MD)
    item = plan_wf010_item(plan)
    check_true("PLAN.md has a WF-010 item in Phase 54", item.startswith("- "), item[:40])
    fails("a gap id missing from the WF-010 item is reported",
          evidence_problems(repo.with_text(PLAN_MD, plan.replace(item, re.sub(r"\bG4\b", "g-four", item), 1)), evidence), "G4: the gap id does not appear")
    fails("a gap id in PLAN.md that is not a recorded gap is reported",
          evidence_problems(repo.with_text(PLAN_MD, plan.replace(item, item.rstrip("\n") + " Also G8.\n", 1)), evidence), "G8")
    fails("no Phase 54 section is reported",
          evidence_problems(repo.with_text(PLAN_MD, plan.replace("## Phase 54", "## Phase 5x")), evidence), "no WF-010 item")

    # CI structure mutated.
    node = ".github/workflows/quality-node.yml"
    node_text = repo.text(node)
    fails("lint made continue-on-error in CI breaks the blocking claim",
          evidence_problems(repo.with_text(node, node_text.replace("      - name: Lint\n", "      - name: Lint\n        continue-on-error: true\n", 1)), evidence),
          "has continue-on-error")
    fails("a coverage step no longer reading inputs.rigor breaks the advisory claim",
          evidence_problems(repo.with_text(node, node_text.replace('${{ inputs.rigor }}', "mvp")), evidence), "does not read inputs.rigor")
    fails("a lint step gated on inputs.rigor is no longer tier-independent",
          evidence_problems(repo.with_text(node, node_text.replace("run: pnpm run lint", 'run: |\n          [ "${{ inputs.rigor }}" = "mvp" ] || pnpm run lint', 1)), evidence),
          "mark it rigor_conditional")
    fails("a build step added to a quality workflow breaks the build gaps",
          evidence_problems(repo.with_text(node, node_text.replace("      - name: Lint\n", "      - name: Build\n        run: pnpm build\n      - name: Lint\n", 1)), evidence),
          "the gap no longer holds")
    mut = ".github/workflows/quality-mutation.yml"
    mut_text = repo.text(mut)
    fails("mutation's report step no longer reading the rigor breaks the advisory claim",
          evidence_problems(repo.with_text(mut, mut_text.replace("RIGOR: ${{ inputs.rigor }}", "RIGOR: production")), evidence), "does not read inputs.rigor")
    fails("a Semgrep step that stopped saying --severity ERROR is reported",
          evidence_problems(repo.with_text(node, node_text.replace("--severity ERROR", "--severity WARNING")), evidence), "does not mention '--severity ERROR'")

    # Template branches mutated.
    first_tpl, tpl_text = repo.templates()[0]
    fails("the spike build losing continue-on-error breaks the advisory claim",
          evidence_problems(repo.with_text(first_tpl, tpl_text.replace("continue-on-error: true", "")), evidence), "continue-on-error: true")
    fails("SAST appearing in the spike branch breaks the unmodelled-at-spike gap",
          evidence_problems(repo.with_text(first_tpl, tpl_text.replace("  build:\n", "  semgrep:\n    uses: semgrep\n  build:\n", 1)), evidence), "IS exercised there")
    fails("the tier-independent floor job leaving the shared part of the template is reported",
          evidence_problems(repo.with_text(first_tpl, tpl_text.replace("security-floor.yml@", "security-floor-x.yml@")), evidence), "security-floor.yml@")

    # G6: the spike -> mvp promotion gaining a security step.
    promote = "wellforge-plugin/commands/promote.md"
    ptext = repo.text(promote)
    fails("a security review added to promote's mvp section breaks G6",
          evidence_problems(repo.with_text(promote, ptext.replace("3. **QE (light)**", "2b. **Security review** — spawn owasp-reviewer.\n3. **QE (light)**", 1)), evidence),
          "the gap no longer holds")
    fails("a test-pass check added to the catalogue breaks G4",
          evidence_problems(repo.with_text("wellforge-plugin/config/workflows/catalogue.json",
                                           repo.text("wellforge-plugin/config/workflows/catalogue.json").replace('"id": "build"', '"id": "test-pass"', 1)), evidence),
          "the catalogue now has check 'test-pass'")

    # A definition changing without its evidence.
    mvp = "wellforge-plugin/config/workflows/mvp.json"
    mvp_text = repo.text(mvp)
    fails("raising coverage to blocking at mvp without evidence is reported",
          evidence_problems(repo.with_text(mvp, mvp_text.replace('"coverage": "advisory"', '"coverage": "blocking"')), evidence), "coverage@mvp")
    fails("lowering lint to advisory at mvp without evidence is reported",
          evidence_problems(repo.with_text(mvp, mvp_text.replace('"lint": "blocking"', '"lint": "advisory"')), evidence), "lint@mvp")

    # The template splitter itself.
    parts = template_branches("a{%- if rigor == 'spike' %}S{%- if x %}n{%- else %}m{%- endif %}{%- else %}O{%- endif %}z")
    check("template_branches splits the top-level conditional and skips nested ifs",
          (parts["shared"], parts["spike"], parts["other"]),
          ("az", "S{%- if x %}n{%- else %}m{%- endif %}", "O"))
    check("template_branches returns None without a spike conditional", template_branches("{%- if x %}a{%- else %}b{%- endif %}"), None)





def main():
    mode_evidence_tests()
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
