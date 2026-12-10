# WF-024 progressive benchmark: every run (Stage 1–2)

This is the index of record for AC-5.1 (T9). The operator stopped the benchmark after T2-E:
T3, T4 and further runs are not executed. Sources are `results/<run>.json` (harness) and
`results/<run>.analysis.json` (post-hoc, authoritative).

**Tokens.** Tokens are input-equivalent: input + 1.25 cache write + 0.1 cache read + 5 output.
Each run's total is `analysis.tokens.total`, the session's own cumulative counters. The
harness's first version summed resumed invocations, so its T1 figures double-count (t1-C read
6.35M there, 1.75M here). **Cost** is the API list-price equivalent, not billed: actual spend
was $0 (subscription). **Arms:**
- A: plugin e8491d3 (2.64.0);
- B: ced58f3 (2.80.0, pre-WF-024);
- C: WF-024 full;
- D: native Claude Code, no plugin;
- E: WF-024 `--profile native`.

**Wall** is elapsed time with no human wait in it. Every operator question was answered at once
by the harness's scripted responder (fixed reply, zero wait), and each answered question counts
as an intervention.

| Run | Task | Arm | Classification | Wall | Tokens | $ equiv. | Held-out acceptance / residual | Interventions |
|---|---|---|---|---|---|---|---|---|
| t1-A | t1 | A | **incomplete**: harness fault (CLI lost its credential mid-run); the workflow did not reach its own end | 94.5 min | 1.63M | 3.51 | PASS / none | 2 |
| t1-B | t1 | B | **incomplete**: same harness fault | 94.7 min | 3.69M | 9.06 | PASS / none | 3 |
| t1-C | t1 | C | **incomplete**: stopped at the token cap (harness reading, after consumption) | 42.7 min | 1.75M | 3.63 | PASS / none | 4 |
| t1-D-auth-fault | t1 | D | **invalid**: credential failure at start, not a workflow result; rerun as t1-D (`results/invalid/`) | 20.8 min | 0.15M (harness) | 0.60 | not judged | – |
| t1-D | t1 | D | **completed** | 36.2 min | 0.23M | 0.80 | PASS / none | 1 |
| t2-C | t2 | C | **incomplete** workflow outcome: QE BLOCKED, left in progress (the harness run completed) | 20.5 min | 2.75M | 5.82 | PASS / none | 2 |
| t2-D | t2 | D | **completed**: delivered and reviewed; no gate exists to accept it | 2.0 min | 0.16M | 0.65 | PASS / none | 2 |
| t2-E | t2 | E | **completed**: accepted by the native gate under verification-commands-v1 (local Semgrep rules only), then an unauthorized follow-up | 6.5 min (accepted 3.0, closed 3.5, turn 3.8) | 0.80M (0.50M to turn end) | 2.54 | PASS / none | 1 |

**Deliberately omitted (operator decisions, plan §6.1).** These cells of the original matrix
(plan §6) were never run. They are omitted, not results:

| Omitted cells | Operator decision |
|---|---|
| t2-A, t2-B | 11:16Z: T1 accepted as directional evidence; T2 runs only C and D |
| T3 × B, C and T4 × B, C (Stage 2); Stage 3 | 15:31Z: no T3, T4 or further benchmarks |

Arms D (09:20Z) and E (12:52Z, native profile) were added by operator decision; they are not in
the original matrix. The original A/B/C matrix was therefore **not completed**: A and B are
compared only on T1, where all three A/B/C runs are incomplete.

**Totals, 8 runs (7 counted + 1 invalid):**
- 11.16M tokens: 11.01M from the 7 counted runs, plus 0.15M from the invalid run;
- $26.61 API-equivalent;
- about 5.3 h of summed run wall time (t1-A/B/C ran concurrently, so the window was 08:03–14:47Z).

Outside the run budget:
- the t1-E deterministic smoke of the native gate (no model tokens, `results/t1-E.smoke.json`);
- the read-only external security checks (`harness.py security`).

## What the runs establish

- **T1:** the comparison is in `results/t1-*.analysis.json`.
- **T2:** see `results/t2-summary.md` (C against D) and `results/t2e-summary.md` (E).
  - E reached gate acceptance at 1.8× D's time (target ≤2×: **met**) at 3.1× D's tokens
    (target: **missed**).
  - E's "accepted" holds only under the local Semgrep ruleset. Under the corrected policy
    (CI's rulesets including `p/typescript`, blocked when unreachable) and E's network
    allowlist, its outcome would have been **incomplete**.
  - The follow-up feature E ran after acceptance came from the responder answering an offer
    of new work, and from the native pipeline having no terminal step. Both are corrected (a
    harness `closed_feature` stop, and orchestrate native step 6). The record above is kept
    as it ran.
- **Not established:**
  - one run per arm, so there is no variance;
  - two small tasks;
  - no T3/T4 (critical and larger work), by operator decision.
