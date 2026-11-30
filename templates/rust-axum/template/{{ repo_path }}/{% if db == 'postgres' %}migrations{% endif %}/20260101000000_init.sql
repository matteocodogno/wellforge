-- The first migration. sqlx applies every `migrations/<version>_<name>.sql` in order, at
-- startup and in the integration tests. Add a table here or in the next file:
--   mise run db:migrate:new <name>
SELECT 1;
