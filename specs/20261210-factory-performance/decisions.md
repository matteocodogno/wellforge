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
