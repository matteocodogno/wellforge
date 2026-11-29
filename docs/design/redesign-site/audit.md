---
target: site/index.html
level: light
status: approved
approved: 2026-11-29
date: 2026-11-29
---

# Redesign audit: WellForge landing page (wellforge.dev)

## Target

`site/index.html`, the public landing page: one self-contained file (938 lines, embedded CSS
lines 24-337, a little JS lines 834-936), no build step, assets in `site/brand/`.

Rendered with headless Chrome (`--force-prefers-reduced-motion`, so the scroll-reveal
sections are visible) at **1280** and **500** px wide (headless Chrome clips below ~500, so
360/390 was not checked in a render; the CSS was read for 360). Scratch shots are in
`.forge/design/site/` (`full-1280.png`, `full-500.png` and crops; not committed).
`slop-check.py site --json` was run: **10 findings** (color 4, type 6), scanner level
`heavy`. Contrast was computed (WCAG relative luminance) for every token pair below.

Line numbers in the Redline are against the file **as audited**. Adding tokens to `:root`
shifts every later line, so locate each item by the selector it names; the line is the
anchor, the selector is the key. Apply bottom-to-top, or re-anchor by selector.

## Invariants

QE checks the result against this list.

1. **Sections, their order and ids stay:** hero, `#problem`, `#output`, `#pillars`, `#flow`,
   `#architecture`, `#why-not`, `#presets`, `#tiers`, `#workflows`, `#status`, `#start`,
   footer. No section added, removed or reordered.
2. **Content and facts stay.** The only text change is R4.1 (`licence` to `license`).
   Every claim, command, count, version and link target is unchanged. The playbook
   `commands` and the install blocks are byte-identical (the copy buttons read their text).
3. **Navigation anchors and links stay:** the nav `href`s, the `skip` link to `#main`, every
   GitHub / docs URL, the `see every command` link.
4. **Brand stays:** the Forgey mascot (`brand/forgey-440.webp`, footer, with its alt text),
   `brand/icon-192.png` in the nav and footer, favicon / manifest / og-image, the ember
   accent, the forge-terminal hero.
5. **Version badges stay live.** The four `img.shields.io` badges keep their URL, query and
   data source. R2.11 changes only the colour parameters.
6. **Self-contained:** no new dependency, no external font, no CDN, no image added. Fonts stay
   the system stack and the system monospace.
7. **Reduced motion does not regress.** The `@media (prefers-reduced-motion: reduce)` block
   keeps killing every animation and transition; the JS early-returns for reduced motion are
   untouched; nothing may be hidden when JS is off or motion is reduced.
8. **Computed contrast does not regress.** Every text and background pair stays at or above
   4.5:1 (3:1 for 24px+ text and UI boundaries). The pairs the file already states (header
   comment, lines 25-30) keep their values.
9. **Focus stays visible:** `:focus-visible` ember ring (line 60) untouched.
10. **Responsive:** no horizontal page scroll at 360-1280; wide content (`pre`, the tier
    table) scrolls inside its own container.
11. **Behaviour stays:** hero terminal typing and replay, copy buttons, scroll reveal and the
    stagger, sticky nav with `scroll-padding-top`, the `hide-sm` nav collapse.

## Findings

### Scanner (10 signs, all in `site/index.html`)

| Pass | Id | Where | Verdict |
|---|---|---|---|
| color | `hue-gradient-css` | 53 `body` radial glow `#2a1c16` to `--bg` | **Keep, acknowledge.** A tone shift inside one warm neutral, and the page's single warm light source. Mark `slop-ok` (R2.2). |
| color | `hue-gradient-css` + `gradient-text` | 91-92 `.hero h1 .hot`, ember to heat | **Fix.** Gradient text. Solid ember is 7.3:1 on `--bg` and the line is 56px, so it reads as strongly without the fade (R2.3). |
| color | `hue-gradient-css` | 117 `.vs-col.with`, ember-soft to transparent | **Fix.** A flat tinted surface plus the ember border already marks the column (R2.4). |
| type | `heavy-weight-css` | 90 `.hero h1`, 107 `.sec-head h2` (800) | **Fix.** Weight 600 through one heading token (R5.2-R5.4). |
| type | `tracked-uppercase` | 88 `.eyebrow`, 109 `.kicker`, 215 `.play .when`, 231 `.whynot dt` | **Fix.** Sentence case, normal tracking (R5.5-R5.8). |

### What only the render and a read of the CSS show

Spacing
- 70 `margin` / `padding` / `gap` declarations sit off the 4px grid, in `rem` fractions
  (`0.9rem`, `1.1rem`, `0.65rem`, `1.6rem`, `0.85rem`, ...), so the scanner (px only) sees none
  of them. Gaps between sibling grids are `1.1rem` while cards pad `1.5rem` and `1.6rem` in
  different places: same thing, different size (`.vs-col` and `.status-col` pad
  `1.5rem 1.6rem`, `.card`, `.layer`, `.play` pad `1.5rem`).

Color
- **Ember is the accent, but it is spent everywhere.** On one scroll it marks 11 section
  kickers, 5 playbook `when` labels, 8 `dt` labels in the "Why not" section (see the 1280
  crop: eight orange caps labels in four cards), 6 pillar numbers, the term-step numerals,
  every link, and the CTA. When 30 things are the accent, the CTA is not the accent.
- **Three more hues contradict the page's own comment.** Lines 28-29 say purple stays only
  as the prompt glyph in code. In the render purple is also the `production` tier header,
  the `wellforge-plugin/` layer tag and the plugin shield; blue is the `mvp` header, the
  `copier.yml` tag, the `full-stack` chip and the template shield; green is the `spike`
  header, the third layer tag and the gates shield. None of those hues encodes anything
  (the three layers and the three tiers are not colour-coded anywhere else).
- **Coloured glow** under the hero terminal (line 306, `rgba(255,123,57,0.25)` shadow): an
  orange halo behind the one dark panel (`colored-glow`; the scanner misses it because the
  pattern needs a utility class).
- Literals that repeat: `#d7dee8` x4, `#8b949e` (= `--comment`) at line 125,
  `rgba(255,123,57,0.55)`, `#2a1c16`. They belong in the token block.

Type
- **22 distinct font sizes** (`0.72`, `0.76`, `0.78`, `0.8`, `0.82`, `0.84`, `0.85`, `0.86`,
  `0.88`, `0.9`, `0.92`, `0.93`, `0.94`, `0.95`, `0.98`, `1`, `1.02`, `1.05`, `1.1`, `1.12`,
  `1.15`, plus the clamps), eight of them within 0.04rem of a neighbour. Card titles are
  `1.15`, `1.12`, `1.05`, `1.02` and `1rem` depending on the card type.
- Headings render at **700** (the browser default for `h3`/`h4`) and `.brand`, `.kicker`,
  `.step .n`, `.node .role`, `.btn` (650) are 650-700; only `h1` and `h2` are 800. Everything
  on the page is bold, so weight carries no hierarchy; size and colour should.
- Negative tracking on small text: `.brand` (17.6px, `-0.02em`), `.card h3` and `.play h3`
  (18px, `-0.01em`), `.node .role` (15px, `-0.01em`).
- Widows in the 1280 render: `Three layers, because a plugin alone / can't` and
  `... and none was the whole / answer.`

Layout / details
- Hero terminal: the first command (`brew tap ... https://github.com/...`) wraps at the URL
  and the continuation starts under the `$`; `...manage their work / orders` leaves an
  orphan word. Same at 500 (`plugin / installed`). A hanging indent fixes all of them.
- Tier table at 500px: `Main loop, from a one-paragraph brief` wraps over five lines, the
  `production` header touches the container edge. The scroll container exists but the table
  has no minimum width, so it crushes instead of scrolling.
- `.tier-scroll` scrolls horizontally but is not keyboard-focusable (a keyboard user cannot
  scroll it).
- Stray indentation at lines 688 and 707 (source only).
- Every one of the 11 sections opens with the same centred kicker + H2 + paragraph block; it
  is consistent, but the rhythm never changes. Noted as a Suggestion, not a defect.

Copy
- No hype words, no exclamation marks, no emoji, no greeting headline, no trailing periods on
  headings, no bare `+12%`. The one defect is `licence` (footer, line 830) next to
  `MIT License` (line 826): mixed spellings.
- `a building, CI-gated ... repo` (title, hero, presets, playbook) reads as a noun ("a
  building") on first pass. Not a slop sign; see Suggestions.

Icons
- None used. `✓ ✕ ○ →` are typography, not decoration. No findings.

Motion
- `.card:hover`, `.layer:hover`, `.play:hover` lift 3px and turn the border ember, but none
  of those cards is a link or a button: a false affordance (`hover-lift`; the scanner only
  looks for the Tailwind class). `.btn:hover` lifts 2px; `.step:hover .n` scales 1.1.
- `.pipe.in .node` and `::after` loop `7s infinite` once scrolled into view: an idle
  animation on an explanatory diagram, while the header comment promises "one orchestrated
  moment" (the hero terminal). Two easings coexist: `cubic-bezier(.2,.7,.2,1)` and the
  default `ease` (reveal opacity, `.term .line.show`).
- Fine and kept: the hero terminal typing, the single scroll-reveal with `translate` and
  `opacity` only, the reduced-motion block, JS reduced-motion guards.

### Contrast, computed (WCAG 2.x)

| Pair | Ratio |
|---|---|
| `--ember` on `--bg` / `--surface` / `--surface-2` / `--code-bg` | 7.34 / 6.71 / 6.17 / 7.55 |
| `--muted` on `--bg` / `--surface` / `--surface-2` | 7.56 / 6.91 / 6.35 |
| `--comment` on `--code-bg` / `--bg` | 6.33 / 6.15 |
| `--text` on `--surface-2` | 13.46 |
| `--purple`, `--blue` on their 16% tint chips (layer tags, preset tag) | 4.64, 4.80 (pass, barely) |
| `--ember` on `--ember-wash` (`#1c171a`, R2.1) | 6.86 |
| `--muted` on `--ember-wash` / on `--bg-warm` (`#2a1c16`) | 7.07 / 6.58 |
| `--ember` on `--bg-warm` | 6.38 |
| `--bg` on `--ember` (primary button) | 7.34 |
| `--border` on `--bg` (UI boundary; decorative card edge) | 1.55 (not interactive; unchanged) |

Everything the redline introduces is at or above 6.3:1.

## Level

**light.**

The scanner says `heavy`, but its level is a count (10 hits). Read by pass: the 4 color hits
are one warm family (a warm-neutral glow, an ember-to-heat text fade, an ember-soft wash),
the remainder of the page is already deliberate. There are no icon, copy-tell, px-spacing,
or hype findings. The type hits are mechanical (a weight, a casing rule, a tracking rule)
and fix with theme-level values, not a new voice. What a heavy redo would throw away is
real: a deliberate accent change with computed contrast, a coherent forge identity (ember,
Forgey, the terminal as the one orchestrated moment), a working token block, honest
reduced-motion handling, a `pre`-based transcript that is readable with no JS. The work is
polish: discipline the accent, collapse two ad-hoc scales (spacing, type size) into tokens,
remove the remaining tells, fix three render defects. Bigger ideas are in Suggestions.

## Direction

inherited, nothing restarted:

- **Brand kept:** the ember accent (`--ember #ff7b39`, `--heat #ffb86b` for the "still
  open" status), the Forgey mascot and `brand/` assets, the dark neutral ramp
  (`--bg #0d1117`, `--surface #161b22`, `--surface-2 #1c2230`, `--code-bg #0a0d12`,
  `--border #30363d`), the system sans and system mono stacks, `--radius: 14px`, the
  forge-terminal hero, the alternating `bg` / `surface` section bands.
- **Palette kept, accent tightened:** ember stays the only accent. It leads on the CTA, the
  nav ring, links, section kickers, the pillar numbers and the `infrastructure` chip. It
  stops labelling every small caption (the `when` and `dt` labels go to the text roles).
  Purple stays only in code prompts; blue stays out (token removed); green and heat stay
  semantic (`proven` and `open` in Status, `✓` marks, terminal output).
- **Type kept, hierarchy repaired:** same system faces; weights 400 / 600 (no 700-800);
  sentence case labels; one six-step size scale instead of 22 sizes.
- **Layout kept:** every section, grid and breakpoint as is. Spacing moves onto the 4px grid
  through a token scale; the three render defects are fixed in place.

## Redline

Passes in order: spacing, color, copy, type, layout, details, motion (icons: no findings).
The token blocks go in `:root` (after `--maxw: 1120px;`, line 47) in one edit: R1.1, R2.1,
R5.1 and R8.1 together, so later items can reference them.

### 1. Spacing

- [x] R1.1 `site/index.html:47` `:root` — add the spacing scale (multiples of 4px):
  `--sp-1: 0.25rem; --sp-2: 0.5rem; --sp-3: 0.75rem; --sp-4: 1rem; --sp-5: 1.25rem;
  --sp-6: 1.5rem; --sp-7: 1.75rem; --sp-9: 2.25rem; --sp-10: 2.5rem;`
  Rounding rule used below: nearest multiple of 4px; ties go to the smaller value that
  keeps siblings equal.
- [x] R1.2 `:63` `.skip` — `padding: 0.5rem 0.9rem` -> `padding: var(--sp-2) var(--sp-4)`.
- [x] R1.3 `:74` `.brand` — `gap: 0.6rem` -> `gap: var(--sp-2)`.
- [x] R1.4 `:77` `.nav-links` — `gap: 1.4rem` -> `gap: var(--sp-6)`.
- [x] R1.5 `:80` `.nav-cta` — `padding: 0.45rem 0.9rem` -> `padding: var(--sp-2) var(--sp-4)`.
- [x] R1.6 `:87` `.hero-grid` (inside `max-width: 960px`) — `gap: 2.4rem` -> `gap: var(--sp-10)`.
- [x] R1.7 `:89` `.eyebrow` — `padding: 0.3rem 0.9rem` -> `padding: var(--sp-1) var(--sp-4)`;
  `margin-bottom: 1.4rem` -> `margin-bottom: var(--sp-6)`.
- [x] R1.8 `:93` `.flow` — `margin-top: 1.3rem` -> `margin-top: var(--sp-5)`.
- [x] R1.9 `:95` `.cta-row` — `gap: 0.8rem` -> `gap: var(--sp-3)`.
- [x] R1.10 `:96` `.btn` — `padding: 0.7rem 1.3rem` -> `padding: var(--sp-3) var(--sp-5)`.
- [x] R1.11 `:101` `.badges` — `margin-top: 1.8rem` -> `margin-top: var(--sp-7)`.
- [x] R1.12 `:106` `.sec-head` — `margin: 0 auto 2.6rem` -> `margin: 0 auto var(--sp-10)`.
- [x] R1.13 `:108` `.sec-head p` — `margin-top: 0.8rem` -> `margin-top: var(--sp-3)`.
- [x] R1.14 `:114` `.vs` — `gap: 1.1rem` -> `gap: var(--sp-4)`.
- [x] R1.15 `:116` `.vs-col` — `padding: 1.5rem 1.6rem` -> `padding: var(--sp-6)`.
- [x] R1.16 `:118` `.vs-col h3` — `margin-bottom: 0.9rem` -> `margin-bottom: var(--sp-4)`.
- [x] R1.17 `:121` `.vs-col ul` — `gap: 0.65rem` -> `gap: var(--sp-3)`.
- [x] R1.18 `:122` `.vs-col li` — `padding-left: 1.6rem` -> `padding-left: var(--sp-6)`.
- [x] R1.19 `:129` `.tree-wrap` — `gap: 2.2rem` -> `gap: var(--sp-9)`.
- [x] R1.20 `:131` `pre.tree` — `padding: 1.2rem 1.3rem` -> `padding: var(--sp-5)`.
- [x] R1.21 `:136` `.tree-points` — `gap: 1.2rem` -> `gap: var(--sp-5)`.
- [x] R1.22 `:137` `.tree-points h3` — `margin-bottom: 0.2rem` -> `margin-bottom: var(--sp-1)`.
- [x] R1.23 `:141` `.grid` — `gap: 1.1rem` -> `gap: var(--sp-4)`.
- [x] R1.24 `:149` `.layers` — `gap: 1.1rem` -> `gap: var(--sp-4)`.
- [x] R1.25 `:153` `.layer .tag` — `padding: 0.25rem 0.6rem` -> `padding: var(--sp-1) var(--sp-2)`;
  `margin-bottom: 0.9rem` -> `margin-bottom: var(--sp-4)`.
- [x] R1.26 `:159` `.layer .covers` — `margin-top: 0.9rem` -> `margin-top: var(--sp-4)`.
- [x] R1.27 `:165` `.tier-table th, .tier-table td` — `padding: 0.85rem 1.1rem` ->
  `padding: var(--sp-3) var(--sp-4)`.
- [x] R1.28 `:175` `.floor` — `margin: 1.4rem auto 0` -> `margin: var(--sp-6) auto 0`.
- [x] R1.29 `:179` `.start-grid` — `gap: 2.4rem` -> `gap: var(--sp-10)`.
- [x] R1.30 `:181` `.step` — `gap: 1.1rem` -> `gap: var(--sp-4)`; `padding: 1.1rem 0` ->
  `padding: var(--sp-4) 0`.
- [x] R1.31 `:187` `.step h3` — `margin-bottom: 0.2rem` -> `margin-bottom: var(--sp-1)`.
- [x] R1.32 `:190` `pre.code` — `padding: 1.1rem 1.2rem` -> `padding: var(--sp-4) var(--sp-5)`.
- [x] R1.33 `:194` `.copy` — `top: 0.6rem; right: 0.6rem` -> `top: var(--sp-2); right: var(--sp-2)`.
- [x] R1.34 `:195` `.copy` — `padding: 0.2rem 0.6rem` -> `padding: var(--sp-1) var(--sp-2)`.
- [x] R1.35 `:200` `.preset-tag` — `padding: 0.22rem 0.6rem` -> `padding: var(--sp-1) var(--sp-2)`;
  `margin-bottom: 0.7rem` -> `margin-bottom: var(--sp-3)`.
- [x] R1.36 `:204` `.card .stack` — `margin-top: 0.9rem` -> `margin-top: var(--sp-4)`.
- [x] R1.37 `:206` `.adopt-note` — `margin-top: 1.6rem` -> `margin-top: var(--sp-6)`.
- [x] R1.38 `:209` `.plays` — `gap: 1.1rem` -> `gap: var(--sp-4)`.
- [x] R1.39 `:212` `.play-more` — `margin-top: 0.6rem` -> `margin-top: var(--sp-2)`.
- [x] R1.40 `:216` `.play h3` — `margin: 0.35rem 0 0.5rem` -> `margin: var(--sp-1) 0 var(--sp-2)`.
- [x] R1.41 `:217` `.play > p` — `margin-bottom: 1.1rem` -> `margin-bottom: var(--sp-4)`.
- [x] R1.42 `:218` `.play pre` — `padding: 0.85rem 1rem` -> `padding: var(--sp-3) var(--sp-4)`.
- [x] R1.43 `:227` `.whynot` — `gap: 1.1rem` -> `gap: var(--sp-4)`.
- [x] R1.44 `:230` `.whynot dl` — `margin-top: 0.7rem` -> `margin-top: var(--sp-3)`.
- [x] R1.45 `:233` `.scope-note` — `margin: 1.8rem auto 0` -> `margin: var(--sp-7) auto 0`.
- [x] R1.46 `:237` `.status` — `gap: 1.1rem` -> `gap: var(--sp-4)`.
- [x] R1.47 `:239` `.status-col` — `padding: 1.5rem 1.6rem` -> `padding: var(--sp-6)`.
- [x] R1.48 `:240` `.status-col h3` — `margin-bottom: 0.9rem` -> `margin-bottom: var(--sp-4)`.
- [x] R1.49 `:243` `.status-col ul` — `gap: 0.7rem` -> `gap: var(--sp-3)`.
- [x] R1.50 `:244` `.status-col li` — `padding-left: 1.6rem` -> `padding-left: var(--sp-6)`.
- [x] R1.51 `:249` `.status-foot` — `margin: 1.6rem auto 0` -> `margin: var(--sp-6) auto 0`.
- [x] R1.52 `:255` `.foot h4` — `margin-bottom: 0.7rem` -> `margin-bottom: var(--sp-3)`.
- [x] R1.53 `:256` `.foot ul` — `gap: 0.4rem` -> `gap: var(--sp-2)`.
- [x] R1.54 `:263` `.foot-base` — `margin-top: 2.2rem` -> `margin-top: var(--sp-9)`;
  `padding-top: 1.4rem` -> `padding-top: var(--sp-6)`.
- [x] R1.55 `:287` `.pipe` — `gap: 1.6rem` -> `gap: var(--sp-6)`.
- [x] R1.56 `:289` `.node` — `padding: 1.1rem 1rem` -> `padding: var(--sp-4)`; `gap: 0.35rem` ->
  `gap: var(--sp-1)`.
- [x] R1.57 `:293` `.node:not(:last-child)::after` — `right: -1.6rem; width: 1.6rem` ->
  `right: calc(-1 * var(--sp-6)); width: var(--sp-6)` (the connector spans the new gap).
- [x] R1.58 `:294` `.pipe-note` — `margin: 1.6rem auto 0` -> `margin: var(--sp-6) auto 0`.
- [x] R1.59 `:296-297` (inside `max-width: 800px`) `.pipe` and `.node:not(:last-child)::after` —
  `gap: 1.4rem` -> `gap: var(--sp-6)`; `bottom: -1.4rem` -> `bottom: calc(-1 * var(--sp-6))`;
  `height: 1.4rem` -> `height: var(--sp-6)`.
- [x] R1.60 `:307` `.term-bar` — `gap: 0.8rem` -> `gap: var(--sp-3)`; `padding: 0.6rem 0.9rem` ->
  `padding: var(--sp-2) var(--sp-4)`.
- [x] R1.61 `:311` `.replay` — `padding: 0.2rem 0.6rem` -> `padding: var(--sp-1) var(--sp-2)`.
- [x] R1.62 `:313` `.term-steps` — `padding: 0.7rem 0.9rem 0` -> `padding: var(--sp-3) var(--sp-4) 0`.
- [x] R1.63 `:314` `.term-steps li` — `padding: 0.15rem 0.7rem` -> `padding: var(--sp-1) var(--sp-3)`.
- [x] R1.64 `:316` `.term-steps li b` — `margin-right: 0.3rem` -> `margin-right: var(--sp-1)`.
- [x] R1.65 `:319` `.term-body` — `padding: 1rem 1.2rem` -> `padding: var(--sp-4) var(--sp-5)`.
- [x] R1.66 `:325` `.term-note` — `padding: 0 1.2rem 0.9rem` -> `padding: 0 var(--sp-5) var(--sp-4)`.

### 2. Color

- [x] R2.1 `:47` `:root` — add, after `--ember-soft`: `--bg-warm: #2a1c16;`
  `--ember-line: rgba(255,123,57,0.55);` `--ember-wash: #1c171a;` `--code-text: #d7dee8;`.
  Then **delete `--blue: #4c8dff;`** once R2.6-R2.8 are applied (no other use remains;
  `grep -n "var(--blue)"` must return nothing).
- [x] R2.2 `:53` `body` — replace `#2a1c16` with `var(--bg-warm)` and append, on the same
  line, `/* slop-ok: tone shift inside one warm neutral, the page's single light source */`.
  Result: scanner reports this line as acknowledged, not as a finding.
- [x] R2.3 `:91-92` `.hero h1 .hot` — replace the whole rule with
  `.hero h1 .hot { color: var(--ember); }` (drops `linear-gradient`, `background-clip`,
  `color: transparent`). Contrast 7.3:1 on `--bg`, 6.4 on `--bg-warm`.
- [x] R2.4 `:117` `.vs-col.with` — `border-color: rgba(255,123,57,0.55); background:
  linear-gradient(180deg, var(--ember-soft), transparent 70%), var(--bg);` ->
  `border-color: var(--ember-line); background: var(--ember-wash);`.
- [x] R2.5 `:306` `.term` — `box-shadow: 0 30px 80px -30px rgba(255,123,57,0.25)` ->
  `box-shadow: 0 24px 64px -32px rgba(0,0,0,0.6)` (neutral depth; the `body` glow already
  carries the warmth).
- [x] R2.6 `:154-156` `.layer:nth-child(1|2|3) .tag` — delete the three rules; in `.layer .tag`
  (line 153) add `background: var(--surface-2); color: var(--text);`. The three layers are not
  categories colour-coded anywhere else. Contrast 13.5:1.
- [x] R2.7 `:167-170` `.tier-table thead th` — delete `.s`, `.m`, `.p` colour rules (lines
  168-170); set line 167 to `.tier-table thead th { font-family: ui-monospace, monospace;
  font-size: var(--fs-5); color: var(--text); }`. The tier name already says which tier.
  Applied with `font-size: 1rem` kept: `--fs-5` does not exist until R5.1 (pass 5), and an undefined
  token would drop the size to the inherited 0.93rem. Pass 5 (R5.11, `:167`) swaps it to `var(--fs-5)`.
- [x] R2.8 `:201` `.preset-tag.full` — `background: rgba(76,141,255,0.16); color: var(--blue)` ->
  `background: var(--surface-2); color: var(--text)`. `.preset-tag.infra` (ember) stays: the
  odd one out is the one that gets the accent.
- [x] R2.9 `:215` `.play .when` — `color: var(--ember)` -> `color: var(--muted)`.
  `:231` `.whynot dt` — `color: var(--ember)` -> `color: var(--text)`. (Casing / weight in
  R5.7, R5.8.)
- [x] R2.10 `:125` `.vs-col.without li::before` — `color: #8b949e` -> `color: var(--comment)`.
  `:132`, `:191`, `:219`, `:319` (`pre.tree`, `pre.code`, `.play pre`, `.term-body`) —
  `color: #d7dee8` -> `color: var(--code-text)`.
- [x] R2.11 `:376-379` the four shield `img`s — change **only** colour params in the `src`;
  keep every other character of each URL: `color=1f6feb` -> `labelColor=161b22&amp;color=30363d`;
  `color=8957e5` -> `labelColor=161b22&amp;color=30363d`; `color=2da44e` ->
  `labelColor=161b22&amp;color=30363d`; `license-MIT-green` -> `license-MIT-30363d`. The
  badges stay live and in the same order; they stop adding three hues next to the CTA.
- [x] R2.12 `:25-30` `Tokens` comment — update to match: `Purple stays only as the prompt
  glyph in code` is now literally true; add `bg-warm, ember-wash, ember-line, code-text,
  spacing --sp-*, type --fs-*` (`--fs-*` left out until R5.1 defines it) to the list of tokens and `ember on ember-wash 6.9,
  muted on bg-warm 6.6` to the computed-contrast list.

### 4. Copy

- [x] R4.1 `:830` `.foot-base` — `licence` -> `license` (matches `MIT License` at line 826).

### 5. Type

- [x] R5.1 `:47` `:root` — add the size scale and weights:
  `--fs-1: 0.75rem; --fs-2: 0.8125rem; --fs-3: 0.875rem; --fs-4: 0.9375rem; --fs-5: 1rem;
  --fs-6: 1.125rem; --fw-heading: 600;`.
- [x] R5.2 `:61` (after the `code, pre, .mono` rule) — add
  `h1, h2, h3, h4 { font-weight: var(--fw-heading); }`. This fixes the 700 that `h3` / `h4`
  get from the browser, in one place.
- [x] R5.3 `:90` `.hero h1` — delete `font-weight: 800;` (inherits 600). Keep
  `letter-spacing: -0.03em` (56px display).
- [x] R5.4 `:107` `.sec-head h2` — delete `font-weight: 800;`. Keep `-0.02em`.
- [x] R5.5 `:88` `.eyebrow` — delete `letter-spacing: 0.08em; text-transform: uppercase;`;
  `font-size: 0.78rem` -> `font-size: var(--fs-2)`; add `font-weight: 500`.
- [x] R5.6 `:109` `.kicker` — `font-weight: 700` -> `font-weight: 600`; delete
  `letter-spacing: 0.1em; text-transform: uppercase;`; `font-size: 0.8rem` ->
  `font-size: var(--fs-3)`.
- [x] R5.7 `:215` `.play .when` — `font-weight: 700` -> `font-weight: 500`; delete
  `letter-spacing: 0.08em; text-transform: uppercase;`; `font-size: 0.72rem` ->
  `font-size: var(--fs-2)`.
- [x] R5.8 `:231` `.whynot dt` — `font-weight: 700` -> `font-weight: 600`; delete
  `letter-spacing: 0.08em; text-transform: uppercase;`; `font-size: 0.72rem` ->
  `font-size: var(--fs-2)`.
- [x] R5.9 Weights 650-700 onto the token: `:74` `.brand` `font-weight: 700` ->
  `var(--fw-heading)`; `:96` `.btn` `650` -> `600`; `:185` `.step .n` `700` -> `600`;
  `:290` `.node .role` `700` -> `var(--fw-heading)`.
- [x] R5.10 Tight tracking off small text (delete the declaration): `:74` `.brand`
  `letter-spacing: -0.02em`; `:145` `.card h3` `letter-spacing: -0.01em`; `:216` `.play h3`
  `letter-spacing: -0.01em`; `:290` `.node .role` `letter-spacing: -0.01em`.
- [x] R5.11 Collapse the 22 sizes onto the scale. Each line: old value -> token.
  - `:74` `.brand` 1.1rem -> `var(--fs-6)`
  - `:77` `.nav-links` 0.92rem -> `var(--fs-3)`
  - `:96` `.btn` 0.98rem -> `var(--fs-5)`
  - `:108` `.sec-head p` 1.05rem -> `var(--fs-5)`
  - `:118` `.vs-col h3` 1rem -> `var(--fs-6)`
  - `:122` `.vs-col li` 0.95rem -> `var(--fs-4)`
  - `:132` `pre.tree` 0.84rem -> `var(--fs-2)`
  - `:137` `.tree-points h3` 1.02rem -> `var(--fs-6)`
  - `:138` `.tree-points p` 0.93rem -> `var(--fs-4)`
  - `:144` `.card .num` 0.8rem -> `var(--fs-2)`
  - `:145` `.card h3` 1.15rem -> `var(--fs-6)`
  - `:146` `.card p` 0.95rem -> `var(--fs-4)`
  - `:153` `.layer .tag` 0.78rem -> `var(--fs-2)`
  - `:157` `.layer h3` 1.05rem -> `var(--fs-6)`
  - `:158` `.layer p` 0.92rem -> `var(--fs-4)`
  - `:159` `.layer .covers` 0.82rem -> `var(--fs-2)`
  - `:163` `.tier-table` 0.93rem -> `var(--fs-4)`
  - `:167` `.tier-table thead th` 1rem -> `var(--fs-5)` (written in R2.7; applied, now `var(--fs-5)`)
  - `:174` `.tier-table thead td` 0.86rem -> `var(--fs-3)`
  - `:175` `.floor` 0.94rem -> `var(--fs-4)`
  - `:185` `.step .n` 0.88rem -> `var(--fs-3)`
  - `:187` `.step h3` 1.05rem -> `var(--fs-6)`
  - `:188` `.step p` 0.93rem -> `var(--fs-4)`
  - `:191` `pre.code` 0.86rem -> `var(--fs-2)`
  - `:195` `.copy` 0.76rem -> `var(--fs-1)`
  - `:199` `.preset-tag` 0.72rem -> `var(--fs-1)`
  - `:203` `.card h3 .mono-slug` 0.98rem -> `var(--fs-5)`
  - `:204` `.card .stack` 0.82rem -> `var(--fs-2)`
  - `:206` `.adopt-note` 0.95rem -> `var(--fs-4)`
  - `:212` `.play-more` 0.95rem -> `var(--fs-4)`
  - `:216` `.play h3` 1.12rem -> `var(--fs-6)`
  - `:217` `.play > p` 0.92rem -> `var(--fs-4)`
  - `:219` `.play pre` 0.82rem -> `var(--fs-2)`
  - `:223` `.play-note` 0.95rem -> `var(--fs-4)`
  - `:229` `.whynot .card h3` 1.05rem -> `var(--fs-6)`
  - `:230` `.whynot dl` 0.92rem -> `var(--fs-4)`
  - `:233` `.scope-note` 0.95rem -> `var(--fs-4)`
  - `:240` `.status-col h3` 1rem -> `var(--fs-6)`
  - `:244` `.status-col li` 0.93rem -> `var(--fs-4)`
  - `:249` `.status-foot` 0.95rem -> `var(--fs-4)`
  - `:252` `footer` 0.9rem -> `var(--fs-3)`
  - `:255` `.foot h4` 0.85rem -> `var(--fs-3)`
  - `:261` `.forgey p` 0.86rem -> `var(--fs-3)`
  - `:263` `.foot-base` 0.82rem -> `var(--fs-2)`
  - `:290` `.node .role` 0.95rem -> `var(--fs-4)`
  - `:291` `.node .art` 0.76rem -> `var(--fs-1)`
  - `:294` `.pipe-note` 0.93rem -> `var(--fs-4)`
  - `:310` `.term-title` 0.8rem -> `var(--fs-2)`
  - `:311` `.replay` 0.78rem -> `var(--fs-1)`
  - `:314` `.term-steps li` 0.78rem -> `var(--fs-1)`
  - `:319` `.term-body` 0.82rem -> `var(--fs-2)`
  - `:325` `.term-note` 0.76rem -> `var(--fs-1)`
  - `:583` inline `style="font-size:0.86rem"` -> `style="font-size:var(--fs-3)"`
  - Leave: `:90` `.hero h1` and `:107` `.sec-head h2` `clamp()` and `:93` `.flow` `clamp()`
    (fluid display sizes), `:301-302` none.

### 6. Layout

- [x] R6.1 `:90`, `:107`, `:108` — add `text-wrap: balance;` to `.hero h1`, `.sec-head h2` and
  `.sec-head p`. Removes the `can't` and `answer.` widows; unsupported browsers ignore it.
- [x] R6.2 `:163` `.tier-table` — add `min-width: 36rem;`. The existing `.tier-scroll`
  (`overflow-x: auto`) then scrolls the table at 500px instead of crushing five-line cells.

### 7. Details

- [x] R7.1 `:632` `<div class="tier-scroll">` -> `<div class="tier-scroll" tabindex="0"
  role="region" aria-label="Rigor tiers compared">` (keyboard scroll; the global
  `:focus-visible` ring applies; the ring needs `border-radius: 4px`, already set at line 60).
- [x] R7.2 `:320` after `.term-body .line { ... }` — add
  `.term-body .line.cmd { padding-left: 2ch; text-indent: -2ch; }`. Wrapped command lines
  hang under the command, not under the `$` / `>` prompt (both prompts are 2ch wide with the
  space). Check the typing animation (the `.t` span is typed in place; no layout change).
- [x] R7.3 `:688` and `:707` — whitespace only: `                <div class="play">` ->
  `        <div class="play">`; `                                              </div>` ->
  `      </div>`.

### 8. Motion

- [x] R8.1 `:47` `:root` — add `--ease: cubic-bezier(.2,.7,.2,1);`.
- [x] R8.2 One curve: `:272` `.hero-copy > *, .hero .term` `cubic-bezier(.2,.7,.2,1)` ->
  `var(--ease)`; `:281` `[data-reveal]` transition -> `opacity .6s var(--ease) var(--d, 0s),
  translate .6s var(--ease) var(--d, 0s)` (drop the trailing `border-color .15s, transform
  .15s`, which only existed for the card hover removed in R8.3); `:327`
  `.term.anim .line.show` `animation: rise .35s ease both` -> `animation: rise .35s
  var(--ease) both`.
- [x] R8.3 No lift on things that are not links: delete the rules `.card:hover` (:143),
  `.layer:hover` (:152), `.play:hover` (:214); delete `transition: border-color .15s,
  transform .15s;` from `.card` (:142), `.layer` (:151), `.play` (:213).
- [x] R8.4 `:98`, `:100` — `.btn-primary:hover` -> `{ text-decoration: none; filter:
  brightness(1.08); }`; `.btn-ghost:hover` -> `{ text-decoration: none; border-color:
  var(--ember); }`; (no `transform`). After line 100 add `.btn:active { transform:
  scale(0.98); }`.
- [x] R8.5 `:184-186` `.step .n` — delete `transition: transform .2s;` and the `.step:hover .n`
  rule (line 186).
- [x] R8.6 `:301-302` pipeline wave plays once: `.pipe.in .node { animation: node-lit 4s
  ease-in-out 1; animation-delay: calc(var(--i) * .5s); }` and `.pipe.in .node::after {
  animation: link-lit 4s ease-in-out 1; animation-delay: calc(var(--i) * .5s + .25s); }`
  (`infinite` -> `1`, `7s` -> `4s`). The diagram settles, static, after about 5s.
- [x] R8.7 `:335` reduced-motion block — `.card:hover, .play:hover, .layer:hover, .btn:hover,
  .step:hover .n { transform: none; }` -> `.btn:active { transform: none; }`. The rest of
  the block (lines 331-334) is unchanged.

Item count per pass: spacing 66, color 12, copy 1, type 11, layout 2, details 3, motion 7
(102 items; R5.11 and R1.x are one line per selector).
Expected after: `slop-check.py site --json` -> 0 findings (line 53 acknowledged with `slop-ok`);
the `colored-glow` and `hover-lift` equivalents that the scanner cannot see are gone as well.

## Claims to confirm

**Owner, 2026-11-29: all confirmed true — keep unchanged.** R2.11 (grey shields): approved.

The redline keeps every one of these unchanged until answered.

1. `index.html:727` "Several projects scaffolded with WellForge, pushed to GitHub, CI green
   end to end." How many, which, are they public? "Several" cannot be checked from the repo.
2. `:728` "Brownfield repos adopted with /wellforge:adopt, running the same workflow and
   gates." Plural, same question.
3. `:729` and `:6` "Scaffolding a new project takes minutes" / "in minutes". What was
   measured (the scaffold alone, or through a verified build and green CI)?
4. `:739` "the first real install on a generated project turned up five defects, all fixed
   in the templates." Is it still five, and is there a changelog or issue to point at?
5. `:730` "Gate thresholds verified against real projects, not just the presets."
6. `:737` "scaffold at one version, change the template, copier update, zero conflicts."
   Is this exercised in CI (the page says "WellForge's own CI runs every self-test", line
   738), and does it still hold for all three presets?
7. `:364`, `:7`, `:10` "A week of AI-infra setup" and `:414` "Hours of AI and CI wiring".
   The headline number is an estimate, not a measurement.
8. `:736` "All six pillars are built, plus rigor tiers and release management."
9. `:447` "Nothing in it is a placeholder." The tree is a partial listing of the
   `hono-react` preset: `.worktreeinclude`, `.release-it.json`, `RELEASING.md*`, `AGENTS.md`,
   `CLAUDE.md`, `specs/`, `backend/`, `frontend/`, `docker-compose.yml*`, `mise.toml*`
   exist under `templates/hono-react/template/`; `.claude/settings.json`,
   `.forge/manifest.json` and `.github/workflows/quality.yml` sit behind Jinja-templated
   paths and were not generated and diffed here. The template also ships `README.md`, which
   the tree omits.
10. `:465` "Secret files are denied by permission rule in every mode, auto included."
11. `:562-578` Competitor characterisations (BMAD "Heavyweight", Kiro "tied to its own IDE
    and runtime", the superpowers MIT-with-credit note). The page already hedges at line
    583; a date stamp ("compared in <month year>") would make it checkable.
12. `:601` "Spring Boot 4" and the other preset stack lists: pinned versions can drift from
    `templates/*`.
13. `:376-379` Badge sources are live (not checked offline): the template badge reads the
    latest GitHub Release, the gates badge the latest `gates-v*` tag.

## Suggestions

Out of the redline on purpose (a bigger idea, a content decision, or a new asset).

1. **Wording `a building, CI-gated repo`** (lines 6, 365, 593, 664): "a building" parses as a
   noun. `a repo that builds, CI-gated, spec-driven` says it. A copy decision (it is the
   brand phrase), so not redlined; needs the owner's call.
2. **Break the section template.** All 11 sections open with the same centred kicker + H2 +
   paragraph. For `#output` and `#start` (copy on one side, an artefact on the other) a
   left-aligned head in the text column would remove a repeated centred block and show the
   page's rhythm at a glance. Layout change, so deferred.
3. **Forgey in the hero.** The mascot appears only in the footer (132px). The hero's right
   column is the terminal; a small Forgey beside the term-steps chips (static, from
   `brand/forgey-440.webp`, no new asset) would tie the brand to the first screen. Adds an
   element; owner's call.
4. **Hero prompt for image generation, if wanted later** (no generation runs here): "Forgey,
   a friendly robot-octopus blacksmith, at an anvil, hammer raised, sparks in ember orange
   `#ff7b39` against a near-black blue `#0d1117` background, flat vector, soft rim light, no
   text" for an `og-image` refresh. The existing `og-image.png` is kept.
5. **Section ember budget as a rule.** After R2.9 ember leads on CTA, links, kickers, pillar
   numbers and the `infrastructure` chip. Write it down in `site/README.md` ("one accent, five
   jobs") so the next edit does not re-spend it. Docs change, not in this audit.
6. **Contrast of the `border` token** is 1.55:1; decorative card edges are fine, but if the
   table ever becomes interactive, raise `--border` for UI boundaries to 3:1.

## Result

Re-review of commits f22c1e1, 7f7250a, 0179c68 against the baseline 0dfa41d, 2026-11-29.
Rendered with headless Chrome (reduced motion) at 1280 and 500 wide, result and baseline,
compared section by section (shots in `.forge/design/site/review-{base,new}-{1280,500}.png`,
not committed).

### Numbers

| | Before | After |
|---|---|---|
| `slop-check.py site --json` findings | 10 (color 4, type 6, level heavy) | **0** (level none; the `body` glow is acknowledged with `slop-ok`) |
| R-items (102) applied as written | 0 | **102** |
| R-items declined | | 0 |
| R-items regressed something | | 0 |
| Off-grid `rem` spacing declarations | 70 | 0 in the redlined set; the remainder (`1.5rem`, `2rem`, `3rem`, `4.5rem`, `1rem`, `0.5rem`) are already on the 4px grid |
| Distinct font sizes | 22 | 6 tokens plus 3 fluid `clamp()` display sizes |

The diff was read line by line against R1-R8; every item is present, anchored by selector.
Decisions in decisions.md, judged: all sound. Keeping `.tier-table thead th` at `1rem` until
`--fs-5` existed (round 1) was correct, and round 2 closed it. Leaving the small positive
tracking on `.preset-tag` (0.03em) and `.foot h4` (0.02em) is right: R5.10 targets negative
tracking only. Keeping the `.btn` transition so `:active` animates is right (`transform` is
an allowed animated property). The `slop-ok` on the `body` declaration line is as specified.
The shield-colour assumption left one inconsistency behind (R9.1).

### What the render shows changed

- **Hero:** the eyebrow reads as a sentence-case pill instead of tracked caps; the headline is
  600 weight, the `turned into one command.` line is flat ember (no fade) and no longer the
  heaviest thing on the screen; the terminal's orange halo is gone (neutral shadow); wrapped
  commands hang under the command, not under the `$` / `>` prompt (`brew tap ... / https://...`,
  `... work / orders`), at 1280 and at 500.
- **Badges:** three hues (blue, purple, green) collapsed to one grey-on-dark family, so the CTA
  is the only saturated thing beside the headline.
- **Accent:** ember now marks the CTA, links, section kickers, pillar numbers and the
  `infrastructure` chip. The 5 `when` labels and the 8 `dt` labels in Why-not are muted/text;
  the layer tags, the tier headers and the `full-stack` chips are neutral. The page reads as
  one accent, not four hues.
- **Type:** kickers and labels are sentence case at normal tracking; h1-h4 at 600; card titles
  are one size across card types. The widows `can't` and `answer.` are gone at 1280
  (`Three layers, because a plugin alone can't` on one line; the Why-not subtitle balances to
  two even lines).
- **Tier table at 500:** scrolls inside its container at a 36rem minimum instead of crushing
  cells over five lines; keyboard-focusable region with a label.
- **Motion:** no lift on non-links; the pipeline wave plays once; one easing curve.
- **Unchanged by design:** section order and rhythm (still 11 identical centred heads, still
  in Suggestions), the hero's right column, the footer mascot.

### Invariants: verdict PASS

1. Sections, order, ids: the id set and the `href` set are identical to the baseline.
2. Content: the body diff against the baseline is exactly R4.1 (`licence` to `license`), the
   R2.11 colour parameters, the R7.1 attributes, and the R5.11 inline size on the "these
   projects move fast" span. Playbook commands and install blocks are byte-identical; the
   script block is byte-identical.
3. Links: unchanged.
4. Brand: Forgey (`brand/forgey-440.webp`, alt text), `icon-192.png` in nav and footer,
   favicon / manifest / og-image: unchanged.
5. Shields: with the colour parameters removed, all four URLs are identical to the baseline
   (same data sources, query and order). Still live.
6. Self-contained: no new host, font, CDN or image.
7. Reduced motion: the block is intact (`.btn:active { transform: none; }` replaces the hover
   rule); the JS is untouched; nothing is hidden without JS.
8. Contrast, recomputed for every pair that changed: ember on `--ember-wash` 6.86; `--muted`
   (#9aa5b1) on `--ember-wash` 7.07, on `--bg-warm` 6.58, on `--surface` 6.91, on
   `--surface-2` 6.35; `--text` on `--surface-2` 13.46 (layer tags, `full-stack` chip);
   `--text` on `--ember-wash` 14.97; `--comment` (the `✕` marks) on `--bg` 6.15; `--code-text`
   on `--code-bg` 14.37; ember on `--bg-warm` 6.38; white on the badge grey `#30363d` 12.2 and
   on the license badge's default `#555` label 7.46. Lowest pair on the page: 6.15. All pass.
9. Focus ring: untouched; the `tier-scroll` region picks it up.
10. Responsive: no horizontal page overflow at 500; `pre` and the tier table scroll inside
    their own containers. (360 not rendered; headless Chrome clips below about 500. The one
    change that matters there is `min-width: 36rem` inside the scroll container, which cannot
    widen the page.)
11. Behaviour: terminal typing and replay, copy buttons, reveal, sticky nav: JS identical.

### Still open

No regression. R9.1-R9.3 are small leftovers of the passes; R9.4 is a render defect that was
already in the baseline and the audit missed. Each is a place and an exact change.

- [ ] R9.1 `site/index.html`, the license badge `<img alt="license: MIT">` (line 392) — change
  `src="https://img.shields.io/badge/license-MIT-30363d"` to
  `src="https://img.shields.io/badge/license-MIT-30363d?labelColor=161b22"`. R2.11 specified
  the bare URL, which leaves the default grey label (`#555`), so this one badge no longer
  matches the other three (dark `161b22` label); the render shows it. Colour parameter only;
  data and order unchanged.
- [ ] R9.2 `.card h3` (line 167) — `margin: 0.5rem 0 0.5rem;;` -> `margin: var(--sp-2) 0;`.
  `.play h3` (line 229) — `margin: var(--sp-1) 0 var(--sp-2);;` -> `margin: var(--sp-1) 0 var(--sp-2);`.
  The double `;` is the residue of deleting `letter-spacing` (R5.10). Harmless, but a linter
  will flag it.
- [ ] R9.3 Motion comment in the `<style>` block (line 282) — replace "so they compose with
  the hover `transform`." with "so they compose with any `transform`." The hover transforms
  were removed by R8.3-R8.5, so the comment is now false.
- [ ] R9.4 `pre.code` (line 204) — `padding: var(--sp-4) var(--sp-5)` ->
  `padding: var(--sp-9) var(--sp-5) var(--sp-4)`. The absolutely-positioned `.copy` button
  (top `--sp-2`, about 24px tall) sits over the first line: in the third install block
  (`# ...or in Codex: install the plugin, then once per project`) the line runs under the
  button at 1280. Already so in the baseline; the extra top padding puts the first line
  below the button in all three blocks. Check the blocks still align with the step list at
  1280.

The Suggestions list above is unchanged and still needs the owner's call.
