-- Undo scripts\playoff_status.sql. Run as postgres:
--   & "C:\Program Files\PostgreSQL\16\bin\psql.exe" -h localhost -U postgres -d rockwood -v ON_ERROR_STOP=1 -f scripts\rollback_playoff_status.sql
-- Drops the stored weeks too; playoff_status_import.py can only re-create the current week (ESPN
-- keeps no history of its playoff odds).

BEGIN;
DROP TABLE playoff_status;
DROP TABLE playoff_settings;
COMMIT;
