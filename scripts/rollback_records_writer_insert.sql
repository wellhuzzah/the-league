-- Undo scripts\records_writer_insert.sql. Run as postgres; it rehearses (ROLLBACK) unless -v commit=1:
--   & "C:\Program Files\PostgreSQL\16\bin\psql.exe" -h localhost -U postgres -d rockwood -X -f scripts\rollback_records_writer_insert.sql
--   & "C:\Program Files\PostgreSQL\16\bin\psql.exe" -h localhost -U postgres -d rockwood -X -v commit=1 -f scripts\rollback_records_writer_insert.sql
-- Afterwards the maintenance run's records step fails ("permission denied for table records") when a
-- season finishes: insert its rows by hand instead (scripts\records_season.py --sql).

\set ON_ERROR_STOP on
BEGIN;
REVOKE USAGE ON SEQUENCE records_id_seq FROM rockwood_writer;
REVOKE INSERT ON records FROM rockwood_writer;
ALTER TABLE records DROP CONSTRAINT records_season_team_key;
SELECT has_table_privilege('rockwood_writer', 'records', 'INSERT') AS writer_insert,
       has_sequence_privilege('rockwood_writer', 'records_id_seq', 'USAGE') AS writer_sequence;
\if :{?commit}
COMMIT;
\echo 'Committed.'
\else
ROLLBACK;
\echo 'Rehearsal: rolled back. Run again with -v commit=1 to apply.'
\endif
