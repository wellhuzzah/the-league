#!/usr/bin/env python
r"""
records_season.py - a season's rows in `records`, the table behind the All-Time Standings, the Team
page's season list and career stats, the Seasons page and the Tower. Regular-season columns only:

	wins, losses, draws            regular-season games (weeks 1-13), ESPN's winners (tiebreaks included)
	points_for, points_against     the same games' scores, league adjustments included
	most_points                    the season's top points_for (exactly one team; a tie stops the script)

The playoff columns (final_standing, championship, sacko) are not handled yet.

Nothing here writes to the database. `records` is written by hand as postgres (rockwood_reference.md,
"records"): rockwood_writer can't write it. The script reads the season read-only as rockwood_api and
checks every team against ESPN's own record (mTeam record.overall, regular season only; one call,
archived to espn_raw/). It compares the result with the rows already stored for the season. With --sql
it writes the data-fix script for the rows that differ, and its rollback, in the form
rockwood_reference.md asks for: one transaction, each UPDATE keyed by id and checking the row's old
values.

	venv\Scripts\python.exe scripts\records_season.py --season 2025          # report only
	venv\Scripts\python.exe scripts\records_season.py --season 2025 --sql    # + scripts\records_2025.sql
	                                                                         #   and rollback_records_2025.sql

The SQL rehearses by default (it ends in ROLLBACK); -v commit=1 makes it commit:

	psql -h localhost -U postgres -d rockwood -X -f scripts\records_2025.sql
	psql -h localhost -U postgres -d rockwood -X -v commit=1 -f scripts\records_2025.sql

A season with no rows yet (the one just finished) is reported, not written. Inserting its rows is not
built yet. Each row needs final_standing (NOT NULL), championship and sacko, which come from the
playoffs. Also, having rows is what marks a season finished across the site: before them, the Seasons
page and the Tower treat it as in progress.

Seasons before 2018 are checked against matchups only (ESPN's per-season endpoint starts in 2018).
Exit 0: rows match, or the SQL was written. 1: something it can't trust. 2: the season has no rows yet.
"""

import argparse
import asyncio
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
from espn_raw import fetch_archived  # noqa: E402

COLUMNS = ("wins", "losses", "draws", "points_for", "points_against", "most_points")
FIRST_ESPN_SEASON = 2018
CENT = Decimal("0.01")

GAMES = """
	SELECT tg.team_id, t.owner, count(*) AS games,
	       count(*) FILTER (WHERE tg.result = 'W') AS wins,
	       count(*) FILTER (WHERE tg.result = 'L') AS losses,
	       count(*) FILTER (WHERE tg.result = 'T') AS draws,
	       sum(tg.score) AS points_for, sum(tg.opp_score) AS points_against
	FROM team_games tg JOIN teams t ON t.team_id = tg.team_id
	WHERE tg.season = $1 AND NOT tg.is_playoffs
	GROUP BY tg.team_id, t.owner"""


class Untrusted(Exception):
	"""Something about the season that the script won't build SQL on."""


def build_rows(games, reg_weeks, team_ids):
	"""{team_id: row} from the per-team game totals. Every mapped team must have played every
	regular-season week, and exactly one team must have the top points_for."""
	got = {g["team_id"] for g in games}
	if got != set(team_ids):
		raise Untrusted(f"teams with games {sorted(got)} are not the season's teams {sorted(team_ids)}")
	short = sorted(g["owner"] for g in games if g["games"] != reg_weeks)
	if short:
		raise Untrusted(f"regular season not complete ({reg_weeks} games each): {', '.join(short)}")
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
	"""Teams whose W-L-T or PF/PA differ from ESPN's. espn: {team_id: (w, l, t, pf, pa)}."""
	out = []
	for team_id, r in sorted(rows.items(), key=lambda x: x[1]["owner"]):
		e = espn.get(team_id)
		ours = (r["wins"], r["losses"], r["draws"], r["points_for"], r["points_against"])
		if e is None or e[:3] != ours[:3] or abs(e[3] - ours[3]) > CENT / 2 or abs(e[4] - ours[4]) > CENT / 2:
			out.append(f"{r['owner']}: ours {ours[0]}-{ours[1]}-{ours[2]} {ours[3]}/{ours[4]}, ESPN "
			           + ("missing" if e is None else f"{e[0]}-{e[1]}-{e[2]} {e[3]}/{e[4]}"))
	return out


def changes(rows, stored):
	"""[(stored row, {column: (old, new)})] for stored rows whose regular-season columns differ."""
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
	if v is None:
		return "NULL"
	if isinstance(v, bool):
		return "true" if v else "false"
	if isinstance(v, Decimal):
		return str(v.quantize(CENT))
	return str(int(v))


def fix_sql(season, owners, fixes, undo=False):
	"""The data-fix script (or its rollback, undo=True) for changes(). owners: {team_id: owner}."""
	name = f"rollback_records_{season}.sql" if undo else f"records_{season}.sql"
	other = f"records_{season}.sql" if undo else f"rollback_records_{season}.sql"
	head = [
		f"-- {name}: {'undo of the fix to ' if undo else ''}records {season}, regular-season columns of {len(fixes)} rows",
		f"-- (wins, losses, draws, points_for, points_against, most_points). Generated {date.today()} by",
		"-- scripts/records_season.py from the season's regular-season games, which agreed with ESPN's mTeam.",
		"-- Run as postgres. It rehearses (ROLLBACK) unless -v commit=1 is given:",
		f"--   psql -h localhost -U postgres -d rockwood -X -f scripts\\{name}",
		f"--   psql -h localhost -U postgres -d rockwood -X -v commit=1 -f scripts\\{name}",
	]
	if not undo:
		head.append(f"-- Back up first: pg_dump -h localhost -U postgres -d rockwood -t records -Fc "
		            f"-f backups\\records_{season}_{date.today():%Y%m%d}.dump")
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
			f"\t   AND {' AND '.join(f'{c} IS NOT DISTINCT FROM {literal(before[c])}' for c in COLUMNS)};\n"
			f"\tIF NOT FOUND THEN RAISE EXCEPTION 'records id {s['id']} ({season}, team {s['team_id']}) "
			f"is not as expected'; END IF;")
	return "\n".join(head + [
		"\\set ON_ERROR_STOP on",
		"BEGIN;",
		"DO $$",
		"BEGIN",
		*body,
		"END $$;",
		"\\if :{?commit}",
		"COMMIT;",
		"\\echo 'Committed.'",
		"\\else",
		"ROLLBACK;",
		"\\echo 'Rehearsal: rolled back. Run again with -v commit=1 to apply.'",
		"\\endif",
		""])


def fetch_espn(season, team_map):
	"""{team_id: (w, l, t, pf, pa)} from ESPN's mTeam record.overall (the regular season)."""
	r = fetch_archived(espn_session(), BASE_URL.format(year=season), season, ["mTeam"], timeout=60)
	r.raise_for_status()
	out = {}
	for t in r.json().get("teams") or []:
		if t.get("id") not in team_map:
			raise Untrusted(f"ESPN team {t.get('id')} is not in espn_team_map for {season}")
		o = t["record"]["overall"]
		out[team_map[t["id"]]] = (int(o["wins"]), int(o["losses"]), int(o["ties"]),
		                          Decimal(str(o["pointsFor"])), Decimal(str(o["pointsAgainst"])))
	return out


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
			stored = [dict(r) for r in await conn.fetch(
				f"SELECT id, team_id, {', '.join(COLUMNS)} FROM records WHERE season = $1", season)]
	finally:
		await conn.close()
	return team_map, reg_weeks, games, open_games, stored


def report(rows, fixes, stored):
	changed = {s["team_id"]: diff for s, diff in fixes}
	print(f"  {'owner':10} {'W-L-T':8} {'PF':>8} {'PA':>8}  MP  stored")
	for team_id, r in sorted(rows.items(), key=lambda x: (-x[1]["wins"], -x[1]["points_for"])):
		status = "-" if not stored else ("differs: " + ", ".join(changed[team_id]) if team_id in changed else "same")
		record = f"{r['wins']}-{r['losses']}-{r['draws']}"
		print(f"  {r['owner']:10} {record:8} {r['points_for']:>8} "
		      f"{r['points_against']:>8}  {'*' if r['most_points'] else ' '}   {status}")


def main():
	ap = argparse.ArgumentParser(description="Check a season's records rows (regular-season columns) "
	                                         "and write the SQL to fix them.")
	ap.add_argument("--season", type=int, required=True)
	ap.add_argument("--sql", action="store_true", help="write scripts\\records_<season>.sql and its rollback")
	args = ap.parse_args()
	season = args.season

	team_map, reg_weeks, games, open_games, stored = asyncio.run(load(season))
	try:
		if not team_map:
			raise Untrusted(f"no espn_team_map rows for {season}")
		if open_games:
			raise Untrusted(f"{open_games} regular-season games have no winner and unequal scores")
		rows = build_rows(games, reg_weeks, team_map.values())
		if season >= FIRST_ESPN_SEASON:
			bad = espn_mismatches(rows, fetch_espn(season, team_map))
			if bad:
				raise Untrusted("ESPN's record differs:\n    " + "\n    ".join(bad))
			espn_note = "agrees with ESPN's mTeam"
		else:
			espn_note = "not checked against ESPN (before 2018)"
		fixes = changes(rows, stored) if stored else []
	except Untrusted as e:
		sys.exit(f"ERROR: {season}: {e}")

	print(f"=== records {season}: {len(rows)} teams, {reg_weeks} regular-season weeks, {espn_note} ===")
	report(rows, fixes, stored)
	if not stored:
		print(f"\n{season} has no records rows yet. Inserting them is not built: a row needs final_standing "
		      "(NOT NULL), championship and sacko from the playoffs, and the rows mark the season finished "
		      "across the site.")
		sys.exit(2)
	if not fixes:
		print(f"\nThe stored {season} rows already match. Nothing to write.")
		return
	print(f"\n{len(fixes)} of {len(stored)} stored rows differ.")
	if not args.sql:
		print("Run again with --sql to write the fix and its rollback.")
		return
	owners = {t: r["owner"] for t, r in rows.items()}
	for undo in (False, True):
		path = os.path.join(ROOT, "scripts", f"{'rollback_' if undo else ''}records_{season}.sql")
		if os.path.exists(path):
			sys.exit(f"ERROR: {path} already exists; move it aside first")
		with open(path, "w", encoding="utf-8", newline="\n") as f:
			f.write(fix_sql(season, owners, fixes, undo))
		print(f"Wrote {path}")
	print("Rehearse it, back up records, apply with -v commit=1, then run "
	      "venv\\Scripts\\python.exe -B -m unittest tests.test_records_audit -v")


if __name__ == "__main__":
	main()
