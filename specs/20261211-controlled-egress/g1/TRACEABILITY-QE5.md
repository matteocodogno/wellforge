# QE5: independent validation of the G1 acceptance driver, round 14 (measured at 7859fdc, branch wf008c-rebase)

Scope: whole driver (`g1-host.sh`, `g1-guest.sh`, `g1-phases-a.sh`, `g1-phases-b.sh`, `wf008c-g1-node.py`,
`wf008c-node-run.py`) against `TRACEABILITY.md`, integration.md §2.3, §7.46, §7.47 and the operator's round-14 conditions.
Read-only: nothing was edited except this file, nothing committed, no VM, Docker or network used.

## Verdict: READY WITH CONDITIONS

The scheduling fix is correct for the product, and K3 and K3dual can now run beside the held worker. The event-based
evidence method is real and not vacuous in its main path. Two MAJOR gaps in the amendment's judge should be closed before
provisioning, because each leaves an operator condition met only on paper. Both are small and driver-only (MAJOR-1,
MAJOR-2). One MINOR (MINOR-3) can fail a window spuriously and should be fixed in the same edit.

**No finding needs a product change, a test hook or an image republication.**

Deterministic tests, run here with the repo venv python: `wf008c-g1-concurrency` 76 passed 0 failed; `wf008c-g1-net` 196/0;
`wf008c-g1-a20`, `-judges`, `-k7ctl`, `-probes`, `-waitworker` each "0 failure(s)".

## 1. Operator conditions

| # | Condition | Result | Evidence |
|---|---|---|---|
| 1 | Disjoint footprints for K3 and K3dual | MET | `g1-guest.sh:275-296, 318-327`. `mkrepo` writes the footprint to the spec frontmatter and `mkreq` writes the same value to `scope.paths`. `dispatch.footprint_of` (`dispatch.py:50`) takes exactly `scope.paths`. K3 uses `docs/accept.md`, `docs/k3-none/**` and `docs/k3-refused/**`. K3dual uses `docs/accept.md` beside `d7_request`'s `docs/hello.txt` (`g1-guest.sh:421,425`). All pairs are disjoint under the real `footprints_overlap` (policy.py:64). |
| 2 | All scheduler constraints, not only overlap | MET | `ready_set` (policy.py:155-190) has four constraints: node cap 2, run cap 2, footprint overlap node-wide (live, in-flight and already-taken), and eligibility (start edges, approvals, budget). The test exercises all four on a real `Store` with `R.submit` and `Scheduler` at default bounds: node-bound case, start-prerequisite case, freed-slot order. Defaults are right: `config.py:13,71-72,230`. |
| 3 | Regression test of real simultaneous execution, with a negative control | MET for the scheduler, with the limits in MINOR-8 | Negative controls: the old `docs/**` dispatches nothing beside the live attempt (the §7.46 failure reproduced); one ungranted run widened; K3dual ungranted `docs/**`; the serialized event order fails `colive` as "not concurrent"; a gate container does not count in harness mode. Actual execution is proven in the window from daemon events, not from the plan. |
| 4 | Audit of the other phases | MET, see section 4 | |
| 5 | check-all and independent QE | This file. I did not run check-all, only the G1 test files. | |
| 6 | Concurrency verified in-window before the exposure checks | MET | K3 (`g1-phases-a.sh:341-343`): `pa_colive` (mode any, both ungranted runs) precedes `pa_k7live`, `k3judge` and `k3evjudge`. K3dual (`:404-405, 423, 429`): `pa_colive` (mode harness) precedes `wait_closed`, `k3dualjudge` and the leak search. The tests assert this order (concurrency.test section 7). The sampler and collector run from before the first submit, but they only record. All verdicts come after `colive`. |

## 2. Evidence-method amendment (operator, 2026-12-21)

| Condition | Result | Evidence |
|---|---|---|
| Collector started before any submit | MET | K3: `pa_events_start` (`:327`) precedes `authorized_run` and `submit`. K3dual (`:392`) precedes the first `submit`. It waits for the `started` line, which is written only after the daemon has answered the `/events` request, so the stream is open. The node restart (`restart_ready`) happens before the collector, so a restart cannot cut the stream. |
| Every container correlated with run, attempt and role | PARTIAL: MAJOR-2 | The collector records run, kind, attempt and role. The judge only ever looks at containers whose `wf.run` is one of the three runs. A wf-* container with no run label, or another run's, is invisible. |
| Actual concurrency proven | MET | `colive_events` (`wf008c-g1-node.py:964`) requires a container START inside [start, die) of the granted worker; the worker ending first is a failure; the harness mode needs a `wrk` whose attempt has an `egr` relay. `k3evjudge` re-proves it after the fact (`conc-ungranted`, `conc-refused`). I ran the `colive` CLI: exit 0, exit 3 (waiting) and the refusal path all behave. |
| Reconciled against the durable records, both ways | MET, with a gap in MAJOR-2 | `reconcile` (orphan containers BLOCKED), `coverage` (a launched gate or `#hv` attempt without a `wrk` container BLOCKED), exposure and A1 rows (positive control for the granted harness attempts, negative for the short-lived ones). The facts fields all exist: `run.run_id`, `tasks[].attempts[].attempt_id/launched`, `a1[].attempt_id`, `exposures[].attempt_id` (`wf008c-node-run.py:217-269`). `launched` comes from the `task.completed` detail. If it is missing (None), the attempt counts as launched, which is the safe direction. |
| Credential-delivery and launch-configuration paths verified independently, with negative controls | PARTIAL: MAJOR-1 | See MAJOR-1. |
| Missing evidence is BLOCKED, never PASS | MET | Malformed stream, no `started`, unclean stop, config not read, orphan, attempt without container, missing granted worker `die`, and zero gate containers each give BLOCKED (exit 4). The phase dies on 4 and on 1 (`g1-phases-a.sh:357-363`). A harness-mode positive control with no granted harness attempts is BLOCKED. |
| Live sampling of the concurrent ungranted worker in K3dual stays mandatory | MET | `k3dual_judge` is unchanged: `uw` sampled, absent, `conc` required. The sampler runs in K3dual. The test asserts both. |
| No credential value persisted | MET | The value arrives on stdin only. The collector keeps flags, env NAMES, a command sha256 and a hit count. Exec actions are cut to the verb. The test greps the raw stream in four encodings. `$G1/evidence` is itself searched by the K3dual leak search. |
| No weakening beyond what was approved | MET with one wording issue (MINOR-4) | The K3 text in §2.3 is amended only for gates, verifiers and helpers; relay, forwarder, sandbox, workers, K3dual stay live. |

## 3. Findings

### MAJOR-1: launch-configuration flags are recorded but never judged; the delivery path has no in-window negative or positive control

`launch_config_summary` (`wf008c-g1-node.py:819-832`) records `open_stdin`, `attach_stdin`, `bootstrap` and `network_mode`.
`k3_events_judge` (`:1003-1075`) uses only `value_hits`. The product launches a gate or verifier with
`stdin_protocol "none"`: no OpenStdin, no bootstrap command (`supervisor.py:719-722`, `container.py:1013-1016`). A worker that
receives a grant has `OpenStdin` and `Cmd[:4]` equal to the bootstrap prefix (`credentials.py:43,372`). That is a clean, cheap,
in-window discriminator, and it is exactly the "launch configuration path with negative controls" the operator asked for.
Today the independent verification of the delivery path is the absence of a value in the configuration, the exposure and A1
rows, plus substring checks on `supervisor.py` source in the test (`concurrency.test.py` section 6, for example
`"grants" in argv_fn...`), which are weak.

Driver-only fix, in `k3_events_judge`:
- (a) for every short `wrk` container (refs `prepare`, `verify`, `#hv`), FAIL if `config.open_stdin`, `attach_stdin` or `bootstrap` is true;
- (b) positive control: the granted execute and review worker containers must have been read at create with `bootstrap` and `open_stdin` true, else BLOCKED;
- (c) add negative-control cases to `wf008c-g1-concurrency.test.py` (a gate whose config shows bootstrap or stdin; a granted worker without bootstrap).

### MAJOR-2: containers the judge cannot attribute are silently out of scope

`k3_events_judge` builds `ours` from `c["run"] in the three run ids` (`:1030`). The orphan test only looks at containers that
carry an attempt label (`:1032`). So a wf-* container in the stream with no `wf.run`, or no `wf.attempt`, is neither
configuration-checked nor reported. These are exactly the "helper" containers the amendment claims to evidence.
`pa_quiescent` makes a foreign run unlikely, but not an unlabelled container.

Driver-only fix: after `ours`, collect every wf-* container in the stream that is outside the three runs and is not the
runtime canary (`role == "canary"`). Make any such container BLOCKED, listing its name, kind and role. Add a test with an
unlabelled container.

### MINOR-3: a partially written last line of the stream makes `colive` fail the phase

`load_events` raises on a malformed line, and `colive_events` turns that into exit 1, which `pa_colive` treats as fatal
(`g1-phases-a.sh:219-221`). The collector writes line-buffered while `pa_colive` reads the file every 0.5 s. I confirmed the
behavior with a truncated last line: the CLI returns "malformed event stream", rc 1. The race window is tiny (a record
straddling a page boundary), but it would fail a mandatory phase.

Fix: in `colive_events` only (not the final judge, where the collector has stopped), drop an unterminated last line, or treat
a parse error as rc 3 (retry) until the deadline.

### MINOR-4: history-verifier timing, wording and the mandatory live check disagree

§7.47 and TRACEABILITY say gates, verifiers and helpers live about 40-90 ms and are evidenced by events. Yet
`k3_judge` still requires the granted run's history-verifier to be sampled live (`:623-628`), and TRACEABILITY.md (the
"Unchanged" line) keeps that mandatory. The preserved §7.46 evidence shows the verifier WAS sampled, 2 of 2 containers
(`evidence-wfg1-895b1873.txt:214`), while gates were 0, so verifiers evidently live longer than a tick. The check is
therefore probably fine, but it is probabilistic and the record contradicts itself.

Fix: record the verifier container lifetimes from the new event stream and state which is true. If they can fall below a
tick, make the verifier count OBSERVED like the gates; `k3evjudge` already covers verifiers fully, and the operator's
approval names verifiers.

### MINOR-5: `colive` and `conc-*` accept any container kind

In K3 mode "any", a relay or sandbox of run C counts as "the ungranted run had a container beside the worker". The checks
should prefer a `wrk` gate or verifier container of each ungranted run (those are the containers the amendment is about).
Optional tightening: require kind `wrk` in `conc-ungranted` and `conc-refused`.

### MINOR-6: K3dual's event stream is not reconciled or checked for a clean stop

`pa_events_stop` checks only the collector's exit status (`g1-phases-a.sh:200-203`). K3dual uses the stream only for the
concurrency proof, and live sampling stays mandatory there, so this is acceptable. State it in the amendment record, or add
the `clean` check.

### MINOR-7: operational risks of the real window (none is a defect)

- Inspect at create: each create event starts a thread that opens a new connection and calls `/containers/<id>/json`
  (`:853-866, 905-908`). Gate and verifier containers live roughly 100-150 ms from create to destroy. A miss gives
  `config_miss` and BLOCKED, which stops K3 safely. The K7 live search runs the heavy leak scans right after `colive`, while
  B's and C's gates are still creating containers, so the load is highest then. Lower the risk by inspecting inline in the
  event loop, or by reusing one keep-alive connection, rather than a thread per container.
- First concurrency under `a20_quiesced`: `pa_k7live` pauses the node's main process (SIGSTOP) and checks
  `a20_clean` once before the pause (`g1-guest.sh:206`). Before round 14 only the granted run was live. Now B's and C's gate
  and verifier attempts are in flight. The product's own classification should accept them, as it does A's, but no deterministic test covers this.
- The collector needs Python 3 `HTTPResponse.read1` on chunked responses, which the fake-daemon test covers, and root access to the rootless socket. Both are as in the sampler.

### MINOR-8: limits of the regression test

The scheduler world uses the host backend and the fake adapter. It does not claim hv attempts (live, with the gate's
footprint, while a gate runs) and no run of `native-gate.py` on the narrowed footprints. By reading the code it works:
`footprint_paths` (`native-gate.py:202`) gives `docs/accept.md` and `docs/k3-none/`; `DOC_PATH` matches both
(`native-gate.py:55`); `_in_footprint` (`forge-state.py:1371`) accepts the synthetic deliverable. This is the first time a
literal-file footprint is used on the node. A cheap deterministic check would be a local `native-gate.py prepare` in a temp
repository built like `mkrepo`.

### MINOR-9: time budget

K3's hold went 420 s to 600 s, applied to both the execute and review workers, so about +6 minutes. The new waits (300 s,
840 s) are upper bounds that a passing run does not use. RUNBOOK §3 puts the window at about 7 h within 8 h, with a 20-minute
clock reserve. After round 14 the margin is about 35 minutes, enough only if the 7 h estimate holds. Nothing in the driver
needs to change. If a late phase hits the 20-minute refusal, it is NOT-RUN and the closure rule (FAIL=0, NOT-RUN=0) fails. Run order and timing are the operator's call.

## 4. Audit of the rest of the driver against the product

- **Scheduling.** Phases that submit several runs at once (`k5d`: 8 runs on the default `docs/**`) are serialized by the
  scheduler. They wait on each run in turn (1800 s each), and nothing there depends on overlap. The held-worker phases
  (`net`, `nonglobal`, `fwdkill`, `cancelloss`, `crash`, `crashrl`) submit one run and wait on it. Eleven phases call `wait_worker` unbound; it refuses two relays, and `pa_quiescent` guards K3 and K3dual.
- **Budgets.** The default `run_wall_s` 3600 and `attempt_timeout_s` 1200 (`request.py:89`) cover the holds (K3 600 s per worker, K3dual B 900 s with timeout 1000).
- **Quiescence.** `pa_quiescent` reads the run list (flat `run_id` and `state`, `gateway.py:493`), treats a failed listing as fatal and `closed` as the only closed state. It then calls `left_wf`, which excludes the canary.
- **TRACEABILITY.** The K3 and K3dual rows and the round-14 section map each mandatory item to a phase. The K7 amendment, the O1 K3dual and the round-13 decisions are untouched. `k3_judge` was not changed for the other sampled checks.
- **Closure rule.** Not changed in this round (`RUNBOOK.md` §4.4).
- **Product edits.** The commit touches no product files; the diff is under `scripts/tests`, `specs`, and `ci.yml`.

## 5. Conditions before provisioning

1. Fix MAJOR-1 (launch-configuration judgment with positive and negative controls).
2. Fix MAJOR-2 (unattributed wf-* container is BLOCKED).
3. Fix MINOR-3 (tolerate a partial last line in `colive`).
4. Resolve the wording in MINOR-4 (record verifier lifetime; decide the live-sample requirement).
5. After the edits, re-run `wf008c-g1-concurrency.test.py`, `-probes` and check-all, and the security reviewer for the amendment.

I have not given the security confirmation the operator asked for. This is a QE validation; security confirmation is a separate pass.

## Re-verification on 00d02b0

Read the diff 7859fdc..00d02b0 (`wf008c-g1-node.py`, `g1-phases-a.sh`, the concurrency and probes tests, integration.md
§7.47 tail). Ran the deterministic G1 tests only: `wf008c-g1-concurrency` 87 passed 0 failed, `-net` 196/0, and a20, judges,
k7ctl, probes and waitworker each "0 failure(s)". check-all was not run by me.

**Verdict: READY.** No remaining MAJOR. No finding needs a product change, a test hook or an image republication.

| Finding | Status | Evidence |
|---|---|---|
| MAJOR-1 launch path | Closed | `k3_events_judge` `launch-path`: FAIL for any short container with the bootstrap, or any short `wrk` with stdin open. `launch-positive`: the granted execute and review workers must show bootstrap and stdin open, BLOCKED if their config was not read or no such worker exists. The `--egress-proxy` flag sits after `Cmd[:4]`, so the bootstrap test still matches. Negative controls in the test (stdin open, bootstrap on a gate, granted workers without bootstrap). |
| MAJOR-2 correlation | Closed | `labels`: any wf-* container outside the three runs or without an attempt label is BLOCKED; the `wf-canary-` name is excepted. Tests: foreign run, no attempt label, canary. |
| MINOR-3 torn last line | Closed | `load_events(live=True)` drops an unterminated last line, used only by `colive`; a terminated malformed line is still an error. Tested both ways. |
| MINOR-4 verifier | Closed | The granted run's sampled history-verifier is an OBSERVED count; a sampled hit still fails through the all-containers absence check; its evidence is `k3evjudge` coverage, config and launch checks. |
| MINOR-5 | Closed | `colive` and `conc-*` count only `wrk`. Tested with a relay standing in. |
| MINOR-6 | Closed by record plus a stronger stop | The K3dual limit is recorded. The collector now writes a stop reason; only the driver's stop file is clean, and the new `complete` check BLOCKS a container still running at the stop. |
| MINOR-7 | Unchanged, accepted | The inspect-at-create race can only BLOCK. Not mitigated; a retry or inline inspect remains optional. Concurrent B/C gates under `a20_quiesced` remain untested before the window. |
| MINOR-8 | Claimed closed | integration.md says `native-gate.py prepare` on each narrowed footprint gives the same assessment as `docs/**`. I did not re-run it. It matches my reading of the code. |
| MINOR-9 | Unchanged | Time budget as before. |

Extra changes checked: env names kept only if well-formed, container name, image and unescaped encoding scanned, container
id validated before inspect, `pa_quiescent` fails on a run list of unknown shape (`"state"` missing is fatal). All consistent
and covered by tests.

Residual risks, none blocking:
- The `labels` and `complete` checks make K3 stricter. A legitimate unlabelled wf-* helper, or a container started but not
  ended at the stop, would BLOCK the phase. That is the intended fail-safe direction.
- The security confirmation remains a separate pass (security reported CONSISTENT WITH CONDITIONS on 7859fdc; its three
  conditions are the ones closed above). check-all on 00d02b0 is still to be run by the coordinator.
