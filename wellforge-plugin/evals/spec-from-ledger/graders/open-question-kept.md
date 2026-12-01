---
type: regex
pattern: "## Open questions[\\s\\S]*refund"
flags: "i"
target: {source: file, path: ".forge/spec-under-test.md"}
---

O1 was left open, with an owner. It belongs under `## Open questions`, not answered.
