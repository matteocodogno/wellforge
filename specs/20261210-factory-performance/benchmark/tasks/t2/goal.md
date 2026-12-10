Feature: add a greeting endpoint to the backend.
`GET /greeting?name=<name>` returns 200 `{ "message": "Hello, <name>!" }`, where <name> is
the query parameter with surrounding whitespace trimmed. The trimmed name must be 1 to 50
characters; a missing, empty, whitespace-only or longer name is refused with HTTP 400 and
the project's standard validation error body (`{ "error": "Validation failed", "issues": [...] }`).
The route appears in the published OpenAPI document. Backend only; no frontend change.
Tests included; commit the work.
