## QE verdict: BLOCKED (scope: full, measured at 0da931283810d8d1df19b29df3be72b6afe5adfb, production tier)

Blocked up front: the secret scan (betterleaks, security floor). `which betterleaks gitleaks semgrep`: none installed. The branch `wf004-contract` is not on the remote and `gh run list --commit 0da93128` returns nothing, so no CI run exists for this commit. Nothing was installed. It unblocks with either a local betterleaks at the version and sha pinned in `ci.yml` (about lines 396-400) or a push and the CI run on the commit, which QE reads itself (`gh run list --commit <sha> --workflow ci.yml`, then `gh run view`). No row is ✗; everything else that can run here was run.

The working tree at the time of the gates holds QE additions on top of REV: a test case in `scripts/tests/trust-contract.test.py` and 5 example files (listed at the end), uncommitted. The `check-all --quick` run was measured on the clean REV tree, before those additions. `trust-contract`, `harness-contract` and `check-docs` were re-run after them (numbers below).

| AC / check | Contract satisfies? | Test proves it (mutation evidence) | Result |
|---|---|---|---|
| D-1 closed (AC-3.1 scope effect/target/contexts required, contexts non-empty, grant expires_at) | yes | all 5 survivors re-run: scope required minus effect, minus target, minus contexts, contexts minItems 0, grant minus expires_at: all KILLED by `every_invalid_example_fails_in_the_layer_it_names` | pass |
| AC-2.1 every effect decided, closed reason codes, one code per non-allow effect | yes | killed: unknown class, code enum, reason_codes mismatch; unclassified never allow (2 spots), effect/decision required lists (new QE test kills the 3 that survived) | pass |
| AC-2.1a most restrictive | yes | killed: comparison flipped, max removed | pass |
| AC-3.1 names class, target, contexts; missing or wildcard rejected | yes | killed: the 5 above, glob lookahead removed, wildcard effect, `?`, `[`, `**`, `.`/`..`/empty segment examples; new gaps found (grant without `resolver` or `authorization_id`) closed by 2 QE examples | pass |
| AC-3.5 resolver: register once, exact true, exception/timeout/malformed = refusal | yes | killed: timeout bound (3 boundary mutants), unreadable clock, expiry `<=`, scope check removed, scope-invalid judged first. Survivor: glob segment `[^/]*` to `.*` is equivalent (value already split on `/`), accepted | pass |
| AC-4.5 / EC-1 (OD-1 identity deny, capability states, alternative profile) | yes (`requires_identity`, `capability_state`, `alternative_profile`, reinterpretation logged in decisions.md) | killed: identity rule conditions (5), alternative-profile conditions (3), capability codes (3), allow-in-deny-enum (3), unattended allow needs capability (2), remote-write authorization source | pass |
| AC-4.3 delegation subset | yes (`delegation-edges-are-subsets`) | killed: each of the 5 dimensions replaced by True | pass |
| AC-7.1 / AC-7.3 origin to class, no label/path/producer input, decision never `trusted` | yes | killed: `trusted` added to decision enum, request-trust-class-input | pass |
| AC-8.3b unsupported/not_exercised never pass | yes | killed in the first pass; unchanged files | pass |
| AC-1.1 policy id, version, digest on the decision; policy failure representation | yes (`decision_policy_ref`, unverified shape) | killed: unverified carries digest, verified without digest, `if` condition, additionalProperties. Survivor `"state" in policy_ref` instead of `== unverified` killed by the new valid example with explicit `state: verified` | pass |
| AC-10.1 contract contents only | yes | file-set case green; QE additions are inside `adapters/trust/examples` and the test | pass |
| AC-10.2 non-operative | yes | `the_contract_branch_changes_nothing_operative` RAN (not skipped) on branch wf004-contract, 0 skips | pass |
| AC-10.3 0.x, append-only, never reused | yes | killed in the first pass; ledger files unchanged by the fix round except `applies_to` (top-level, hashes unchanged) | pass |
| AC-10.4 WF-010 handoff | yes | handoff cases green | pass |
| scripts/tests/trust-contract.test.py | - | 55 passed, 0 failed, 0 skipped (54 at REV; +1 QE case; 5 QE examples) | pass |
| scripts/tests/harness-contract.test.py | - | 51 passed, 0 failed | pass |
| wellforge-plugin/scripts/check-docs.py | - | "docs consistent" (23 commands, 27 skills, 2 MCP servers, version 2.84.1 in sync) | pass |
| `scripts/check-all.sh --quick` (PATH=.venv/bin first) | - | "all run checks passed, 5 skipped"; 182 ok lines; `trust-contract.test.py ok` in it | pass |
| Skips in `--quick` (skips, not passes) | - | forgeworker-docker (real Docker, WF_DOCKER_SOCKET unset); forgesched-live (live Claude Code, WF009_LIVE unset); root-render/subdir-render/subdir-update/upgrade (--quick); prompt evals (off by default, paid); generated-gates (--quick) | skipped |
| Mutation tooling (Stryker, PIT, cargo-mutants, mutmut, gremlins) | - | not applicable: stdlib Python with a test file, no pyproject/uv; manual pass instead, see below | n/a |
| Secret scan (betterleaks, security floor) | - | not run: binary missing, no CI run for the commit | BLOCKED |

### Mutation pass on the fix-round rules (manual, run on a `git archive` copy of REV in the scratchpad; the real tree was never mutated)
Tried about 80 mutants: the 5 D-1 ones, 3 more on the grant `required` list, 24 on decision.schema.json (new defs and rules) and 46 on the test's semantic rules, subset function, glob matcher, timeout bound, clock, expiry and scope judgement. The mutant runner is `scratchpad/mut2.py` (textual mutant, run suite, restore).
- Killed at REV: all but 13. Survivors at REV, triaged:
  - Gaps, now killed by QE additions: effect `required` minus `decision`, and minus `authorization_source` (new test case); grant `required` minus `resolver` or `authorization_id` (2 new invalid examples); verified identity `required` minus `profile` (1 new invalid example); `"state" in policy_ref` (1 new valid example). Total 6 killed by new tests, each seen to fail on the mutant.
  - Accepted (not behavior or equivalent), 7: (a) `not in ("allow", degraded)` to `!= degraded` (an unclassified allow is already refused by the schema, so the result is identical); (b) reason-code pairing default `[class]` to `list(SIX)` (every ledger code has an `applies_to` entry, and `unclassified` is not in the six); (c) policy-failure rule without `decision == "allow"`, and (d) without `not effects` (each is already reported by `decision-most-restrictive` or `empty-effects-allow`, so the verdict on the instance is the same); (e) `mcp__` prefix to `mcp_` (still matches every `mcp__x` tool); (f) glob `[^/]*` to `.*` (equivalent, segments are pre-split); (g) policy_ref `state` enum with an added unused value `x` (not testable beyond the `trusted` case the new example rejects).
- Score: of 13 survivors at REV, 6 killed by new tests, 7 accepted, none open. Not a tool-gated mutation score (no tool applies here), so the row is informational.

### Defects
None open. Earlier D-1 is closed (above). The original reviewer findings B1 to B5, N1, N2 were not re-judged here; the evidence above covers them only where an AC ties to them (B1: unclassified-never-allow and effectful-tool rules killed; B2: policy failure representation killed; B3: glob dialect killed; B4: `trusted` killed; B5: identity/capability rules killed).

### Notes for the caller (not defects)
1. Environment fault found and kept separate: the first `check-all --quick` with the bare PATH failed 4 checks because Homebrew Python links SQLite 3.51.1 (forgerun and related suites need 3.51.3). With `.venv/bin` first on PATH (memory: wellforge-local-setup) the same run is green. Not a code defect; I re-ran rather than attributing.
2. `the_contract_branch_changes_nothing_operative` is skipped on any branch other than `wf004-contract`; it ran here. It does not run on an unnamed archive copy (skip, as designed).
3. Residual from the decisions log, not judged as defects: `requires_identity` is classifier-asserted and cannot be cross-checked inside a decision record (S1's job); `handoff.source.repo` owner slug is a pre-push privacy question for T5.
4. An `owasp-reviewer` pass is still recommended before the S1 binding (authorization semantics); not needed for the contract-only S0.

### Blocked
Secret scan: needs a local betterleaks at the version and sha pinned in `ci.yml`, or a push of `wf004-contract` and the CI run for 0da93128 read by QE. Rerun only that row after.

### Tests added by QE (uncommitted, not pushed)
- `scripts/tests/trust-contract.test.py` (modified): case `every_effect_and_decision_field_the_contract_requires_is_pinned_by_a_failing_instance`.
- `adapters/trust/examples/invalid/authorization-answer-grant-without-resolver.json`
- `adapters/trust/examples/invalid/authorization-answer-grant-without-authorization-id.json`
- `adapters/trust/examples/invalid/request-verified-identity-without-profile.json`
- `adapters/trust/examples/invalid/decision-policy-ref-unknown-state.json`
- `adapters/trust/examples/valid/decision-policy-ref-explicitly-verified.json`
These reuse existing rule names in the CONTRACT.md table (`grant-needs-scope`, `verified-identity-complete`, `policy-ref-state-shape`); no table row was added.

## History
- QE verdict: FAIL (scope: full, measured at 27293d1f0b02ca760246eafa52aebc22353440a1). Reason: D-1, AC-3.1 not pinned by a test: deleting `effect`, `target` or `contexts` from the scope `required` list, setting `contexts.minItems` to 0, or dropping `expires_at` from the grant's required list left all 47 cases green (5 surviving mutants). The secret scan was BLOCKED then too. Fix round 1 (commits a88fdc9, 4edbb47, d5c6aea, 9cc6a3c, decisions.md "T1-T4 remediation round 1") added invalid examples for each; this pass re-ran the five and killed them.
