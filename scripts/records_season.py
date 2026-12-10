#!/usr/bin/env python
r"""
records_season.py - a season's rows in `records`, the table behind the All-Time Standings, the Team
page's season list and career stats, the Seasons page and the Tower. Every column:

	wins, losses, draws            regular-season games (weeks 1-13), ESPN's winners (tiebreaks included)
	points_for, points_against     the same games' scores, league adjustments included
	most_points                    the season's top points_for (exactly one team; a tie stops the script)
	final_standing                 ESPN's final rank (mTeam rankCalculatedFinal), 1 to the number of teams
	championship, sacko            final_standing 1, and the last final_standing

ESPN's final rank agrees with every stored final_standing, 2009-2025 (234 rows), and the champion and the
sacko have always been 1st and last. The script also checks that the champion won the season's final (its
last WINNERS_BRACKET game) and that the runner-up lost it.

Only --apply (below) writes to the database; otherwise `records` is written by hand as postgres
(rockwood_reference.md, "records"). The script reads the season read-only as rockwood_api and
checks every team against ESPN's own mTeam (record.overall is the regular season; one call, archived to
espn_raw/). It compares the result with the rows already stored for the season. With --sql it writes the
data-fix script and its rollback, in the form rockwood_reference.md asks for: one transaction, every
statement checking the rows it touches.

	venv\Scripts\python.exe scripts\records_season.py --season 2025          # report only
	venv\Scripts\python.exe scripts\records_season.py --season 2025 --sql    # + scripts\records_2025.sql
	                                                                         #   and rollback_records_2025.sql
	venv\Scripts\python.exe scripts\records_season.py --season 2026 --apply  # insert a finished season's rows

For a season with rows, the SQL updates the rows that differ (each UPDATE keyed by id and checking the
row's old values). For the season just finished, which has no rows yet, it inserts every team's row, and
the rollback deletes exactly those rows. The rows are what marks a season finished across the site
(Seasons page, Tower), so they go in after the final, once the maintenance run of the Thursday after it
has picked up stat corrections. Until ESPN has final ranks for every team (they read 0 while the season is
on) and the final is in matchups, the script reports that and stops with exit 2.

--apply is how that insert normally happens: weekly_maintenance.py's records step runs it on that
Thursday. For a finished season with no rows it inserts them as DATABASE_URL's role, rockwood_writer, in
one transaction that reads them back before committing, then writes the SQL pair as --sql would: the
INSERT as the record of what went in, the rollback as the undo (run as postgres). rockwood_writer may
INSERT into records but not UPDATE or DELETE it (schema_v3.sql section 14), so --apply never changes a
stored row: if a season's rows differ it reports them and exits 3, and the fix stays a --sql run by hand.
It stops before inserting if either file already exists (an unapplied --sql run: apply that one, or move
it aside).

The SQL rehearses by default (it ends in ROLLBACK); -v commit=1 makes it commit:

	psql -h localhost -U postgres -d rockwood -X -f scripts\records_2025.sql
	psql -h localhost -U postgres -d rockwood -X -v commit=1 -f scripts\records_2025.sql

ESPN's per-season endpoint doesn't serve seasons before 2018, so those are checked against the newest
archived mTeam (espn_raw\<season>\mTeam\none\, fetched through leagueHistory) without calling ESPN.

Exit 0: the stored rows match, the SQL was written, or --apply inserted the rows. 1: something it can't
trust, or the insert failed (nothing inserted). 2: the season isn't finished (or its regular season isn't
complete in matchups). 3: stored rows differ (--sql writes the fix). 4: the season is finished and has no
rows yet (--sql or --apply). After 0, 3 and 4 the last line starts "Summary: " (what it found, then the
champion and the sacko), which the maintenance run logs.
"""

import argparse
import asyncio
import glob
import json
import os
import sys
from datetime import date
from decimal import Decimal

import asyncpg
from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
load_dotenv(os.path.join(ROOT, ".env"))

from espn_import import BASE_URL, REG_SEASON_WEEKS, espn_session  # noqa: E402
from espn_raw import archive_path, fetch_archived, load_archived  # noqa: E402

COLUMNS = ("wins", "losses", "draws", "points_for", "points_against", "most_points",
           "final_standing", "championship", "sacko")
FIRST_ESPN_SEASON = 2018
CENT = Decimal("0.01")
TENTH = Decimal("0.1")

GAMES = """
	SELECT tg.team_id, t.owner, count(*) AS games,
	       count(*) FILTER (WHERE tg.result = 'W') AS wins,
	       count(*) FILTER (WHERE tg.result = 'L') AS losses,
	       count(*) FILTER (WHERE tg.result = 'T') AS draws,
	       sum(tg.score) AS points_for, sum(tg.opp_score) AS points_against
	FROM team_games tg JOIN teams t ON t.team_id = tg.team_id
	WHERE tg.season = $1 AND NOT tg.is_playoffs
	GROUP BY tg.team_id, t.owner"""

# The season's last winners-bracket week: once the season is over, its one game is the final.
FINAL = """
	SELECT week, home_team_id, away_team_id, winner_team_id
	FROM matchups
	WHERE season = $1 AND playoff_tier = 'WINNERS_BRACKET'
	  AND week = (SELECT max(week) FROM matchups WHERE season = $1 AND playoff_tier = 'WINNERS_BRACKET')"""

STORED = f"SELECT id, team_id, {', '.join(COLUMNS)} FROM records WHERE season = $1"


class Untrusted(Exception):
	"""Something about the season that the script won't build SQL on."""


class NotFinished(Untrusted):
	"""The season isn't over (or not yet in matchups): nothing to build yet. Exit 2."""


def build_rows(games, reg_weeks, team_ids):
	"""{team_id: row} from the per-team game totals. Every mapped team must have played every
	regular-season week, and exactly one team must have the top points_for."""
	got = {g["team_id"] for g in games}
	if got != set(team_ids):
		raise Untrusted(f"teams with games {sorted(got)} are not the season's teams {sorted(team_ids)}")
	short = sorted(g["owner"] for g in games if g["games"] != reg_weeks)
	if short:
		raise NotFinished(f"regular season not complete ({reg_weeks} games each): {', '.join(short)}")
	rows = {}
	for g in games:
		rows[g["team_id"]] = {
			"owner": g["owner"], "wins": int(g["wins"]), "losses": int(g["losses"]), "draws": int(g["draws"]),
			"points_for": Decimal(g["points_for"]).quantize(CENT),
			"points_against": Decimal(g["points_against"]).quantize(CENT)}
	top = max(r["points_for"] for r in rows.values())
	leaders = sorted(r["owner"] for r in rows.values() if r["points_for"] == top)
	if len(leaders) != 1:
		raise Untrusted(f"most_points is a tie at {top}: {', '.join(leaders)} (decide by hand)")
	for r in rows.values():
		r["most_points"] = r["points_for"] == top
	return rows


def espn_mismatches(rows, espn):
	"""Teams whose W-L-T or PF/PA differ from ESPN's. espn: {team_id: (w, l, t, pf, pa, ...)}."""
	out = []
	for team_id, r in sorted(rows.items(), key=lambda x: x[1]["owner"]):
		e = espn.get(team_id)
		ours = (r["wins"], r["losses"], r["draws"], r["points_for"], r["points_against"])
		if e is None or e[:3] != ours[:3] or abs(e[3] - ours[3]) > CENT / 2 or abs(e[4] - ours[4]) > CENT / 2:
			out.append(f"{r['owner']}: ours {ours[0]}-{ours[1]}-{ours[2]} {ours[3]}/{ours[4]}, ESPN "
			           + ("missing" if e is None else f"{e[0]}-{e[1]}-{e[2]} {e[3]}/{e[4]}"))
	return out


def playoff_columns(rows, ranks, final, last_week):
	"""Add final_standing, championship and sacko to rows (in place) from ESPN's final ranks.
	ranks: {team_id: rankCalculatedFinal}, 0 while the season is on. final: the FINAL query's rows.
	last_week: the season's last week in matchups. The final must be stored, in that week, and its
	winner and loser must be ESPN's 1 and 2."""
	n = len(rows)
	got = sorted(ranks.get(t) or 0 for t in rows)
	if not any(got):
		raise NotFinished("ESPN has no final ranks yet (rankCalculatedFinal is 0 until the season is over)")
	if 0 in got:
		raise NotFinished(f"ESPN has final ranks for only {n - got.count(0)} of {n} teams so far")
	if got != list(range(1, n + 1)):
		raise Untrusted(f"ESPN's final ranks are not 1-{n}: {got}")
	if not final:
		raise NotFinished("ESPN has final ranks, but matchups has no winners-bracket games yet")
	if len(final) != 1 or final[0]["week"] != last_week:
		raise NotFinished(f"ESPN has final ranks, but the final isn't in matchups yet: the last winners-bracket "
		                  f"week ({final[0]['week']}) has {len(final)} games and the last week stored is {last_week}")
	g = final[0]
	if g["winner_team_id"] is None or g["away_team_id"] is None:
		raise Untrusted(f"the final (week {g['week']}) has no winner")
	loser = g["away_team_id"] if g["winner_team_id"] == g["home_team_id"] else g["home_team_id"]
	won, lost = ranks.get(g["winner_team_id"]), ranks.get(loser)
	if (won, lost) != (1, 2):
		raise Untrusted(f"ESPN ranks the final's winner (team {g['winner_team_id']}) {won} and its loser "
		                f"(team {loser}) {lost}, not 1 and 2")
	for team_id, r in rows.items():
		r["final_standing"] = ranks[team_id]
		r["championship"] = ranks[team_id] == 1
		r["sacko"] = ranks[team_id] == n


def changes(rows, stored):
	"""[(stored row, {column: (old, new)})] for stored rows whose columns differ."""
	by_team = {}
	for s in stored:
		if s["team_id"] in by_team:
			raise Untrusted(f"two records rows for team {s['team_id']} (ids {by_team[s['team_id']]['id']}, {s['id']})")
		by_team[s["team_id"]] = s
	if set(by_team) != set(rows):
		raise Untrusted(f"stored rows are for teams {sorted(by_team)}, the season's teams are {sorted(rows)}")
	out = []
	for team_id, s in sorted(by_team.items(), key=lambda x: rows[x[0]]["owner"]):
		diff = {c: (s[c], rows[team_id][c]) for c in COLUMNS if not same(s[c], rows[team_id][c])}
		if diff:
			out.append((s, diff))
	return out


def same(a, b):
	if isinstance(a, Decimal) or isinstance(b, Decimal):
		return a is not None and b is not None and Decimal(a) == Decimal(b)
	return a == b


def literal(v):
	"""SQL literal. Points keep one decimal place unless they need two (1500.8, 1300.25), like every
	stored row: the scores are in tenths."""
	if v is None:
		return "NULL"
	if isinstance(v, bool):
		return "true" if v else "false"
	if isinstance(v, Decimal):
		v = v.quantize(CENT)
		return str(v.quantize(TENTH) if v == v.quantize(TENTH) else v)
	return str(int(v))


def matches(row):
	"""SQL condition: every column of the row as given."""
	return " AND ".join(f"{c} IS NOT DISTINCT FROM {literal(row[c])}" for c in COLUMNS)


def run_lines(name):
	return [
		"-- Run as postgres. It rehearses (ROLLBACK) unless -v commit=1 is given:",
		f"--   psql -h localhost -U postgres -d rockwood -X -f scripts\\{name}",
		f"--   psql -h localhost -U postgres -d rockwood -X -v commit=1 -f scripts\\{name}"]


def backup_line(season):
	return (f"-- Back up first: pg_dump -h localhost -U postgres -d rockwood -t records -Fc "
	        f"-f backups\\records_{season}_{date.today():%Y%m%d}.dump")


def do_block(body, declare=""):
	"""A script's DO block: body's statements, each raising on anything unexpected."""
	return "\n".join(["DO $$", *([declare] if declare else []), "BEGIN", *body, "END $$;"])


def transaction(head, body, declare=""):
	return "\n".join(head + [
		"\\set ON_ERROR_STOP on",
		"BEGIN;",
		do_block(body, declare),
		"\\if :{?commit}",
		"COMMIT;",
		"\\echo 'Committed.'",
		"\\else",
		"ROLLBACK;",
		"\\echo 'Rehearsal: rolled back. Run again with -v commit=1 to apply.'",
		"\\endif",
		""])


def fix_sql(season, owners, fixes, undo=False):
	"""The data-fix script (or its rollback, undo=True) for changes(). owners: {team_id: owner}."""
	name = f"rollback_records_{season}.sql" if undo else f"records_{season}.sql"
	other = f"records_{season}.sql" if undo else f"rollback_records_{season}.sql"
	head = [
		f"-- {name}: {'undo of the fix to ' if undo else ''}records {season}, {len(fixes)} rows.",
		f"-- Generated {date.today()} by scripts/records_season.py from the season's games, which agreed with",
		"-- ESPN's mTeam. Each UPDATE sets every column and checks the row's old values:",
		f"-- {', '.join(COLUMNS)}.",
		*run_lines(name),
	]
	if not undo:
		head.append(backup_line(season))
	head.append(f"-- {'Redo' if undo else 'Undo'}: scripts\\{other}")
	body = []
	for s, diff in fixes:
		old = {c: s[c] for c in COLUMNS}
		new = {**old, **{c: v[1] for c, v in diff.items()}}
		before, after = (new, old) if undo else (old, new)
		owner = owners[s["team_id"]]
		head.append(f"--   id {s['id']} {owner}: " + ", ".join(
			f"{c} {literal(before[c])} -> {literal(after[c])}" for c in COLUMNS if not same(before[c], after[c])))
		body.append(
			f"\tUPDATE records SET {', '.join(f'{c} = {literal(after[c])}' for c in COLUMNS)}\n"
			f"\t WHERE id = {s['id']} AND season = {season} AND team_id = {s['team_id']}\n"
			f"\t   AND {matches(before)};\n"
			f"\tIF NOT FOUND THEN RAISE EXCEPTION 'records id {s['id']} ({season}, team {s['team_id']}) "
			f"is not as expected'; END IF;")
	return transaction(head, body)


def by_standing(rows):
	"""[(team_id, row)], the champion first."""
	return sorted(rows.items(), key=lambda x: x[1]["final_standing"])


def insert_body(season, ordered):
	"""The DO block's statements that insert ordered ([(team_id, row)]). They stop if the season already has
	rows, and unless every row went in."""
	n = len(ordered)
	values = ",\n".join(
		f"\t\t({season}, {team_id}, " + ", ".join(literal(r[c]) for c in COLUMNS) + ")" for team_id, r in ordered)
	return [
		f"\tIF EXISTS (SELECT 1 FROM records WHERE season = {season}) THEN\n"
		f"\t\tRAISE EXCEPTION 'records already has rows for {season}';\n"
		f"\tEND IF;",
		f"\tINSERT INTO records (season, team_id, {', '.join(COLUMNS)})\n\tVALUES\n{values};",
		f"\tGET DIAGNOSTICS n = ROW_COUNT;\n"
		f"\tIF n <> {n} THEN RAISE EXCEPTION 'inserted % rows, expected {n}', n; END IF;",
	]


def insert_sql(season, rows, undo=False, applied=False):
	"""The INSERT of a finished season's rows, or (undo=True) the DELETE of exactly those rows. applied: --apply
	has just inserted them, so the INSERT is the record of what went in and the DELETE is the undo."""
	name = f"rollback_records_{season}.sql" if undo else f"records_{season}.sql"
	other = f"records_{season}.sql" if undo else f"rollback_records_{season}.sql"
	n = len(rows)
	ordered = by_standing(rows)
	head = [
		f"-- {name}: {'delete' if undo else 'insert'} the {n} records rows of {season}"
		+ (f", which scripts\\{other} inserted." if undo else ", the season just finished."),
		f"-- Generated {date.today()} by scripts/records_season.py from the season's games and ESPN's mTeam",
		"-- (W-L-T and PF/PA agreed; final_standing is ESPN's rankCalculatedFinal, and the champion won the final).",
	]
	if applied:
		head.append(f"-- records_season.py --apply inserted the rows on {date.today()} as rockwood_writer (weekly maintenance). "
		            + ("This file undoes that, as postgres." if undo else
		               "This file is the record of it: run again, it stops, since the rows exist."))
	head += run_lines(name)
	if undo:
		head.append(f"-- It stops if any of the rows has changed since, or if {season} has rows the insert didn't write.")
	else:
		head += [
			backup_line(season),
			f"-- The rows mark {season} finished across the site (Seasons page, All-Time Standings, Team pages, Tower).",
			"-- A rehearsal uses up records_id_seq values, so the committed rows' ids may skip a few (harmless).",
		]
	head.append(f"-- {'Redo' if undo else 'Undo'}: scripts\\{other}")
	for team_id, r in ordered:
		flags = [f for f, on in (("champion", r["championship"]), ("sacko", r["sacko"]),
		                         ("most points", r["most_points"])) if on]
		head.append(f"--   {r['final_standing']:>2}. {r['owner']} (team {team_id}): {r['wins']}-{r['losses']}-{r['draws']}, "
		            f"{literal(r['points_for'])}/{literal(r['points_against'])}" + (f", {', '.join(flags)}" if flags else ""))
	if undo:
		body = []
		for team_id, r in ordered:
			body.append(
				f"\tDELETE FROM records WHERE season = {season} AND team_id = {team_id}\n"
				f"\t   AND {matches(r)};\n"
				f"\tGET DIAGNOSTICS n = ROW_COUNT;\n"
				f"\tIF n <> 1 THEN RAISE EXCEPTION 'records {season}, team {team_id}: % rows as inserted, expected 1', n; END IF;")
		body.append(
			f"\tIF EXISTS (SELECT 1 FROM records WHERE season = {season}) THEN\n"
			f"\t\tRAISE EXCEPTION 'records has {season} rows that {other} did not insert';\n"
			f"\tEND IF;")
	else:
		body = insert_body(season, ordered)
	return transaction(head, body, declare="DECLARE n integer;")


def fetch_espn(season, team_map):
	"""(source, {team_id: (w, l, t, pf, pa, final_rank)}) from ESPN's mTeam: record.overall (the regular
	season) and rankCalculatedFinal (0 until the season is over). From 2018 one live call, archived to
	espn_raw/. Earlier seasons, which the per-season endpoint no longer serves, come from the newest
	archived response (fetched through leagueHistory); (None, None) if there isn't one."""
	if season >= FIRST_ESPN_SEASON:
		r = fetch_archived(espn_session(), BASE_URL.format(year=season), season, ["mTeam"], timeout=60)
		r.raise_for_status()
		data, source = r.json(), "ESPN's mTeam"
	else:
		files = sorted(glob.glob(os.path.join(archive_path(season, ["mTeam"], None), "*_200.json.gz")))
		if not files:
			return None, None
		data, source = json.loads(load_archived(files[-1])), f"ESPN's archived mTeam ({os.path.basename(files[-1])})"
	if isinstance(data, list):  # leagueHistory wraps the season in a list
		data = data[0] if data else {}
	out = {}
	for t in data.get("teams") or []:
		if t.get("id") not in team_map:
			raise Untrusted(f"ESPN team {t.get('id')} is not in espn_team_map for {season}")
		o = t["record"]["overall"]
		out[team_map[t["id"]]] = (int(o["wins"]), int(o["losses"]), int(o["ties"]),
		                          Decimal(str(o["pointsFor"])), Decimal(str(o["pointsAgainst"])),
		                          int(t.get("rankCalculatedFinal") or 0))
	return source, out


async def load(season):
	url = os.getenv("API_DATABASE_URL")
	if not url:
		sys.exit("ERROR: API_DATABASE_URL is not set in .env")
	conn = await asyncpg.connect(url, ssl=False)
	try:
		async with conn.transaction(readonly=True):
			team_map = {r["espn_team_id"]: r["team_id"] for r in await conn.fetch(
				"SELECT espn_team_id, team_id FROM espn_team_map WHERE season = $1", season)}
			reg_weeks = await conn.fetchval(
				"SELECT reg_season_weeks FROM playoff_settings WHERE season = $1", season) or REG_SEASON_WEEKS
			games = [dict(r) for r in await conn.fetch(GAMES, season)]
			open_games = await conn.fetchval("""
				SELECT count(*) FROM matchups WHERE season = $1 AND NOT is_playoffs
				  AND winner_team_id IS NULL AND home_score <> away_score""", season)
			final = [dict(r) for r in await conn.fetch(FINAL, season)]
			last_week = await conn.fetchval("SELECT max(week) FROM matchups WHERE season = $1", season)
			stored = [dict(r) for r in await conn.fetch(STORED, season)]
	finally:
		await conn.close()
	return team_map, reg_weeks, games, open_games, final, last_week, stored


async def insert_rows(season, rows):
	"""Insert a finished season's rows as DATABASE_URL's role (rockwood_writer: INSERT on records, no UPDATE or
	DELETE), in one transaction that reads them back and rolls back unless they are exactly as built."""
	url = os.getenv("DATABASE_URL")
	if not url:
		raise Untrusted("DATABASE_URL is not set in .env")
	conn = await asyncpg.connect(url, ssl=False)
	try:
		async with conn.transaction():
			await conn.execute(do_block(insert_body(season, by_standing(rows)), declare="DECLARE n integer;"))
			back = [dict(r) for r in await conn.fetch(STORED, season)]
			if changes(rows, back):
				raise Untrusted("the inserted rows read back differently, so the insert was rolled back")
	finally:
		await conn.close()


def report(rows, fixes, stored):
	changed = {s["team_id"]: diff for s, diff in fixes}
	print(f"  {'#':>2}  {'owner':10} {'W-L-T':8} {'PF':>8} {'PA':>8}  MP  {'':8}  stored")
	for team_id, r in sorted(rows.items(), key=lambda x: x[1]["final_standing"]):
		status = "-" if not stored else ("differs: " + ", ".join(changed[team_id]) if team_id in changed else "same")
		record = f"{r['wins']}-{r['losses']}-{r['draws']}"
		title = "champion" if r["championship"] else "sacko" if r["sacko"] else ""
		print(f"  {r['final_standing']:>2}  {r['owner']:10} {record:8} {r['points_for']:>8} "
		      f"{r['points_against']:>8}  {'*' if r['most_points'] else ' '}   {title:8}  {status}")


def pair_paths(season, sql_dir):
	"""records_<season>.sql and its rollback, in sql_dir."""
	return [os.path.join(sql_dir, f"{'rollback_' if undo else ''}records_{season}.sql") for undo in (False, True)]


def write_pair(paths, make):
	"""Write make(undo=False) and make(undo=True) to paths, or neither if one of them exists."""
	for path in paths:
		if os.path.exists(path):
			sys.exit(f"ERROR: {path} already exists; move it aside first")
	for path, undo in zip(paths, (False, True)):
		with open(path, "w", encoding="utf-8", newline="\n") as f:
			f.write(make(undo=undo))
		print(f"Wrote {path}")


def summary_line(season, rows, state):
	"""The last line, which weekly_maintenance.py logs: what the run found, then the champion and the sacko."""
	champion = next(r["owner"] for r in rows.values() if r["championship"])
	sacko = next(r["owner"] for r in rows.values() if r["sacko"])
	return f"Summary: {season}: {state}; champion {champion}, sacko {sacko}"


def main():
	ap = argparse.ArgumentParser(description="Check a season's records rows against its games and ESPN, "
	                                         "and write the SQL to fix them or, for the season just "
	                                         "finished, to insert them (--apply inserts them).")
	ap.add_argument("--season", type=int, required=True)
	mode = ap.add_mutually_exclusive_group()
	mode.add_argument("--sql", action="store_true", help="write scripts\\records_<season>.sql and its rollback")
	mode.add_argument("--apply", action="store_true",
	                  help="insert the rows of a finished season that has none, as DATABASE_URL's role, then "
	                       "write the SQL pair as the record and the undo")
	ap.add_argument("--sql-dir", default=os.path.join(ROOT, "scripts"),
	                help="where --sql and --apply write the pair (default scripts\\)")
	args = ap.parse_args()
	season = args.season

	team_map, reg_weeks, games, open_games, final, last_week, stored = asyncio.run(load(season))
	try:
		if not team_map:
			raise Untrusted(f"no espn_team_map rows for {season}")
		if open_games:
			raise Untrusted(f"{open_games} regular-season games have no winner and unequal scores")
		rows = build_rows(games, reg_weeks, team_map.values())
		source, espn = fetch_espn(season, team_map)
		if espn is None:
			raise Untrusted(f"no ESPN mTeam for {season}: none archived, and the per-season endpoint "
			                f"starts in {FIRST_ESPN_SEASON}")
		bad = espn_mismatches(rows, espn)
		if bad:
			raise Untrusted("ESPN's record differs:\n    " + "\n    ".join(bad))
		playoff_columns(rows, {t: e[5] for t, e in espn.items()}, final, last_week)
		fixes = changes(rows, stored) if stored else []
	except NotFinished as e:
		print(f"{season} isn't finished: {e}."
		      + (f"\nNote: records already has {len(stored)} rows for {season}." if stored else ""))
		return 2
	except Untrusted as e:
		sys.exit(f"ERROR: {season}: {e}")

	print(f"=== records {season}: {len(rows)} teams, {reg_weeks} regular-season weeks, "
	      f"agrees with {source}, final in week {final[0]['week']} ===")
	report(rows, fixes, stored)
	paths = pair_paths(season, args.sql_dir)
	if not stored:
		if args.apply:
			taken = [p for p in paths if os.path.exists(p)]
			if taken:
				sys.exit(f"ERROR: {season}: {taken[0]} already exists (an --sql run not applied?): apply it or "
				         "move it aside. Nothing inserted.")
			try:
				asyncio.run(insert_rows(season, rows))
			except Exception as e:  # the transaction rolled back, or never began
				sys.exit(f"ERROR: {season}: the insert failed, nothing inserted: {type(e).__name__}: {e}")
			print(f"\nInserted the {len(rows)} rows of {season}: the site now shows the season as finished.")
			write_pair(paths, lambda undo: insert_sql(season, rows, undo, applied=True))
			print(summary_line(season, rows, f"inserted {len(rows)} rows"))
			return 0
		print(f"\n{season} has no records rows yet; these {len(rows)} are ready to insert. Inserting them "
		      "marks the season finished across the site.")
		if not args.sql:
			print("Run again with --sql to write the INSERT and its rollback, or with --apply to insert them.")
			print(summary_line(season, rows, f"ready to insert {len(rows)} rows"))
			return 4
		write_pair(paths, lambda undo: insert_sql(season, rows, undo))
		print("Rehearse it, back up records, apply with -v commit=1, then run this script again (it should say "
		      "the rows match) and venv\\Scripts\\python.exe -B -m unittest tests.test_records_audit -v")
		print(summary_line(season, rows, "INSERT written"))
		return 0
	if not fixes:
		print(f"\nThe stored {season} rows already match. Nothing to write.")
		print(summary_line(season, rows, f"the {len(stored)} stored rows match"))
		return 0
	print(f"\n{len(fixes)} of {len(stored)} stored rows differ.")
	columns = sorted({c for _, diff in fixes for c in diff}, key=COLUMNS.index)
	state = f"{len(fixes)} of {len(stored)} stored rows differ ({', '.join(columns)})"
	if not args.sql:
		print("Run again with --sql to write the fix and its rollback, then apply it by hand as postgres"
		      + (" (--apply never changes stored rows)." if args.apply else "."))
		print(summary_line(season, rows, state))
		return 3
	owners = {t: r["owner"] for t, r in rows.items()}
	write_pair(paths, lambda undo: fix_sql(season, owners, fixes, undo))
	print("Rehearse it, back up records, apply with -v commit=1, then run "
	      "venv\\Scripts\\python.exe -B -m unittest tests.test_records_audit -v")
	print(summary_line(season, rows, f"fix for {len(fixes)} rows written"))
	return 0


if __name__ == "__main__":
	sys.exit(main())
