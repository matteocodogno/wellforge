---
name: frontend-design
description: >
  WellForge visual direction — choosing palette, typography, layout and the one signature
  element deliberately, instead of the look every project in the stack gets by default. Use
  when designing a NEW product surface (a greenfield first UI, a landing/marketing/public
  page, a standalone prototype or demo), when reshaping an existing UI on purpose, or when
  the user asks for "personality", "a visual identity", or something that "doesn't look
  AI-generated". Do NOT use to add a feature inside a project that already has a design
  system — there the system wins. Authoritative for the surface-class gate, the two-pass
  token system, the anti-default calibration list, the contrast/motion floor, and how
  direction lands in design.md and the theme (never ad-hoc CSS).
---

# Frontend design — visual direction, gated

Everything else in WellForge pushes toward **sameness**, on purpose: reuse the component
library, match the surrounding code, never introduce a second UI library. That is correct for
the internal apps most of the pipeline builds, and wrong exactly when the surface *is* the
product — a landing page, a first impression, a demo someone decides on in eight seconds.

This skill is the narrow escape hatch. It is not a licence to redecorate: it applies to a
specific class of surface, produces a **token system** decided before any code, and hands that
system to frontend-dev to implement as **theme tokens**. Sameness stays the default; this is
the documented exception.

## The surface-class gate — run this first, state the result

| Surface | Verdict | What you do |
|---|---|---|
| A feature inside a project that already has a theme (every **adopted**/brownfield project, every scaffold past its first UI) | **The system wins** | Apply it well. No new palette, no new type pairing, no new radius scale. Reuse components, use existing tokens, add nothing to the token set. Read only the *Quality floor* and *CSS pitfalls* below, then go back to the designer's normal flow. |
| A new **public-facing** area of an existing product (first landing page, marketing site, docs shell, a new product line) | **Extend, don't restart** | Inherit the existing type system and neutral scale. You get **one** new axis — usually an accent plus the signature element. State what you inherited and what you changed. |
| A greenfield project's first UI, a standalone prototype, a demo or artifact whose whole job is impression | **Full direction** | The two-pass process below. |
| An **existing** screen someone asked to fix because it looks generated — "unslop it", "polish this dashboard", "make it not look AI-made", or a live site given only by its URL | **Redline audit** | *Reshaping an existing screen* below: audit first, then decide how much to change. The audit's level, not taste, picks which of the three verdicts above the direction follows. |

Ambiguous? **Ask** — same rule as discovering the component library: never resolve ambiguity
by defaulting. And there is no path where distinctiveness beats a stated brief: **where the
user or the spec pins an axis down, that wins**, including when it asks for one of the
defaults listed below.

## Rigor tiers

Per [`rigor-tiers`](../rigor-tiers/SKILL.md): `production`/`mvp` run the designer, so both passes run there. `spike`
never spawns the designer — but the main loop may load this skill when the spike's *whole
point* is a visual prototype. In that case run **pass 1 only**: name the tokens, skip the
critique round and the evidence log, mark it `// SPIKE:` and move.

## Pass 1 — the token system, before any code

Four named things. No prose designs, no "modern and clean" — every entry is a value someone
can implement or argue with.

- **Color** — 4–6 named hex values (`ink`, `paper`, `signal`, …), each with the job it does.
  Not "a palette generated from a hue"; roles first, then values.
- **Type** — the faces for 2+ roles: a characterful **display** face used with restraint, a
  **body** face that complements rather than echoes it, and a **utility** face if there is
  data or captions. Name the scale, weights and tracking. **State the delivery mechanism**
  per face — self-hosted (`@fontsource/*` or a local `woff2`) or a system stack. A CDN
  `<link>` is not a delivery mechanism in a project with a CSP or an offline build; check
  before you choose a face you cannot ship.
- **Layout** — one sentence of prose plus an ASCII wireframe. Compare two before picking one.
- **Signature** — the single element this page is remembered by, and why it belongs to *this*
  subject. One. Everything around it stays quiet.

Ground it in the actual subject. The spec's domain — its materials, artifacts, vocabulary,
the shape of its data — is where non-generic choices come from. If the spec doesn't pin the
subject down enough to design from, name the subject, its audience and the page's single job
yourself, and say that you did.

## Pass 2 — critique the plan, then write code

Review the token system against the brief **before** implementing. The test: *would this plan
come out roughly identical for a different brief in the same stack?* If yes, it is a default
wearing a plan's clothes — revise it and say what you changed and why.

Three looks currently dominate AI-generated design; all are legitimate for some briefs, and
none of them should be where you spend a free axis:

1. Warm cream background (~`#F4F1EA`), high-contrast serif display, terracotta accent.
2. Near-black background, one bright acid-green or vermilion accent.
3. Broadsheet layout: hairline rules, zero border-radius, dense newspaper columns.

WellForge has a **fourth** default, and it is ours: untouched Mantine plus Tailwind's
slate/indigo, `rounded-md`, `shadow-sm`, a stat row with a gradient number. It is the right
answer for an internal admin screen and a non-answer for a product surface. Recognise it when
you produce it.

Also question structural devices that only *look* like information: numbered eyebrows
(01 / 02 / 03) earn their place when the content genuinely is an ordered sequence and the
order matters to the reader — otherwise they are decoration with a monospace font. Same for
motion: one orchestrated moment beats scattered effects, and scattered effects are themselves
a tell.

Match execution to ambition — maximalist directions need elaborate follow-through, minimal
ones need precision in spacing and type. Then remove one accessory before you ship.

## Where it lands

The durable artifact is a section in `design.md`, between **Component inventory** and
**Accessibility** ([`spec-driven`](../spec-driven/SKILL.md) format):

```markdown
## Visual direction
<surface class + verdict from the gate, in one line>

| Token | Value | Job |
|---|---|---|
| `--color-ink` | `#…` | body text, rules |
| … | | |

Type: <display face + delivery> / <body face + delivery> / <utility>; scale <…>
Layout: <one sentence>
Signature: <the one element>
Risk: <the deliberate choice you would have to defend, and the argument for it>
```

Then, at implementation time:

- **frontend-dev implements this as theme configuration** — Mantine `createTheme` /
  CSS custom properties / the Tailwind theme extension — *never* as hex literals inside
  components. A token used by exactly one component is a smell: promote it or delete it.
- Mockups, and the directions you tried and rejected, go under `.forge/design/<feature>/`
  alongside the [`visual-companion`](../visual-companion/SKILL.md) evidence. That directory is **gitignored** in the
  templates — it is scratch, not the record. If a rejected direction matters, it belongs in
  the `Risk:` line, not only in the scratch dir.

## Reshaping an existing screen — the redline audit

The two passes above design a surface that does not exist yet. A screen that exists, and
reads as generated, needs the opposite order: **find what is wrong before deciding what it
should be**. The work is a designer's redline review — one layer at a time across the whole
screen — and its product is a document someone else implements: the designer audits and
directs, the orchestrator dispatches, frontend-dev changes the code (`/wellforge:orchestrate`,
*Pipeline: redesign*).

The method — audit before direction, the three levels, the five-line direction, the pass
order — is adapted from unslop by Damir Sokolovsky (https://github.com/heydamir/unslop,
CC BY 4.0), reworked for a pipeline where the designer never edits code.

**Fix the craft, keep the product.** The features, the content, the facts and the order of
sections stay; every size, color, word and image becomes deliberate. That is the redesign's
invariant, and it is written down before anything else.

### 1. Look at the real screen

- **In the repository:** find the files that render it, and render it — the Playwright
  browser tools against the running app, at the widths the screen is used at. Judge what
  people see, not only the code.
- **A live site, URL only:** snapshot it. With the browser tools: navigate, scroll to the
  bottom and back (lazy sections load), take a full-page screenshot, then capture
  `document.documentElement.outerHTML` with a `<base href="<url>">` injected into `<head>`
  so relative assets still resolve offline. Save both under `.forge/design/<slug>/`
  (`original.html`, `original.png`) and render the saved copy once to compare. Scripted
  backgrounds and canvas effects do not survive a snapshot — describe them in the audit from
  the live page. A page too large to capture whole: capture the section in scope plus its
  stylesheet links, and say so. The redesign is then a static page in code the user hands to
  whoever owns the site; say that in the audit too.
- **A screenshot only:** frontend-dev rebuilds it as one static HTML file first, and that is
  the original.

### 2. Audit — deterministic first, then your eyes

Run `<plugin>/scripts/slop-check.py --json` over the screen's files (or the snapshot) — the
mechanical tells, each with its fix (the *Quality floor* bullet below). Then add what a scanner
cannot see, from the render: hierarchy that does not read, things off a shared column,
sibling cards with different padding, a chart type that does not fit its data, every element
highlighted so nothing leads, a headline that would fit another product. One line per sign,
with where it lives.

### 3. Decide how much to change — honestly

| Level | When | Direction |
|---|---|---|
| **heavy** | signs across most passes (color, type, icons, copy) | full five-line direction below, then the redline over every pass |
| **light** | mostly designed, a few signs left | **polish**: fix only what the audit found; inherit the existing brand, palette, type and layout. Bigger ideas go to *Suggestions*, not the redline |
| **none** | nothing of substance | say so; at most three refinements with exact values, applied only if the user asks. Never change a good screen to make it different |

`slop-check`'s `summary.level` is a starting point for this call, not the call.

### 4. Direction — five lines, from the product

Derived from what the screen says the product does and for whom, never from what is trending.

- **Product** — what it does, for whom, one plain sentence.
- **Character** — two or three concrete words (`calm, exact, a little warm`). *Clean, modern,
  sleek, minimal, premium* are refused: they describe every template.
- **World** — the place or material the product belongs to; it tints the neutrals and picks
  the accent.
- **Moments** — the one or two places that get rich color and detail (the main chart, a
  rendered object, the product preview). Everything else is quiet chrome.
- **Signature** — one small detail only this product would have, used consistently.

A real brand (a logo, a color, a face that is not itself a tell) is kept and the direction is
built around it. A violet-to-blue gradient and a sparkle are not a brand unless the user says
they are. In a project with a design system the direction is expressed **in its tokens** —
the system still wins on components; what changes is which tokens, how many, and where.

### 5. The redline — passes in order, every item implementable

Grouped by pass, in this order, because each changes how the next reads: **spacing → color →
icons → copy → type → layout → details → motion**. Copy comes before type and layout because
a headline's length decides its size and placement; motion comes last because it should fit a
screen that already works without it.

Every item names a place and an exact change — `R2.3 src/pages/Dashboard.tsx:41 — card
surface: drop bg-gradient-to-br, use the raised-surface token (--surface-2)`. Not "improve
the colors". An item frontend-dev cannot implement without asking is not finished. Tokens,
not literals: a value that appears in more than one item belongs in the theme, and the item
says which token.

Out of the redline, by rule:
- **Claims that cannot be checked** (`Loved by 10,000+ teams`, `10x faster`) — listed under
  *Claims to confirm* for the user; the redline keeps them unchanged until answered.
- **Generated imagery** — a hero scene or an object is a *Suggestion* with the prompt you
  would use; no paid generation runs from this pipeline.
- **Anything that changes what the product does** — a new section, a removed feature, a new
  route. That is a feature with its own spec.

### Where it lands

`docs/design/redesign-<slug>/audit.md` — the durable record (`.forge/design/` is scratch):

```markdown
---
target: <paths, or the URL>
level: heavy | light | none
status: draft          # the orchestrator records approved at the gate — never the designer
date: YYYY-MM-DD
---

# Redesign audit: <screen>

## Target
<what was looked at, how it was rendered, widths; for a URL, the snapshot paths>

## Invariants
<what must not change: sections and their order, content and facts, features and routes,
behaviour, the a11y floor — QE checks the result against this list>

## Findings
<by pass: one line per sign, where it lives, slop-check id when it came from the scanner>

## Direction
<heavy: the five lines · light: "inherited — <brand, palette, type kept>" · none: omitted>

## Redline
### 1. Spacing
- [ ] R1.1 <file:line> — <change, exact value or token>
### 2. Color
…  (only the passes that have items)

## Claims to confirm
## Suggestions
## Result
<appended after implementation: slop-check before/after, items applied / declined and why>
```

## Craft defaults — exact values, not taste

What the token system (Pass 1) and a redline item assume when nothing else decides.
**Precedence: the brief or spec → the project's design system → these defaults.** In a
project with a theme ("the system wins") they fill only the gaps the system leaves, and they
are applied **through the theme** — Mantine `createTheme` (`headings.fontWeight`,
`defaultRadius`, `spacing`), CSS custom properties, the Tailwind theme — never per component.
Most of them are also signs in `config/slop-signs.yml`; the id is given where one exists.

**Spacing**
- Everything on a **4px grid**; 2px only to nudge inside a small control (`off-grid-spacing`).
- Same thing, same size: one row height and gap per list, one padding per row of cards.
- Space shows grouping: smaller inside a group than between groups. A section label sits
  closer to its own items than to the section above.
- Density sets padding: compact panels and sidebars ~16, cards 20–24, page edges 24–32;
  navigation rows 32–36 tall with 2–4 between them.

**Radius**
- **Nested radius**: inner = outer − the padding between them, never below 4.
- By size: controls 8–10, cards 12–16, panels 14–20. Not everything is a pill.

**Color**
- One neutral ramp, tinted toward the product's world; surfaces, borders and text all from
  it. In apps the surfaces stay near-neutral — the content carries the color.
- **Three text roles** — primary, secondary, muted. Not ten near-identical tints.
- **One accent per screen**, used rarely: the primary action, the selection, the one number
  that matters. Text on it, or it as text, clears 4.5:1 — darken it until it does.
- **One accent per chart**: the series that matters leads, the rest are neutral steps; more
  hues only when series must be told apart, and one still leads.
- Semantic colors carry meaning only (good change, error), toned to sit in the palette.
- Borders are hairlines: the text color at 6–10% opacity. On dark themes depth comes from
  surface steps, not shadows. A gradient is a tone shift inside one neutral, never hue to
  hue (`hue-gradient`, `gradient-text`, `colored-glow`).

**Type**
- **Weights 400 and 500**; 600 for rare emphasis; no 700–900 headings (`heavy-weight`).
  Hierarchy comes from size and color. Mantine's headings default to 700 — set
  `headings.fontWeight` in the theme when the direction says so, not on each `Title`.
- Sentence case; no tracked uppercase labels (`tracked-uppercase`). Tight tracking is for
  large display text only (`tight-small-text`). No italic for emphasis.
- **Numbers: `tabular-nums`** (`font-variant-numeric: tabular-nums`), one format per screen —
  not `$48,210` beside `$124,860.40`.

**Copy**
- **No exclamation marks** in interface text (`exclamation-copy`).
- **A change says what it compares to**: `+12% vs last month`, `3 fewer than last week` —
  never a bare `+12%`.
- The title names the context (the page, the account, the period), not a greeting
  (`greeting-headline`). Short labels and placeholders: `Search` (`wordy-placeholder`).
- Headlines, labels, buttons and captions take no trailing period.
- No hype words (`hype-copy`): say what the product does, for whom, with its own nouns.
  Mock data is plausible — never `$123,456` or `[X]`.

**Icons** — one set (the project's; otherwise lucide), one size (16 or 18) and stroke (1.5),
in the text role's color; no emoji as icons (`emoji-icon`).

**Charts and stat cards** — one main chart is clearly the largest; the type fits the data
(a trend is a line, a comparison bars, a share one stacked bar, a goal a progress bar). A
stat card is a label, a figure and its change with what it compares to — no sparkline
added to fill it.

**Motion** — one ease-out curve; animate `transform` and `opacity`, never layout
properties; hover is a color or surface step, press a tiny scale-down (`transition-all`,
`hover-lift`, `idle-animation`). `prefers-reduced-motion` is in the floor below.

## Quality floor — checkable, not aspirational

- **Contrast: compute it, don't eyeball it.** Every text/background pair the palette allows
  must clear 4.5:1 (3:1 for ≥24px text and for UI boundaries). A palette that hasn't been
  checked isn't finished. This is the visual half of design.md's **Accessibility** section —
  it does not replace it.
- **Focus is visible.** Replacing the default focus ring is fine; replacing it with something
  *less* visible is a defect. A custom ring must survive both the light and dark palette.
- **Reduced motion is honoured by media query**, not by restraint. `prefers-reduced-motion:
  reduce` kills or shortens every non-essential transition.
- **Responsive to 360px.** The signature element degrades gracefully or is dropped at small
  widths — it never causes horizontal scroll.
- **Scan for slop: run the check, don't trust your memory.** `<plugin>/scripts/slop-check.py
  <ui dir>` (resolve `<plugin>` and run it with pyyaml as `/wellforge:doctor` does — the
  Bash tool gets no `${CLAUDE_PLUGIN_ROOT}`) lists the generated-UI tells — off-grid
  spacing, hue gradients, glows, emoji icons, hype copy, 800–900 weights, idle motion —
  with each one's fix, in pass order; `--json` for a list to hand on. Advisory, as the CI `ui-slop` gate is: a finding is a question, and a
  deliberate choice is kept with a `slop-ok: <reason>` comment on its line.

## CSS pitfalls in this stack

- Watch selector specificity between section-level classes and element-level ones — the
  classic symptom is section padding that silently cancels out.
- In Mantine + Tailwind the recurring bug is a Tailwind utility losing to Mantine's own
  styles. Fix it through the theme, `styles`/`classNames` props, or `Box` — not with a wall
  of `!important`.

## What this skill does NOT license

- No new UI library, no new CSS-in-JS runtime, no font that the project's CSP or build cannot
  actually deliver ([`react-ts-vite`](../react-ts-vite/SKILL.md) conventions still hold).
- No rewriting existing screens because the new direction is nicer — not as a side effect
  of another feature (the drift rule). Reshaping a screen is its own unit of work: a redline
  audit with its own gate (*Pipeline: redesign*), never something a feature picks up on the way.
- The designer still writes no code: this produces the `## Visual direction` section or the
  redesign audit, and frontend-dev implements it.
