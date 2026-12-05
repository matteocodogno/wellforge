# 20261205 — Stage Privileges Are Harness-Neutral Capabilities Derived From Agent Frontmatter

**Date:** 2026-12-05  
**Status:** Accepted (WF-006 spec approved 2026-12-05; AC-1.6 and AC-2.3)  
**Deciders:** WellForge maintainers (WF-006 owner; the maintainer approved the spec and plan on 2026-12-05)  
**Project:** wellforge (`wellforge-plugin/config/workflows/`, `wellforge-plugin/scripts/workflow.py`, `wellforge-plugin/agents/*.md`)

---

## Context

A stage that writes a spec, a plan or code is only legitimate if its role can write. AC-2.3 requires the validator to reject a stage that gives a role a privilege its agent file does not grant (for example, `scout` writing `plan.md`). The privileges that exist are tool names of one runtime (`Read`, `Write`, `Bash`). A workflow definition that names those tools is tied to that runtime, which AC-1.6 forbids, and a definition that states no privilege at all cannot be checked (AC-2.3 becomes uncheckable).

## Decision

We will express each stage's needed privileges as abstract capabilities from a closed set (`read`, `search`, `write`, `execute`, `web`). `workflow.py` derives each role's granted capabilities from the agent's frontmatter `tools` and `disallowedTools` through one mapping table, and the schema and the plan contain no tool, harness or provider name. The `harness-specific` plan rule rejects any such name in definition strings.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a permission is named in the vocabulary of one system, and that name is then read as a fact about every system that runs the pipeline. A rule that means "this role may write" becomes "this tool name is present", and the rule either breaks in another system or silently passes there. The inverse also happens: a privilege is claimed in a file where no source can confirm it, so the claim cannot be checked against what the role is actually allowed.

The symmetric cases: **grant and deny** — a privilege removed by a denial list must be removed in the abstract vocabulary too, and a denial that removes one tool while an equivalent tool remains still leaves the capability granted; both are checked. **Declared and derived** — a stage that asks for more than its role is allowed is the same failure as a role that is allowed more than its stage needs, so both directions are checked against the same source. **Read side and write side** — a stage that only reads and a stage that writes must each be checked against the role's capabilities, not against a name. **Shared data and per-runtime data** — a tool, provider or runtime token that appears in shared policy is the same leak wherever it occurs, including in free text. Recognise it wherever a permission is stated by a name that belongs to one runtime, or a privilege appears in a file that no source confirms.

## Options considered

### Option A — Abstract capabilities, mapped from agent frontmatter by one table (chosen)

**Pros:**
- A definition can state the privilege a stage needs without naming a runtime.
- The mapping is one table; a new tool that maps to an existing capability is one row.
- AC-2.3 can be checked against the agent's own file.

**Cons:**
- The mapping table is code that reads the plugin's agent format; a new runtime's tool needs a row before it can be checked.
- Five capabilities are coarser than the tools; a role with `write` may write through more than one tool.

### Option B — Harness tool names in the schema (rejected)

**Pros:** no mapping table; direct comparison with the agent file.

**Cons:** the definition is tied to one runtime's tool names, which AC-1.6 forbids.

**Rejected** for that reason.

### Option C — No privilege data (rejected)

**Pros:** nothing to maintain.

**Cons:** AC-2.3 becomes uncheckable; a stage can be given a privilege its role lacks, and no rule sees it.

**Rejected** because the failure it leaves open is the one the validator exists to refuse.

## Consequences

**Positive:**
- A stage that asks a role to write what it cannot write is rejected before it is compiled.
- The definitions and the plan would survive a runtime whose tool names differ.

**Negative / trade-offs:**
- A mapping row must be added whenever a new tool is added to an agent file, or the validator reports that capability as unknown (the rule `harness-specific` and the mapping test catch this).

**Risks:**
- The mapping is too coarse: a role with `write` can write through a tool that is not the one the stage intended. Mitigation: the mapping is pinned per agent by test, and the stage's `writes` list is checked against the role separately.
- A harness-specific token reaches shared data through a free-text note. Mitigation: the `harness-specific` rule scans free text as well as structured fields.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
