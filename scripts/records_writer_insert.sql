-- Season close-out by the maintenance run (2026-12-10). Run as postgres; it rehearses (ROLLBACK)
-- unless -v commit=1 is given:
--   & "C:\Program Files\PostgreSQL\16\bin\psql.exe" -h localhost -U postgres -d rockwood -X -f scripts\records_writer_insert.sql
--   & "C:\Program Files\PostgreSQL\16\bin\psql.exe" -h localhost -U postgres -d rockwood -X -v commit=1 -f scripts\records_writer_insert.sql
-- Recorded in schema_v3.sql section 14. Undo: scripts\rollback_records_writer_insert.sql.
-- weekly_maintenance.py's records step inserts a finished season's rows as rockwood_writer
-- (scripts\records_season.py --apply). rockwood_writer may INSERT into records, never UPDATE or DELETE:
-- it can add a season once but can't change or remove a stored row, so fixes stay by hand as postgres.
-- The unique key makes a second insert of a season (two runs at once) fail instead of doubling its rows.

\set ON_ERROR_STOP on
BEGIN;
ALTER TABLE records ADD CONSTRAINT records_season_team_key UNIQUE (season, team_id);
GRANT INSERT ON records TO rockwood_writer;
GRANT USAGE ON SEQUENCE records_id_seq TO rockwood_writer;
SELECT has_table_privilege('rockwood_writer', 'records', 'INSERT') AS writer_insert,
       has_table_privilege('rockwood_writer', 'records', 'UPDATE') AS writer_update,
       has_table_privilege('rockwood_writer', 'records', 'DELETE') AS writer_delete,
       has_sequence_privilege('rockwood_writer', 'records_id_seq', 'USAGE') AS writer_sequence;
\if :{?commit}
COMMIT;
\echo 'Committed.'
\else
ROLLBACK;
\echo 'Rehearsal: rolled back. Run again with -v commit=1 to apply.'
\endif
