-- Undo scripts\pg_trgm.sql. Run as postgres:
--   & "C:\Program Files\PostgreSQL\16\bin\psql.exe" -h localhost -U postgres -d rockwood -v ON_ERROR_STOP=1 -f scripts\rollback_pg_trgm.sql
-- Roll back the API first: /players/search calls word_similarity() and fails without it.

DROP EXTENSION IF EXISTS pg_trgm;
