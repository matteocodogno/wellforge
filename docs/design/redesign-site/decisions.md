# Decisions — redesign of site/index.html

What the agents decided that the approved audit did not dictate, one line each, per round.

## Round 1 — passes 1-2 (spacing, color), f22c1e1

- scope: kept `.tier-table thead th` at `font-size: 1rem` rather than `var(--fs-5)` — why: `--fs-5` is defined only in R5.1 (pass 5), and an undefined token would silently change the size — where: site/index.html R2.7, notes in audit.md R2.7 and R5.11
- scope: left `--fs-*` out of the tokens comment (R2.12) — why: the tokens don't exist yet, so naming them would make the comment false — where: site/index.html header comment, audit.md R2.12
- reinterpretation: put the layer `.tag` `background`/`color` (R2.6) on the same declaration line as the spacing change (R1.25) — why: both edit the same single-line rule — where: site/index.html `.layer .tag`
- default: placed the `slop-ok` comment on the same line as the `body` background declaration — why: the scanner acknowledges per line, as the audit specified — where: site/index.html body rule
- assumption: the grey license badge URL `license-MIT-30363d` (the static-badge hex colour form) renders as a grey badge — why: the render showed grey, but the badge is live and fetched at view time — where: site/index.html shields

## Round 2 — passes 3-5 (icons, copy, type), 7f7250a

- default: left `.preset-tag { letter-spacing: 0.03em }` and `.foot h4 { letter-spacing: 0.02em }` in place — why: neither is in R5.10, and both are small positive tracking, not the negative tight tracking R5.10 targets — where: site/index.html
- default: sizes that move noticeably (`.vs-col h3` and `.status-col h3` 1rem → `--fs-6`, `.card h3` 1.15rem → `--fs-6`) follow the audit's mapping exactly — why: the audit gives these as the target — where: site/index.html (R5.11)
- scope: added `--fs-*` and `--fw-heading` to the tokens comment (R2.12 carry-over) — why: to keep the comment true — where: site/index.html header comment
- scope: appended "applied, now `var(--fs-5)`" to the R5.11 `.tier-table thead th` sub-line — why: traceability of the round-1 carry-over — where: docs/design/redesign-site/audit.md

## Round 3 — passes 6-8 (layout, details, motion), 0179c68 (amended from c8c658d)

- default: applied R6.1-R8.7 verbatim, re-anchored by selector since earlier passes shifted line numbers — why: the audit says the selector is the key — where: site/index.html
- assumption: `text-wrap: balance` on `.sec-head p` also applies at 1280px, where the two-line subtitle visibly rebalances — why: the audit specifies it for the widow fix and the result reads fine — where: site/index.html `.sec-head p`
- reinterpretation: kept the `.btn` transition list, so the new `:active` scale animates over .15s — why: the audit removes only the `:hover` transforms; `transform` is an allowed animated property — where: site/index.html `.btn`
