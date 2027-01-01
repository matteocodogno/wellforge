# Decisions — Trust boundary for agents and MCP (WF-004)

Choices that the spec did not dictate on its own. The first entries are the operator's binding
interpretations of the approved revision; agent decisions made during implementation are
appended below them by the main loop. Disagree with one? It is drift: amend the spec/plan and
re-sync tasks — do not quietly edit the code.

## Operator · binding interpretations of spec revision 3 · 2027-01-01

Approved revision: commit `947205f236d32ee228d67cd05c001c2c83bf28f4`, `spec.md` sha256
`e6694fd33b750bc7a3ce2b5078d6346533008011f014b257ef60d96346ed9be7`. These interpretations bind
the plan, the tasks and the implementation.

- OD-1 (unverified agent identity, AC-4.5): an interactive ask is acceptable only for an
  operation that can be authorized independently of the missing agent-identity guarantee. An
  operation that requires verified agent identity or privilege inheritance cannot be
  established by operator consent: it stays refused unless an explicitly approved alternative
  profile provides the required enforcement. A profile is never silently downgraded.
- OD-2 (user-scope MCP servers, AC-5.x, AC-6.3): unattended execution refuses when configured
  MCP capabilities cannot be verified against the trusted allowlist. A server's presence in
  user-scope configuration is not an authorization. An allowlisted server is still constrained
  to its authorized tools, targets and effects.
- EC-1 (egress vs remote write, AC-6.x): controlled network egress and remote-write
  authorization are distinct guarantees. WF-008C enforces network destinations within its
  supported scope; application-level write prevention is not inferred from destination
  allowlisting. Remote-write restrictions are verified independently (scoped credentials, tool
  mediation, enforceable authorization mechanisms where available); a mandatory guarantee that
  cannot be established is reported unsupported and the affected unattended profile refuses.
- Envelope: the operator inserts the `envelope:` frontmatter by hand. Agreed limits: at most
  four PR CI workflow executions (final candidate reserved), two remediation rounds, independent
  review with re-verification, no additional paid provider usage, no manual CI dispatch or
  capacity retry, no merge, release, version bump or image publication without separate
  approval.
- Sequencing: plan, contract design with executable contract tests, the contract-only PR and the
  WF-010 handoff are approved; the handoff is produced without waiting for the full WF-004
  implementation; the contract PR is not merged without the operator's approval.

Normative check against revision 3: AC-4.5 (interactive ask for calls that need the missing
guarantee) and AC-6.6 (WF-008C cited for profiles needing containment, readable as covering
remote write) contradict OD-1 and EC-1 and need an amendment; OD-2 is already supported by
AC-3.1, AC-3.5, AC-5.1–AC-5.3 and AC-6.3.

## Operator · approval of spec revision 3a · 2027-01-01

- Approved: replacement of AC-4.5, replacement of AC-6.6, new AC-6.6a, exactly as proposed;
  `status: approved`, `approved: 2027-01-01`.
- Approved revision 3a: commit `4cd0e25b9a0ad427196b571032e7b2e8bd5b1f38`, `spec.md` sha256
  `c207063141e5cc28f7699bcec4dbf5f2823ce0c88d3e6995257fa55fed228e68`.
- Revision history: draft `56ac821` (2026-12-04, carried as `8292f4e`); revision 2 `10241d3`;
  revision 3 `947205f` (sha256 `e6694fd3…9be7`); revision 3a `4cd0e25` (approved).
- Approved next: `/wellforge:plan`, contract design with executable contract tests, the
  contract-first PR, its independent verification, the machine-readable WF-010 handoff. The
  contract PR is not merged without the operator's approval; no release, version bump or image
  publication. Only material architecture, scope, security or budget exceptions are escalated.

## Operator · plan approval · 2027-01-01

- `plan.md` approved as committed in `7fb66f4` ("plan approved"); status set to `approved`, the
  three ADRs moved from Proposed to Accepted. The execution envelope is still to be inserted in
  the spec frontmatter by the operator; until then no push or PR.

## T1–T4 · backend-dev · 2027-01-01
- scope: T4 committed but not ticked — why: quick check red because check-docs requires a `ci.yml` run line and `.github/` is forbidden in S0 — where: tasks.md, scripts/check-all.sh
- reinterpretation: kept the decision output shape exactly as in the plan (no `session_mode`); "no ask while unattended" is a semantic rule over (request, decision) — why: the plan's shape has nothing the schema can relate it to — where: decision.schema.json, CONTRACT.md rule table
- assumption: invalid-example convention is a wrapper file `{schema, description, instance, [request], breaks:{rule, enforced_by}}` — why: a top-level annotation would break closed-object schemas — where: CONTRACT.md "Examples", examples/**
- reinterpretation: `unattended_contract.mandatory` is minItems 6 in the schema, with "each of the six exactly once" a semantic rule — why: the subset has no uniqueItems or contains — where: trust-policy.schema.json, test
- assumption: `call.input` is the single open object (`x-opaque`); all other objects are closed — why: the tool input is untrusted and opaque by design — where: decision.schema.json
- assumption: MCP target patterns and scope targets must contain one non-wildcard, non-space character, and MCP versions must be exact semver pins — why: the subset has no `not`, and "matches everything" and unpinned ranges need rejecting — where: both schemas
- assumption: resolver double refusal codes — `null`, `granted:false` and expired give TB-AUTH-MISSING; exception, timeout, malformed and scope mismatch give TB-AUTH-RESOLVER; wildcard effect or all-matching target gives TB-AUTH-SCOPE, checked before schema validity; several resolvers are asked in registration order, first valid grant wins, otherwise the first failure code — why: the plan states the codes but not the precedence or expiry code — where: CONTRACT.md, test
- assumption: one reason code per non-allow effect means `reason_codes` is the list of those effects' codes in effect order, duplicates kept; an allow effect has none — why: plan text fixes only "exactly one" — where: CONTRACT.md, test
- default: `versions.json` records a sha256 of each code's meaning, so "re-meant" is mechanically detectable — why: AC-10.3 wants a tested ledger; editing a meaning now needs a new version entry — where: versions.json, test
- default: routine — example targets, ids and fixtures use `.invalid` hosts and no secret-like names (the guard hook blocked a literal dotfile name, so the secret-read example target is `workspace:secret-name`) (3)
- default: the T3 file `CONTRACT.md` was amended once inside the T3 commit (status sentence on its own line); no T1 to T3 file was touched by the T4 commit.

## Main loop · plan amendment R-1 · 2027-01-01
- reinterpretation: the "nothing under `.github/`" rule was the plan's and the tasks' test row, not spec AC-10.2 (which requires no runtime decision change). `check-docs.py` requires every suite to be named in `ci.yml`, so S0 adds that one `run:` line (and a comment); the diff guard accepts only that. Not escalated: no AC, security control, external effect or budget changes. Plan §Amendments R-1; tasks T4 re-synced.
