#!/usr/bin/env python
r"""
league_recap.py - a short recap of one week of league games, for the league's Discord channel.

	venv\Scripts\python.exe scripts\league_recap.py [--season S] [--week W]        print it, post nothing
	venv\Scripts\python.exe scripts\league_recap.py --post [--season S] [--week W]  post it now
	venv\Scripts\python.exe scripts\league_recap.py --auto [--season S] [--new-week] [--dry-run]

Without --week: the season's newest stored week. Without --season: the current one (from August on).

The recap is the week's results, winner first and the highest winning score first. In the playoffs the
winners bracket comes first, under its round name (Play-in, Quarterfinals, Semifinals, Final, from
app/playoffs.py as on the site's Playoffs tab) and with seeds, then the consolation games, then the toilet
bowl, and the final's winner is named champion. Then six highlights by the Awards tab's rules, none of which
counts the toilet bowl: high and low score, then closest game, biggest blowout, heartbreaker (the highest
losing score) and ugly win (the lowest winning score), which leave out ties too; a blowout needs both teams
to have scored and an ugly win a loser who scored. A week with one game besides the toilet bowl (the
play-in) has no highlights. From the last regular-season week on, next week's playoff games once they are
set. Last, a link to the season's page. A score that includes a league score adjustment has an asterisk,
as on the site.

--auto is weekly_maintenance.py's recap step, run in season after a scores step that didn't fail. It posts
each stored week newer than the last one posted (league_recap.state, gitignored; at most the newest
MAX_CATCH_UP, oldest first) and records each one as it goes. With no state file yet it posts only a week
this maintenance run imported (--new-week); otherwise it records the newest week without posting it, so a
webhook added in the middle of a week doesn't post that week days late. --dry-run shows what --auto would
post, without posting or recording anything. --post by hand records the week too, if it is newer.

LEAGUE_WEBHOOK_URL (.env): a Discord webhook for the league's channel. Nothing is posted without it. The
URL is a secret: it is never printed, and a failed post shows only the HTTP status or the error's type.
Mentions are switched off, so nothing in a recap can ping anyone.

Exit: 0 printed or posted (with --dry-run: something would be posted); 2 nothing to post (no webhook,
nothing new, or the state file was just started); 1 an error. A week whose post failed isn't recorded, so
the next run tries it again.
"""

import argparse
import asyncio
import json
import os
import re
import sys
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal

import asyncpg
import requests
from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
load_dotenv(os.path.join(ROOT, ".env"))

from app.playoffs import build_bracket  # noqa: E402

SITE = "https://theleague.letsfriggen.party"
STATE = os.path.join(ROOT, "league_recap.state")
REG_SEASON_WEEKS = 13          # for a season with no playoff_settings row (as espn_import.py)
MAX_CATCH_UP = 2               # weeks one --auto run may post: one missed run's worth
DISCORD_LIMIT = 2000           # characters in one message
DISCORD_HOOK = re.compile(r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+/?(?:\?[\w=&-]*)?")
BRACKET, CONSOLATION, TOILET = "WINNERS_BRACKET", "WINNERS_CONSOLATION_LADDER", "LOSERS_CONSOLATION_LADDER"
MARKDOWN = re.compile(r"([\\*_~`|>#<\[\]()])")

WEEKS = "SELECT DISTINCT week FROM matchups WHERE season = $1 ORDER BY week"
GAMES = """
	SELECT playoff_tier, is_playoffs, winner_team_id,
	       home_team_id, home_score, home_adjustment, away_team_id, away_score, away_adjustment
	FROM matchups
	WHERE season = $1 AND week = $2 AND away_team_id IS NOT NULL
	ORDER BY id"""
SEEDS = """
	SELECT team_id, through_week FROM playoff_status
	WHERE season = $1 AND through_week = (SELECT max(through_week) FROM playoff_status WHERE season = $1)
	ORDER BY playoff_seed"""
# As the site's bracket endpoint (app/routers/seasons.py), but only up to the week being recapped
BRACKET_GAMES = """
	SELECT week, home_team_id, away_team_id, home_score, away_score, winner_team_id
	FROM matchups
	WHERE season = $1 AND week <= $2 AND playoff_tier = 'WINNERS_BRACKET' AND winner_team_id IS NOT NULL
	ORDER BY week, id"""


class Problem(Exception):
	"""Stops the run (exit 1). Its text never holds the webhook URL."""


# --------------------------------------------------------------------------- #
# the recap's text (pure: no database, network or files)
# --------------------------------------------------------------------------- #
def pts(x):
	"""A score as the site shows it: one decimal, or two when the second isn't 0."""
	s = f"{Decimal(str(x)):.2f}"
	return s[:-1] if s.endswith("0") else s


def ordinal(n):
	return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def esc(text):
	"""Escape Discord markdown in a name, so it shows as typed."""
	return MARKDOWN.sub(r"\\\1", text)


def game(row, owners):
	"""A stored game as {tier, playoffs, tie, win, lose}; win and lose are sides {team, owner, score, adj}.
	A game with no winner is a tie (only decided games are stored); a tiebreak winner stays the winner."""
	side = lambda t, s, a: {"team": t, "owner": owners.get(t, f"team {t}"), "score": Decimal(str(s)), "adj": a or 0}
	home = side(row["home_team_id"], row["home_score"], row["home_adjustment"])
	away = side(row["away_team_id"], row["away_score"], row["away_adjustment"])
	winner = row["winner_team_id"]
	if winner == away["team"] or (winner is None and away["score"] > home["score"]):
		home, away = away, home
	return {"tier": row["playoff_tier"], "playoffs": bool(row["is_playoffs"]), "tie": winner is None,
	        "win": home, "lose": away}


def score(side):
	return pts(side["score"]) + ("\\*" if side["adj"] else "")


def margin(g):
	return g["win"]["score"] - g["lose"]["score"]


def names(sides):
	return " and ".join(esc(s["owner"]) for s in sides)


def highlights(games):
	"""[(label, text)]: the Awards tab's six single-game awards, for one week, none of them counting the
	toilet bowl; a score's place ("the week's 3rd-best score") is among those games too. The first in owner
	order wins a tie for any of them, except high and low score, which name everyone on that score. They
	need at least two games to pick from (a play-in week has one, which would be every award at once), and
	the blowout is never the closest game too."""
	games = sorted((g for g in games if g["tier"] != TOILET), key=lambda g: (g["win"]["owner"], g["lose"]["owner"]))
	if len(games) < 2:
		return []
	sides = sorted((s for g in games for s in (g["win"], g["lose"])), key=lambda s: s["owner"])
	place = lambda s: 1 + sum(1 for o in sides if o["score"] > s["score"])
	best = lambda s: "best score" if place(s) == 1 else f"{ordinal(place(s))}-best score"
	first = lambda cands, key: min(cands, key=key) if cands else None
	out = []
	for label, value in (("High score", max(s["score"] for s in sides)), ("Low score", min(s["score"] for s in sides))):
		on = [s for s in sides if s["score"] == value]
		out.append((label, f"{names(on)}, {pts(value)}" + ("\\*" if any(s["adj"] for s in on) else "")))
	decided = [g for g in games if not g["tie"]]
	if len(decided) < 2:
		return out
	closest = first([g for g in decided if margin(g) != 0], margin)
	blowout = first([g for g in decided if g["win"]["score"] > 0 and g["lose"]["score"] > 0 and margin(g) > 0
	                  and g is not closest],
	                lambda g: -margin(g))
	heart = first(decided, lambda g: -g["lose"]["score"])
	ugly = first([g for g in decided if g["lose"]["score"] > 0], lambda g: g["win"]["score"])
	beat = lambda g: f"{esc(g['win']['owner'])} beat {esc(g['lose']['owner'])} by {pts(margin(g))}"
	if closest:
		out.append(("Closest game", beat(closest)))
	if blowout:
		out.append(("Biggest blowout", beat(blowout)))
	if heart:
		out.append(("Heartbreaker", f"{esc(heart['lose']['owner'])} lost with {score(heart['lose'])}, "
		                            f"the week's {best(heart['lose'])}"))
	if ugly:
		out.append(("Ugly win", f"{esc(ugly['win']['owner'])} won with {score(ugly['win'])}, "
		                        f"the week's {best(ugly['win'])}"))
	return out


def result_line(g, seed_of):
	"""'**#1 ryan j 130.2** – 99.0 #9 jake d': the winner (bold) first; seeds when seed_of has them."""
	tag = lambda s: f"#{seed_of[s['team']]} " if s["team"] in seed_of else ""
	w, l = g["win"], g["lose"]
	left, right = f"{tag(w)}{esc(w['owner'])} {score(w)}", f"{score(l)} {tag(l)}{esc(l['owner'])}"
	if g["tie"]:
		return f"{left} – {right} (tie)"
	return f"**{left}** – {right}" + (" (won on the tiebreak)" if w["score"] == l["score"] else "")


def sections(games, seed_of, round_name):
	"""[(title or None, [result lines])]: one untitled list in the regular season; in the playoffs the
	winners bracket (seeded), the consolation games, then the toilet bowl."""
	games = sorted(games, key=lambda g: (-g["win"]["score"], g["win"]["owner"]))
	if not any(g["playoffs"] for g in games):
		return [(None, [result_line(g, {}) for g in games])]
	out = []
	for tier, title in ((BRACKET, round_name), (CONSOLATION, "Consolation"), (TOILET, "Toilet bowl")):
		lines = [result_line(g, seed_of if tier == BRACKET else {}) for g in games if g["tier"] == tier]
		if lines:
			out.append((title, lines))
	other = [result_line(g, {}) for g in games if g["tier"] not in (BRACKET, CONSOLATION, TOILET)]
	if other:
		out.append(("Other games", other))
	return out


def next_round(rounds, week, owners):
	"""'**Next week, Semifinals:** #1 ryan j v #4 ben m · …', once every game of the next round is set."""
	r = next((r for r in rounds if r["week"] == week + 1), None)
	if r is None:
		return None
	pairs = [c["slots"] for c in r["games"] if len(c["slots"]) == 2]
	byes = sorted(c["slots"][0]["seed"] for c in r["games"] if len(c["slots"]) == 1 and "seed" in c["slots"][0])
	if not pairs or any("team_id" not in s for p in pairs for s in p):
		return None
	team = lambda s: f"#{s['seed']} {esc(owners.get(s['team_id'], 'team ' + str(s['team_id'])))}"
	pairs = sorted((sorted(p, key=lambda s: s["seed"]) for p in pairs), key=lambda p: p[0]["seed"])
	text = " · ".join(f"{team(a)} v {team(b)}" for a, b in pairs)
	if len(byes) == 1:
		text += f" (#{byes[0]} has a bye)"
	elif byes and byes == list(range(byes[0], byes[0] + len(byes))):
		text += f" (#{byes[0]}–#{byes[-1]} have byes)"
	elif byes:
		text += " (byes: " + ", ".join(f"#{b}" for b in byes) + ")"
	return f"**Next week, {r['name']}:** {text}"


def recap(season, week, data):
	"""The recap of one week, as posted. data: read_week()'s dict."""
	owners, reg, n = data["owners"], data["reg_weeks"], data["playoff_teams"]
	games = [game(r, owners) for r in data["games"]]
	if not games:
		raise Problem(f"no {season} week {week} games stored")
	if not any(g["playoffs"] for g in games) and data["teams"] and 2 * len(games) != data["teams"]:
		raise Problem(f"{season} week {week} has {len(games)} of {data['teams'] // 2} games stored")
	seed_of, rounds = {}, []
	if (week >= reg and n and len(data["seeds"]) >= n
	        and data["seeds_through"] is not None and data["seeds_through"] >= reg):
		seed_of = {t: i + 1 for i, t in enumerate(data["seeds"][:n])}
		rounds = build_bracket(data["seeds"], n, reg + 1, data["played"])
	this = next((r for r in rounds if r["week"] == week), None)
	playoffs = any(g["playoffs"] for g in games)
	round_name = this["name"] if this else "Playoffs"

	lines = [f"**Rockwood · {season} Week {week}" + (f" · {round_name}" if playoffs else "") + "**"]
	if this and this["name"] == "Final":
		final = [g for g in games if g["tier"] == BRACKET and not g["tie"]]
		if len(final) == 1:
			lines.append(f"**{esc(final[0]['win']['owner'])} is the {season} champion.**")
	for title, results in sections(games, seed_of, round_name):
		lines.append("")
		if title:
			lines.append(f"__{title}__")
		lines += results
	best = highlights(games)
	if best:
		lines.append("")
		lines += [f"**{label}:** {text}" for label, text in best]
	if any(s["adj"] for g in games for s in (g["win"], g["lose"])):
		lines.append("\\* includes a league score adjustment")
	nxt = next_round(rounds, week, owners) if rounds else None
	if nxt:
		lines += ["", nxt]
	lines.append(f"<{SITE}/seasons/{season}>")
	text = "\n".join(lines)
	if len(text) > DISCORD_LIMIT:
		raise Problem(f"the {season} week {week} recap is {len(text)} characters, over Discord's {DISCORD_LIMIT}")
	return text


def due(state, season, weeks, new_week):
	"""(weeks to post, oldest first; a week to record without posting it, or None). state: the last
	(season, week) recorded, or None. weeks: the season's stored weeks, ascending."""
	if not weeks:
		return [], None
	if state is None:
		return ([weeks[-1]], None) if new_week else ([], weeks[-1])
	return [w for w in weeks if (season, w) > state][-MAX_CATCH_UP:], None


# --------------------------------------------------------------------------- #
# database, webhook and state file
# --------------------------------------------------------------------------- #
async def read_week(conn, season, week):
	settings = await conn.fetchrow("SELECT playoff_teams, reg_season_weeks FROM playoff_settings WHERE season = $1",
	                               season)
	seeds = await conn.fetch(SEEDS, season)
	played = defaultdict(list)
	for g in await conn.fetch(BRACKET_GAMES, season, week):
		played[g["week"]].append((g["home_team_id"], g["away_team_id"], g["home_score"], g["away_score"],
		                          g["winner_team_id"]))
	return {
		"games": [dict(r) for r in await conn.fetch(GAMES, season, week)],
		"owners": {r["team_id"]: r["owner"] for r in await conn.fetch("SELECT team_id, owner FROM teams")},
		"teams": await conn.fetchval("SELECT count(*) FROM espn_team_map WHERE season = $1", season),
		"reg_weeks": settings["reg_season_weeks"] if settings else REG_SEASON_WEEKS,
		"playoff_teams": settings["playoff_teams"] if settings else None,
		"seeds": [r["team_id"] for r in seeds],
		"seeds_through": seeds[0]["through_week"] if seeds else None,
		"played": dict(played),
	}


async def stored_weeks(conn, season):
	return [r["week"] for r in await conn.fetch(WEEKS, season)]


def read_db(fn, *args):
	"""fn(conn, *args) in a read-only transaction, as API_DATABASE_URL's role (rockwood_api)."""
	url = os.getenv("API_DATABASE_URL")
	if not url:
		raise Problem("API_DATABASE_URL is not set in .env")

	async def go():
		conn = await asyncpg.connect(url, ssl=False)
		try:
			async with conn.transaction(readonly=True):
				return await fn(conn, *args)
		finally:
			await conn.close()
	return asyncio.run(go())


def webhook():
	"""LEAGUE_WEBHOOK_URL, or None when it isn't set."""
	url = (os.getenv("LEAGUE_WEBHOOK_URL") or "").strip()
	if url and not DISCORD_HOOK.fullmatch(url):
		raise Problem("LEAGUE_WEBHOOK_URL is not a Discord webhook URL (https://discord.com/api/webhooks/...)")
	return url or None


def post(url, text):
	"""Post one message. None if it went through, else what went wrong: an HTTP status or the error's type.
	Never the exception's text, which can hold the URL."""
	try:
		r = requests.post(url, params={"wait": "true"}, timeout=15,
		                  json={"content": text, "allowed_mentions": {"parse": []}})
	except requests.RequestException as e:
		return type(e).__name__
	return None if r.ok else f"HTTP {r.status_code}"


def read_state(path=None):
	"""(season, week) last recorded, or None if there is no state file yet."""
	path = path or STATE
	name = os.path.basename(path)
	try:
		with open(path, encoding="utf-8") as f:
			s = json.load(f)
		return int(s["season"]), int(s["week"])
	except FileNotFoundError:
		return None
	except (OSError, ValueError, TypeError, KeyError) as e:
		raise Problem(f"can't read {name} ({type(e).__name__}): fix it, or delete it to start over")


def write_state(season, week, how, path=None):
	"""Record (season, week) as posted, or as where --auto started ("started")."""
	path = path or STATE
	tmp = path + ".tmp"
	with open(tmp, "w", encoding="utf-8") as f:
		json.dump({"season": season, "week": week, how: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}, f)
		f.write("\n")
	os.replace(tmp, path)


# --------------------------------------------------------------------------- #
def auto(season, new_week, dry_run, state_path=None):
	state_path = state_path or STATE
	url = webhook()
	if url is None and not dry_run:
		print("LEAGUE_WEBHOOK_URL not set; nothing posted")
		return 2
	would = "would " if dry_run else ""
	state = read_state(state_path)
	weeks = read_db(stored_weeks, season)
	to_post, start = due(state, season, weeks, new_week)
	if start is not None:
		if not dry_run:
			write_state(season, start, "started", state_path)
		print(f"{would}start at {season} week {start} without posting it; recaps begin with the next week imported")
		return 2
	if not to_post:
		print(f"nothing new: {state[0]} week {state[1]} is the last posted" if state else f"no {season} games stored yet")
		return 2
	done = []
	for week in to_post:
		text = recap(season, week, read_db(read_week, season, week))
		print(text + "\n")
		if not dry_run:
			err = post(url, text)
			if err:
				print(f"ERROR: posting {season} week {week} failed ({err}); not recorded, so the next run tries again"
				      + (f" (posted: week {', '.join(map(str, done))})" if done else ""))
				return 1
			write_state(season, week, "posted", state_path)
		done.append(week)
	print(f"{would}post{'' if dry_run else 'ed'} {season} week{'s' if len(done) > 1 else ''} {', '.join(map(str, done))}")
	return 0


def by_hand(season, week, send, state_path=None):
	state_path = state_path or STATE
	weeks = read_db(stored_weeks, season)
	week = week or (weeks[-1] if weeks else None)
	if week not in weeks:
		raise Problem(f"no {season} games stored" + (f" for week {week}" if week else ""))
	text = recap(season, week, read_db(read_week, season, week))
	print(text)
	if send:
		url = webhook()
		if url is None:
			raise Problem("LEAGUE_WEBHOOK_URL is not set in .env")
		err = post(url, text)
		if err:
			raise Problem(f"posting {season} week {week} failed ({err})")
		state = read_state(state_path)
		if state is None or (season, week) > state:
			write_state(season, week, "posted", state_path)
		print(f"\nposted {season} week {week}")
	return 0


def main(argv=None):
	ap = argparse.ArgumentParser(description="A week's recap for the league's Discord channel: print it, post "
	                                         "it, or (--auto) post each new week once.")
	ap.add_argument("--season", type=int, help="default: the current season")
	ap.add_argument("--week", type=int, help="default: the season's newest stored week (not with --auto)")
	mode = ap.add_mutually_exclusive_group()
	mode.add_argument("--post", action="store_true", help="post it to LEAGUE_WEBHOOK_URL now")
	mode.add_argument("--auto", action="store_true", help="weekly_maintenance.py's step: post each new week once")
	ap.add_argument("--new-week", action="store_true", help="with --auto: this maintenance run imported a new week")
	ap.add_argument("--dry-run", action="store_true", help="with --auto: show what it would post; post and record nothing")
	args = ap.parse_args(argv)
	if not args.auto and (args.new_week or args.dry_run):
		ap.error("--new-week and --dry-run go with --auto")
	if args.auto and args.week:
		ap.error("--auto picks its own weeks; leave out --week")
	if hasattr(sys.stdout, "reconfigure"):
		sys.stdout.reconfigure(errors="replace")
	today = date.today()
	season = args.season or (today.year if today.month >= 8 else today.year - 1)    # as weekly_maintenance.py
	try:
		if args.auto:
			return auto(season, args.new_week, args.dry_run)
		return by_hand(season, args.week, args.post)
	except Problem as e:
		print(f"ERROR: {e}")
		return 1


if __name__ == "__main__":
	sys.exit(main())
