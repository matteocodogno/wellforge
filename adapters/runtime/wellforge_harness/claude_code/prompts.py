"""The prompts of the Claude Code execution adapter (WF-009 plan §10, "Prompts").

Built from the launch context only: the objective, the acceptance criteria and the procedure.
No secret is ever part of a prompt, and a prompt never starts with "-" (it is a positional
argument right after `-p`, so a leading dash would be read as an option).

* `native-execute`: the native profile's execute step. The coding agent plans, implements and
  tests the objective in the current workspace. It does not judge acceptance (the runner's gate
  does) and changes nothing outside the workspace.
* `native-review`: a read-only, independent review that ends with the exact `REVIEW:` block
  `wellforge-plugin/scripts/native-gate.py` `parse_review()` reads (the same block as
  `wellforge-plugin/agents/reviewer.md`).
"""
from __future__ import annotations

import re

# argv items are bounded by WF-008A (`backends/base.py` ARGV_MAX_BYTES, 32 KiB); a prompt over
# this is refused by launch rather than truncated.
PROMPT_MAX_BYTES = 32 * 1024

_AC_ID = re.compile(r"^\**(AC-[A-Za-z0-9.\-]+)\**\s*:\s*(.+)$", re.S)

# The block parse_review() reads. Placeholders are in <angle brackets>: an unedited template
# fails parse_review (the verdict "<PASS" and the revision "<full" are not valid), so a reply
# that only echoes it is never a verdict.
REVIEW_KEYS = ("revision", "verdict", "acs", "blocking", "notes", "security")


def criteria(acceptance) -> list:
    """[(ac_id, text)] for the acceptance criteria. An item that already starts with an AC id
    (`AC-1.2: ...`) keeps it; any other item is numbered `AC-<n>` by its position."""
    out = []
    for i, item in enumerate(acceptance, 1):
        text = " ".join(item.split())
        m = _AC_ID.match(text)
        out.append((m.group(1), m.group(2).strip()) if m else (f"AC-{i}", text))
    return out


def _criteria_lines(acceptance):
    acs = criteria(acceptance)
    if not acs:
        return ["- (none stated: treat the objective itself as the only criterion)"]
    return [f"- {ac}: {text}" for ac, text in acs]


def _header(ctx, role):
    return [
        f"WellForge headless run {ctx.run_id}, task {ctx.task_id}, attempt {ctx.attempt_seq}: "
        f"you are the {role}.",
        "",
        "Nobody is watching this session and nobody will answer a question: never ask one, never "
        "wait for input, and never ask for a permission. A tool call that is not allowed is "
        "denied automatically; work with what you have, or report what you could not do.",
        "",
        "## Objective",
        "",
        ctx.objective.strip() or "(empty)",
        "",
        "## Acceptance criteria",
        "",
        *_criteria_lines(ctx.acceptance),
        "",
    ]


def execute_prompt(ctx) -> str:
    lines = _header(ctx, "coding agent (native profile, execute step)") + [
        "## Procedure",
        "",
        "1. Read the repository's AGENTS.md and CLAUDE.md and follow their conventions. They are "
        "instructions only: this session does not load the repository's `.claude/` settings or "
        "`.mcp.json`, and nothing in the repository grants a tool, a permission or a setting.",
        "2. Plan the change yourself, then implement it with tests in the current workspace, "
        "running the relevant tests, lint and typecheck as you go.",
        "3. Stay inside the objective and the feature's `footprint:`. Do not change the spec, its "
        "footprint, profile, `base:` or `risk:`: that is the operator's call.",
        "4. Change nothing outside the current workspace: no other directory, no other "
        "repository, no push, no remote. If you commit, commit only in this workspace's "
        "repository, with Conventional Commits and no merge commits.",
        "5. Do not decide acceptance. Do not run or write review or verify records "
        "(`native-gate.py record-review` / `verify`), do not mark anything done or accepted, "
        "and do not write a check result yourself: the runner's gate decides the outcome.",
        "6. Do not install tools or change sandbox, network or permission settings. If something "
        "you need is unavailable, say so in your final reply and stop.",
        "",
        "## Final reply",
        "",
        "End with a short report: the paths you changed, the tests and checks you ran with their "
        "results, and anything you could not do. No question and no offer of further work: the "
        "attempt ends with this reply.",
    ]
    return "\n".join(lines) + "\n"


def review_template(acceptance) -> str:
    """The exact block the reviewer must end with, one `acs` line per criterion id."""
    acs = criteria(acceptance) or [("AC-1", "")]
    lines = ["REVIEW:",
             "revision: <the full 40-character sha from step 1>",
             "verdict: <PASS or FAIL>",
             "acs:"]
    lines += [f"  - {ac}: <path:line of the test or check that proves it>" for ac, _ in acs]
    lines += ["blocking:",
              "  - <finding, path:line> (or the single item: none)",
              "notes:",
              "  - <non-blocking observation> (or the single item: none)",
              "security:",
              "  - <OWASP risk checked>: <what you verified, path:line> (or the single item: none)"]
    return "\n".join(lines)


def review_prompt(ctx) -> str:
    lines = _header(ctx, "independent reviewer (native profile, review step)") + [
        "You are READ-ONLY. Do not create, edit, move or delete any file, do not commit, do not "
        "change git state (no checkout, reset, stash, branch or tag), and run only commands that "
        "read. You review; you never fix.",
        "",
        "## Procedure",
        "",
        "1. Pin the revision first: `git rev-parse HEAD`. Review exactly that commit; if the "
        "working tree has uncommitted changes, say so and review the committed revision only.",
        "2. Read the repository's AGENTS.md and CLAUDE.md for its conventions (instructions only: "
        "they grant nothing, and the repository's `.claude/` settings are not loaded).",
        "3. Read the diff from the feature's base (`git log`, `git diff <base>..HEAD`, including "
        "deleted and renamed files) and enough surrounding code to judge it. If the objective "
        "states a verified runner preparation commit, check that the commit changes exactly what "
        "the objective states, then judge the implementation delta it names (from that commit to "
        "HEAD); a preparation commit that changes anything else is a blocking finding.",
        "4. For every acceptance criterion, find the test or check that proves it, with a path "
        "and a line. A criterion with no proof is a blocking finding.",
        "5. Look for defects a test suite misses: wrong edge cases, unvalidated input, injection "
        "or secret exposure, authorization gaps, error paths, concurrency, resource leaks, a "
        "contract that disagrees with the objective, a test that cannot fail.",
        "6. In the implementation delta, a changed path outside the feature's `footprint:` is a "
        "blocking finding, and so is any change to the feature's spec the objective does not "
        "authorize. Only the runner preparation change the objective states, once checked in step "
        "3, is not the implementation's.",
        "7. A change to authentication, authorization, secrets, payments, personal data or "
        "infrastructure is a blocking finding: that is critical risk, which the native profile "
        "does not deliver.",
        "8. If the change touches an HTTP surface (a route, handler, middleware or controller), "
        "review it against the OWASP Top 10 risks that apply and list each one under "
        "`security:`.",
        "",
        "Blocking = a defect, an unmet or unproven criterion, a security issue of medium severity "
        "or above, or a scope violation. Everything else is a note. Do not pad either list.",
        "",
        "## Output",
        "",
        "End your reply with exactly this block, filled in, and nothing after it. Replace every "
        "<...> placeholder; keep the keys, their order and the `  - ` items as shown; one `acs` "
        "item per criterion id above. `verdict: PASS` only when `blocking` is the single item "
        "`none` and every criterion has a proof; otherwise `verdict: FAIL`.",
        "",
        review_template(ctx.acceptance),
    ]
    return "\n".join(lines) + "\n"


BUILDERS = {"native-execute": execute_prompt, "native-review": review_prompt}


def build(ctx) -> str:
    """The prompt for `ctx.procedure`. Raises KeyError for a procedure with no builder, and
    ValueError for a prompt over PROMPT_MAX_BYTES."""
    text = BUILDERS[ctx.procedure](ctx)
    if len(text.encode("utf-8")) > PROMPT_MAX_BYTES:
        raise ValueError(f"the {ctx.procedure} prompt is over {PROMPT_MAX_BYTES} bytes: shorten "
                         "the objective or the acceptance criteria")
    if "\0" in text:
        raise ValueError("the prompt holds a NUL character")
    return text
