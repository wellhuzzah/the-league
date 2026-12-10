r"""
API smoke test: every GET route in the app, called with realistic parameters, must return 200 and
the top-level shape recorded in SHAPES (a list's length floor and its first item's keys, or a
dict's keys). A GET route with no case here fails the test, so new routes get covered. Every object
anywhere in a response that has a player_name must also have an espn_player_id (Tower and a
player's own card excepted), because the site links players by id.

Unlike test_guardrails.py this needs the database: it starts uvicorn from this working tree on a
spare loopback port (so it tests the code on disk, not the running service), which reads .env and
connects as rockwood_api, exactly as production does. It never calls POST /tower/score; its only write
is GET /tower/daily storing today's round in tower_daily when no request has yet (as production would).

	venv\Scripts\python.exe -B -m unittest tests.test_api_smoke -v

An API_DATABASE_URL in the environment wins over .env's, for the server and this test alike (as
load_dotenv leaves a set variable alone): scripts/restore_drill.py points it at a restored copy.
Skipped when neither has one. When an endpoint's response shape changes on purpose, update its
SHAPES entry in the same change.
"""

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from dotenv import dotenv_values  # noqa: E402

API_URL = os.environ.get("API_DATABASE_URL") or dotenv_values(os.path.join(ROOT, ".env")).get("API_DATABASE_URL")

# (route template, URL to call). Years: 2025 is the last complete season, 2026 is in progress,
# 2012 predates box scores (2018+). Team 1 and 2, week 5, Josh Allen and WR have data everywhere;
# teams 1 and 2 played in 2021 week 1; 3918298 is Josh Allen's ESPN id, -16033 the Ravens D/ST's
# (D/ST ids are negative) and 12549 Brandon Pettigrew's (drafted, never in a box score).
CASES = [
	("/", "/"),
	("/seasons/", "/seasons/"),
	("/seasons/{year}", "/seasons/2025"),
	("/seasons/{year}", "/seasons/2026"),
	("/seasons/{year}", "/seasons/2012"),
	("/seasons/{year}/bracket", "/seasons/2026/bracket"),
	("/seasons/{year}/bracket", "/seasons/2025/bracket"),
	("/seasons/{year}/bracket", "/seasons/2012/bracket"),
	("/seasons/{year}/awards", "/seasons/2025/awards"),
	("/seasons/{year}/awards", "/seasons/2026/awards"),
	("/seasons/{year}/awards", "/seasons/2012/awards"),
	("/records/summary", "/records/summary"),
	("/records/luck", "/records/luck"),
	("/draft/", "/draft/"),
	("/draft/value/history", "/draft/value/history"),
	("/draft/{year}", "/draft/2025"),
	("/draft/{year}", "/draft/2012"),
	("/matchups/h2h/{team_id_a}/{team_id_b}", "/matchups/h2h/1/2"),
	("/matchups/random-h2h", "/matchups/random-h2h"),
	("/teams/", "/teams/"),
	("/teams/{team_id}", "/teams/1"),
	("/boxscores/week/{season}/{week}", "/boxscores/week/2025/5"),
	("/boxscores/week/{season}/{week}", "/boxscores/week/2025/5?include_bench=true"),
	("/boxscores/week/{season}/{week}", "/boxscores/week/2021/1?team_id=1&team_id=2"),
	("/boxscores/random-player", "/boxscores/random-player"),
	("/boxscores/position/{position:path}/summary", "/boxscores/position/WR/summary"),
	("/boxscores/position/{position:path}/summary", "/boxscores/position/D%2FST/summary"),
	("/players/search", "/players/search?q=Josh%20Allen"),
	("/players/search", "/players/search?q=Ja%27Marr"),
	("/players/search", "/players/search?q=McCaffery"),
	("/players/{espn_player_id}", "/players/3918298"),
	("/players/{espn_player_id}", "/players/-16033"),
	("/players/{espn_player_id}", "/players/12549"),
	("/tower/round", "/tower/round"),
	("/tower/daily", "/tower/daily"),
	("/tower/leaderboard", "/tower/leaderboard"),
	("/transactions/seasons", "/transactions/seasons"),
	("/transactions/season/{year}/week/{week}", "/transactions/season/2025/week/5"),
	("/transactions/team/{team_id}/season/{year}", "/transactions/team/1/season/2025"),
	("/transactions/team/{team_id}", "/transactions/team/1"),
	("/transactions/records/biggest-bids", "/transactions/records/biggest-bids"),
	("/transactions/records/biggest-losing-bids", "/transactions/records/biggest-losing-bids"),
	("/transactions/records/biggest-overpays", "/transactions/records/biggest-overpays"),
	("/transactions/records/bargains", "/transactions/records/bargains"),
	("/transactions/records/bargains", "/transactions/records/bargains?paid=false&season=2025"),
	("/transactions/records/most-contested", "/transactions/records/most-contested"),
]

# URL -> ("list", first item's keys, minimum length) or ("dict", keys). The minimum is the
# default limit for endpoints that take one (so a changed default fails), else 1.
SHAPES = {
	'/': ("dict", ['message', 'status']),
	'/seasons/': ("list", ['champion', 'highest_pf', 'in_progress', 'sacko', 'season', 'teams'], 1),
	'/seasons/2025': ("dict", ['luck', 'season', 'standings', 'top_scorer', 'weekly_scores']),
	'/seasons/2026': ("dict", ['luck', 'season', 'standings', 'top_scorer', 'weekly_scores']),
	'/seasons/2012': ("dict", ['luck', 'season', 'standings', 'top_scorer', 'weekly_scores']),
	'/seasons/2026/bracket': ("dict", ['first_week', 'from_week', 'mode', 'playoff_teams', 'rounds', 'season', 'through_week']),
	'/seasons/2025/bracket': ("dict", ['first_week', 'from_week', 'mode', 'playoff_teams', 'rounds', 'season', 'through_week']),
	'/seasons/2012/bracket': ("dict", ['first_week', 'from_week', 'mode', 'playoff_teams', 'rounds', 'season', 'through_week']),
	'/seasons/2025/awards': ("dict", ['awards', 'has_box_scores', 'in_progress', 'season', 'through_week']),
	'/seasons/2026/awards': ("dict", ['awards', 'has_box_scores', 'in_progress', 'season', 'through_week']),
	'/seasons/2012/awards': ("dict", ['awards', 'has_box_scores', 'in_progress', 'season', 'through_week']),
	'/records/summary': ("dict", ['best_week', 'blowouts', 'closest', 'draft_tendencies', 'highest_losing', 'highest_season', 'loss_streaks', 'lowest_season', 'lowest_winning', 'standings', 'win_streaks', 'worst_week']),
	'/records/luck': ("list", ['actual_wins', 'bps', 'expected_wins', 'luck', 'owner', 'seasons'], 1),
	'/draft/': ("list", ['keeper_picks', 'rounds', 'season', 'total_picks'], 1),
	'/draft/value/history': ("dict", ['busts', 'steals']),
	'/draft/2025': ("dict", ['rounds', 'season', 'value']),
	'/draft/2012': ("dict", ['rounds', 'season', 'value']),
	'/matchups/h2h/1/2': ("dict", ['games', 'playoff_games', 'regular_season_games', 'team_a_id', 'team_a_wins', 'team_b_id', 'team_b_wins', 'ties', 'toilet_games', 'total_games']),
	'/matchups/random-h2h': ("dict", ['highlights', 'summary', 'team_a', 'team_b']),
	'/teams/': ("list", ['championships', 'first_season', 'last_season', 'most_points_seasons', 'owner', 'ppg', 'sackos', 'seasons_played', 'team_id', 'total_draws', 'total_losses', 'total_points_against', 'total_points_for', 'total_wins', 'win_pct'], 1),
	'/teams/1': ("dict", ['best_weeks', 'career', 'h2h', 'owner', 'position_totals', 'seasons', 'team_id']),
	'/boxscores/week/2025/5': ("dict", ['season', 'teams', 'week']),
	'/boxscores/week/2025/5?include_bench=true': ("dict", ['season', 'teams', 'week']),
	'/boxscores/week/2021/1?team_id=1&team_id=2': ("dict", ['season', 'teams', 'week']),
	'/boxscores/random-player': ("dict", ['appearances', 'avg_points', 'best_game', 'best_game_detail', 'draft', 'espn_player_id', 'nfl_team', 'nfl_team_name', 'player_name', 'position', 'seasons', 'top_owner', 'total_points', 'worst_game']),
	'/boxscores/position/WR/summary': ("dict", ['bottom_games', 'by_season', 'draft', 'draft_by_season', 'most_drafted', 'most_rostered', 'position', 'scoring', 'top_games']),
	'/boxscores/position/D%2FST/summary': ("dict", ['bottom_games', 'by_season', 'draft', 'draft_by_season', 'most_drafted', 'most_rostered', 'position', 'scoring', 'top_games']),
	'/players/search?q=Josh%20Allen': ("dict", ['fuzzy', 'players', 'query']),
	'/players/search?q=Ja%27Marr': ("dict", ['fuzzy', 'players', 'query']),
	'/players/search?q=McCaffery': ("dict", ['fuzzy', 'players', 'query']),
	'/players/3918298': ("dict", ['box', 'draft', 'espn_player_id', 'nfl_team', 'nfl_team_name', 'player_name', 'transactions']),
	'/players/-16033': ("dict", ['box', 'draft', 'espn_player_id', 'nfl_team', 'nfl_team_name', 'player_name', 'transactions']),
	'/players/12549': ("dict", ['box', 'draft', 'espn_player_id', 'nfl_team', 'nfl_team_name', 'player_name', 'transactions']),
	'/tower/round': ("dict", ['count', 'questions']),
	'/tower/daily': ("dict", ['count', 'daily_seed', 'questions']),
	'/tower/leaderboard': ("dict", ['daily_seed', 'entries']),
	'/transactions/seasons': ("list", ['faab_spent', 'first_week', 'free_agent_moves', 'has_losing_bids', 'last_week', 'season', 'transactions', 'waiver_claims_won', 'weeks'], 1),
	'/transactions/season/2025/week/5': ("dict", ['season', 'transactions', 'week']),
	'/transactions/team/1/season/2025': ("dict", ['owner', 'season', 'team_id', 'transactions']),
	'/transactions/team/1': ("dict", ['owner', 'seasons', 'team_id']),
	'/transactions/records/biggest-bids': ("list", ['bid_amount', 'espn_player_id', 'event_at', 'nfl_team', 'nfl_team_name', 'owner', 'player_name', 'position', 'season', 'team_id', 'week'], 25),
	'/transactions/records/biggest-losing-bids': ("list", ['bid_amount', 'espn_player_id', 'event_at', 'nfl_team', 'nfl_team_name', 'owner', 'player_name', 'position', 'season', 'status', 'team_id', 'week', 'winner_owner', 'winning_bid'], 25),
	'/transactions/records/biggest-overpays': ("list", ['bid_amount', 'espn_player_id', 'event_at', 'nfl_team', 'nfl_team_name', 'overpay', 'owner', 'player_name', 'position', 'runner_up_bid', 'runner_up_owner', 'season', 'team_id', 'week'], 25),
	'/transactions/records/bargains': ("list", ['bid_amount', 'espn_player_id', 'event_at', 'games', 'nfl_team', 'nfl_team_name', 'owner', 'player_name', 'points', 'points_per_dollar', 'position', 'ppg', 'season', 'team_id', 'type', 'week'], 25),
	'/transactions/records/bargains?paid=false&season=2025': ("list", ['bid_amount', 'espn_player_id', 'event_at', 'games', 'nfl_team', 'nfl_team_name', 'owner', 'player_name', 'points', 'points_per_dollar', 'position', 'ppg', 'season', 'team_id', 'type', 'week'], 25),
	'/transactions/records/most-contested': ("list", ['bids', 'claims', 'espn_player_id', 'nfl_team', 'nfl_team_name', 'player_name', 'position', 'run_date', 'season', 'teams', 'week', 'winner_owner', 'winning_bid'], 25),
}


def shape_problem(body, expected):
	"""None if body matches the expected shape, else a description of the difference."""
	kind, keys = expected[0], expected[1]
	if kind == "dict":
		if not isinstance(body, dict):
			return f"expected an object, got {type(body).__name__}"
		got = sorted(body)
	else:
		if not isinstance(body, list):
			return f"expected a list, got {type(body).__name__}"
		if len(body) < expected[2]:
			return f"expected at least {expected[2]} items, got {len(body)}"
		if not body:
			return None
		got = sorted(body[0]) if isinstance(body[0], dict) else type(body[0]).__name__
	if got != keys:
		return f"keys differ: missing {sorted(set(keys) - set(got))}, extra {sorted(set(got) - set(keys))}"
	return None


def unlinked_players(body, path="$"):
	"""Paths of objects that name a player (player_name) but carry no espn_player_id. The site links
	every player name by id, never by name, so every player object needs one."""
	found = []
	if isinstance(body, dict):
		if "player_name" in body and body.get("espn_player_id") is None:
			found.append(path)
		for k, v in body.items():
			found += unlinked_players(v, f"{path}.{k}")
	elif isinstance(body, list):
		for i, v in enumerate(body):
			found += unlinked_players(v, f"{path}[{i}]")
	return found


# Responses exempt from unlinked_players: the Tower (quiz questions, not player objects) and a
# player's own card, whose rows are all that player (the card's top level carries the id).
def needs_player_ids(url):
	return not url.startswith("/tower/") and not (url.startswith("/players/") and not url.startswith("/players/search"))


@unittest.skipUnless(API_URL, "API_DATABASE_URL not set in the environment or .env")
class ApiSmoke(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		with socket.socket() as s:
			s.bind(("127.0.0.1", 0))
			port = s.getsockname()[1]
		cls.base = f"http://127.0.0.1:{port}"
		cls.server_log = tempfile.TemporaryFile()
		cls.server = subprocess.Popen(
			[sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port),
			 "--root-path", "/api", "--no-server-header"],
			cwd=ROOT, stdout=cls.server_log, stderr=subprocess.STDOUT)
		deadline = time.time() + 30
		while True:
			try:
				urllib.request.urlopen(cls.base + "/", timeout=2).close()
				break
			except (urllib.error.URLError, ConnectionError):
				if time.time() > deadline or cls.server.poll() is not None:
					cls.tearDownClass()
					raise RuntimeError("test API server did not start")
				time.sleep(0.3)

	@classmethod
	def tearDownClass(cls):
		cls.server.terminate()
		cls.server.wait(timeout=10)
		cls.server_log.close()

	def server_tail(self):
		self.server_log.seek(0)
		return self.server_log.read().decode(errors="replace")[-1500:]

	def test_connects_as_rockwood_api(self):
		import asyncpg

		async def who():
			conn = await asyncpg.connect(API_URL, ssl=False)
			try:
				return await conn.fetchval("SELECT current_user")
			finally:
				await conn.close()
		self.assertEqual(asyncio.run(who()), "rockwood_api")

	def test_every_get_route_has_a_case(self):
		# From the OpenAPI schema (public API; app.openapi() works with the docs URLs off). Since
		# fastapi 0.161 app.routes holds included routers, not their routes. The schema drops
		# the :path converter, so the templates are compared without it.
		from app.main import app
		routes = {p for p, ops in app.openapi()["paths"].items() if "get" in ops}
		covered = {template.replace(":path}", "}") for template, _ in CASES}
		self.assertEqual(sorted(routes - covered), [], "GET routes with no smoke-test case")
		self.assertEqual(sorted(covered - routes), [], "cases for routes that no longer exist")

	def test_routes(self):
		for template, url in CASES:
			with self.subTest(url=url):
				try:
					with urllib.request.urlopen(self.base + url, timeout=60) as r:
						status, body = r.status, json.load(r)
				except urllib.error.HTTPError as e:
					self.fail(f"{url} -> {e.code}\n{self.server_tail()}")
				self.assertEqual(status, 200)
				self.assertIn(url, SHAPES, "no SHAPES entry")
				if needs_player_ids(url):
					self.assertEqual(unlinked_players(body)[:5], [], f"{url}: player objects without espn_player_id")
				problem = shape_problem(body, SHAPES[url])
				self.assertIsNone(problem, f"{url}: {problem}")

	def test_player_search_spelling(self):
		# A name containing the search wins, ignoring case, punctuation and spaces; only when none
		# does, the closest spellings (pg_trgm), flagged fuzzy. (query, fuzzy, first names expected)
		cases = [
			("Josh Allen", False, ["Josh Allen"]),
			("Jamarr Chase", False, ["Ja'Marr Chase"]),
			("Smith Njigba", False, ["Jaxon Smith-Njigba"]),
			("TJ Hockenson", False, ["T.J. Hockenson"]),
			("amon ra", False, ["Amon-Ra St. Brown"]),
			# Luke never started and wasn't drafted; he's found through his adds (2024, 2025), after
			# Christian at the same score
			("McCaffery", True, ["Christian McCaffrey", "Luke McCaffrey"]),
			("Hokenson", True, ["T.J. Hockenson"]),
			# only ever added or dropped: these used to find nothing, or spelling suggestions
			("Seth McGowan", False, ["Seth McGowan"]),
			("Bolden", False, ["Brandon Bolden"]),
			("Calvin Austin", False, ["Calvin Austin III"]),
			("Tyreke Hill", True, ["Tyreek Hill"]),
			("Gronkowsky", True, ["Rob Gronkowski"]),
			("Brady Tom", True, ["Tom Brady"]),
			("Pettigrw", True, ["Brandon Pettigrew"]),
			("Qwertyuiop", False, []),
		]
		for q, fuzzy, first in cases:
			with self.subTest(q=q):
				url = self.base + "/players/search?q=" + urllib.parse.quote(q)
				body = json.load(urllib.request.urlopen(url, timeout=60))
				names = [p["player_name"] for p in body["players"]]
				self.assertEqual(body["fuzzy"], fuzzy, names)
				self.assertEqual(names[:len(first)], first)
				if fuzzy:
					self.assertEqual(len(names), len(first), "fuzzy matches beyond the expected")

	def test_player_search_adds_only(self):
		# A player found only through executed adds and drops: no starts or picks, the adds counted,
		# the seasons of the moves; listed after the players with starts or picks. Brandon Bolden
		# (2021-2022) has 4 adds and 4 drops; his card opens with only transactions.
		get = lambda url: json.load(urllib.request.urlopen(self.base + url, timeout=60))
		body = get("/players/search?q=Brandon%20Bolden")
		self.assertFalse(body["fuzzy"])
		p = body["players"][0]
		self.assertEqual((p["espn_player_id"], p["player_name"], p["position"], p["appearances"], p["drafted"],
		                  p["added"], p["seasons"]), (15478, "Brandon Bolden", "RB", 0, 0, 4, [2021, 2022]))
		card = get("/players/15478")
		self.assertEqual((card["box"]["total_appearances"], card["draft"]["times_drafted"],
		                  card["transactions"]["times_added"], card["transactions"]["times_dropped"]), (0, 0, 4, 4))
		# every row has added; a starter's counts his matching adds
		for row in get("/players/search?q=Josh%20Allen")["players"]:
			self.assertIsInstance(row["added"], int)
		mixed = get("/players/search?q=McCaffrey")["players"]
		self.assertEqual([r["player_name"] for r in mixed][:2], ["Christian McCaffrey", "Luke McCaffrey"])
		self.assertEqual((mixed[1]["appearances"], mixed[1]["drafted"], mixed[1]["added"]), (0, 0, 2))

	def test_tower_questions(self):
		# Every question carries its options and the two distractors the client removes, in order
		keys = ['answer', 'board', 'category', 'difficulty', 'eliminate', 'flavor', 'framing', 'id', 'options', 'question']
		for url in ("/tower/round", "/tower/daily"):
			body = json.load(urllib.request.urlopen(self.base + url, timeout=60))
			self.assertEqual(body["count"], 10, url)
			for q in body["questions"]:
				with self.subTest(url=url, id=q["id"]):
					self.assertEqual(sorted(q), keys)
					self.assertEqual(len(set(q["options"])), 4)
					self.assertIn(q["answer"], q["options"])
					self.assertEqual(len(set(q["eliminate"])), 2)
					self.assertTrue(set(q["eliminate"]) <= set(q["options"]) - {q["answer"]})
		daily = [json.load(urllib.request.urlopen(self.base + "/tower/daily", timeout=60)) for _ in range(2)]
		self.assertEqual(daily[0], daily[1])

	def test_luck_adds_up(self):
		# Luck sums to 0 over the league (up to each row's rounding to 0.01), per season and career;
		# career counts every season, the in-progress one included.
		get = lambda url: json.load(urllib.request.urlopen(self.base + url, timeout=60))
		team_seasons = 0
		for s in get("/seasons/"):
			luck = get(f"/seasons/{s['season']}")["luck"]
			with self.subTest(season=s["season"]):
				self.assertLessEqual(abs(sum(r["luck"] for r in luck)), 0.005 * len(luck) + 1e-9)
			team_seasons += len(luck)
		career = get("/records/luck")
		self.assertLessEqual(abs(sum(r["luck"] for r in career)), 0.005 * len(career) + 1e-9)
		self.assertEqual(sum(r["seasons"] for r in career), team_seasons)

	@staticmethod
	def toilet_games():
		"""(season, week, team_id) of every toilet bowl game, read from the database: no route gives every
		game's tier for a season."""
		import asyncpg

		async def fetch():
			conn = await asyncpg.connect(API_URL, ssl=False)
			try:
				async with conn.transaction(readonly=True):
					return await conn.fetch("SELECT season, week, team_id FROM team_games "
					                        "WHERE playoff_tier = 'LOSERS_CONSOLATION_LADDER'")
			finally:
				await conn.close()
		return {(int(r["season"]), r["week"], r["team_id"]) for r in asyncio.run(fetch())}

	def test_awards_agree_with_the_season_page(self):
		# The Awards tab sits under the Season page's stamps: MVP and the most bullshit team must be the
		# stamps' picks (SeasonPage.jsx: the first of equals in list order). High and low score are the
		# stamps' picks too, but among games that aren't toilet bowl games: the stamps count those, the
		# awards don't. A team's points started over the regular season are its scores less league
		# adjustments.
		get = lambda url: json.load(urllib.request.urlopen(self.base + url, timeout=60))
		player_awards = ("mvp", "waiver_mvp", "draft_steal", "draft_bust", "benchwarmer", "sharpest", "coulda_won")
		toilet = self.toilet_games()
		self.assertTrue(toilet)
		for s in get("/seasons/"):
			year = s["season"]
			page, got = get(f"/seasons/{year}"), get(f"/seasons/{year}/awards")
			a = got["awards"]
			with self.subTest(season=year):
				self.assertEqual(got["in_progress"], s["in_progress"])
				weekly = page["weekly_scores"]
				counted = [r for r in weekly if (year, r["week"], r["team_id"]) not in toilet]
				for key, pick in (("high_score", max), ("low_score", min)):
					first = next(r for r in counted if r["score"] == pick(r["score"] for r in counted))
					self.assertEqual((a[key]["week"], a[key]["owner"], a[key]["score"]),
									 (first["week"], first["owner"], first["score"]), key)
				luck = page["luck"]
				self.assertEqual(a["luckiest"]["owner"], luck[0]["owner"])
				self.assertEqual(a["most_bullshit"]["owner"], min(luck, key=lambda r: r["luck"])["owner"])
				mvp = page["top_scorer"]
				self.assertEqual(mvp and (mvp["espn_player_id"], mvp["total_points"]),
								 a["mvp"] and (a["mvp"]["espn_player_id"], a["mvp"]["total_points"]))
				if not got["has_box_scores"]:
					self.assertEqual([a[k] for k in player_awards], [None] * len(player_awards))
					continue
				bench = a["benchwarmer"]
				started = sum(r["score"] - r["adjustment"] for r in weekly
							  if r["team_id"] == bench["team_id"] and not r["is_playoffs"])
				self.assertAlmostEqual(bench["started"], started, places=2)
				self.assertGreaterEqual(bench["best"], bench["started"])

	def test_one_steal_and_bust_on_the_draft_page_and_the_awards_tab(self):
		# One rule (app/draft_value.py): each season's Draft page steal and bust are the Awards tab's, with the
		# same points, and the all-time lists start with the best steal and the worst bust of them.
		get = lambda url: json.load(urllib.request.urlopen(self.base + url, timeout=60))
		steals, busts = [], []
		for s in get("/seasons/"):
			got = get(f"/seasons/{s['season']}/awards")
			if not got["has_box_scores"]:
				continue
			value = get(f"/draft/{s['season']}")["value"]
			with self.subTest(season=s["season"]):
				for key, pick in (("draft_steal", value["steal"]), ("draft_bust", value["bust"])):
					a = got["awards"][key]
					self.assertEqual((a["overall_pick"], a["value"], a["pos_rank"], a["points"]),
									 (pick["overall_pick"], pick["value"], pick["pos_rank"], pick["season_points"]), key)
				self.assertFalse(value["bust"]["is_keeper"])
			steals.append(value["steal"]["value"])
			busts.append(value["bust"]["value"])
		self.assertGreaterEqual(len(steals), 9)
		history = get("/draft/value/history")
		self.assertEqual((history["steals"][0]["value"], history["busts"][0]["value"]), (max(steals), min(busts)))


if __name__ == "__main__":
	unittest.main()
