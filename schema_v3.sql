-- schema_v3.sql — Rockwood schema changes after v2.
-- Applied by hand with psql or an asyncpg one-off, in the order below.

-- ===========================================================================
-- 1. box_scores: full rosters, real lineup slot ids, has_stats   (2026-10-07)
-- ===========================================================================

-- 1a. backup (also: pg_dump -t box_scores -> backups\box_scores_20261007.sql)
CREATE TABLE box_scores_backup_20261007 AS SELECT * FROM box_scores;

-- 1b. lineup_slot becomes ESPN's lineupSlotId
--     (0 QB, 2 RB, 4 WR, 6 TE, 16 D/ST, 17 K, 23 FLEX, 20 bench, 21 IR).
--     Old values were the constant 'QB' (2018-2025) or slot labels (2026); nothing
--     read the column. espn_import.py --box-scores-only refills every row.
ALTER TABLE box_scores ALTER COLUMN lineup_slot TYPE SMALLINT USING NULL;

-- 1c. has_stats: FALSE when ESPN has no actual stat line for the player that
--     week (NFL bye or inactive); points_scored is then 0.
ALTER TABLE box_scores ADD COLUMN has_stats BOOLEAN;

-- 1d. after the re-import has filled every row
ALTER TABLE box_scores ALTER COLUMN lineup_slot SET NOT NULL;
ALTER TABLE box_scores ADD CONSTRAINT box_scores_starter_from_slot
	CHECK (is_starter = (lineup_slot NOT IN (20, 21)));

-- ===========================================================================
-- 2. transactions + transaction_items   (applied October 2026; live tables checked against this 2026-10-22)
-- ===========================================================================
-- One row per ESPN transaction (WAIVER, FREEAGENT, or ROSTER with a DROP), and
-- one row per player moved in it. Loaded by espn_transactions_import.py.
-- Event time: COALESCE(processed_at, proposed_at). processDate exists only on
-- waiver rows; both dates are stored exactly as ESPN gives them (2018 rounds
-- processDate to the hour, so it can be earlier than proposedDate).
CREATE TABLE transactions (
	id                  SERIAL PRIMARY KEY,
	espn_txn_id         UUID NOT NULL UNIQUE,
	espn_related_txn_id UUID,                  -- relatedTransactionId as given by ESPN
	cancel_twin_of      UUID,                  -- set on a system CANCEL row that duplicates a failed
	                                           -- claim (2018: matched on items); = that claim's espn_txn_id
	season              NUMERIC(4,0) NOT NULL,
	week                INTEGER NOT NULL,      -- the transaction's scoringPeriodId
	team_id             INTEGER NOT NULL REFERENCES teams(team_id),  -- from the items, not top-level teamId
	type                VARCHAR(16) NOT NULL,  -- WAIVER / FREEAGENT / ROSTER
	status              VARCHAR(48) NOT NULL,  -- EXECUTED, CANCELED, FAILED_* (open list)
	bid_amount          INTEGER,
	proposed_at         TIMESTAMPTZ NOT NULL,
	processed_at        TIMESTAMPTZ
);
CREATE INDEX idx_transactions_season_week ON transactions (season, week);
CREATE INDEX idx_transactions_team        ON transactions (team_id);

CREATE TABLE transaction_items (
	id               SERIAL PRIMARY KEY,
	transaction_id   INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
	item_type        VARCHAR(4) NOT NULL CHECK (item_type IN ('ADD', 'DROP')),
	espn_player_id   INTEGER NOT NULL,        -- negative = D/ST
	player_name      VARCHAR,                 -- NULL if ESPN's player list had no name
	position         VARCHAR,
	from_team_id     INTEGER REFERENCES teams(team_id),  -- NULL = free agent pool (ESPN 0 / -1)
	to_team_id       INTEGER REFERENCES teams(team_id),  -- NULL = free agent pool
	UNIQUE (transaction_id, item_type, espn_player_id)
);
CREATE INDEX idx_transaction_items_player ON transaction_items (espn_player_id);

-- ===========================================================================
-- 3. Least-privilege roles + ANALYZE function   (2026-10-22, audit Phase 1)
-- ===========================================================================
-- Run as postgres. Passwords are set separately (ALTER ROLE ... PASSWORD) and live only in .env;
-- roles are cluster-wide and not in pg_dump, so on a new server run this before restoring.

CREATE ROLE rockwood_api    LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 20;
CREATE ROLE rockwood_writer LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 10;
CREATE ROLE rockwood_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 2;
GRANT pg_read_all_data TO rockwood_backup;

REVOKE TEMPORARY ON DATABASE rockwood FROM PUBLIC;
GRANT CONNECT ON DATABASE rockwood TO rockwood_api, rockwood_writer, rockwood_backup;
GRANT USAGE ON SCHEMA public TO rockwood_api, rockwood_writer;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO rockwood_api, rockwood_writer;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT SELECT ON TABLES TO rockwood_api, rockwood_writer;

-- API: the one write route, POST /tower/score
GRANT INSERT ON tower_scores TO rockwood_api;
GRANT USAGE ON SEQUENCE tower_scores_id_seq TO rockwood_api;

-- Writer: exactly what espn_import.py and espn_transactions_import.py execute
GRANT INSERT, UPDATE ON espn_team_map, matchups, box_scores, transactions TO rockwood_writer;  -- ON CONFLICT DO UPDATE
GRANT INSERT         ON draft_picks TO rockwood_writer;                                       -- ON CONFLICT DO NOTHING
GRANT INSERT, DELETE ON transaction_items TO rockwood_writer;                                 -- delete + reinsert per txn
GRANT USAGE ON SEQUENCE espn_team_map_id_seq, matchups_id_seq, box_scores_id_seq,
                        transactions_id_seq, draft_picks_id_seq, transaction_items_id_seq TO rockwood_writer;

-- PG 16: only a table's owner may ANALYZE it, so weekly_maintenance calls this instead
CREATE FUNCTION public.rockwood_analyze() RETURNS void
	LANGUAGE plpgsql SECURITY DEFINER
	SET search_path = pg_catalog, public
AS $$
BEGIN
	ANALYZE;
END $$;
REVOKE EXECUTE ON FUNCTION public.rockwood_analyze() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.rockwood_analyze() TO rockwood_writer;

-- ===========================================================================
-- 4. Name and week lookup indexes   (2026-10-22, audit Phase 2)
-- ===========================================================================
-- Exact case-insensitive name lookups (transactions exact search, random-player's draft info)
-- go from seq scans (~20 ms) to index scans (<0.1 ms). They don't help ILIKE '%term%'.

CREATE INDEX idx_box_scores_player_lower        ON box_scores (lower(player_name));
CREATE INDEX idx_transaction_items_player_lower ON transaction_items (lower(player_name));
CREATE INDEX idx_draft_picks_player_lower       ON draft_picks (lower(player_name));
CREATE INDEX idx_box_scores_season_week         ON box_scores (season, week);
ANALYZE box_scores, transaction_items, draft_picks;

-- ===========================================================================
-- 5. team_games view, dead objects dropped, generated is_starter   (2026-10-22, audit Phase 3)
-- ===========================================================================
-- Before: rockwood_pre_phase3.dump on D:. Undo: scripts\rollback_phase3.sql (+ rollback_phase3.ps1,
-- which also restores the two dropped tables from that dump).

BEGIN;

-- One row per team per matchup: "that team's side" without JOIN teams ON team_id IN (home, away).
-- SELECT reaches rockwood_api and rockwood_writer through the default privileges.
CREATE VIEW team_games AS
SELECT m.id AS matchup_id, m.season, m.week, m.is_playoffs,
       m.home_team_id AS team_id, m.away_team_id AS opp_id,
       m.home_score AS score, m.away_score AS opp_score, m.margin,
       CASE WHEN m.winner_team_id IS NULL THEN 'T'
            WHEN m.winner_team_id = m.home_team_id THEN 'W' ELSE 'L' END AS result
FROM matchups m
UNION ALL
SELECT m.id, m.season, m.week, m.is_playoffs,
       m.away_team_id, m.home_team_id,
       m.away_score, m.home_score, m.margin,
       CASE WHEN m.winner_team_id IS NULL THEN 'T'
            WHEN m.winner_team_id = m.away_team_id THEN 'W' ELSE 'L' END
FROM matchups m;

-- Read and written by nothing
DROP TABLE draft_order;
DROP TABLE box_scores_backup_20261007;
ALTER TABLE espn_team_map DROP COLUMN team_name;   -- NULL in all 248 rows

-- is_starter derived by the database instead of by espn_import.py plus a CHECK
ALTER TABLE box_scores DROP CONSTRAINT box_scores_starter_from_slot;
ALTER TABLE box_scores DROP COLUMN is_starter;
ALTER TABLE box_scores ADD COLUMN is_starter boolean
	GENERATED ALWAYS AS (lineup_slot NOT IN (20, 21)) STORED NOT NULL;

COMMIT;
ANALYZE box_scores, espn_team_map, matchups;

-- ===========================================================================
-- 6. box_scores.played   (2026-10-25, audit Phase 3 follow-up)
-- ===========================================================================
-- Did the player play that week? From ESPN's actual stat line: played = it has a stat beyond the team
-- result (won/lost/tied, stats 155-157). A bye or no NFL team has no line at all; inactive/injured has
-- a team-result-only line. This matches ESPN's games-played stat (210) on all 14,839 2019+ starts;
-- 2018 responses lack 210. espn_import.py writes it; existing rows were filled from espn_raw by
-- scripts\backfill_played.py (29,557 rows, every one matched its archived points). NULL = unknown.
-- Used to keep did-not-play weeks out of the position explorer's lowest scores.

ALTER TABLE box_scores ADD COLUMN played boolean;

-- ===========================================================================
-- 7. matchups.playoff_tier   (2026-11-05, post-audit item 1: luck formula)
-- ===========================================================================
-- ESPN's playoffTierType for the game: NONE (regular season), WINNERS_BRACKET,
-- WINNERS_CONSOLATION_LADDER (3rd/5th/7th-place games) or LOSERS_CONSOLATION_LADDER. NULL = unknown.
-- Luck counts playoff games only when this is WINNERS_BRACKET. espn_import.py writes it (and warns
-- when a label doesn't fit the week); existing rows were filled from espn_raw by
-- scripts\backfill_playoff_tier.py (all 1,926 rows matched an archived game, scores checked).
-- team_games gains the column at the end; CREATE OR REPLACE keeps the view's grants.
-- rockwood_writer's INSERT/UPDATE on matchups covers it; no grant change.
-- Undo: scripts\rollback_playoff_tier.sql (also part of rollback_phase3.sql).

BEGIN;

ALTER TABLE matchups ADD COLUMN playoff_tier text;

CREATE OR REPLACE VIEW team_games AS
SELECT m.id AS matchup_id, m.season, m.week, m.is_playoffs,
       m.home_team_id AS team_id, m.away_team_id AS opp_id,
       m.home_score AS score, m.away_score AS opp_score, m.margin,
       CASE WHEN m.winner_team_id IS NULL THEN 'T'
            WHEN m.winner_team_id = m.home_team_id THEN 'W' ELSE 'L' END AS result,
       m.playoff_tier
FROM matchups m
UNION ALL
SELECT m.id, m.season, m.week, m.is_playoffs,
       m.away_team_id, m.home_team_id,
       m.away_score, m.home_score, m.margin,
       CASE WHEN m.winner_team_id IS NULL THEN 'T'
            WHEN m.winner_team_id = m.away_team_id THEN 'W' ELSE 'L' END,
       m.playoff_tier
FROM matchups m;

COMMIT;

-- ===========================================================================
-- 8. matchups.home_adjustment / away_adjustment   (2026-11-11, records audit)
-- ===========================================================================
-- A score adjustment the league made to a team's total that week (ESPN's schedule
-- home/away.adjustment, e.g. a stat correction). ESPN's totalPoints leaves it out; the score ESPN
-- shows, and the one that decided the game, includes it. home_score/away_score store that final
-- score, so they agree with the winner and with records PF/PA; the adjustment is kept so pages can
-- mark an adjusted score. Three games have one: 2010 W1 (+1), 2011 W9 (+2, changes the winner),
-- 2012 W2 (+6). espn_import.py writes both. team_games gains adjustment and opp_adjustment.
-- Applied by scripts\records_audit_fix.sql in the same transaction as the data fix.
-- Undo: scripts\rollback_records_audit.sql.

BEGIN;

ALTER TABLE matchups ADD COLUMN home_adjustment numeric(6,2) NOT NULL DEFAULT 0,
                     ADD COLUMN away_adjustment numeric(6,2) NOT NULL DEFAULT 0;

CREATE OR REPLACE VIEW team_games AS
SELECT m.id AS matchup_id, m.season, m.week, m.is_playoffs,
       m.home_team_id AS team_id, m.away_team_id AS opp_id,
       m.home_score AS score, m.away_score AS opp_score, m.margin,
       CASE WHEN m.winner_team_id IS NULL THEN 'T'
            WHEN m.winner_team_id = m.home_team_id THEN 'W' ELSE 'L' END AS result,
       m.playoff_tier,
       m.home_adjustment AS adjustment, m.away_adjustment AS opp_adjustment
FROM matchups m
UNION ALL
SELECT m.id, m.season, m.week, m.is_playoffs,
       m.away_team_id, m.home_team_id,
       m.away_score, m.home_score, m.margin,
       CASE WHEN m.winner_team_id IS NULL THEN 'T'
            WHEN m.winner_team_id = m.away_team_id THEN 'W' ELSE 'L' END,
       m.playoff_tier,
       m.away_adjustment, m.home_adjustment
FROM matchups m;

COMMIT;

-- ===========================================================================
-- 9. The Tower: tower_daily, keep-best tower_scores   (2026-11-12, Tower overhaul)
-- ===========================================================================
-- tower_daily: GET /tower/daily stores the day's round on the first request (INSERT ... ON CONFLICT
-- DO NOTHING, then reads the row back), so the daily is the same for everyone all day, across API
-- restarts and the Thursday import. rockwood_backup reads it through pg_read_all_data.
-- tower_scores: one row per player per board (each daily, and free play), the name compared trimmed
-- and case-insensitively; POST /tower/score upserts and only a higher score replaces the row.
-- Applied by scripts\tower_overhaul.sql (which also dedupes first; no rows matched).
-- Undo: scripts\rollback_tower_overhaul.sql (rollback_tower_overhaul.ps1 also restores the code).

BEGIN;

CREATE TABLE tower_daily (
	daily_seed  DATE PRIMARY KEY,
	questions   JSONB NOT NULL,
	created_at  TIMESTAMPTZ DEFAULT now()
);
GRANT SELECT, INSERT ON tower_daily TO rockwood_api;

CREATE UNIQUE INDEX tower_scores_best_daily ON tower_scores (lower(trim(player_name)), daily_seed)
	WHERE daily_seed IS NOT NULL;
CREATE UNIQUE INDEX tower_scores_best_free ON tower_scores (lower(trim(player_name)))
	WHERE daily_seed IS NULL;
GRANT UPDATE ON tower_scores TO rockwood_api;

COMMIT;

-- ===========================================================================
-- 10. espn_player_id NOT NULL on draft_picks and box_scores   (2026-11-13, clickable player names)
-- ===========================================================================
-- The site links every player name by ESPN id, never by name, so every row needs one. Both tables
-- had 0 nulls (transaction_items already forbids them). espn_import.py skips, with a warning, any
-- roster entry or draft pick ESPN sends without a playerId.
-- Applied by scripts\player_id_not_null.sql. Undo: scripts\rollback_player_id_not_null.sql
--   ALTER TABLE draft_picks ALTER COLUMN espn_player_id DROP NOT NULL;
--   ALTER TABLE box_scores  ALTER COLUMN espn_player_id DROP NOT NULL;

BEGIN;
ALTER TABLE draft_picks ALTER COLUMN espn_player_id SET NOT NULL;
ALTER TABLE box_scores  ALTER COLUMN espn_player_id SET NOT NULL;
COMMIT;

-- ===========================================================================
-- 11. NFL teams: nfl_teams, player_team_weeks, players   (2026-11-13, NFL team data phase 1)
-- ===========================================================================
-- Each player's NFL team per week, the team list per season, and each league player's team now.
-- nfl_team_import.py fills all three (rockwood_writer) from the ESPN archive and nflverse's weekly
-- rosters; the weekly job's teams step runs it. No row in player_team_weeks = unknown. Rules and
-- evidence: docs/nfl_team_handoff.md. box_scores.nfl_team (varchar, always NULL) stays unused.
-- Applied by scripts\nfl_teams.sql. Undo: scripts\rollback_nfl_teams.sql (drops the three tables).

BEGIN;

CREATE TABLE nfl_teams (
	season       SMALLINT    NOT NULL,
	pro_team_id  SMALLINT    NOT NULL,
	abbrev       VARCHAR(4)  NOT NULL,
	location     VARCHAR(40) NOT NULL,
	name         VARCHAR(40) NOT NULL,
	bye_week     SMALLINT,
	PRIMARY KEY (season, pro_team_id)
);

CREATE TABLE player_team_weeks (
	espn_player_id  INTEGER     NOT NULL,
	season          SMALLINT    NOT NULL,
	week            SMALLINT    NOT NULL,
	pro_team_id     SMALLINT    NOT NULL,
	source          VARCHAR(10) NOT NULL CHECK (source IN ('espn', 'nflverse', 'gap_fill', 'bye', 'dst_id')),
	PRIMARY KEY (espn_player_id, season, week),
	FOREIGN KEY (season, pro_team_id) REFERENCES nfl_teams
);
CREATE INDEX idx_player_team_weeks_season_week ON player_team_weeks (season, week);

CREATE TABLE players (
	espn_player_id  INTEGER     PRIMARY KEY,
	pro_team_id     SMALLINT,
	team_season     SMALLINT    NOT NULL,
	updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
	FOREIGN KEY (team_season, pro_team_id) REFERENCES nfl_teams
);

GRANT INSERT, UPDATE, DELETE ON nfl_teams, player_team_weeks, players TO rockwood_writer;

COMMIT;

-- ===========================================================================
-- 12. Playoff picture: playoff_status, playoff_settings   (2026-11-27)
-- ===========================================================================
-- ESPN's seed, clinch status and simulated playoff odds per team per completed regular-season week,
-- and the season's playoff format. playoff_status_import.py fills both (rockwood_writer) from ESPN's
-- mTeam + mStandings + mSettings views; the weekly job's standings step runs it. The Season page's
-- standings tags and playoff bracket read them (app/routers/seasons.py). clinch and playoff_pct are
-- NULL for a season fetched after it ended: ESPN keeps only the final seeds.
-- Applied by scripts\playoff_status.sql. Undo: scripts\rollback_playoff_status.sql.

BEGIN;

CREATE TABLE playoff_status (
	season        SMALLINT     NOT NULL,
	through_week  SMALLINT     NOT NULL,
	team_id       INTEGER      NOT NULL REFERENCES teams,
	playoff_seed  SMALLINT     NOT NULL,
	clinch        VARCHAR(24),
	playoff_pct   NUMERIC(6,5) CHECK (playoff_pct BETWEEN 0 AND 1),
	updated_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
	PRIMARY KEY (season, through_week, team_id),
	UNIQUE (season, through_week, playoff_seed)
);

CREATE TABLE playoff_settings (
	season            SMALLINT    PRIMARY KEY,
	playoff_teams     SMALLINT    NOT NULL,
	reg_season_weeks  SMALLINT    NOT NULL,
	reseed            BOOLEAN     NOT NULL,
	updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

GRANT INSERT, UPDATE, DELETE ON playoff_status, playoff_settings TO rockwood_writer;

COMMIT;

-- ===========================================================================
-- 13. Fuzzy player search: pg_trgm   (2026-12-08)
-- ===========================================================================
-- /players/search (app/routers/players.py) first matches names containing the search, ignoring case,
-- punctuation and spaces. When none does, it ranks names with pg_trgm's word_similarity() and
-- returns the closest as fuzzy suggestions ("McCaffery" -> Christian McCaffrey). No index: it scans
-- about 1,300 distinct names. The functions are EXECUTE to PUBLIC, so rockwood_api needs no grant.
-- Applied by scripts\pg_trgm.sql. Undo: scripts\rollback_pg_trgm.sql.

CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- ===========================================================================
-- 14. Season close-out by the maintenance run   (2026-12-10)
-- ===========================================================================
-- weekly_maintenance.py's records step inserts a finished season's records rows on the Thursday run
-- after the final (scripts\records_season.py --apply, as rockwood_writer). rockwood_writer may INSERT
-- into records, never UPDATE or DELETE: the run can add a season once but can't change or remove a
-- stored row, so fixes stay by hand as postgres (records_season.py --sql). The unique key makes a
-- second insert of a season (two runs at once) fail instead of doubling its rows.
-- Applied by scripts\records_writer_insert.sql. Undo: scripts\rollback_records_writer_insert.sql.

BEGIN;
ALTER TABLE records ADD CONSTRAINT records_season_team_key UNIQUE (season, team_id);
GRANT INSERT ON records TO rockwood_writer;
GRANT USAGE ON SEQUENCE records_id_seq TO rockwood_writer;
COMMIT;
