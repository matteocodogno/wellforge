# 20261203 — The Pilot Repository Enforces the Branch Policy Every WellForge Repository Carries

**Date:** 2026-12-03  
**Status:** Accepted (WF-003 spec amendment SA-1, Option A, chosen 2026-12-03; the settings are applied in task T9, before the negative gate cases in US-3)  
**Deciders:** WellForge maintainers (WF-003 owner, who gave approval 2b for this change)  
**Project:** `matteocodogno/wellforge-pilots` (`main`); the connections-skill policy in `wellforge-plugin/skills/connections/references/github.md` §2–3

---

## Context

On 2026-12-03, `main` in the pilot repository had no branch protection. `…/branches/main/protection` returned 404 and `…/rulesets` returned an empty list, and `allow_merge_commit` was `true`, so a failing check blocked nothing. The negative gate cases in US-3 are draft pull requests, and GitHub refuses to merge any draft, so the statement "the PR cannot merge" would have held whether the gate was red or green. It therefore tested nothing about the gate. The connections-skill policy prescribes, for every WellForge repository, no merge commits, linear history and required status checks. Phase 7's claim that a green gate means something depends on enforcement at the point where code reaches `main`.

## Decision

We will apply the connections-skill policy to `main` in `wellforge-pilots` before the negative cases run. That means `allow_merge_commit=false`, `required_linear_history=true`, and the catalog and storefront quality gate jobs and the three floor jobs as required status checks. `enforce_admins` stays `false` and no review is required, as decided for `wellforge` under B-08. This keeps the owner's fast-forward pushes in US-1 and US-2 possible. AC-3.1 is reworded so that the failing check is "a required status check on `main`", which can be observed on a draft pull request. The settings are recorded before and after the change.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a claim that something is blocked is backed by a signal the repository produces, while no enforcement reads that signal. The signal goes red, so the claim reads as proven, but the route to the protected branch stays open. The claim is then true on paper and false in the repository it describes. The enforcement is often kept somewhere else, in a template, a central skill or a CI file, and it is assumed to be present where the claim is made.

This shape is symmetric. On the **enforcement side**, a required check can name a job that is no longer produced, because the job was renamed. The rule then never reports, and the gate is unenforced without anyone seeing an error. On the **bypass side**, an administrator or owner route around the enforcement is a gap; it must be stated as a gap, not left implicit, because the claim "cannot happen" is then false for that route. On the **read side**, a skill or document that describes the policy is not the same as the policy in the repository it governs. Recognise it by taking any sentence of the form "X cannot happen" or "X is blocked", finding the setting or code path in the repository the sentence is about that makes it true, and checking that the setting exists there and names a signal the repository actually produces.

## Options considered

### Option A — Connections-skill policy on pilots `main`; required check names equal job names; `enforce_admins=false`, no review (chosen)

**Pros:**
- The claim "a red gate blocks" becomes observable on a draft pull request, which is what the negative cases need.
- The pilot matches the policy that every other WellForge repository carries.
- Central gate configuration is untouched, so AC-3.4 holds.

**Cons:**
- The owner can still push directly to `main`. This is a deliberate gap, and it is stated.
- A single maintainer can merge without a review.
- Required check names must be kept equal to the job names by hand, so a rename of a job has to change the protection too.

### Option B — Reword "cannot merge" as "the check rollup is failing"; record "pilot `main` is unprotected" as a known limitation and a pilot finding (rejected)

**Pros:** no settings change before US-3; the evidence describes exactly what was observed.

**Cons:** a "green gate means something" claim then cannot include "and it blocks". The pilot is left without the policy that every WellForge repository is supposed to carry, and the release is judged on that pilot.

**Rejected** because the limitation would be a known gap in the very repository the release claim rests on. Leaving the pilot unprotected and calling that a limitation has the same effect.

## Consequences

**Positive:**
- The negative-case table in `EVIDENCE.md` shows that a red gate blocks a merge, not only that it turned red.
- The pilot repository follows the same policy as every other WellForge repository.

**Negative / trade-offs:**
- Direct pushes to `main` remain possible for the owner. The owner's fast-forward pushes in US-1 and US-2 depend on this.
- No review is required, so the protection is a required-check gate and not a second pair of eyes.

**Risks:**
- A required check whose name no longer matches a produced job is silently unenforced. Mitigation: the before and after API responses are recorded in T9, and the negative cases in T10 show the named check failing on a draft pull request.
- The bypass path could be mistaken for enforcement. Mitigation: `enforce_admins=false` is recorded as a deliberate gap in the evidence, as B-08 recorded it for `wellforge`.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
