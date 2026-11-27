#!/usr/bin/env python
"""
playoff_status_import.py - ESPN's playoff picture for a season: each team's seed, clinch status and
simulated playoff odds (playoff_status, one row per team per completed regular-season week) and the
playoff format (playoff_settings). One ESPN call, views mTeam + mStandings + mSettings, archived to
espn_raw/ like every other fetch.

	playoffSeed        mTeam: ESPN's seeding rule and tiebreaks, 1 = top
	playoffClinchType  mStandings: UNKNOWN, PLAYOFFS, PLAYOFFS_BYE, ELIMINATED (others are possible;
	                   stored as sent, and named in a warning)
	playoffPct         mStandings currentSimulationResults: ESPN's simulated playoff odds, 0-1
	                   (a season fetched after it ended has no clinch type or odds: both stored NULL)
	through_week       games every team has played (ESPN's W+L+T), so the week the picture is after.
	                   A run replaces that week's rows only; earlier weeks stay as history.

	venv\\Scripts\\python.exe playoff_status_import.py --season 2026 --dry-run

Needs the season's espn_team_map (espn_import.py writes it). Output ends with "=== SUMMARY ===" (JSON)
and a WARNINGS block; weekly_maintenance.py reads both. Exit 1 on anything it can't trust.
"""

import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from decimal import Decimal

import asyncpg
from dotenv import load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(HERE, ".env"))

from espn_import import BASE_URL, espn_session  # noqa: E402
from espn_raw import fetch_archived  # noqa: E402

VIEWS = ["mTeam", "mStandings", "mSettings"]
KNOWN_CLINCH = {"UNKNOWN", "PLAYOFFS", "PLAYOFFS_BYE", "ELIMINATED"}


def parse(data, season_map, warnings):
	"""(rows, settings) from one ESPN response. rows: [(team_id, seed, clinch, pct, games played)]."""
	teams = data.get("teams") or []
	if not teams:
		sys.exit("ERROR: ESPN returned no teams")
	sched = (data.get("settings") or {}).get("scheduleSettings") or {}
	try:
		settings = {"playoff_teams": int(sched["playoffTeamCount"]), "reg_season_weeks": int(sched["matchupPeriodCount"]),
		            "reseed": bool(sched["playoffReseed"])}
	except (KeyError, TypeError, ValueError):
		sys.exit("ERROR: no playoff settings in the response (mSettings)")
	rows = []
	for t in teams:
		if t.get("id") not in season_map:
			sys.exit(f"ERROR: ESPN team {t.get('id')} is not in espn_team_map for this season (run espn_import.py first)")
		try:
			rec = t["record"]["overall"]
			played = int(rec["wins"]) + int(rec["losses"]) + int(rec["ties"])
			seed = int(t["playoffSeed"])
		except (KeyError, TypeError, ValueError):
			sys.exit(f"ERROR: ESPN team {t.get('id')} lacks a record or playoffSeed")
		# A season fetched after it ended has neither (ESPN keeps only the final seeds): stored as NULL
		clinch = t.get("playoffClinchType")
		sim = t.get("currentSimulationResults")
		try:
			pct = None if sim is None else Decimal(str(sim["playoffPct"])).quantize(Decimal("0.00001"))
		except (KeyError, TypeError, ValueError, ArithmeticError):
			sys.exit(f"ERROR: ESPN team {t['id']}: unreadable playoffPct")
		if (clinch is None) != (pct is None):
			sys.exit(f"ERROR: ESPN team {t['id']} has only one of playoffClinchType and playoffPct")
		if clinch is not None and clinch not in KNOWN_CLINCH:
			warnings.append(f"ESPN team {t['id']}: clinch type {clinch!r} not seen before (stored as sent)")
		rows.append((season_map[t["id"]], seed, clinch, pct, played))
	return rows, settings


async def run(seasons, dry_run):
	conn = await asyncpg.connect(os.getenv("DATABASE_URL"), ssl=False)
	sess = espn_session()
	summary, warnings = {"seasons": {}}, []
	mode = "DRY RUN (no DB writes)" if dry_run else "LIVE"
	print(f"=== Playoff status import, seasons {', '.join(map(str, seasons))}, {mode} ===")
	try:
		for season in seasons:
			season_map = {r["espn_team_id"]: r["team_id"] for r in await conn.fetch(
				"SELECT espn_team_id, team_id FROM espn_team_map WHERE season = $1", season)}
			r = fetch_archived(sess, BASE_URL.format(year=season), season, VIEWS, timeout=60)
			r.raise_for_status()
			rows, settings = parse(r.json(), season_map, warnings)

			played = sorted({p for *_, p in rows})
			if len(played) != 1:
				sys.exit(f"ERROR: {season}: teams have played different numbers of games {played}")
			week = played[0]
			if week > settings["reg_season_weeks"]:
				sys.exit(f"ERROR: {season}: {week} games played, more than {settings['reg_season_weeks']} regular-season weeks")
			stored = await conn.fetchrow("""
				SELECT max(through_week) AS latest, count(*) FILTER (WHERE through_week = $2) AS this_week
				FROM playoff_status WHERE season = $1""", season, week)
			report = {
				"teams": len(rows), "mapped_teams": len(season_map), "through_week": week,
				"seeds": sorted(s for _, s, *_ in rows), "clinch": dict(Counter(c for _, _, c, *_ in rows)),
				"settings": settings, "stored_latest_week": stored["latest"], "replace": stored["this_week"],
			}
			summary["seasons"][str(season)] = report
			print(f"[{season}] through week {week}: {len(rows)} teams | clinch {report['clinch']} | "
			      f"settings {settings} | replaces {stored['this_week']} stored rows")
			for team_id, seed, clinch, pct, _ in sorted(rows, key=lambda x: x[1]):
				print(f"  seed {seed:2} team {team_id:3} {clinch or '-':13} {'-' if pct is None else f'{float(pct):.3f}'}")
			if dry_run:
				continue
			async with conn.transaction():
				await conn.execute("DELETE FROM playoff_status WHERE season = $1 AND through_week = $2", season, week)
				await conn.executemany("""
					INSERT INTO playoff_status (season, through_week, team_id, playoff_seed, clinch, playoff_pct)
					VALUES ($1, $2, $3, $4, $5, $6)""",
					[(season, week, team_id, seed, clinch, pct) for team_id, seed, clinch, pct, _ in rows])
				await conn.execute("""
					INSERT INTO playoff_settings (season, playoff_teams, reg_season_weeks, reseed)
					VALUES ($1, $2, $3, $4)
					ON CONFLICT (season) DO UPDATE SET playoff_teams = EXCLUDED.playoff_teams,
						reg_season_weeks = EXCLUDED.reg_season_weeks, reseed = EXCLUDED.reseed, updated_at = now()""",
					season, settings["playoff_teams"], settings["reg_season_weeks"], settings["reseed"])
	finally:
		await conn.close()

	print("\n=== SUMMARY ===")
	print(json.dumps(summary, indent=2))
	print(f"\n=== WARNINGS ({len(warnings)}) ===" if warnings else "\nNo warnings.")
	for w in warnings:
		print("  - " + w)
	print()
	if dry_run:
		print("\n(DRY RUN: nothing was written to the database.)")


def main():
	ap = argparse.ArgumentParser(description="Import ESPN's playoff picture (seeds, clinches, odds) into Rockwood.")
	ap.add_argument("--season", type=int, action="append", required=True, help="season year; repeat for several")
	ap.add_argument("--dry-run", action="store_true", help="fetch and report without writing")
	args = ap.parse_args()
	asyncio.run(run(sorted(args.season), args.dry_run))


if __name__ == "__main__":
	main()
