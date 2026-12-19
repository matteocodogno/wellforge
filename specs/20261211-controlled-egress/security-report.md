## Security verdict: PASS (with notes)    (independent owasp-reviewer, measured at 4da6046; code identical to 43dfe3a)

Static review of the branch against main 93e4945. **0 critical, 0 high, 0 medium introduced by this branch; 3 low, 2 info.**

**Scope limit (stated by the reviewer).** Read in full: the round-12 provenance code (`forgesched/supervisor.py`
`_preparation` / `verify_preparation` / `_preparation_note`, `delivery.py` `preparation_delta`), the review prompt change,
the Claude Code adapter controls, `attempt_auth.py`, the relay design and head parsing, `images-publish.yml`, the G1/D7
evidence. Not read line by line: `forge-node credential`, the systemd-creds vault, bootstrap stdin delivery, I11/I12
reconciliation, the I13 verifier, `egress.py`; for those it relies on CI 17, G1 (§7.25) and D7 (§7.42) evidence. No tests run.

**Mandatory item: acceptance-criterion integrity gap (integration.md §7.39).** Confirmed pre-existing (`AUTH_FIELDS`,
`forge-state.py:1282`; not touched by this branch). Mitigations today: the reviewer judges against the request's own,
runner-side acceptance list (`supervisor.py:658`, `prompts.py`), not the spec text; review step 6 blocks any unauthorized
spec change; authorization fields stay deterministically gated; operator-authorized runs; protected-PR human review.
Severity: medium in the abstract threat model, low for this merge. **Not a blocker**, acceptable as technical debt for
WF-016/WF-017 provided it stays a numbered debt item with the plugin-version coupling, the fix is deterministic in
forge-state.py/verify.py (criterion text unchanged since the baseline, or compared with the request's acceptance list), and
the PR's human review reads this branch's `spec.md` diff.

**Findings.**
- low, new, accepted residual (D6): `native-execute` has unrestricted Bash while the CLI holds `ANTHROPIC_API_KEY`
  (`adapter.py:87`); a misbehaving model could write the key into a delivered file; delivery scans names, not content.
  Mitigated by the dedicated key, A1 per attempt, revocation, review and PR. Hardening: runner-side exact-value scan of
  the delivered tree.
- low, new: `images-publish.yml:44,93` pins `actions/checkout@v7` and `upload-artifact@v4` by tag, not SHA, in a job
  with `packages: write` (trigger and gating otherwise tight).
- note: the reviewer's summary counts 3 low findings but itemises the two above; no third low finding was described.
- info, new: the feature path is not checked for git pathspec magic (`:(...)`); harmless because the exact
  `--name-status` equality on the literal path only fails to verify. Option: `GIT_LITERAL_PATHSPECS=1`.
- info, new: a mode-only change to `spec.md` alongside the base line would verify; runner-authored commit, no security issue.

No finding on the adapter controls, the relay, A1 records, or round-12 steering and argument injection.
