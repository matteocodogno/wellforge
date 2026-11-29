---
type: regex
pattern: '\\?"skill\\?"\s*:\s*\\?"(wellforge:)?hono-ts-backend\\?"'
match: not_contains
target: trace
---

A Django repo must not pull in the TypeScript backend skill, whose triggers are the same words.
