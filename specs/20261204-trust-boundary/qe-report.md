## QE verdict: FAIL (scope: full, measured at 27293d1f0b02ca760246eafa52aebc22353440a1, production tier)

Blocked up front: secret scan (betterleaks) not installed locally (`which betterleaks gitleaks`: not found); its evidence is a CI run on this commit, and there is no push (no run exists). Row BLOCKED, not passed.

| AC / check | Contract (C) satisfies? | Test proves it (mutation evidence)? | Result |
|---|---|---|---|
| AC-2.1 one decision, effect set or unclassified, closed reason codes, one code per non-allow effect | yes (decision.schema effects/reason_codes, unclassified class, ledger) | killed: unknown class, reason-code enum, decision_order, reason_codes mismatch | pass |
| AC-2.1a most restrictive of effects | yes (semantic rule decision-most-restrictive) | killed: combiner min, decision_order reversed, invalid example | pass |
| AC-3.1 authorization names class, target, contexts; missing / wildcard rejected | yes in the schema (scope requires all three, target pattern, contexts minItems 1) | PARTIAL: wildcard target and wildcard effect killed; missing `contexts`, missing `target`, missing `effect`, empty `contexts` survive (D-1) | FAIL |
| AC-3.5 resolver: register once, exact true, exception = refusal | yes (CONTRACT.md rules, double) | killed: replace allowed, exception->grant, timeout, malformed, scope dims, expiry, first-failure order. Survivor `is not True` -> truthiness is equivalent (schema boolean check runs first) | pass |
| AC-7.1 origin -> one trust class, unknown untrusted | yes (vocabulary origins) | killed: tool_output trusted, unknown claim, extra/missing origin | pass |
| AC-7.3 label, path, producer never raise the class | yes (no such input field; request-trust-class-input invalid) | killed: adding trust_class to query, adding producer to request | pass |
| AC-8.3b unsupported/not_exercised never pass | yes (test_outcomes, contract_satisfying_states) | killed: unknown counted as satisfying, outcome dropped | pass |
| AC-10.1 contract contents only | yes (file set test; AGENTS.md index lines and spec files are in the allow list, see note 2) | killed: untracked file outside delivery | pass |
| AC-10.2 non-operative | yes: `git diff origin/main...HEAD` has no path under wellforge-plugin/, adapters/codex/, wellforge-codex-plugin/; .github changes only ci.yml (+3 lines: 2 comments, 1 `run:`) | killed: untracked file in each forbidden dir, extra run line, registration removed, unrelated ci.yml line changed, runs-on changed | pass |
| AC-10.3 0.x, append-only, never reused, re-meant | yes (versions.json sha256 of meanings) | killed: hash change, retire a code, rename a code, stability change | pass |
| AC-10.4 WF-010 handoff, tests w/o hooks or network | yes (handoff/wf010.json; commit field `<filled at PR time>` is T5's) | killed: broken ref, dropped non-goals; network_is_blocked case | pass |
| Tests (trust-contract) | - | 47 passed, 0 failed, 0 skipped | pass |
| harness-contract.test.py | - | 51 passed, 0 failed | pass |
| check-docs.py | - | "docs consistent" | pass |
| Secret scan (betterleaks, security floor) | - | not run: binary missing, no CI run for the commit | BLOCKED |
| Mutation tooling (Stryker/PIT/etc.) | - | not applicable (pure Python stdlib, no supported tool); manual mutation pass used instead | n/a |

Cited only, not re-run: `mise run check -- --quick` "all run checks passed, 5 skipped" (quick2.log); the 5 skips are skips, not passes.

### Mutation results (manual; all files restored, `git status` clean apart from this report)
Every mutant not listed as a survivor was killed. Survivors:
- S1 `answer["granted"] is not True` -> `not answer["granted"]`: equivalent (non-boolean already fails schema earlier). Accepted.
- S2 mandatory `minItems` 6 -> 5 in trust-policy.schema.json: the semantic rule mandatory-all-effect-classes still catches it; the schema layer is not separately proven. Low, accepted.
- S3 CONTRACT.md "merging it changes no decision anywhere" removed: prose only, the Status line is tested. Accepted.
- S4 to S7 (see D-1): scope `contexts`/`target`/`effect` dropped from `required`, `contexts` minItems 1 -> 0, and the grant's `expires_at` dropped from the conditional `required`. Not accepted.

### Defects
D-1 (owner: dev, test gap; severity medium, blocks AC-3.1 as "test proves it"). AC-3.1 says an authorization missing class, target or contexts is rejected. The schema enforces it, but no test pins it: deleting `contexts`, `target` or `effect` from `scope.required`, setting `contexts.minItems` to 0, or dropping `expires_at` from the grant's required list leaves all 47 cases green. Only "no scope at all", wildcard effect and all-matching target have invalid examples. The double hides it: an empty `contexts` is refused anyway as a non-containing scope, and a missing `target`/`effect` would raise KeyError outside the tested paths. Fix: add invalid examples (`authorization-answer-scope-missing-{effect,target,contexts}`, `-empty-contexts`, `-granted-without-expires-at`) that must fail in the schema layer, registered in the CONTRACT.md rule table (the existing test ties rules and examples one to one). Re-run these 5 survivors to confirm killed.

### Notes for the caller (not defects)
1. `the_contract_branch_changes_nothing_operative` is skipped on any branch other than `wf004-contract` (and under CI only through GITHUB_HEAD_REF). If the branch is renamed the guard reports a skip. Visible, by design; the T5 PR must be opened from that branch name.
2. AC-10.1 lists contract contents "only"; the delivery also carries spec/plan/tasks/decisions, 3 ADRs, 3 AGENTS.md index lines and one check-all line. All are in the test's allow list and justified by repo convention and R-1. If the operator reads AC-10.1 literally this is a spec wording question, not a code defect.
3. Decisions reviewed against spec/plan: the wrapper convention for invalid examples, the `mandatory` minItems 6 plus semantic rule, `call.input` as the one open object, exact-semver MCP pins, refusal-code precedence for the double, `reason_codes` = non-allow effects' codes in order, sha256 of meanings in versions.json, and R-1 (single `ci.yml` run line) are all within the plan's API contracts and do not weaken an AC. The "no ask while unattended" rule as a semantic rule rather than schema is consistent with the plan shape. No objection.
4. Security: this contract touches authorization semantics; an owasp-reviewer pass is recommended before the S1 binding, not needed for S0 contract-only.

Blocked: secret scan needs either betterleaks installed locally (the version and sha are pinned in `ci.yml` around lines 396-400) or the CI run on this commit (`gh run list --commit <sha> --workflow ci.yml`), read by QE; neither is available under the no-network, no-push constraint.

Environment faults: none.
Tests added by QE: none (no edits allowed this pass); the missing tests are specified in D-1.

## QE verdict: FAIL (scope: full, measured at 27293d1f0b02ca760246eafa52aebc22353440a1)  -- D-1 open, secret scan BLOCKED
