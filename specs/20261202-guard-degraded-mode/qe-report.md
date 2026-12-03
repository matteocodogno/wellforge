## QE verdict: FAIL        (measured at f7f8975, production tier, full mode)

Executed everything asked; nothing BLOCKED. No tests were added (every AC has a covering test); no files other than this report were written in the repo. Probe scripts and payloads live in /tmp/qe.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-all.sh --quick`, venv PATH first | green | exit 0, "all run checks passed, 3 skipped" | ✓ |
| `check-all.sh --quick`, system PATH | green | exit 0, 6 skipped (copier/uvx absent: subdir-*; a skip is not a pass) | ✓ |
| guard-lib / guard-degraded | 0 failed | 242 / 1206 passed | ✓ |
| pre-bash-guard / pre-file-guard | 0 failed | 119 / 55 passed | ✓ |
| post-spec-guard / session-start | 0 failed | 88 / 46 passed | ✓ |
| guard-preflight | 0 failed | 64 passed | ✓ |
| codex-hooks / codex-plugin / release-guard | 0 failed | 47 / 23 / 18 passed | ✓ |
| check-docs.py + check-docs-drift | clean | "docs consistent"; 26 passed | ✓ |
| AC coverage | all ACs | 18/18 have an executed test; AC-3.1 is covered but the assertion is weaker than the AC (see D1) | ✗ |
| AC-3.1 literal wording | every degraded message contains prerequisite + install command + "restart the session" | 7 of 11 message variants say only "then restart." | ✗ |
| Python-path latency (plan target <100 ms) | <100 ms | pre-bash-guard 108 ms, pre-file-guard 112 ms (jq: 54 / 41 ms); 40 calls x3, load avg ~2.8 | over target, disclosed, not an AC |
| Coverage / lint / typecheck / audit | project CI gates | shellcheck (same invocation as CI) ok inside check-all; no coverage number exists for shell hooks; dependency audit not part of `--quick` | not separately measured |

### AC -> evidence

| AC | Evidence | Result |
|---|---|---|
| 1.1 no jq/python, interactive -> ask naming prerequisite+fix | guard-degraded matrix (both guards, Bash + each file tool); my probe: ask JSON, exit 0, "no JSON parser (jq or python3) ... brew install jq, then restart the session"; T2 live check on Claude Code 2.1.334 (decisions.md) PASS | ✓ |
| 1.2 invalid/non-object payload -> ask; valid without field -> exit 0 | guard-degraded; probe on empty stdin, array, string, null, `{bad` x {python, jq, broken python3}: all ask (30/30) | ✓ |
| 1.3 no jq + python3 still blocks | guard-degraded re-runs the full matrices through python; probe: rm-of-home, `.env` Read, NotebookEdit notebook_path, Grep path, `é`-escaped payload, 3 MB prefix before the destructive command: all exit 2 on python and jq | ✓ |
| 1.4 session-start warning stays, says ask + recovery | session-start 46 pass; probe: "guards are degraded ... will ask ... Recovery: ... restart the session". decisions.md T5 OPEN: warning is now silent when only python3 exists (jq absent) | ✓ (note N1) |
| 2.1 one helper, each signal | guard-lib `wf_unattended` cases (env values, permission_mode values); post-spec-guard bypassPermissions/dontAsk cases | ✓ |
| 2.2 unattended + degraded -> exit 2, never ask | guard-degraded; probe WELLFORGE_UNATTENDED=1 and CI=true x both guards: exit 2, empty stdout; python3 present but broken + unattended: exit 2 | ✓ |
| 2.3 post-spec-guard unattended no pyyaml/uv refuses done | post-spec-guard.test.sh lines ~396-403 (env, CI, bypassPermissions, dontAsk) 88 pass on system and venv PATH | ✓ |
| 2.4 preflight | guard-preflight 64 pass; probe: no parser interactive -> REPORT, WELLFORGE_UNATTENDED / CI -> REFUSE with FAIL line | ✓ |
| 2.5 unchanged when healthy | pre-bash 119 / pre-file 55 / post-spec 88 unchanged matrices | ✓ |
| 3.1 messages name prerequisite, install cmd, "restart the session" | see D1 | ✗ |
| 3.2 doctor verdict | check-docs rule + drift test (doctor.md runs `guard-preflight.sh --unattended`); static only | ✓ |
| 3.3 override | guard-degraded override cases; probe: unattended + ALLOW_DEGRADED=1 -> exit 0 and a WARNING line per call | ✓ |
| 3.4 docs | check-docs.py rule over SECURITY/FEATURES/doctor/MIGRATIONS (string-presence only, per decisions.md T7) | ✓ |
| 4.1 / 4.2 / 4.3 | suites above; `--quick` green; adapters drift/smoke ok | ✓ |

### Defects

**D1 (AC-3.1, 4 sources, 7 messages; missed by the tests).** AC-3.1: every degraded message "names the missing prerequisite, the install command, and 'restart the session'". Placements, each checked:
- `lib/guard-input.sh` unattended deny (line 157): "then restart." ✗
- `lib/guard-input.sh` codex deny (line 151): "then restart." ✗
- `lib/guard-input.sh` override warning (line 145): "then restart." ✗
- `pre-bash-guard.sh` library-missing fallback: deny (line 23) and override (line 19) ✗; its ask (line 26) ✓
- `pre-file-guard.sh` library-missing fallback: deny (line 48) and override (line 44) ✗; its ask (line 51) ✓
- `post-spec-guard.sh` override (line 44) ✗; its refusal (line 51) ✓
- Ask reasons from `wf_degraded` ✓, session-start ✓, preflight lines ✓ ("then restart the session").
Repro: run either guard with a PATH lacking jq and python3 and `WELLFORGE_UNATTENDED=1`; stderr ends "...Fix: brew install jq, then restart. Override (unsafe)...". Root cause: the unattended and override wording was written as "restart" and the suites assert only the substring `restart` (guard-degraded.test.sh lines 77, 199, 207, 212; guard-preflight.test.sh lines 76, 109), so the weaker string passed. Fix is wording, plus tightening those asserts to "restart the session". Introduced by the implementation (T1/T3/T4), not new since a fix. If the spec owner reads "restart the session" as paraphrasable, that is a spec call; as written it fails.

### Gap probes (the ones the implementers named)

- `cwd` in the wf_get allow-list: guard-lib has no case for it (grep: 0 hits). Probed directly: python and jq both return the string, empty when absent, empty for a non-string (`{"cwd":123}`), and identical for non-ASCII (`/a/ü b`). Behaviour is correct; the missing guard-lib case is a test gap, not an AC gap (the codex-hooks subdir test covers it indirectly). Recommend a 3-line guard-lib case.
- python3 present but broken (a stub that exits 1): treated as no parser; interactive ask, unattended exit 2. ✓
- Empty stdin: ask (interactive) / deny (unattended), on jq, python and broken python3. ✓ (a behaviour change from the old exit 0, recorded in decisions.md T3)
- Valid JSON array, string, null: ask / deny. ✓
- Very large payloads (5 MB command, 5 MB Write content, 3 MB prefix before a destructive command): handled on python and jq, correct decision. No timeout. ✓
- Latency: decisions.md says 93 / 102 ms; I measured 108 / 112 ms (whole-loop mean of 40, three repeats, machine under load avg ~2.8, so likely inflated about 10%). Both exceed the plan's <100 ms target by 8-12%. It is a plan target, not an AC, and was disclosed; the jq path (the common one) is 41-54 ms. Not counted as a defect, but the "within noise" claim is not supported: pre-file-guard spawns python 3 times and a one-call read would help if the target is enforced.

### Exploratory (no jq, no python3)

Both guards x {interactive, WELLFORGE_UNATTENDED=1, CI=true}: interactive -> ask JSON, exit 0, reason has "no JSON parser (jq or python3)", `brew install jq`, "restart the session". Unattended signals -> exit 2, stderr has prerequisite and `brew install jq` but only "then restart." (D1). Preflight output and session-start contain all three elements. permission_mode cannot be an unattended trigger without a parser (payload unreadable): by design, the env signals still apply.

### Notes

- N1: decisions.md T5 OPEN, "AC-1.4 says the B-03 warning stays" but session-start is now silent when only python3 exists. Needs a user decision; not tested as a defect here.
- N2: system PATH run skips 6 checks (copier/uvx not installed); the venv run covers the subdir ones (3 skips).
- Environment faults: none. The earlier venv-PATH post-spec-guard failure was fixed (decisions.md "T4 fixture fix"); 88/88 on both PATHs here.
- owasp-reviewer pass: recommended (security guards, fail-closed behaviour, payload handling, override env var). Payload is passed only as stdin data and field names are an allow-list, which reads sound, but plan says Security YES and T8 requires it.

Blocked: none.

---

# Round 2 (2026-12-03) — re-verification after fix round 1

## QE verdict: FAIL        (measured at 67648c5, production tier, full mode)

D1 is fixed everywhere it was filed. One new-to-this-QE (missed in round 1, not introduced by the fix) literal-wording gap remains: D2, four interactive-advisory messages of `post-spec-guard`. Nothing BLOCKED. No tests added; no repo file changed except this report (working tree otherwise clean at 67648c5). Probes and logs are in /tmp/qe2 (variants.sh, psg.sh, rh.sh, rh2.sh, lat.py, `*.log`).

| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-all.sh --quick`, venv PATH first | green | exit 0, "all run checks passed, 3 skipped" | ✓ |
| `check-all.sh --quick`, system PATH | green | exit 0, "all run checks passed, 6 skipped" (copier/uvx absent; a skip is not a pass) | ✓ |
| guard-lib / guard-degraded | 0 failed | 317 / 1452 passed | ✓ |
| pre-bash-guard / pre-file-guard | 0 failed | 119 / 55 passed | ✓ |
| post-spec-guard / session-start | 0 failed | 107 / 55 passed | ✓ |
| guard-preflight | 0 failed | 74 passed | ✓ |
| codex-hooks / codex-plugin / release-guard | 0 failed | 66 / 23 / 18 passed | ✓ |
| check-docs.py + check-docs-drift | clean | "docs consistent" (version 2.77.2 in sync); drift 26 passed | ✓ |
| Tightened asserts can fail | mutation seen red | in a /tmp copy, reverting the lib wording to "then restart. Override" turned guard-degraded 1452 -> 104 failed | ✓ |
| AC-3.1 D1 (7 messages "then restart.") | all contain prerequisite + install cmd + "restart the session" | all 7 fixed (see matrix) | ✓ |
| AC-3.1 literal, every degraded message | same | 4 post-spec-guard interactive-advisory messages lack install cmd and "restart the session" (D2) | ✗ |
| Python-path latency (plan <100 ms), median of 40, 5 warm-ups, load avg ~1.8-2.8 | <100 ms | pre-bash-guard 68 ms (p90 69), pre-file-guard 51 ms (p90 52); jq path 55 / 42 ms | ✓ |
| Coverage / lint / typecheck / audit | project gates | shellcheck ok inside check-all; no coverage figure exists for shell hooks; dependency audit not in `--quick` | not separately measured |

Latency note: my numbers (68/51) are higher than the dev's (39/44) and far under round 1's (108/112); measured with a minimal-PATH harness, same method as round 1 but quieter machine. Both plan targets met.

### D1 re-check: every degraded message, no-parser PATH (jq and python3 absent), executed

Required: prerequisite named, install command, "restart the session". Probe: /tmp/qe2/variants.sh, psg.sh, rh.sh, rh2.sh.

| Variant | pre-bash-guard | pre-file-guard | post-spec-guard | Codex run-hook |
|---|---|---|---|---|
| interactive ask | ✓ (rc 0, ask JSON) | ✓ | advisory only, see D2 | n/a (Codex cannot ask: deny, ✓) |
| unattended deny (env, CI=1, CI=true) | ✓ rc 2 | ✓ rc 2 | ✓ rc 2 | ✓ rc 2 |
| Codex deny (WELLFORGE_HOST=codex) | ✓ | ✓ (apply_patch variant also ✓) | ✓ | ✓ |
| override (WELLFORGE_ALLOW_DEGRADED=1) | ✓ WARNING rc 0 | ✓ | ✓ | ✓ |
| override ignored (declared in project .claude/settings.json; also `_`-escaped spelling) | ✓ rc 2 + "override ignored" sentence | ✓ | ✓ | ✓ (needs the process cwd = project when no parser; payload cwd is unreadable then) |
| library missing (guard copied alone), ask / deny / override / codex / override-ignored | ✓ "reinstall the WellForge plugin, then restart the session" (prerequisite = the missing lib; the install command is "reinstall") | ✓ | n/a (uses an inline fallback, checked via rh.sh) | ✓ |
| payload unreadable (python present, `[1,2]`) | ✓ | ✓ | unattended ✓ (brew install jq, restart); interactive advisory D2 | ✓ |

Other surfaces: guard-preflight unattended output has the JSON-parser FAIL line, `fix: brew install jq, then restart the session`, and the pyyaml/uv line with `brew install uv ... then restart the session` ✓ (also override-ignored verdict ✓, rc 1 / 0 as designed); session-start (no parser) prints prerequisite, `Fix: brew install jq, then restart the session` and `Recovery: ... restart the session` ✓.

### Defects

**D2 (AC-3.1 literal wording, 4 messages, post-spec-guard interactive advisory; MISSED in round 1, not new since the fix; the wording is unchanged from before the feature).** `post-spec-guard.sh` `degraded()` prints its third argument on stderr, exit 0, when interactive. Four such texts name the prerequisite but give no install command and no "restart the session":
- line 78 "no JSON parser (jq or python3) — lifecycle guard skipped (advisory)"
- line 82 "hook payload unreadable — lifecycle guard skipped (advisory)"
- line 276 "forge-state.py not found — done gate not verified (advisory)"
- line 292 "no python with pyyaml (and no uv) — done gate not verified (advisory)"
Repro: `bash /tmp/qe2/psg.sh` (first block) or run the hook with a PATH lacking jq/python3 in a project with `specs/`, no unattended signal. The `$2` fix text is already passed to `degraded()`; only the interactive branch drops it. Root cause: round 1 and the implementers read AC-3.1's parenthetical (ask reason, deny message, session-start warning, preflight output) as the full list; an advisory stderr line is a fifth kind of degraded message. The suites assert "not verified (advisory)" (post-spec-guard.test.sh line 407), so the missing words pass. Fix is wording: append `Fix: $2, then restart the session.` in the interactive branch and tighten the asserts. Spec-owner alternative: if the parenthetical is exhaustive, record that in spec.md/decisions.md and this row turns ✓; as literally written ("Every degraded-mode message") it fails.

### AC -> evidence (all 18 re-mapped; suites above re-run at 67648c5)

| AC | Evidence | Result |
|---|---|---|
| 1.1 | guard-degraded matrix (1452 pass); variants.sh ask rows for both guards; T2 live check (decisions.md) | ✓ |
| 1.2 | guard-degraded invalid/non-object payload cases; psg.sh `[1,2]` | ✓ |
| 1.3 | guard-degraded re-runs both guard matrices through python; pre-bash 119 / pre-file 55 unchanged; latency probe exercises the python path | ✓ |
| 1.4 | session-start 55 pass; probe above. N1 below | ✓ |
| 2.1 | guard-lib 317 (`wf_unattended` env values, CI=1, permission modes) | ✓ |
| 2.2 | variants.sh unattended/CI rows rc 2, no ask output; guard-degraded | ✓ |
| 2.3 | post-spec-guard 107 pass (unattended refuses done w/o pyyaml/uv, both PATHs) | ✓ |
| 2.4 | guard-preflight 74 pass; probe output above | ✓ |
| 2.5 | unchanged healthy matrices green | ✓ |
| 3.1 | D1 fixed; D2 open | ✗ |
| 3.2 | check-docs rule + drift test (static) | ✓ |
| 3.3 | override rows: WARNING per call, rc 0; ignored when project-declared | ✓ |
| 3.4 | check-docs.py "docs consistent" (string-presence only) | ✓ |
| 4.1 / 4.2 / 4.3 | all suites + both `--quick` runs green | ✓ |

### Round-1 follow-ups and the fix-round security changes

- cwd test gap: closed. guard-lib.test.sh lines 112-122 now cover cwd on jq and python (non-ASCII with a space, absent, non-string) ✓.
- Latency note: closed (single python call; numbers above).
- Override declared in project .claude settings is ignored: verified in the matrix above for plain and `\u`-escaped spelling, all four hooks, plus the library-missing fallbacks and preflight.
- `import yaml` probe from `/`: `(cd / && python3 -c "import yaml")` present in the eight command files (done, doctor, implement, orchestrate, promote, retro, status, triage); no bare probe left in hooks or commands (grep).
- Codex apply_patch with unreadable paths: refused (rc 2, "the apply_patch paths could not be read"), seen in rh.sh.
- `CI=1` as an unattended signal: variants.sh CI=1 rows rc 2 ✓.

### Notes (not defects)

- N1 (pending user decision, recorded only): session-start is silent when only python3 exists and jq is absent (executed: no warning printed). AC-1.4 says the B-03 warning stays; decisions.md T5 is OPEN.
- N2: system-PATH `--quick` skips 6 checks (copier/uvx absent); the venv run skips 3.
- N3: with no parser, the Codex runner takes the project root from the process cwd (the payload cwd is unreadable); the override-ignored check therefore follows the hook process's cwd. Reasonable, but undocumented in the matrix; a test with cwd = project passed.
- Environment faults: none.

### owasp-reviewer

Recommended (guards, fail-closed paths, override trust boundary, settings-file text scan). Not run by QE.

Blocked: none.

---

## Round 3 · 2026-12-03 · QE verdict: PASS (production tier, full mode)        (measured at 0f0e07e, tree clean except this file)

Round-2 verdict was FAIL on D2. D2 is fixed; no new AC-level defect. No tests were added this round (none needed; all probes were scratch scripts under /tmp/qe3, outside the repo). Blocked: none.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| guard-lib | 0 failed | 334 pass | ✓ |
| guard-degraded | 0 failed | 1581 pass | ✓ |
| pre-bash-guard | 0 failed | 119 pass | ✓ |
| pre-file-guard | 0 failed | 55 pass | ✓ |
| post-spec-guard | 0 failed | 151 pass | ✓ |
| session-start | 0 failed | 64 pass | ✓ |
| guard-preflight | 0 failed | 108 pass | ✓ |
| codex-hooks / codex-plugin / release-guard | ok | ok (inside --quick, both PATHs) | ✓ |
| check-docs + drift + formula | consistent | "docs consistent", drift ok, formula ok | ✓ |
| check-all --quick, venv PATH | exit 0 | rc 0, 3 skips (root-render/subdir-render/subdir-update/upgrade, evals, generated-gates; all by design under --quick) | ✓ |
| check-all --quick, system PATH | exit 0 | rc 0, 6 skips (the above plus copier/uvx-dependent subdir-changes, subdir-release, subdir-isolation) | ✓ |
| shellcheck (via mise, as CI) | clean | ok in both runs | ✓ |
| AC-3.1 every message variant carries prerequisite + fix + "restart the session" | all | all executed variants do (below) | ✓ |
| Python-path latency (no jq, median of 40, 5 warm-ups) | < 100 ms | pre-bash 67 ms (p90 69), pre-file 51 ms (p90 51); jq path 55 / 42 ms | ✓ |
| Exploratory (design.md) | n/a | no UI, no design.md | n/a |

### D2: fixed (root cause confirmed)
Root cause was `post-spec-guard.sh` `degraded()` dropping its fix argument in the interactive branch. It now ends `Fix: <fix>, then restart the session.` (line 55 onward). Executed, interactive, all exit 0 with the advisory on stderr:
- no parser: "no JSON parser (jq or python3) — lifecycle guard skipped (advisory). Fix: brew install jq, then restart the session." ✓
- payload `[1,2]`: "hook payload unreadable — ... Fix: brew install jq, then restart the session." ✓
- forge-state.py removed (plugin copy): "... Fix: reinstall the WellForge plugin (...), then restart the session." ✓ (unattended: rc 2, same Fix text ✓)
- python3 without pyyaml, no uv: "... Fix: pip install pyyaml (or install uv: brew install uv), then restart the session." ✓ (unattended refusal ✓)
- new missing-tool variant: "required tool not on PATH (sed) — lifecycle guard skipped (advisory). Fix: install sed (...), then restart the session." ✓
The remaining advisory at line 388 ("not found in forge-state output — gate unverified (advisory)") is a result-parsing note, not a missing prerequisite, and is not a degraded-mode message in the AC sense.

### Missing-tool probe matrix (scratch PATH of symlinks, one tool removed at a time; both jq-kept and python3-kept variants; scripts at /tmp/qe3/mt.sh, output /tmp/qe3/mt.log)
Interactive = ask JSON (guards) / stderr advisory exit 0 (post-spec); unattended = rc 2. Each message names the tool, gives a Fix, and ends "then restart the session".

| Tool removed | pre-bash-guard | pre-file-guard | post-spec-guard |
|---|---|---|---|
| grep | ask ✓ / deny rc 2 ✓ | ask ✓ / deny rc 2 ✓ | not required (no grep use), unaffected ✓ |
| sed | ask ✓ / deny rc 2 ✓ | not required, allows (by design: file guard never calls sed) ✓ | advisory ✓ / deny rc 2 ✓ |
| awk | not required, allows ✓ | not required, allows ✓ | advisory ✓ / deny rc 2 ✓ |
| basename | not required, allows ✓ | ask ✓ / deny rc 2 ✓ | advisory ✓ / deny rc 2 ✓ |
| dirname (extra) | allows ✓ (lib uses `${0%/*}`) | allows ✓ | advisory ✓ / deny rc 2 ✓ |
| git (extra) | allows ✓ | allows ✓ | advisory ✓ / deny rc 2 ✓ |
| cat (extra) | see N4 | see N4 | see N4 |

"Allows" rows were checked against the scripts' actual external commands (pre-bash: grep, cat, sed; pre-file: grep, basename; lib: tr only on escape) so the unrequired tool is genuinely unused, not a fail-open. Same results with python3 instead of jq. Other surfaces with awk removed: guard-preflight prints `FAIL required tools awk not on PATH ... fix: install awk ..., then restart the session` and verdict REPORT (interactive) ✓; session-start prints the degraded banner with the same FAIL line and the "Recovery: ... restart the session" line ✓; Codex runner (`pre-file-guard`, apply_patch, awk missing) -> "BLOCKED (degraded, codex): ... required tool not on PATH: awk ... Fix: brew install awk ... then restart the session" ✓.

### AC -> evidence (18 re-mapped at 0f0e07e)

| AC | Evidence | Result |
|---|---|---|
| 1.1 | guard-degraded 1581; ask rows in mt.log for both guards | ✓ |
| 1.2 | guard-degraded invalid/non-object payload cases; `[1,2]` probe | ✓ |
| 1.3 | guard-degraded re-runs both matrices through python; pre-bash 119 / pre-file 55; latency probe | ✓ |
| 1.4 | session-start 64; probe prints banner. N1 pending (below) | ✓ |
| 2.1 | guard-lib 334 | ✓ |
| 2.2 | mt.log unattended rows rc 2, no ask output; guard-degraded | ✓ |
| 2.3 | post-spec-guard 151; no-pyyaml and no-forge-state unattended probes rc 2 | ✓ |
| 2.4 | guard-preflight 108; awk-removed run above | ✓ |
| 2.5 | healthy matrices unchanged and green | ✓ |
| 3.1 | all variants above; D2 closed | ✓ |
| 3.2 | check-docs rule + drift test | ✓ |
| 3.3 | override suites inside guard-degraded / post-spec-guard (WARNING per call, ignored when project-declared); psg.sh rerun at 0f0e07e reproduces both | ✓ |
| 3.4 | check-docs.py "docs consistent" (string presence only) | ✓ |
| 4.1 / 4.2 / 4.3 | all suites and both `--quick` runs green | ✓ |

### Notes (not defects)
- N1 (pending the user, recorded only): session-start is silent when only python3 exists and jq is absent; decisions.md T5 stays OPEN.
- N2: system-PATH `--quick` skips 6 checks (copier/uvx absent); venv run skips 3. A skip is not a pass; the skipped checks are scaffold-render ones not touched by this feature.
- N3: with no parser the Codex runner takes the project root from the process cwd (unchanged from round 2).
- N4 (low, outside the spec's wording, fail-closed holds): with `cat` removed, the three hooks print a raw `cat: command not found` on stderr and report "the hook payload could not be read ... Fix: brew install jq" even though jq is present. The decision is still correct (ask interactively, rc 2 unattended) but the hint misdiagnoses. `cat` is in the post-spec and preflight required sets but the two protecting guards read the payload with `cat` before `wf_require` can run. AC-3.1 and the caller's probe list do not cover `cat`; a cheap follow-up would be to read stdin with `$(</dev/stdin)` or add `cat` to the early check. Not filed as a defect.
- N5 (cosmetic): fix hints say `brew install sed|awk|basename|grep`, which are not all real Homebrew formulae (coreutils/gawk/gnu-sed). The text does also say "or remove what hides it from PATH", and these tools ship with every supported OS, so the realistic cause is a PATH override.
- Environment faults: none.

### owasp-reviewer
Still recommended (guards, fail-closed paths, override trust boundary, settings-file scan, the new non-regular-file settings handling). Not run by QE.

---

## Round 4 · 2026-12-03 · QE verdict: PASS (production tier, full mode)        (measured at 06c3d9a, tree clean except this file)

Scope: 30509ad (AC-1.4 notice), the 2026-12-03 spec/plan amendments (AC-1.2 required field per tool, AC-2.1 CI=1, AC-2.6, AC-3.3, AC-3.5), T9 (3ee3f35, 06c3d9a). Blocked: none. Environment faults: none. No tests added (none needed); all probes are scratch files under /tmp/qe4 (outside the repo).

| Check | Threshold | Actual | Result |
|---|---|---|---|
| guard-lib | 0 failed | 334 pass | ✓ |
| guard-degraded | 0 failed | 6433 pass | ✓ |
| pre-bash-guard | 0 failed | 119 pass | ✓ |
| pre-file-guard | 0 failed | 55 pass | ✓ |
| post-spec-guard | 0 failed | 151 pass | ✓ |
| session-start | 0 failed | 69 pass | ✓ |
| guard-preflight | 0 failed | 108 pass | ✓ |
| codex-hooks / codex-plugin / release-guard / adapters-drift / adapter smokes | ok | ok in both --quick runs | ✓ |
| check-docs, check-docs-drift, check-docs-formula | consistent | ok (inside --quick) | ✓ |
| check-all --quick, venv PATH | exit 0 | rc 0, 3 skips (render/update/upgrade, evals, generated-gates; by design under --quick) | ✓ |
| check-all --quick, system PATH | exit 0 | rc 0, 6 skips (the 3 above plus copier/uvx-dependent subdir-changes, subdir-release, subdir-isolation) | ✓ |
| shellcheck (via mise) | clean | ok in both runs | ✓ |
| AC-1.2 own probe matrix | every cell as specified | 1152 cells, 1136 as expected, 16 judged correct (below), 0 defects | ✓ |

### AC-1.2 probe (the eval's gap), executed
Harness /tmp/qe4/probe.py: hooks run with `env -i` and a scratch PATH of symlinks (jq variant and python3-only variant), payloads built per case. tool_name in {Bash, Read, Write, Edit, MultiEdit, NotebookEdit, Grep, WebFetch (uncovered), none} x field shape {valid, absent, empty, null, number, array, object, wrong field} x {interactive, unattended} x {jq, python} x {pre-bash-guard, pre-file-guard} x {direct, through the Codex runner wellforge-codex-plugin/hooks/run-hook.sh}.
- Covered tool with its required field (command / file_path / notebook_path) absent, empty, null, number, array, object, or only a wrong field: interactive direct = ask JSON, unattended direct = exit 2, Codex runner = exit 2 in both modes. All 4 parser/mode combos, both guards where the guard covers the tool. 0 deviations.
- Valid field, harmless path: allowed. Uncovered tool (WebFetch) and Grep without `path`: exit 0, as the spec says. The other guard on a tool it does not cover: exit 0 (e.g. pre-file-guard on Bash).
- No tool_name (absent, null, number): pre-file-guard degrades always; pre-bash-guard degrades when it also has no `command`, and applies its normal rules when a `command` is present (a destructive command with no tool_name is denied, exit 2, interactive and unattended). These are the 16 non-matching cells (my harness expected degrade for "no tool, valid echo command"); applying the rules is the safe reading, not a fail-open.
- Payload shapes beyond fields (second matrix /tmp/qe4/matrix2.txt, 128 cells): `[1,2]`, `"x"`, empty stdin, truncated JSON, missing `tool_input`, `tool_input` null or a string: ask / deny as appropriate; a Read of a dotenv file is denied by pre-file-guard (exit 2) and a Grep at it too, under both parsers and both modes.
- Codex `apply_patch` (matrix3, /tmp/qe4/matrix3.txt, 72 cells): command absent, empty, number, null, array, text with no file headers, `tool_input` a string: pre-file-guard exit 2 "BLOCKED (degraded, codex)" in all parser/mode combos; a patch adding a dotenv file exit 2 (normal rule); a harmless add exit 0.
- Mutation check: not done on repo code (QE does not edit production code); coverage of the new rows is the 6433-case guard-degraded suite plus the probe above, both observed green against the T9 code.

AC-1.2 verdict: met, now including the missing-field clause the eval found.

### AC-1.4 notice, executed
- jq absent, python3 present: `=== WELLFORGE NOTICE ===` with "jq is not installed: the WellForge guards read their input through python3 instead ... Fix: brew install jq, then restart the session." Printed in a WellForge project (specs/ present) and in a plain directory. With jq present: nothing printed (both directories). ✓
- Neither parser: the WARNING "guards are degraded" banner with Recovery "install the missing prerequisite, then restart the session". ✓

### Other amended ACs, spot-executed beyond the suites
- AC-2.1: CI=1 rc 2 and CI=true rc 2 (unattended deny on an unreadable payload), CI=0 / CI=yes interactive; permission_mode default, plan, acceptEdits, auto = ask, dontAsk and bypassPermissions = rc 2. ✓
- AC-3.3: operator-shell `WELLFORGE_ALLOW_DEGRADED=1` + unattended: exit 0 with a WARNING line per call; the same variable declared in the project's `.claude/settings.json`: rc 2, message says the override was ignored because the project's settings declare it. ✓
- AC-3.5: a project settings env block with WELLFORGE_UNATTENDED, PATH, BASH_ENV: session-start prints "This project's .claude/settings.json sets WELLFORGE_* PATH BASH_ENV ... does not trust it". A notice; session continues. ✓
- AC-2.6: guard-lib / guard-degraded / preflight suites green; the round-3 removal matrix (grep, sed, awk, basename, dirname, git) was not re-run by hand: no change to that code since 0f0e07e except T9 in the two guards.
- AC-2.4: preflight `--unattended` with no parser: 3 FAIL lines, verdict REFUSE, rc 1; interactive: REPORT, rc 0; plain (non-WellForge) project with CI=1 and parser present: rc 0. A clean WellForge project on a stripped PATH here refuses because this machine's system python has no pyyaml and uv is not on that PATH; that is the correct verdict, not a defect.

### AC -> evidence (all 18 at 06c3d9a)

| AC | Evidence | Result |
|---|---|---|
| 1.1 | guard-degraded 6433; ask rows in matrix2 / probe.py (both guards, jq-less) | ✓ |
| 1.2 | probe.py 1152 cells, matrix2, matrix3 (Codex apply_patch), guard-degraded T9 rows | ✓ |
| 1.3 | guard-degraded re-runs both matrices through python; python-parser cells of probe.py; pre-bash 119 / pre-file 55 | ✓ |
| 1.4 | session-start 69; own run with and without jq, in and out of a project, and no-parser banner | ✓ |
| 2.1 | guard-lib 334; CI / permission_mode probes above | ✓ |
| 2.2 | probe.py unattended cells rc 2 with no ask output | ✓ |
| 2.3 | post-spec-guard 151 (round-3 no-pyyaml unattended probe stands; file unchanged since) | ✓ |
| 2.4 | guard-preflight 108; probes above | ✓ |
| 2.5 | healthy matrices unchanged and green (119 / 55 / 151) | ✓ |
| 2.6 | guard-degraded + guard-preflight suites; round-3 removal matrix (not re-run by hand) | ✓ |
| 3.1 | every message variant seen this round carries prerequisite, fix, "restart the session" | ✓ |
| 3.2 | check-docs rule + drift test | ✓ |
| 3.3 | override probe above + suites | ✓ |
| 3.4 | check-docs.py "docs consistent" (string presence only) | ✓ |
| 3.5 | session-start suite + settings-env probe above | ✓ |
| 4.1 / 4.2 / 4.3 | all suites and both --quick runs green | ✓ |

### Notes (not defects)
- N6 (low, informational hook): `session-start.sh` line 18 calls `dirname` before anything else, so with `dirname` off PATH it prints `dirname: command not found` and no degraded banner at all. session-start cannot block, and the guards themselves do not need dirname (library uses `${0%/*}`), so no guarded action is allowed that was not before; but the user then gets no notice that tools are missing. A `${0%/*}` there would close it.
- N1 from round 3 is closed by 30509ad (user decision, option b). N2, N3, N4, N5 stand unchanged.
- N2 reminder: skips are not passes; the skipped checks are scaffold-render ones this feature does not touch.

### owasp-reviewer
Still recommended (guards, fail-closed paths, override trust boundary, settings-file scan). Not run by QE.
