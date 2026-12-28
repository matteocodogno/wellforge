---
verdict: PASS WITH NOTES
revision: "39ccac7f8c85f9ebdabb9b12131ff4c953f8943b"
base: main 93e4945
counts: 0 critical, 0 high, 0 medium, 3 low, 3 info
---

## Security verdict: PASS (with notes)    (independent owasp-reviewer, measured at 39ccac7; base main 93e4945)

0 critical · 0 high · 0 medium · 3 low · 3 info. A read-only review of the diff and the code; no guest, no network call.

### Scope
- **Since 888528e:** 11 files, all docs or records (the ADR, `decisions.md`, `eval-report.md`, `g1/TRACEABILITY.md`,
  `integration.md`, `ledger.md`, `plan.md`, `qe-report.md`, `security-report.md`, `spec.md`, `tasks.md`). The same diff
  restricted to `wellforge-plugin`, `adapters`, `.github` and `scripts` is empty, so the earlier code findings and
  verifications are unaffected.
- **Assessed:** the operator-approved spec amendments A1-A4 and AC-5.4 (`decisions.md`, last section) and the ADR
  amendment note.

### Assessment
1. **No approved guarantee is weakened.** The relay-path Guarantee (relayed, port 443, exact hostname, SNI equal, only
   `lo`) is unchanged; the guard paragraph is additive. AC-1.2's refusals are unchanged and the catalogue move to the
   root-owned `<etc>/egress.json` is a strengthening (never service-writable). AC-5.4 is new and additive. AC-3.4 and
   AC-1.x-AC-6.x are untouched. The trusted set grows by the guard, the installer and the root-owned catalogue: a stated
   trust expansion the operator accepted.
2. **The guard is scoped to installed Linux nodes and matches the code.** `forgenode/service.py` `verify_identity()`
   runs `_check_egress_guard` under `if lay.platform == "linux":`, before ready and before every dispatch, whatever the
   policy; refusal `egress_guard_unverified`. An autonomous service is refused on macOS (`autonomous_refusal`), so
   "the only autonomous deployment target, I14" is accurate. `forgeworker/policy.py` offers `controlled-egress` on the
   container backend with no guard check, matching "Elsewhere no guard runs". `egressguard.py` is unchanged since the
   last review (ruleset, stub-resolver exception, marker, 5 s check).
3. **The two trade-offs are stated accurately.** The Goal's "no privileged component" is narrowed to the pod, forwarder
   and relay; the AF_VSOCK residual (dockerd and slirp4netns, outside a container) matches `egressguard.py` and the
   node unit's `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6` (`services.py`).
4. **The ADR amendment note is accurate**, with a superseding clause for the older body text. No credential, local
   path, personal data or hostname in the diffed docs.
5. **Earlier lows:** L1 (X10 one direction) remains; L2 (`socket_paths` a sanity check only) remains; L3 (the inferred
   AC-6.1 direct-path row printed as PASS) remains; L4 (Guarantee wording scope) is **resolved** by the scoping. The
   previous report's condition that the amendments were pending approval is satisfied by the recorded approval.
   Integrity gap §7.39 remains open as debt for WF-016/WF-017.

### Findings
- **[low] L1, X10 is one-directional** (`forgeworker-docker.test.py`, X10). Accepted; the structural check (no
  attachment to the other run's bridge or volume) is symmetric.
- **[low] L2, the `socket_paths` probe is a sanity check, not evidence.** The by-name mounts check is the real evidence.
- **[low] L3, the AC-6.1 judge prints its inferred direct-path row as PASS** (`scripts/tests/wf008c-ac61.py`). It rests
  on `launched=true` and the product gate `egress_unverified` in `container.py` `_launch_in`; the row says "product
  gate". Suggested follow-up: a distinct token such as INFERRED.
- **[info]** The non-goal "Host firewalls and privileged helpers" keeps its old opening; the amendment parenthetical is
  accurate.
- **[info]** The AC-6.1 judge does not check the attempt's policy; the relay log and the check and worker events imply
  it for the attempts they cover.
- **[info]** The AF_VSOCK barrier for containers is Docker's default seccomp profile; the product requires only that a
  seccomp filter is active, and the G1 probe is version-specific evidence.

### Verified as sound
The amendment text matches the code and the earlier-verified guard behaviour; A3's credential-removal and A4's
"fencing unchanged" are operator-approved scope statements whose code was covered earlier (S3) and is unchanged. The
amendments agree across `spec.md`, `decisions.md` and the ADR note; no criterion is dropped or relaxed.

## History

### Security verdict: PASS (with notes)    (independent owasp-reviewer, measured at 888528e; base main 93e4945)

0 critical · 0 high · 0 medium · 3 low · 3 info. A read-only review of code and diffs. The X10 test was judged from its
source; its results are in targeted run 52144391912.

### Scope
- **Changed since the previous review at 98a3075** (`git diff 98a3075..888528e`): X10 in
  `wellforge-plugin/scripts/tests/forgeworker-docker.test.py`; `scripts/tests/wf008c-ac61.py` and `.test.py`; one
  `ci.yml` line that runs that test; `spec.md` (amendments A1-A4, AC-5.4); `decisions.md`, `integration.md` §7.65,
  `ledger.md`, `tasks.md`, `qe-report.md`, `eval-report.md`.
- **Unchanged:** the product code (`wellforge-plugin/` without its tests, and `adapters/`). That diff is empty.

### Findings
- **[low] X10 covers one direction only.** Run B probes run A, and only A has a service. A probing B, and B's services
  probing A, are not exercised. The structural check (no attachment to the other run's bridge or socket volume) is
  symmetric by construction; the dynamic proof is not.
- **[low] X10's `socket_paths` probe is a sanity check, not evidence.** It looks for host-side paths, such as the
  volume's mount point, inside B's mount namespace. Those paths mean nothing there under rootless or VM-hosted daemons.
  The real evidence is the by-name check of every B container's mounts, and that check holds.
- **[low] The AC-6.1 judge prints its inferred row as PASS.** The direct-path refusals row is inferred from
  `launched=true`, through the product gate (`container.py` `_launch_in`, about 988-995, which raises
  `egress_unverified` when `_egress_verify` reports a problem). It is not an observation. The row's text says
  "product gate", so it is honest in context, but a separate token would make that plain to someone reading only the
  result token.
- **[low] Scope of the Guarantee wording.** AC-5.4 applies to an installed Linux node. The Goal and Guarantee paragraphs
  read as unconditional, and the spec does not say what holds where the installer-managed guard is absent. A3's
  credential-removal behaviour and A4's "unchanged" fencing claim are operator-approved scope statements; this review
  did not re-verify A4's code, which the previous review covered (S3).
- **[info]** The judge does not check the attempt's policy. The relay log and the check and worker events imply
  `controlled-egress` for the attempts the events cover.
- **[info]** The AF_VSOCK barrier for containers is Docker's default seccomp profile. The product requires only that some
  seccomp filter is active (`Seccomp == "2"`, `container.py` about 207 and 320). The G1 probe is version-specific
  evidence.
- **[info]** The relay has no TCP listener, so X10's "the kernel refused" control proves the address is routable, not
  that a service answers.

Verified as sound:
- **X10's positive controls** make its negatives meaningful. The helper container on A's bridge is removed in
  `oneshot`'s `finally`, and a leak would fail the networks-gone check.
- **The AC-6.1 judge's ordering and image checks.** Its OBSERVED/PASS split is right: an attempt outside the event
  window is never PASS.
- **Spec amendments A1 and A2 match the code:**
  - the guard ruleset and its stub-resolver exception (`egressguard.py` about 175-202);
  - the 5-second check and the durable marker (`egressguard.py` about 87-92 and 674-695);
  - the service gate before ready and before every dispatch (`service.py` `_check_egress_guard`);
  - the root-owned catalogue (`forgeworker/egress.py`).

  No amendment widens trust or drops a guarantee.
- **Records scan of the diff:** no credential-shaped string, personal data, absolute local path or infrastructure
  identifier. The only token-like string is the documented synthetic rehearsal-key prefix.

### Mandatory items
1. **The acceptance-criterion integrity gap (integration.md §7.39) is unchanged and still open,** as technical debt for
   WF-016/WF-017. It now applies directly to this PR: the human reviewer must read the `spec.md` diff, meaning
   AC-1.2, the threat model, the Guarantee and the new AC-5.4. The amendments are pending that approval.
2. **The 5.2c dispositions and the guard's threat model** are unchanged and consistent with D1 as amended.
3. **The earlier findings** (S1 DNS through the resolver stub, now stated in the spec as the guard's one exception; S2-S7)
   are unaffected: the product code is unchanged, and the one `ci.yml` line only adds a test run.

### History
- 888528e (2026-12-27): PASS (with notes), 0/0/0/3 low/3 info. This review.
- 98a3075 (2026-12-27): PASS (with notes), 0/0/0/5 low/1 info. Its full report is kept below.

### Previous review, kept: PASS (with notes) at 98a3075 (independent owasp-reviewer; base main 93e4945)

0 critical · 0 high · 0 medium · 5 low · 1 info. Read-only review; no guests or network calls.

### Scope
Read in full: `.github/workflows/test-image.yml`; `node-diagnostic.yml` (header, triggers, permissions, token handling,
uploads); the `ci.yml` delta since 4da6046; `forgenode/egressguard.py` (constants, ruleset generation, expected rules,
`fail_closed`, `apply`, `check`, `recover`, marker and status paths, host file-write helpers); the `forgeworker/runtime.py`
delta (canary rotation, `canary_seq`, pending-canary recovery, record validation). Skimmed or relied on evidence:
`egressguard.py` judges and `RealHost` internals (signature level); the install, service, services, identity, layout,
doctor and cli deltas (diffstat only); the units and drop-ins (integration.md §7.56–7.64 and the tests' stated
coverage); the new tests and the G1 driver (not reviewed); the real-nft CI results (recorded evidence). The product delta
since 4da6046 is confined to `forgenode`, `forgeworker/runtime.py`, `config/node/lima/wellforge-node.yaml` and tests;
`forgesched` and the native packages are unchanged.

### Findings
- **S1 low, new, accepted: DNS through the resolver stub is the one residual egress path.** `egressguard.py:116`
  (`_policy_rules`) accepts UDP to 127.0.0.53:53 for the service uid and subuids, then drops fib
  local/broadcast/anycast/multicast and the forbidden v4/v6 sets; TCP to the resolver is deliberately not accepted.
  Names the stub resolves upstream can carry a low-bandwidth covert channel the relay cannot see. Mitigations: the stub
  is the only resolver (`resolv.conf` check), LLMNR/mDNS disabled by drop-in, gateway judge, all enforced by the 5 s
  check. Consistent with D1 (amended); a documented residual, not a closed channel.
- **S2 low, new, positive: fail-closed design is sound.** Marker written and fsynced before any stop
  (`egressguard.py:1091-1131`); one irreversible-job stop transaction; ruleset re-loaded on failure; `marker_present`
  treats any error as present; boot and check never re-arm; `recover` needs root, a quiet node and no identity
  processes, then re-verifies before clearing. O_EXCL/O_NOFOLLOW/fchmod/fsync writes; marker and status 0644 under
  root-owned directories, read by the node with a root-owner check. Residual: the guard trusts root and the kernel and
  covers only the service uid and its subuid range (`meta skuid`), by design.
- **S3 low, new: canary rotation and monotonic `canary_seq`.** Persisted counter written with the pending allocation
  before any create; counter bounded to 10^9, a sequence above it rejected; a name collision with a recorded canary
  discards the pending allocation, never adopts, stops or removes it, re-allocates once, then `ownership_mismatch`;
  the re-check under the hold prevents a double canary. No integrity issue; the earlier L1/L3 items are addressed.
- **S4 low, new: CI workflows.** `test-image.yml` and `node-diagnostic.yml` trigger only on pushes to `diagnostic/*`
  (write access needed; fork PRs do not trigger them); `contents: read`, plus `packages: read` for the acceptance job;
  checkout with `persist-credentials: false`; test-image pushes nothing to a registry, 1-day artifact, built-in
  negative checks; node-diagnostic uploads secret-searched evidence for 30 days; `GITHUB_TOKEN` handoff via `env -u`
  plus stdin; `${{ }}` in `run:` limited to `secrets`, `github.actor` (via `env`) and `runner.temp`; no injection
  found. Note: consider the shorter retention for the diagnostic artifact too.
- **S5 low, pre-existing, unchanged: tag-pinned actions** (`actions/checkout@v7`, `actions/upload-artifact@v4`) in
  `images-publish.yml:44,93` and the two new workflows. Pin by SHA, first in `images-publish.yml` (package publishing).
- **S6 low, pre-existing, accepted (D6): `native-execute` has unrestricted Bash while the CLI holds
  `ANTHROPIC_API_KEY`.** Unchanged. D7 showed the relay allowed only `api.anthropic.com:443` and N5 found 0 key hits;
  compensating controls: relay allowlist, spend stop, dedicated key.
- **S7 info, pre-existing: pathspec magic** on the feature path; unchanged, harmless.

### Mandatory items
1. **Acceptance-criterion integrity gap (integration.md §7.39): pre-existing, unchanged** (`forgesched` has no diff
   since 4da6046). The `spec.md` diff versus base adds 218 lines; since 4da6046 it changes only the D1 scope amendment
   ("a guest-local egress guard managed by the installer is in scope; the host's own firewall stays out of scope"),
   which relaxes a scope exclusion and should be read closely. Acceptable only as numbered debt for WF-016/WF-017, with
   the PR's human reviewer reading the `spec.md` diff. Severity: medium in the abstract, low for this merge.
2. **5.2c dispositions and the guard's threat model: consistent with D1 (amended) and D6.** The two host-directed
   probes were withheld (NOT-RUN), with a judge that FAILs if the worker or relay touched a withheld name; relied on the
   recorded evidence that they were never contacted. The guard drops every non-global destination for the service
   identity except the UDP resolver stub; the relay's refusals are the first layer, the guard defense in depth. The
   `2001::/23` carve-out is a literal list, independent of the interpreter's tables. Residuals: S1 and the root/other-uid
   scope.
3. **D7 key handling (§7.64.9): low, acceptable, with a caveat.** The watchdog destroyed the guest (170 min), with the
   node's encrypted key copy on its disk, before `d7revoke`, so no guest-side 401 check ran; revocation rests on the
   operator's console action. Compensating: dedicated, spend-limited (USD 5) key; about USD 0.036 total spend; vault copy
   destroyed with the disk; N5 found no key in logs or processes. Recommendation: one unbilled models-list call with the
   revoked key from the operator host (expect 401), recorded separately; otherwise the PR states the revocation proof is
   operator-console-only.

### History
- 4da6046 (2026-12-19): PASS (with notes): 0 critical/high/medium; §7.39 gap accepted as WF-016/WF-017 debt;
  unrestricted Bash (D6) and tag-pinned actions low; pathspec and mode-only notes info.
