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
