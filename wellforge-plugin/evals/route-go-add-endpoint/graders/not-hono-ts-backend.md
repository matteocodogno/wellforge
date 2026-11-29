---
type: regex
pattern: '\\?"skill\\?"\s*:\s*\\?"(wellforge:)?hono-ts-backend\\?"'
match: not_contains
target: trace
---

A Go repo must not pull in the TypeScript backend skill — the one whose triggers ("add an
endpoint", "add a route") are the same words.
