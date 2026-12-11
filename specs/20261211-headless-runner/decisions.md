# Decisions: WF-009 headless runner

These are choices the agents made that the spec, plan and tasks did not dictate. If you disagree with one, treat it as drift: amend the spec or plan and re-sync the tasks. Do not quietly edit the code.

## Design review · main-loop · 2026-12-11
- **reinterpretation:** AC-12.1 and AC-12.2 were re-scoped after the design review (R2).
  - WF-008A cannot prove that a host process group has terminated on macOS (quiesce.py `host_group_verdict`, host.py `cancel`).
  - A live Claude Code run through the scheduler on this Mac therefore ends in `needs_human`, and its native verdict is unverified.
  - macOS validation of the scheduler uses the container backend on Docker Desktop instead.
  - Why: the alternative was to amend WF-008A's macOS guarantee, which is a material contract change that was not authorized. It is raised for an operator decision.
  - Where: spec.md AC-12.1 and AC-12.2; plan §17 R2.
- **scope:** four WF-008A amendments, A1–A4 (runner session, `harness_config_dir`, `lease_s`, head+tail output). None of them widens a refusal. A1 was approved as D1. A2–A4 are what D1, D3 and D4 need in order to work at all. Where: plan §9, §17.
- **reinterpretation:** "does not read the Keychain" (AC-12.1) means that **WellForge** never reads it. The Claude CLI's own credential store, which may be the Keychain, is the official mechanism (D6). Where: plan §17 R13.
