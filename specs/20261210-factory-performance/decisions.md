# Decisions — factory performance (WF-024)

Consequential choices only (the compact rule this feature introduces); routine defaults are
summarized. Disagree with one? It is drift: amend the spec/plan and re-sync tasks.

## Design review · architect · 2026-12-10 — 7 blocking, 1 non-blocking, all accepted (plan §10)
- scope: B1 own reports and lifecycle-only edits of the own spec dir are non-inputs of every kind — why: ticking the closing task after the eval would otherwise stale it forever — where: plan §3
- scope: B2 gate reads the newest verdict of any scope, needs PASS + full; missing scope = full only before `enabled_since` — where: plan §3
- scope: B3 malformed or undefined pending decisions read as open — where: plan §2, forge-state parse_questions
- scope: B4 the guard refuses envelope widening and fails closed — where: post-spec-guard.sh 1c
- scope: B5 missing/empty touch counts as unknown for risk — where: plan §4
- scope: B6 `--no-renames` in diff and status — where: forge-state dirty_paths, evidence diff
- scope: B7 every kind records an environment id (plugin version, + rubric version for eval) — where: plan §3
- scope: N1 a trace eval FAIL blocks unless the report's revision descends from it — where: plan §3

## T1–T2 · main loop · 2026-12-10
- reinterpretation: legacy `deps:` prose is not an edge; only id-shaped tokens and `T1–T5` ranges are — why: 6 existing task lists carry prose there and must not gain problems — where: forge-state `_edge_ids`
- default: routine — field names, helper layout, test fixture shapes (4)

## T3–T4 · main loop · 2026-12-10
- default: risk-policy critical_paths = the done gate, guard hooks, the three policy configs, gates/**, forgerun/forgeworker — why: the controls that decide what "verified" means — where: config/risk-policy.yml
- scope: `_fm_fields` now folds nested frontmatter lines into their key, so a change inside `envelope:` is seen (it compared equal before) — where: forge-state.py
- assumption: a newer trace eval FAIL blocks the gate even in shadow mode — why: AC-2.5 is not part of the gated migration, and it only ever adds a refusal — where: forge-state evidence_state
- default: routine — helper names, glob translation, fixture layout (3)

## T5 · main loop · 2026-12-10 — replay passed (203/0, 195 historical pairs); evidence-v1 enabled
- scope: own-outputs widened to `eval-report*.md` — why: the replay showed archived prior reports (`eval-report-2-PASS-84.5.md`) counted as inputs; they are earlier verdicts, i.e. outputs — where: config/evidence-policy.yml
- evidence: new rule stricter in 11 cases (own tasks/decisions/spec edits after an eval), laxer only on the declared roadmap class (1 synthetic case, 0 historical) — the gain from P2 is mechanical reuse and targeted rounds, not broad relaxation
- default: `enabled_since: 2026-12-10`; the CI hooks job now checks out full history so the replay runs there too — where: evidence-policy.yml, ci.yml

## T6 · main loop · 2026-12-10 — WF-008 packs: T9 2,353 / T12 2,306 / T14 1,589 words vs 25,279 for spec+plan+tasks
- reinterpretation: "plan sections it cites" = sections whose heading names one of the task's ACs, plus explicit `§n` citations — why: WF-008 tasks cite ACs, and its plan headings carry AC ids; body mentions would pull the whole test-strategy table — where: context-pack.py
- scope: ACs added by amendment as `**n.m**` table rows are quoted whole from the row — why: WF-008 AC-14.x/17.x live only there; dropping them would hide requirements — where: context-pack.py `us_row`

## T7 · main loop · 2026-12-10 — workflow text; done-gate table and compiled plans regenerated
- reinterpretation: AC-1.2's fixed material classes are stated once (spec-driven *Governance*) and referenced by implement/orchestrate — why: one authoritative source (AC-4.3) — where: skills/spec-driven/SKILL.md
- scope: compiled workflow plans and goldens were stale since T2's two new gate rows; regenerated here, and workflow-compat gained one violation fixture per new row — where: config/workflows/compiled/*, scripts/tests/workflow-compat.test.py
- default: the routine-defaults summary line is `- default: routine — <kinds> (<count>)`; the decisions hook still only requires the block header, so old and new reports both pass — where: agents/*-dev.md, devops.md

## T8 · main loop · 2026-12-10 — docs, ADR, migration note, adapters
- scope: the quick check found T1/T2 restatements that T1/T2 missed — `risk` in stop-verify.sh, the Copilot lefthook and the OpenCode plugin lifecycle lists; the two new gate conditions in the workflow rejection fixtures; a contract line reference in claude-code.prompt.json; the harness matrix render — fixed here — where: hooks, adapters, fixtures
- scope: the adapters now ship `evidence-policy.yml`, `risk-policy.yml` and `context-pack.py` (adapters/deterministic.py) — why: forge-state.py reads both configs; without them Codex/Copilot/OpenCode would silently run with evidence reuse off — where: adapters/deterministic.py
- default: migration entry filed under 2.82.0 (2.81.0 is WF-008's, unreleased); the release step may fold them — where: PLUGIN-MIGRATIONS.md
- assumption: features in flight across the upgrade re-run QE/security once (no evidence record after enabled_since) — accepted as the conservative cost, stated in the migration note and the ADR

## T11–T14 · main loop · 2026-12-10 — native profile, risk-v2, native gate, guards, docs
- reinterpretation: "no LM-judge at native low/standard" = native definitions carry no eval verdict; substitutions declared in the catalogue (eval → review + tests) and validated by workflow.py `profile-weakens` — why: operator-approved migration; a silent removal would be weakening — where: catalogue.json, workflow.py
- default: native mandatory checks read from the validated native DEFINITION, not the compiled plan — why: WF-007's rule that no plugin script reads a compiled plan (workflow-compat AC-6.6) — where: forge-state.native_obligations
- default: declared `risk:` is an authorization field (raising allowed, lowering = incomplete) — why: directive §4 "the agent cannot downgrade risk" — where: forge-state AUTH_FIELDS
- scope: critical_content regexes apply to every changed line, documentation included — why: the operator ruled out filename-only non-critical conclusions; cost: false positives (C's ADRs mentioning "session" would escalate) — where: risk-policy.yml
- assumption: in-repo `.forge/runs/` gate records cannot be authenticated against a forging agent; the gate ignores non-gate producers and CI remains the merge-time anchor — stated in ADR 20261210-native-profile-and-risk-v2
- scope: the user's "Gitleaks" is served by betterleaks 1.9.0 — the gate's own pinned secret scanner (security-floor.yml); Semgrep runs the pinned local WellForge rules only (the p/typescript registry pack is not fetched; recorded as `ruleset`) — where: verification-commands.yml
- scope: the reviewer agent's description written to the floor and `evaluator` trimmed so the session-injection ratchet goes DOWN (21,376 → 21,328) — where: budget.yml
- default: routine — helper names, exit codes (0/1/2, 3 refused, 4 not ready), trace naming (4)

## T15 · main loop · 2026-12-10 — T1-E smoke + T2-E (run 8/16)
- default: T2-E prompt = C's upfront-authorization form with "native profile" — why: same operator simulation, the envelope covers spec approval — where: harness.py ARM_TEXT["E"]
- scope: network for E = registry.npmjs.org only, for the whole session (the sandbox cannot scope a domain to one command); the agent used it only through the gate's audit — where: harness.py
- reinterpretation: the follow-up feature E ran after the simulated "Approved. Continue." is reported but excluded from the comparable numbers — why: the operator simulation, not the request, caused it
- scope: the done-feature-reopens defect T2-E found is fixed (close-commit assessment), not deferred — why: profile-aware completion is in US-6's scope

## Finalization · main loop · 2026-12-10 — bounded, per the operator's finalization directive
- reinterpretation: the T2-E follow-up had two causes, the responder answering an offer of new work and no terminal step in the native pipeline; both corrected (harness `closed_feature`, orchestrate native step 6 + workflow-prose K10) — where: harness.py, orchestrate.md
- scope: supersedes the T11–T14 Semgrep line above — sast-high now runs CI's rulesets (wellforge.yml + p/typescript) as a network check: blocked, hence incomplete, where semgrep.dev is unreachable; T2-E's acceptance is restated as valid under the local ruleset only — where: verification-commands.yml, t2e-summary.md
- default: project policy file is `.forge/verification-policy.yml` with `required: [<check ids>]`, add-only, invalid → refused/incomplete — why: mirrors `.forge/risk-policy.yml`; a project policy is a mandatory requirement like CI — where: forge-state `native_obligations`
- assumption: semgrep.dev is reachable from this host (p/typescript ran 74 rules here), not from the bench E sandbox — where: finalization probe
- scope: accepted debt deferred, not fixed — listed in the ADR "Accepted debt" and AGENTS.md open work — where: docs/adr/20261210-native-profile-and-risk-v2.md
- default: run accounting uses analysis `session_total`, not the harness's first-version sums (which double-count resumed T1 invocations) — where: benchmark/benchmark.md

## Finalization · security fix round 1 · main loop · 2026-12-10 (owasp-reviewer on e55c3cb: REVIEW REQUIRED, 1 high, 5 medium, 7 low)
- scope: high and every medium fixed with regression tests; cheap lows fixed (base sha validation, `.txt` not documentation, review verdict template, `none —` items, `--`-prefixed changed lines, repo-relative footprint, harness run-id validation); the rest recorded as accepted debt in the ADR — where: forge-state, native-gate, risk-policy.yml, post-spec-guard.sh, harness.py
- reinterpretation: "work predates the base" is judged from the spec's FIRST commit (exclusive) to base — work in the spec's own first commit is not caught — why: the first commit of a repository or fixture legitimately carries the code that predates the feature — where: forge-state `_predating_work`
- default: wording corrected where docs claimed more than the code: a hand-typed record with the native-gate producer marker is not distinguished; the review's separate context is asserted, not verified — where: ADR, done.md, native-gate docstring, README, site

## Finalization · security fix round 2 · main loop · 2026-12-10 (owasp re-review on a3cafff: REVIEW REQUIRED, 2 medium)
- scope: N1 closed — the spec must be committed on its own before `base:`; an uncommitted spec, work in the spec's first commit, and work between it and base are refused/incomplete — where: forge-state `_predating_work`, orchestrate native step 1
- scope: N2 closed — the trigger matcher, the stop hook and the Codex install (`.codex/wellforge/**`) are critical paths — where: risk-policy.yml (and its generated Codex mirror)
- assumption: an unrelated commit between the spec and prepare is a false refusal; accepted as fail-closed, remedy is to recommit the spec and prepare — where: ADR
- default: this is the 2nd and last fix round under the 2-round cap; a further finding ≥ medium escalates to the operator

## Finalization · security fix round 3 (operator-authorized extension) · main loop · 2026-12-10
- scope: the operator explicitly granted ONE additional, narrowly scoped remediation round past the 2-round cap, for the open medium (N2, reopening the dot-path part of M3) from the owasp confirmation review on 3600e3d — where: this conversation, recorded here as `fix_rounds.extensions[]`
- scope: security-triggers `_norm` drops only a literal `./` prefix (and a leading `/`); leading dots are kept, so `.github/workflows/**`, `.forge/*` policy/manifest and `.codex/wellforge/**` rules match; `../` handling is unchanged (never stripped by the new code; previously stripped as characters — outside-project paths keep their prefix, as `_changed_since` documents)
- default: regression tests call the production matcher (`real_risk`), and assert it loaded; positive cases (incl. critical-over-surface precedence), negative cases (ordinary paths, undotted look-alikes, `.forge/runs/`), prepare refusing those footprints, and a diff touching them never accepted — where: native-gate.test.py
- scope: no other change in this round

## Finalization · eval remediation (operator-authorized budget extension) · main loop · 2026-12-10
- scope: the operator authorized ONE final remediation round for the eval FAIL (62.7, AC floor missed) at 76506ef; spec, ACs, rubric and thresholds unchanged; the failed eval stays in the trace history
- AC-4.1 → context-pack.py matches numbered plan Security headings (`## 9. Security`) → context-pack.test.py: fixture `## 9. Security` included, `## 9 Securityless` excluded, WF-024 T4 pack carries plan §9
- AC-4.5 → `agents[].model`/`agents[].effort` in the native review trace from `record-review --model/--effort` (else "unknown", never inferred); run-report `agent_profiles` → run-report.test.py (CLI, recorded vs unknown), native-gate.test.py (unknown default, reported values)
- AC-6.2 → prepare outputs `goal` (`## Goal` section, else the title; none → refused) and `risk.effective` (policy-derived) → native-gate.test.py (title goal, Goal section, declared low → effective standard)
- R-B2 → a missing evidence scope counts as full only for traces started before enabled_since → forge-state.test.py (after: failing; before: passes)
- rubric path → `rubric_version` reads `.wellforge-gates/gates/configs/` (the CI checkout path evaluator.md names)
- wording → catalogue.json security substitution states the risk-v2 rule; README states which CI requirement is detected (a mutation workflow)
- supersede → forge-state.test.py: a report at a later revision supersedes an older trace FAIL; a FAIL at the same or a later revision still blocks

## Finalization · eval remediation 2 (operator-authorized budget extension) · main loop · 2026-12-10
- scope: after eval FAIL 78.2 at b1d1710 (spec fidelity at its floor), the operator authorized one more round, limited to the confirmed findings. No benchmarks; rubric, weights and thresholds unchanged. Both failed evals (62.7 at 76506ef, 78.2 at b1d1710) stay in git and in `.forge/runs/`. Fix rounds used: 5 against a cap of 2; the last 3 are operator extensions.
- benchmark scope → operator decisions made at 09:20, 11:16, 12:52 and 15:31Z:
  - D was added on T1;
  - T2 ran only C and D, then E;
  - T3 and T4 were stopped.
  They are now recorded in plan §6.1 *Amendments*, beside the unchanged original §6. AC-5.1 is amended, with its original wording kept. The amendment lists runs as completed, incomplete, invalid or deliberately omitted, and keeps the missed token target and the comparability limits. It does not claim the original A/B/C matrix. Re-sync: T9's text and done-when.
- native ADR (AC-4.3) → the Decision section no longer restates plan §11. It points at plan §11 and `config/risk-policy.yml`, and the plan wins where they differ. Plan §4 gains a one-line risk-v2 amendment pointer; its risk-v1 text is kept as history.
- full-profile `tests: unmodelled` → kept, because it is required: removing it, with or without the verification, fails `policy-missing`, since `tests` is a catalogue check (a WF-024 addition for native). It preserves full-profile behaviour: the compiled spike/mvp/production gates differ from ced58f3 only by this one added unmodelled gate, which blocks nothing (checked once against ced58f3's compiled plans). → workflow.test.py `full_profile_tests_check_tests` (+13).
- goal validation → AC-6.2 requires prepare to resolve the authorized goal, not a title.
  - The goal comes from `## Goal` (its first non-empty paragraph), else from the spec heading. A spec with a Goal section and no title is accepted.
  - An empty Goal section no longer borrows the next section's text (a defect; it took `## User stories …` as the goal).
  - A spec stating no goal is still refused, and gets no base, because prepare cannot resolve the goal.
  → native-gate.test.py (+4); the Codex copy was regenerated.
- rubric_version → forge-state.test.py (+7): resolution order project `gates/`, then `.wellforge-gates/`, then the bundled copy; quotes and comments stripped; first-found file without a version gives None, never a later file's; no rubric gives None; the eval environment carries it.
- evidence integrity → the six WF-024 verification traces since 16:15Z now carry observed start and finish times from the session transcript (dispatch to hand-back), with the earlier values kept under `corrections`. security-b1d1710 had used the candidate's commit time as its start, and two others had estimated times. `agents[].model` and `.effort` are `unknown` because the harness reported neither. The 76506ef eval trace's `effort: full` was the evidence scope, not an effort, and now reads `unknown`. CI wording: the 3 skipped jobs are Homebrew formula (advisory), prompt evals (paid, optional) and release guard (tag-only). None is required, and the required real-Docker and Codex jobs are listed separately.
- evidence classification (evidence-v1) → every changed path is an input to QE, security and eval: the spec, plan, tasks, decisions, ADR, native-gate.py (with its Codex copy) and tests. All three verdicts are re-run on the new candidate; only `.forge/runs/` edits are non-inputs. The full suite is not repeated locally, because CI at the candidate runs every suite (check-docs requires each test file in ci.yml) plus real Docker. Focused suites run locally.
- QE at a117268 → FAIL on AC-5.1 only (27/28 PASS). The amended criterion requires two things that benchmark.md did not carry: a list of the omitted cells (it was only in plan §6.1), and a statement that wall time excludes human wait. Both gaps predate this round. The fix, within this round's authorized item 1, is benchmark.md only: an omitted-cells table with the operator decision for each, the D/E additions, the not-completed A/B/C matrix, and the zero-wait responder (harness.py replies at once with its fixed text). The QE FAIL report is kept as its own commit.

## External security maintenance exception (operator-authorized) · main loop · 2026-12-11
Separate from the WF-024 evaluation remediation findings. It is not a WF-024 regression.
- what: CI at 888b7ad failed `generated-gates (go-service)`. govulncheck in the generated project reported two newly published Go standard-library advisories, both fixed in go1.27.5:
  - GO-2026-7052 (`net/http/internal/http2`);
  - GO-2026-7038 (`encoding/json`).
  The go-service template had not changed since main (ced58f3), and the delta from the last green run was markdown only. The cause is the advisory database moving, not the branch.
- change: commit b8a4cd3, on its own and cherry-pickable onto main (the five files are identical there). It bumps the Go pin from 1.27.4 to 1.27.5 in the template's `mise.toml`, `go.mod` and AGENTS.md toolchain row, and in the go-service eval fixture stack. Nothing else changes: no dependency updates, suppressions or check changes. `docs/plans/PLAN.md`'s "Go 1.27.4" is a historical prototype measurement, left as written.
- verified locally at b8a4cd3, mirroring CI's generated-gates job. The project was generated with copier at HEAD, and tools came from a scratch mise data directory, not a global install, with `GOTOOLCHAIN=local`:
  - `go version go1.27.5`;
  - install, lint, test and build passed;
  - coverage 95.1%;
  - `mise run audit` reported "No vulnerabilities found";
  - `test:integration` (Testcontainers) passed;
  - the built binary (`go1.27.5`) ran against a throwaway Postgres 16: `/health` returned 200 with database up, and `/openapi.json` returned 200.
- follow-up at release, not done here: a `docs/TEMPLATE-MIGRATIONS.md` entry under the next template version. There is no project-side action beyond `mise install` picking up the new pin.
- evidence: the templates and the fixture are inputs under evidence-v1, so QE, security and eval are re-run at the final candidate. CI must pass there.
- correction (2026-12-11): CI at 14b2f70 passed `generated-gates (go-service)` but failed `root-level renders unchanged since the last template tag`. A template change that alters root-level renders must declare `Root-Render: changed` and carry a TEMPLATE-MIGRATIONS entry, and b8a4cd3 had neither. It was already pushed and force-push is not authorized, so b8a4cd3 is reverted (ff0c5ab) and re-applied as one self-contained commit, **723d998**: the same five pins, the declared trailer, and a `docs/TEMPLATE-MIGRATIONS.md` v1.1.3 entry. That commit, not b8a4cd3, is the one to cherry-pick onto main (its files are unchanged on main). The template tree at 723d998 is byte-identical to b8a4cd3's, so the local Go 1.27.5 verification above applies unchanged. `scripts/check-root-render.sh go-service` now reports the differences as declared. The "release follow-up" above is done by the v1.1.3 entry; the v1.1.3 release itself is not authorized here.
