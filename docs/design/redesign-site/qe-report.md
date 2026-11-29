# QE verdict: PASS (measured at 983367c, tree clean for site/index.html; baseline 0dfa41d)

Pipeline: redesign, step 6. Checklist: `audit.md` `## Invariants` plus the frontend-design
Quality floor. Full mode (production tier). Plugin 2.66.0 predates redesign verification;
the redesign-audit case was read from the repo copy of the quality-engineer agent and followed.

Nothing was BLOCKED. Notes on method: the Playwright MCP browser was in use by another
session, so rendering used headless Chrome. Headless Chrome clips the window at about 500px,
but a 360px check was still possible: the page was loaded in a 360px-wide `<iframe>` (media
queries follow the iframe width) and `scrollWidth` was read from it. So 360 was measured,
not only read from CSS.

| Check | Expected | Actual | Result |
|---|---|---|---|
| Inv 1: section ids and order | identical to 0dfa41d | main > hero, term, problem, output, pillars, flow, architecture, why-not, presets, tiers, workflows, status, start, footer: identical list, same order | ✓ |
| Inv 2: visible text | only licence -> license | extracted-text diff (scripts and styles excluded): exactly one change, "licence." -> "license." | ✓ |
| Inv 2: commands / install blocks byte-identical | 10 `<pre>` blocks identical | 10/10 byte-identical (base vs HEAD) | ✓ |
| Inv 3: every href / src | unchanged | 35 href/src pairs; the only differences are the 4 shield image URLs (see Inv 5). Nav hrefs, skip link to #main, GitHub/docs links, "see every command" link all identical | ✓ |
| Inv 4: brand assets | forgey-440.webp, icon-192.png, favicon, manifest, og-image, alt text unchanged | all present in the href/src/alt comparison with no diff | ✓ |
| Inv 5: 4 shield URLs | differ only in colour params | only `labelColor=161b22` added and `color=` values changed (to 30363d); path, query, label, dynamic JSON source identical | ✓ |
| Inv 6: no new host / font / CDN / image | none | hosts before and after: example.com, github.com, img.shields.io, wellforge.dev (same); no `@import`, `@font-face`, `url()`; 5 `<link>` tags before and after | ✓ |
| Inv 7: `<script>` block | unchanged | 1 block, byte-identical, so the reduced-motion early-returns are intact | ✓ |
| Inv 7: reduced-motion CSS block | kills every animation and transition | block still has `animation:none !important; transition:none !important`, `scroll-behavior:auto`, reveal visible. Computed with `--force-prefers-reduced-motion`: 0 animations, 0 transitions, 0/57 reveal elements hidden, scroll-behavior auto, at 1280 and 500. Without it: 8 animations, 62 transitions, scroll smooth (the flag is what turns them off) | ✓ |
| Inv 7: nothing hidden with JS off or motion reduced | visible | reveal hiding is applied only by the script (`data-reveal` set in JS); with reduced motion the hero transcript is fully visible in both screenshots | ✓ |
| Inv 8 / floor: contrast, text (4.5:1) | all pairs >= 4.5 | 40 text/background pairs computed (WCAG luminance). Lowest: ember on ember-soft over surface 5.46, comment on surface 5.62, muted on s2 6.35. Header-comment values reproduce: muted/bg 7.56 (7.6), muted/surface 6.91 (6.9), ember/bg 7.34 (7.3), bg on ember 7.34, comment on code 6.33 (6.3), ember/wash 6.86 (6.9), muted/warm 6.58 (6.6) | ✓ |
| Floor: focus ring contrast (UI, 3:1) | >= 3 | ember ring 7.34 on bg, 6.71 on surface, 7.55 on code | ✓ |
| Inv 9 / floor: visible focus | `:focus-visible` ember ring covers links, buttons, `.tier-scroll` | rule unchanged (2px solid ember, offset 3px). Computed after `.focus()`: `.tier-scroll` (tabindex=0, role=region, aria-label), `a.btn-primary` and `button.copy` all match `:focus-visible`, outline solid 2px rgb(255,123,57) | ✓ |
| Inv 10: no horizontal page scroll | scrollWidth == clientWidth | 1280: 1280/1280. 500: 500/500. **360 (iframe): 360/360.** Zero elements outside the viewport other than inside `pre` / `.tier-scroll` | ✓ |
| Inv 10: wide content scrolls in its own container | tier table, pre | tier table 576px (min-width 36rem) in `.tier-scroll` of 312px at 360, 452px at 500: scrolls inside. `pre` blocks scroll inside at 500 (502, 627, 486 over 450) | ✓ |
| Inv 11: behaviour | typing, copy buttons, reveal, sticky nav, hide-sm | script identical; hero typing is in progress in the motion screenshot (cursor after "/we"), full transcript in the reduced-motion one; sticky nav and hide-sm collapse visible in the 500px render (only "Get started" and "GitHub" remain) | ✓ |
| Gate: slop-check site --json | 0 findings | 0 findings, level none (was 10) | ✓ |
| Gate: check-docs.py | pass | "docs consistent, version 2.67.0 in sync", exit 0 | ✓ |

## Defects

None.

## Observations (not defects)

1. `.tier-scroll` gained an `aria-label="Rigor tiers compared"` (with role=region). It is an
   attribute only, not visible text, and it is what makes the new focusable region
   announceable. It is not in the invariants, so it is recorded here as an intended addition.
2. Non-text boundary contrast is unchanged from the baseline: `--border` #30363d is 1.55:1 on
   bg, and the `--ember-line` card border is 2.94:1. Both outline cards and dividers, which
   carry no information a label does not (the ghost button and the copy button have text), so
   they fall outside the 3:1 UI-boundary rule. Not a regression; flagged for awareness.
3. The pipeline diagram animation changed from `infinite` to one iteration, consistent with
   the one-orchestrated-moment note. Reduced motion still kills it.

## Evidence

Screenshots (untracked scratch, not committed), in `.forge/design/site/`:
`qe-1280-rm.png`, `qe-500-rm.png` (full page, reduced motion), `qe-1280-rm-hero.png`,
`qe-500-rm-hero.png`, `qe-1280-hero-motion.png`, `qe-500-hero-motion.png`.
Scripts (invariant diff, contrast, DOM probe) were run from a temp directory and removed.
No owasp-reviewer pass needed: static page, no input handling or new dependency.
