-- ESPN's playoff picture (2026-11-27). Run as postgres:
--   & "C:\Program Files\PostgreSQL\16\bin\psql.exe" -h localhost -U postgres -d rockwood -v ON_ERROR_STOP=1 -f scripts\playoff_status.sql
-- Recorded in schema_v3.sql section 12. Undo: scripts\rollback_playoff_status.sql.
-- playoff_status_import.py fills both tables (rockwood_writer); SELECT reaches rockwood_api and
-- rockwood_writer through the default privileges, and rockwood_backup through pg_read_all_data.

BEGIN;

-- One row per team per completed regular-season week, from ESPN's mTeam + mStandings views. Kept
-- week by week (a run replaces only its own week), so playoff_pct builds a history.
CREATE TABLE playoff_status (
	season        SMALLINT     NOT NULL,
	through_week  SMALLINT     NOT NULL,   -- regular-season games every team has played (ESPN W+L+T)
	team_id       INTEGER      NOT NULL REFERENCES teams,
	playoff_seed  SMALLINT     NOT NULL,   -- ESPN playoffSeed: its seeding rule and tiebreaks, 1 = top
	clinch        VARCHAR(24),             -- ESPN playoffClinchType as sent: UNKNOWN, PLAYOFFS,
	                                       -- PLAYOFFS_BYE, ELIMINATED, ...; NULL = not sent (a
	                                       -- finished season: ESPN keeps only the final seeds)
	playoff_pct   NUMERIC(6,5) CHECK (playoff_pct BETWEEN 0 AND 1),   -- ESPN's simulated odds; NULL as clinch
	updated_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
	PRIMARY KEY (season, through_week, team_id),
	UNIQUE (season, through_week, playoff_seed)
);

-- The season's playoff format, from ESPN mSettings
CREATE TABLE playoff_settings (
	season            SMALLINT    PRIMARY KEY,
	playoff_teams     SMALLINT    NOT NULL,   -- playoffTeamCount
	reg_season_weeks  SMALLINT    NOT NULL,   -- matchupPeriodCount; the playoffs start the week after
	reseed            BOOLEAN     NOT NULL,   -- playoffReseed: each round pairs best seed left vs worst
	updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

GRANT INSERT, UPDATE, DELETE ON playoff_status, playoff_settings TO rockwood_writer;

COMMIT;
