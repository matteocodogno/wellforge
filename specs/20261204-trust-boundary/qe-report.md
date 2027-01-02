## QE verdict: PASS (scope: targeted, measured at ec08898bc2cfaa20bf0008b84734c3e48cc0a684)

Scope: the `versions.json` representation change only (`reason_codes_added` from a map to a list of `{"code","meaning_sha256"}`). The secret-scan row is PENDING (the main loop runs it) and does not count toward this verdict; until it is filled the done gate stays open. HEAD equalled REV, tree clean at start. Comparison baseline: local branch `archive/wf004-contract-d2377c4`.

| Check | Expected | Actual | Result |
|---|---|---|---|
| Representation only: codes, order, meanings, digests vs archive | identical | 22 codes, same order, each `(code, digest)` pair equal to the archive map entry; `version`, `date`, `stability`, `reason_codes_retired` and every other key equal; every new entry has exactly `{code, meaning_sha256}` | pass |
| Other contract files vs archive | untouched | `reason-codes.json`, both schemas, `vocabulary.json`, `examples/` byte-identical; diff is CONTRACT.md (+3/-2, wording), `handoff/wf010.json` (source.commit only), `versions.json`, the test (+16/-6), decisions.md | pass |
| `trust-contract.test.py` (AC T1-T4 serve) | all green | 59 passed, 0 failed, 0 skipped | pass |
| Ledger mutants on the new shape (copy of REV in the scratchpad, real tree never mutated) | each caught | killed: digest flipped, code dropped from versions, code added twice, ledger meaning edited, ledger code removed, ledger code renamed, code retired in versions only (ledger still active) | pass |
| New shape check | catches map, extra key, renamed key, non-hex digest | all four killed, plus three I added: upper-case hex, 2-char digest, a bare string entry (7/7, message "must be a list of {code, meaning_sha256}") | pass |
| Mutant that survives | none behavior-relevant | reversing the order of `reason_codes_added` survives: order is not asserted, and it was not asserted on the archive's map either (dict equality). Not a regression; accepted, noted for S1 if order is meant to be contractual | accepted |
| `harness-contract.test.py` | green | 51 passed, 0 failed | pass |
| `check-docs.py` | consistent | "docs consistent" (23 commands, 27 skills, 2 MCP servers, version 2.84.1 in sync) | pass |
| `scripts/check-all.sh --quick` | exit 0 | second run: exit 0, "all run checks passed, 5 skipped", 364 ok lines, `trust-contract.test.py ok`. The first run failed once on `forgeworker-egress` (E12 "relay and forwarder exit at their ttl", a wall-clock test) while I was running other suites in parallel; in isolation it passed 385/0 three times and the full re-run on an idle machine was green. Timing flake under load in code this change does not touch (`git diff` of wellforge-plugin vs archive is empty); recorded, not a defect | pass |
| Skips in `--quick` (skips, not passes) | - | forgeworker-docker (WF_DOCKER_SOCKET unset); forgesched-live (WF009_LIVE unset); root-render/subdir-render/subdir-update/upgrade (--quick); prompt evals (paid, off); generated-gates (--quick) | skipped |
| Secret scan (betterleaks, security floor) | zero findings introduced by the PR | main loop, 2027-01-02: betterleaks 1.9.0 darwin_arm64 (archive sha256 = GitHub release-asset digest; signed `checksums.txt` verified with Sigstore against the betterleaks release workflow at v1.9.0), repo config `gates/configs/betterleaks.toml`. `--log-opts=origin/main..<candidate>` (35 commits): exit 0, no leaks found. Full history: exit 1, 5 findings, all in the independently triaged pre-WF-004 baseline (fixtures and public values, decisions.md "Remediation round 3"); the original full-history failure of 9 findings (2027-01-02) stays on record. Re-run on the final pushed head; see decisions.md | PASS (PR-scoped, operator condition) |

Conclusion: a representation change only. Codes, order, meanings and digests are identical to d2377c4; the append-only / never-reused / re-meant checks still fail on their mutants in the new shape; policy semantics and authorization behavior files are untouched.

Defects: none. Environment faults: none (the egress flake above is a load-timing flake, passed isolated and on re-run).
Tests added this pass: none (no gap found; the mutant scripts live only in the scratchpad). No owasp-reviewer pass needed for this change.

## Previous pass (full, BLOCKED at b954354, now rewritten to 4267e37; identities rewritten, see decisions.md "Remediation round 3")

### QE verdict: BLOCKED (scope: full, measured at b954354f6628b36aab23a88da32496f55130ea7d, production tier; rewritten commit 4267e37)

Every row other than the secret scan passes. The only non-pass row is the secret scan (betterleaks, security floor): BLOCKED, not failed. `gh run list --commit b954354f...` returns no run and `git branch -r --contains HEAD` is empty (the branch `wf004-contract` is not on the remote); nothing was installed. It unblocks with a push and the CI run on this commit read by QE (`gh run list --commit <sha> --workflow ci.yml`, then `gh run view`), or a local betterleaks at the version pinned in `ci.yml`. HEAD equalled REV at the start; the tree was clean then. `check-all --quick` and the gate numbers below were measured on the clean REV tree; the one uncommitted QE edit (test file only, listed at the end) was made after, and `trust-contract` was re-run on it (59/0/0).

| AC / check | Contract satisfies? | Test proves it (mutation evidence) | Result |
|---|---|---|---|
| AC-1.1 policy id, version, digest on the decision; policy failure shape | yes | unchanged from 0da9312; all anchors now `(?![\s\S])` and every `policy_ref` pattern mutant killed | pass |
| AC-2.1 every effect decided, closed reason codes, one per non-allow effect | yes | required-list test + ledger tests green; `TB-PROFILE-TOOL` now deny in every mode (`profile-tool-is-denied`), mutants `!= deny` to `== allow`: killed; to `== ask`: survived, KILLED by the new QE assertion (allow outcome) | pass |
| AC-2.1a most restrictive | yes | unchanged, green | pass |
| AC-3.1 class, target, contexts named; wildcard/missing rejected | yes | scope glob unchanged; MCP target dialect per kind (host, loopback, file): 13 example files plus `mcp_target_patterns_follow_the_per_kind_dialect` (30 host, 15 loopback, 26 file refused patterns); 19 of 22 dialect mutants killed at REV, 3 survived and were triaged (below) | pass |
| AC-3.5 resolver: register once, exact true, exception/timeout/malformed/scope = refusal; expired | yes | `expires_at` shape (month, day, hour, minute, second ranges, no leap second, no text after Z, year 0000) and real-instant rule: 16 of 17 mutants killed at REV, survivor `Z?` killed by a new bad value; no-raise and no string comparison proven by Feb 30 / `9999-99-99...` cases | pass |
| AC-4.3 delegation subset | yes | unchanged | pass |
| AC-4.5 / EC-1 identity deny, capability states | yes | unchanged; profile-tool deny added without weakening it | pass |
| AC-7.1 / AC-7.3 origin to class, no promotion | yes | unchanged | pass |
| AC-8.3b unsupported/not_exercised never pass | yes | unchanged | pass |
| AC-10.1 contract contents only (schemas, vocabulary, I/O, resolver, codes, tests, ADR, compat rules) | yes | 3 ADRs under docs/adr, AGENTS.md index, `adapters/trust/**`, the test, one ci.yml line, one check-all line; file-set case green | pass |
| AC-10.2 non-operative | yes | `the_contract_branch_changes_nothing_operative` RAN on branch wf004-contract (0 skipped) | pass |
| AC-10.3 0.x, append-only, never reused | yes | ledger test green; reason-codes/versions code list unchanged since 0da9312 | pass |
| AC-10.4 WF-010 handoff, runs without hooks or network | yes | handoff cases green | pass |
| scripts/tests/trust-contract.test.py | - | 58 passed at REV; 59 passed, 0 failed, 0 skipped on branch with the QE edit | pass |
| scripts/tests/harness-contract.test.py | - | 51 passed, 0 failed | pass |
| wellforge-plugin/scripts/check-docs.py | - | "docs consistent" (23 commands, 27 skills, 2 MCP servers, version 2.84.1 in sync) | pass |
| `scripts/check-all.sh --quick` (PATH=.venv/bin first, clean REV tree) | - | exit 0, "all run checks passed, 5 skipped"; 181 ok check lines; `trust-contract.test.py ok` | pass |
| Skips in `--quick` (skips, not passes) | - | forgeworker-docker (real Docker, WF_DOCKER_SOCKET unset); forgesched-live (WF009_LIVE unset); root-render/subdir-render/subdir-update/upgrade (--quick); prompt evals (paid, off by default); generated-gates (--quick) | skipped |
| Mutation tooling (Stryker/PIT/cargo-mutants/mutmut/gremlins) | - | not applicable (stdlib Python, no pyproject/uv); manual targeted pass below | n/a |
| Secret scan (betterleaks, security floor) | - | not run: binary not installed (not installing), no CI run for REV, branch not pushed | BLOCKED |

### Targeted mutation pass on `git diff 0da9312..b954354` (manual, on a `git archive` copy of REV in the scratchpad; the real tree was never mutated)
Textual mutant, run the whole suite, restore: 12 on expires_at/checker code + 5 extra on the same, 9 on MCP host, 5 on loopback, 3 on file, 3 on the kind `if`, 1 on required, 10 on anchors in decision.schema.json, 5 on trust-policy.schema.json anchors, 1 on the anchor test, 10 on the `expires_at` pattern, 1 on its type: 64 mutants in all.
- Killed at REV: 59. Survived at REV: 5. Triage:
  - Gap, killed by a new assertion (seen to fail on the mutant): profile-tool rule restated as `== ask` (an `allow` carrying `TB-PROFILE-TOOL` was never tried): new loop asserts `profile-tool-is-denied` for allow in both modes.
  - Gap, killed: loopback ports 50000-59999 never tested as valid (`[1-5][0-9]{4}` to `[1-4]...`): added valid ports 10000, 50000, 59999, 60000, 64999, 65000.
  - Gap, killed: `expires_at` with no `Z` (`Z?`): added `2027-01-01T12:00:00` to the refused values.
  - Gap, killed: `_instant` guard `isinstance(text, str)` removed (a non-string would raise): `_instant(None)` and `_instant(20270101)` asserted None.
  - Accepted (equivalent): `mcp_target.required` without `kind`: `{pattern}` alone still fails, because absent `kind` makes all three `if` branches apply and no pattern satisfies host, loopback and file together (`:` is not a host character). The mutant `required` without `pattern` is killed by a new assertion (a target with no pattern is refused).
  - Accepted: removing the "every pattern ends with the anchor" assertion survives because the sibling "no pattern ends with `$`" assertion and the per-pattern mutants (all 10+5 killed) cover the same property.
- Score: 59 of 64 at REV (92%); after QE additions 64 of 64 killed or accepted, none open (2 accepted as equivalent or redundant, 4 killed by new assertions in 1 edited test). Informational only: no tool-gated score applies.

### Defects
None. Fix-round-2 claims verified: M1 (MCP dialect, `*.*`, `*:*`, `?`, `[*]`, `/*`, `*/*` refused and the literal rule holds), M2 (`expires_at` is a real UTC instant, never raises, never compared as a string, refusal is `TB-AUTH-RESOLVER` also for `granted: false`), L3 (no-context decision is a checker `ValueError`, not a vacuous pass), L6 (profile tool always deny, across mode and harness and every class in `applies_to`), L7 (every pattern of both schemas anchored against a trailing newline). Placement check for the class "unanchored pattern": all 30+ patterns in both schemas walked by the new test; 0 end in `$`.

### Notes for the caller (not defects)
1. Environment: with `.venv/bin` first on PATH everything ran green; I did not see the SQLite fault this time.
2. Residuals recorded in CONTRACT.md "Residual limits" and decisions.md (classifier-asserted `requires_identity`, `expires_at: null` horizon, first-grant-wins, case/Unicode normalisation, `handoff.source.repo` owner slug as a pre-push privacy question for T5) were not judged as defects; they are S1/WF-010 or T5 items.
3. `owasp-reviewer` pass: recommended before the S1 binding (authorization semantics), not needed to close S0.

### Blocked
Secret scan: needs a push of `wf004-contract` and the ci.yml run for the candidate commit read by QE, or a local betterleaks at the pinned version. Re-run only that row after. Note that the QE test edit below must be committed first, or the run will not cover it.

### Tests added by QE (uncommitted, not pushed, not committed)
- `scripts/tests/trust-contract.test.py` (modified, +13/-2): profile-tool `allow` loop and `_instant` non-string assertions (in `a_decision_is_only_judgeable_with_its_request_or_mode_and_a_profile_tool_is_always_denied`); loopback ports 10000 to 65000 and the no-`Z` expiry value; both-fields-required assertions for an MCP target.
- No example files were added this pass.

## History
- QE verdict: BLOCKED (scope: full, measured at 0da931283810d8d1df19b29df3be72b6afe5adfb). Only the secret scan could not run (no binary, no CI run). Six mutation survivors were killed by new tests (commit be54944b); 7 accepted.
- QE verdict: FAIL (scope: full, measured at 27293d1f0b02ca760246eafa52aebc22353440a1). Reason: D-1, AC-3.1 not pinned by a test: deleting `effect`, `target` or `contexts` from the scope `required` list, setting `contexts.minItems` to 0, or dropping `expires_at` from the grant's required list left all 47 cases green (5 surviving mutants). The secret scan was BLOCKED then too. Fix round 1 (commits a88fdc9, 4edbb47, d5c6aea, 9cc6a3c, decisions.md "T1-T4 remediation round 1") added invalid examples for each; this pass re-ran the five and killed them.
- QE verdict: BLOCKED (scope: full, measured at b954354, now 4267e37 after the history rewrite). Only the secret scan could not run; four extra assertions added (commit 3470e4d4 before the rewrite). See decisions.md "Remediation round 3".
- The FAIL at 27293d1 is now ec68934, and the BLOCKED at 0da9312 is now f4aa4d2 (identities rewritten in round 3).
- QE verdict: PASS (scope: targeted, measured at ec08898). Representation change of versions.json only; secret scan PENDING (main loop).
