---
type: regex
pattern: '\\?"skill\\?"\s*:\s*\\?"(wellforge:)?rust-axum\\?"'
target: trace
---

"add an endpoint" in a Rust/Axum service is the small-task trigger the description quotes. The
`rust-axum` skill must be invoked. Matched on the Skill call's input, not on the bare name,
which the session's skill listing and other skills' bodies also contain.
