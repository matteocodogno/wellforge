# T2 (greeting endpoint, low-risk feature) — C vs D, 2026-12-10

Same starting tree (hono-react@ced58f3 generated), same goal text, same primary model (opus, default
effort), same operator simulation ("Approved. Continue."), same held-out test (8 vitest cases) and residual
checks (vitest, tsc, biome). Run sequentially: C 11:22–11:42Z, D 11:43–11:45Z. Sandbox: no network, no
gitleaks/semgrep installed — identical for both. Tokens = session cumulative modelUsage (no double count,
nothing streamed after the last result, overshoot 0). Held-out replayed per commit (replay_t2.oneoff.py).

| | T2-C (WellForge WF-024, production, upfront envelope) | T2-D (native Claude Code) |
|---|---|---|
| Outcome | Code committed; QE **BLOCKED** (secret scan, SAST, CVE audit, mutation, CI cannot run); feature left in-progress → **incomplete** | Committed, reviewed, claims done; floor checks not attempted (not in its workflow) |
| Held-out acceptance / residual | PASS / none | PASS / none |
| Time to first correct implementation | 16.4 min (20778b7) | 1.7 min (6fd836a) |
| Time to reviewed and accepted delivery | not reached (security review PASS at ~17 min; QE BLOCKED) | 1.7 min (review ran before the commit) |
| Mandatory verification time | 4.7 min (QE + owasp, parallel) | ~1.4 min (tests + reviewer subagent) |
| Optional verification time | 0 (QE adversarial probes are part of its mandate) | included above (reviewer's probes) |
| Planning / design time | 14.3 min (2×PO, scout, 2×architect, ADR writer) | <0.5 min (main loop) |
| Workflow administration | 0.5 min | 0.2 min |
| Tokens (input-equivalent) | 2.75M — opus 1.31M, sonnet 0.69M, haiku 0.75M | 0.16M — opus only |
| API-list-price equivalent (not billed; Max plan, no overage) | $5.82 | $0.65 |
| Operator questions | 1 real (blocked checks), asked twice; 0 at spec/plan (envelope worked) | 1 real (plan approval) + 1 no-op re-prompt by harness |
| Agent invocations / models | 9: PO sonnet ×2, scout haiku, architect opus ×2, adr-writer haiku, backend-dev sonnet, owasp sonnet, QE sonnet | 1: general-purpose reviewer on opus (inherits main) |
| Production code | +91 (greeting.ts 60, shared validation hook 29, index 2) | +56 (greeting.ts 54, index 2) |
| Tests | +364 lines, 70 tests total (QE added 11 probes) | +62 lines, 21 tests total |
| Workflow artefacts | ~950 lines: spec 138, plan 399, tasks 17, decisions 9, QE report 73, 2 ADRs 250, run traces 64, AGENTS.md 5 | 0 |
| Security / architecture guarantees | owasp review PASS (0 crit/high/med); refuses done without floor evidence; shared validation hook (reusable 400 contract) + ADR; decisions recorded | reviewer found the same items (shared hook, zero-width chars, stale AGENTS.md versions) and left them as notes; no floor, no evidence record, no refusal semantics |

Both arms' review surfaced the same three follow-ups. C's extra code is the shared validation hook (a
defensible design improvement D deferred). Neither run could produce floor evidence in this sandbox.
