-- Fuzzy player search (2026-12-08). Run as postgres:
--   & "C:\Program Files\PostgreSQL\16\bin\psql.exe" -h localhost -U postgres -d rockwood -v ON_ERROR_STOP=1 -f scripts\pg_trgm.sql
-- Recorded in schema_v3.sql section 13. Undo: scripts\rollback_pg_trgm.sql.
-- /players/search falls back to pg_trgm's word_similarity() when no name contains the search
-- ("McCaffery" finds "Christian McCaffrey"). Its functions are EXECUTE to PUBLIC, so rockwood_api
-- needs no grant. No index: about 1,300 distinct names are scanned in a few milliseconds.

CREATE EXTENSION IF NOT EXISTS pg_trgm;
