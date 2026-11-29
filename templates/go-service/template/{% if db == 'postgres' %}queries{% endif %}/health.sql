-- One file per resource; sqlc turns each named query into a typed method on db.Queries
-- (mise run db:generate). The health check runs this one, so it goes through the same
-- pool and generated code as every other query.

-- name: Ping :one
SELECT 1::int AS ok;
