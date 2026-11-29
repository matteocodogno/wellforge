---
type: regex
pattern: '\\?"skill\\?"\s*:\s*\\?"(wellforge:)?go-service\\?"'
target: trace
---

"add an endpoint" in a Go service is the small-task trigger the description quotes. The
`go-service` skill must be invoked. Matched on the Skill call's input, not on the bare name,
which the session's skill listing and other skills' bodies also contain.
