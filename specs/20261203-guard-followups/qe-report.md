## QE verdict: PASS (advisory mode, rigor mvp — coverage not measured)        (measured at f8f67c1, working tree clean)

Nothing was blocked: every check below executed. The Linux CI runner could not be run here (macOS host only); see Observations.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| Hook suites (14 `.test.sh` + guard-preflight), CI unset and `CI=true` | all pass | 30/30 runs rc=0; guard-degraded 6458 passed, 0 failed; override-copies 78/78 | ✓ |
| scripts/tests codex-hooks, codex-plugin, release-guard (30), adapters-drift, CI unset and `CI=true` | all pass | 8/8 runs rc=0 | ✓ |
| Adapter smoke copilot 6/6, opencode 6/6, codex 7/7, CI unset and `CI=true` | all pass | 6/6 runs pass | ✓ |
| `scripts/check-all.sh --quick` (includes shellcheck via mise, all suites above, release.test.sh) | exit 0 | exit 0; 3 skipped (render/upgrade, prompt evals, generated-gates; not touched by this change) | ✓ |
| Lint / typecheck | no findings | shellcheck ok via check-all; no ruff/actionlint installed here, workflow YAML parsed with pyyaml | ✓ |
| Security floor: secret scan on the diff b152c37..HEAD | none | no credential-shaped strings; gitleaks/semgrep not installed, so a regex scan only | ✓ (regex only) |
| Coverage | advisory at mvp | not measured; the suites are shell/python self-tests | ADVISORY |
| macOS-only assertions in added test code | none | grep for `sed -i ''`, `stat -f`, `date -j`, `/Users/`, `/opt/homebrew`, `readlink -f` over the added lines: none | ✓ |

### AC to evidence

| AC | Evidence (executed) | Result |
|---|---|---|
| 1.1 | Own probes in `/tmp/qe-out/probe.sh`. NotebookEdit with secret `notebook_path` and harmless `file_path` gave exit 2. NotebookEdit with harmless `notebook_path` and a stray secret `file_path` gave 0. Grep with a secret `path` gave 2; Grep with a harmless `path` and a stray secret `file_path` gave 0. Read with a secret `file_path` gave 2; Read with a harmless `file_path` and secrets in the foreign fields gave 0. Write with a secret `file_path` gave 2. Also pinned in pre-file-guard.test.sh and guard-degraded. | ✓ |
| 1.2 | `Bash`, `bash`, `BASH`, `BaSh` with a destructive command gave 2, and with a benign command gave 0. Read without a command gave 0. `hooks.json` matcher is `Bash`, the Codex generator's is `^Bash$`, and guard-degraded.test.sh pins both. | ✓ |
| 1.3 | guard-degraded 6458/0 (the 6433 baseline plus the new cases). pre-bash, pre-file and codex-hooks suites pass. | ✓ |
| 2.1 | With a PATH that has no `cat`: pre-bash-guard blocks a destructive command (2) and allows a benign one (0). pre-file-guard blocks a secret read (2) and allows a normal one (0). The committed Codex runner blocks (2) and allows (0). session-start exits 0. Neither stdout nor stderr says "install jq". | ✓ |
| 2.2 | With grep, sed or basename missing, unattended runs refuse with "required tool not on PATH: <tool> … Fix: restore the system directories (/usr/bin, /bin) on PATH, then restart the session". The preflight prints the same fix for a missing grep. No `brew install sed\|awk\|grep\|basename` remains in the plugin, adapters or docs. `wf_install_pkg_hint` is removed with no remaining callers. Guards only require the tools they use (awk, dirname, cat and git absent: guards still decide normally, which is as before). | ✓ |
| 2.3 | Launched as `bash <name>` from their own directory: pre-bash-guard (blocks destructive, allows benign), pre-file-guard (blocks a secret, allows normal), post-spec-guard, session-start and guard-preflight (report and `--unattended`, verdict ALLOW) all work. The shipped Codex package runner started by bare name from `wellforge-codex-plugin/hooks` exits 0 on a benign call and 2 on a destructive one, not 1. No `dirname "$0"` is left in guards, session-start, runner or preflight. | ✓ (see Observation 1) |
| 2.4 | A project `.claude/settings.json` with `env: {"BASH_FUNC_grep%%": ...}` makes session-start print "sets BASH_FUNC_* in its env block". A control with `env: {FOO}` prints no such notice. session-start.test.sh pins it. | ✓ |
| 3.1 | override-copies.test.sh: 78/78 against six extracted copies. Mutated scratch copies (via `WF_COPIES_ROOT`) failed as required. Removing the `\u` rule from the runner gave 5 failures, from the preflight 3, from post-spec 3. Replacing post-spec's unreadable-file rule with a plain `-f` test gave "copy 'spec' agrees with the library on: unreadable", 1 failure. The test is also listed in check-all's required suites and the CI hook-fixtures job. | ✓ |
| 4.1 | The Codex package ships `.codex/wellforge/scripts/guard-preflight.sh`, byte-identical to the plugin's. In a generated Codex project (smoke `--keep`), the preflight run from its own directory and by absolute path finds `.codex/wellforge/hooks/scripts` (4/4 guards) and prints `verdict: ALLOW`. The generated wf-doctor SKILL.md runs it in report mode and with `--unattended`. | ✓ |
| 4.2 | The generated OpenCode (`wf-doctor.md`) and Copilot (`wf-doctor.prompt.md`) doctors contain "guard preflight: not applicable — this adapter's guards are not shell hooks reading JSON with jq", and not "preflight unavailable". | ✓ |
| 4.3 | Smoke tests 6/6, 6/6, 7/7 and adapters-drift pass, with `CI` unset and with `CI=true`. | ✓ |
| 5.1 | ci.yml parsed: `formula.if` is `pull_request || refs/heads/main || startsWith(refs/tags/cli-v)`. The release-guard step skips only `formula` and only when the result is skipped and the tag is not `cli-v`. SKIPPED, CANCELLED and FAILED on a `cli-v` tag fail. | ✓ |
| 5.2 | `timeout-minutes: 30`. release-guard.test.py has 30 cases, including formula skipped on plugin, gates and template tags (pass), skipped on `cli-v` (fail), cancelled on `cli-v` (fail), failed on `cli-v` and on a plugin tag (fail), cancelled on a plugin tag (fail), success on `cli-v` (pass). All pass. | ✓ |

Also: the tree is clean, T6's docs are present (PLUGIN-MIGRATIONS has a `2.78.1` entry with "Action: none"), and the committed Codex package scripts match the plugin's.

Defects: none.

Environment faults: none.

Blocked: none. The three `--quick` skips are outside this change.

### Observations (not defects)
1. AC-2.3 says "No hook or script calls `dirname` on its decision path". `post-spec-guard.sh` (lines 116 and 151) still calls `dirname "$FILE"` on the edited file's path, and decisions.md records that it requires `dirname` on PATH. It is not on `$0` and it is PATH-checked, so I read AC-2.3 as being about the script's own directory, which is satisfied. If the AC is meant literally, that is a spec ambiguity for the caller to settle.
2. The `adapters/codex/hooks/run-hook.sh` source template exits 1 ("hook script missing") when run from its source directory, because `scripts/` only exists in the generated package. The committed package runner is the shipped artifact and passes.
3. Linux was not run here. The tests use no macOS-only commands (grep above), but the GitHub run on ubuntu is the confirmation. The unreadable-file probes need a non-root runner, which GitHub's is.
4. Only a regex scan was possible for secrets (no gitleaks/semgrep installed). CI's own scanners are the real gate.

Tests added by QE: none. The existing tests already cover each AC, and the mutation checks above were done in scratch copies under `/tmp/qe-out/` (nothing in the repo changed). No commit, no push, no paid evals.

owasp-reviewer: recommended before release, since the change touches guard input handling and the trust check, though it adds no new dependencies.
