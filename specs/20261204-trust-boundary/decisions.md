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
