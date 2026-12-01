---
type: regex
pattern: "## Constraints[\\s\\S]*PSP adapter"
flags: "i"
target: {source: file, path: ".forge/spec-under-test.md"}
---

A technical decision the user volunteered goes under `## Constraints`.
