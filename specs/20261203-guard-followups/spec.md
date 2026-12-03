---
id: 20261203
slug: guard-followups
status: done
rigor: mvp
created: 2026-12-03
approved: 2026-12-03
done: 2026-12-03
---

# Guard follow-ups after WF-002

## Problem

WF-002 (`specs/20261202-guard-degraded-mode`, plugin 2.78.0) closed with low findings left open
by its security review, QE and eval, and its release exposed a CI blocker. None of them lets a
protected call through today, but each one is a place where a guard is less exact than it
claims, a message misleads, or a release is blocked for a reason unrelated to the release:

- `pre-file-guard` checks the first non-empty of `file_path`, `notebook_path`, `path`, so a
  `NotebookEdit` carrying a harmless `file_path` next to a secret `notebook_path` is checked on
  the harmless one (security LOW).
- `pre-bash-guard` covers the tool name `Bash` exactly; a differently-cased name (`bash`) exits 0.
  Safe only while the hook matcher stays `Bash`, and nothing pins that (security LOW).
- With `cat` missing, the guards read an empty payload and the reason says "install jq" (QE N4).
- Base-tool hints say `brew install sed|awk|grep|basename`, which are not Homebrew formulae; on a
  real machine those tools are missing from PATH, not uninstalled (QE N5).
- `session-start.sh` still calls `dirname`; the guards use `${0%/*}`, which is the whole name
  when a script is run by bare name from its own directory (QE N6, security LOW).
- `session-start` does not flag `BASH_FUNC_*` in a project's settings `env`, though a
  `BASH_FUNC_grep%%` there can define a fake `grep` (security LOW).
- The project-declared-override check exists in five inline copies (lib, three guards'
  fallbacks, the Codex runner, the preflight) with no test that they agree (eval note).
- The adapters' `/wellforge:doctor` prints "preflight unavailable here": the Codex package has
  shell guards but no preflight; OpenCode and Copilot have no shell guards at all.
- Release tags are blocked by the Homebrew formula job: on `plugin-v2.78.0` and `e590ed7` it was
  cancelled after ~15 minutes because GitHub never assigned a macOS runner ("not acquired by
  Runner of type hosted … capacity constraints"), and the release guard counts it as failed. The
  formula only changes on a CLI release.

## User stories

### US-1: Guards check exactly what they cover
As a developer relying on the guards, I want each guard to check the field its tool actually
uses, and to recognise its tool however it is spelled, so that no call slips through a gap
between "what the guard reads" and "what the tool acts on".

**Acceptance criteria:**
- AC-1.1: `pre-file-guard` checks the tool's own field: `file_path` for Read, Write, Edit,
  MultiEdit; `notebook_path` for NotebookEdit; `path` for Grep. A NotebookEdit with a secret
  `notebook_path` and a harmless `file_path` is blocked (exit 2).
- AC-1.2: `pre-bash-guard` treats the tool name case-insensitively (`Bash`, `bash`, `BASH`), and a
  test fails if the `hooks.json` matcher for `pre-bash-guard` (or the Codex generator's) stops
  being Bash only.
- AC-1.3: Every existing guard test (including WF-002's 6433-case `guard-degraded` matrix) still
  passes.

### US-2: Messages and launches that tell the truth
As a developer whose guards report a problem, I want the message to name the real cause and the
real fix, so I do not install the wrong thing.

**Acceptance criteria:**
- AC-2.1: The guards and the Codex runner read the hook payload without `cat`; with `cat`
  missing, a valid payload is checked normally, and nothing says "install jq".
- AC-2.2: A missing base tool (grep, sed, awk, basename, dirname, cat, git) is reported as "not on
  PATH" with the fix "restore the system directories (/usr/bin, /bin) on PATH, then restart the
  session" — no package-manager command for tools every system ships.
- AC-2.3: No hook or script calls `dirname` on its decision path; every `${0%/*}` resolves to `.`
  when the script was started by bare name. A guard started as `bash pre-bash-guard.sh` from its
  own directory still finds its library and applies its rules; the Codex runner started that way
  does not exit 1.
- AC-2.4: `session-start` also flags `BASH_FUNC_*` in the project's `.claude` settings `env`.

### US-3: One copy of the trust check, tested
As a maintainer, I want the five copies of the project-declared-override check to be provably
the same, so a fix to one cannot silently miss the others.

**Acceptance criteria:**
- AC-3.1: A test extracts every copy and fails if any differs from the library's version in what
  it treats as declared (the same probe set run against each copy: plain key, `\u` escape,
  unreadable file, non-regular file, unrelated file).

### US-4: The doctor works in every adapter
As a Codex, OpenCode or Copilot user, I want `/wellforge:doctor` to tell me the truth about the
guards on my install.

**Acceptance criteria:**
- AC-4.1: The Codex package ships `guard-preflight.sh` where it finds the Codex hook scripts, and
  the Codex doctor runs it in report mode and with `--unattended`, printing the verdict.
- AC-4.2: The OpenCode and Copilot doctors say the preflight does not apply (their guards are
  not shell scripts reading JSON with jq), instead of "preflight unavailable".
- AC-4.3: The adapter smoke tests and the Codex package drift test pass.

### US-5: Releases are not blocked by a missing macOS runner
As the maintainer, I want a plugin, template or gates tag to be released on its own checks, so a
GitHub capacity problem on macOS cannot block a release that does not touch the formula.

**Acceptance criteria:**
- AC-5.1: The Homebrew formula job runs on pushes to main, on pull requests and on `cli-v*` tags;
  on other release tags it is skipped, and the release guard accepts it skipped (a FAILED or
  CANCELLED formula job on a `cli-v*` tag still fails the guard).
- AC-5.2: The job has an explicit `timeout-minutes`, and `release-guard.test.py` covers: formula
  skipped on a plugin tag → guard passes; formula cancelled on a `cli-v*` tag → guard fails.

## Non-goals

- Changing which commands or files the guards protect, or any gate threshold.
- Resolving tools to absolute paths from a fixed PATH (a design change; the security review
  placed PATH shadowing out of scope because a repository that controls PATH can ship hooks).
- A preflight for OpenCode or Copilot: they have no shell guards to check.

## Open questions

None.
