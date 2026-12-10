r"""
scripts/league_recap.py: the recap's text, the highlights' rules, which weeks --auto posts, the state file,
and that a failed post never shows the webhook URL. Offline, with made-up games and the 2025 bracket from
tests/test_bracket.py, except the Database class, which reads the stored 2025 playoffs and 2026's newest
week (read-only; skipped when .env has no API_DATABASE_URL). requests.post is a stub that fails the test
everywhere a test doesn't replace it, so nothing can reach a webhook.

	venv\Scripts\python.exe -B -m unittest tests.test_league_recap -v
"""

import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from unittest import mock

from tests.test_bracket import GAMES_2025, SEEDS_2025

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location("league_recap", os.path.join(ROOT, "scripts", "league_recap.py"))
lr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lr)

HOOK = "https://discord.com/api/webhooks/123456789/secret-token_ABC"
OWNERS = {1: "ann", 2: "bob", 3: "cat", 4: "dan", 5: "eve", 6: "fay", 7: "gus", 8: "hal"}
OWNERS_2025 = {t: f"t{t}" for t in SEEDS_2025}


def forbidden(*a, **k):
	raise AssertionError("requests.post called by a test that didn't stub it")


_patch = mock.patch.object(lr.requests, "post", forbidden)


def setUpModule():
	_patch.start()


def tearDownModule():
	_patch.stop()


def row(home, away, hs, as_, tier="NONE", winner="auto", hadj=0, aadj=0):
	if winner == "auto":
		winner = home if hs > as_ else away if as_ > hs else None
	return {"playoff_tier": tier, "is_playoffs": tier != "NONE", "winner_team_id": winner,
	        "home_team_id": home, "home_score": Decimal(str(hs)), "home_adjustment": Decimal(str(hadj)),
	        "away_team_id": away, "away_score": Decimal(str(as_)), "away_adjustment": Decimal(str(aadj))}


def data(games, **kw):
	d = {"games": games, "owners": OWNERS, "teams": 2 * len(games), "reg_weeks": 13, "playoff_teams": None,
	     "seeds": [], "seeds_through": None, "played": {}}
	d.update(kw)
	return d


REGULAR = [row(1, 2, 120, 100), row(3, 4, 90, 89.5), row(5, 6, 150, 60), row(7, 8, 70, 70)]


def week_2025(week):
	"""2025's winners-bracket games of a week as stored rows (team ids from tests/test_bracket.py), plus
	one toilet bowl game between two eliminated teams, and the bracket data as read_week() gives it."""
	games = [row(a, b, sa, sb, "WINNERS_BRACKET", winner=w) for a, b, sa, sb, w in GAMES_2025.get(week, [])]
	if week > 13:
		games.append(row(3, 13, 101.5, 99.0, "LOSERS_CONSOLATION_LADDER"))
	return data(games, owners=OWNERS_2025, teams=14, playoff_teams=9, seeds=SEEDS_2025, seeds_through=13,
	            played={w: g for w, g in GAMES_2025.items() if w <= week})


class Text(unittest.TestCase):
	def test_scores_as_the_site_shows_them(self):
		self.assertEqual([lr.pts(x) for x in (Decimal("152.3"), 100, Decimal("98.75"), Decimal("98.70"), 0.5)],
		                 ["152.3", "100.0", "98.75", "98.7", "0.5"])

	def test_ordinals(self):
		self.assertEqual([lr.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 101, 111)],
		                 ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd", "101st", "111th"])

	def test_names_are_escaped_for_discord(self):
		self.assertEqual(lr.esc("joey_j *the* [GOAT]"), "joey\\_j \\*the\\* \\[GOAT\\]")

	def test_regular_week(self):
		self.assertEqual(lr.recap(2026, 5, data(REGULAR)), "\n".join([
			"**Rockwood · 2026 Week 5**",
			"",
			"**eve 150.0** – 60.0 fay",
			"**ann 120.0** – 100.0 bob",
			"**cat 90.0** – 89.5 dan",
			"gus 70.0 – 70.0 hal (tie)",
			"",
			"**High score:** eve, 150.0",
			"**Low score:** fay, 60.0",
			"**Closest game:** cat beat dan by 0.5",
			"**Biggest blowout:** eve beat fay by 90.0",
			"**Heartbreaker:** bob lost with 100.0, the week's 3rd-best score",
			"**Ugly win:** cat won with 90.0, the week's 4th-best score",
			"<https://theleague.letsfriggen.party/seasons/2026>",
		]))

	def test_a_week_missing_games_is_refused(self):
		with self.assertRaisesRegex(lr.Problem, "2026 week 5 has 4 of 5 games stored"):
			lr.recap(2026, 5, data(REGULAR, teams=10))

	def test_adjusted_score_gets_an_asterisk_and_a_footnote(self):
		text = lr.recap(2011, 9, data([row(1, 2, 57, 56, aadj=-2), row(3, 4, 90, 80)]))
		self.assertIn("**ann 57.0** – 56.0\\* bob", text)
		self.assertIn("\\* includes a league score adjustment", text)
		self.assertNotIn("adjustment", lr.recap(2026, 5, data(REGULAR)))

	def test_tiebreak_winner(self):
		text = lr.recap(2026, 5, data([row(1, 2, 100, 100, winner=1), row(3, 4, 90, 80)]))
		self.assertIn("**ann 100.0** – 100.0 bob (won on the tiebreak)", text)
		self.assertIn("**Closest game:** cat beat dan by 10.0", text)     # a tiebreak has no margin
		self.assertIn("**Heartbreaker:** bob lost with 100.0, the week's best score", text)

	def test_markdown_in_an_owner_name(self):
		owners = {**OWNERS, 1: "a_n*n"}
		self.assertIn("**a\\_n\\*n 120.0** – 100.0 bob", lr.recap(2026, 5, data(REGULAR, owners=owners)))

	def test_too_long_for_discord_is_refused(self):
		owners = {**OWNERS, 1: "x" * 1900}
		with self.assertRaisesRegex(lr.Problem, "over Discord's 2000"):
			lr.recap(2026, 5, data(REGULAR, owners=owners))


class Highlights(unittest.TestCase):
	def labels(self, games):
		return dict(lr.highlights([lr.game(r, OWNERS) for r in games]))

	def test_the_toilet_bowl_counts_for_none_of_them(self):
		got = self.labels([row(1, 2, 100, 90, "WINNERS_BRACKET"), row(3, 4, 95, 94, "WINNERS_CONSOLATION_LADDER"),
		                   row(5, 6, 160, 159.9, "LOSERS_CONSOLATION_LADDER"), row(7, 8, 130, 10, "LOSERS_CONSOLATION_LADDER")])
		self.assertEqual(got, {"High score": "ann, 100.0", "Low score": "bob, 90.0",
		                       "Closest game": "cat beat dan by 1.0", "Biggest blowout": "ann beat bob by 10.0",
		                       "Heartbreaker": "dan lost with 94.0, the week's 3rd-best score",
		                       "Ugly win": "cat won with 95.0, the week's 2nd-best score"})

	def test_a_play_in_week_has_no_highlights(self):
		got = self.labels([row(1, 2, 110.8, 75.9, "WINNERS_BRACKET"), row(3, 4, 100.3, 39.2, "LOSERS_CONSOLATION_LADDER")])
		self.assertEqual(got, {})

	def test_blowout_needs_both_scores_and_ugly_win_a_loser_who_scored(self):
		got = self.labels([row(1, 2, 100, 0), row(3, 4, 90, 80), row(5, 6, 85, 50)])
		self.assertEqual((got["Closest game"], got["Biggest blowout"], got["Ugly win"]),
		                 ("cat beat dan by 10.0", "eve beat fay by 35.0", "eve won with 85.0, the week's 3rd-best score"))

	def test_a_shared_high_score_names_everyone(self):
		self.assertEqual(self.labels([row(1, 2, 120, 100), row(3, 4, 120, 80)])["High score"], "ann and cat, 120.0")

	def test_ties_are_not_the_closest_game(self):
		got = self.labels([row(1, 2, 100, 100), row(3, 4, 90, 80), row(5, 6, 85, 50)])
		self.assertEqual(got["Closest game"], "cat beat dan by 10.0")


class Playoffs(unittest.TestCase):
	"""The 2025 bracket (9 teams, weeks 14-17); team ids shown as t<id>."""

	def test_last_regular_week_previews_the_play_in(self):
		text = lr.recap(2025, 13, data(REGULAR, owners=OWNERS_2025 | OWNERS, playoff_teams=9, seeds=SEEDS_2025,
		                                seeds_through=13))
		self.assertIn("**Next week, Play-in:** #8 t9 v #9 t10 (#1–#7 have byes)", text)
		self.assertTrue(text.startswith("**Rockwood · 2025 Week 13**\n"))

	def test_play_in_week(self):
		self.assertEqual(lr.recap(2025, 14, week_2025(14)), "\n".join([
			"**Rockwood · 2025 Week 14 · Play-in**",
			"",
			"__Play-in__",
			"**#8 t9 110.8** – 75.9 #9 t10",
			"",
			"__Toilet bowl__",
			"**t3 101.5** – 99.0 t13",
			"",
			"**Next week, Quarterfinals:** #1 t4 v #8 t9 · #2 t7 v #7 t8 · #3 t14 v #6 t12 · #4 t11 v #5 t6",
			"<https://theleague.letsfriggen.party/seasons/2025>",
		]))

	def test_quarterfinals(self):
		text = lr.recap(2025, 15, week_2025(15))
		self.assertTrue(text.startswith("**Rockwood · 2025 Week 15 · Quarterfinals**\n\n__Quarterfinals__\n"
		                                "**#4 t11 129.1** – 107.8 #5 t6\n**#3 t14 126.0** – 82.4 #6 t12\n"
		                                "**#7 t8 122.6** – 91.4 #2 t7\n**#1 t4 93.8** – 91.3 #8 t9\n\n"
		                                "__Toilet bowl__\n**t3 101.5** – 99.0 t13\n"), text)
		self.assertIn("**Next week, Semifinals:** #1 t4 v #7 t8 · #3 t14 v #4 t11\n", text)

	def test_final_names_the_champion_and_has_no_next_week(self):
		text = lr.recap(2025, 17, week_2025(17))
		self.assertTrue(text.startswith("**Rockwood · 2025 Week 17 · Final**\n**t14 is the 2025 champion.**\n\n"
		                                "__Final__\n**#3 t14 117.6** – 74.7 #1 t4\n"), text)
		self.assertNotIn("Next week", text)

	def test_without_final_seeds_there_are_no_seeds_or_round_names(self):
		text = lr.recap(2025, 15, {**week_2025(15), "seeds_through": 12})
		self.assertTrue(text.startswith("**Rockwood · 2025 Week 15 · Playoffs**\n\n__Playoffs__\n**t11 129.1**"), text)
		self.assertNotIn("Next week", text)


class Due(unittest.TestCase):
	WEEKS = list(range(1, 14))

	def test_first_run_posts_only_a_week_it_imported(self):
		self.assertEqual(lr.due(None, 2026, self.WEEKS, True), ([13], None))
		self.assertEqual(lr.due(None, 2026, self.WEEKS, False), ([], 13))

	def test_next_week(self):
		self.assertEqual(lr.due((2026, 12), 2026, self.WEEKS, True), ([13], None))
		self.assertEqual(lr.due((2026, 13), 2026, self.WEEKS, False), ([], None))

	def test_catch_up_is_capped(self):
		self.assertEqual(lr.due((2026, 9), 2026, self.WEEKS, True), ([12, 13], None))

	def test_new_season(self):
		self.assertEqual(lr.due((2025, 17), 2026, [1], True), ([1], None))
		self.assertEqual(lr.due((2027, 1), 2026, self.WEEKS, True), ([], None))

	def test_nothing_stored(self):
		self.assertEqual(lr.due(None, 2026, [], True), ([], None))


class StateFile(unittest.TestCase):
	def setUp(self):
		self.dir = tempfile.mkdtemp()
		self.path = os.path.join(self.dir, "league_recap.state")
		self.addCleanup(shutil.rmtree, self.dir)

	def test_round_trip(self):
		self.assertIsNone(lr.read_state(self.path))
		lr.write_state(2026, 14, "posted", self.path)
		self.assertEqual(lr.read_state(self.path), (2026, 14))
		with open(self.path, encoding="utf-8") as f:
			self.assertEqual(sorted(json.load(f)), ["posted", "season", "week"])
		self.assertFalse(os.path.exists(self.path + ".tmp"))

	def test_unreadable_is_an_error(self):
		for body in ("{not json", "[1, 2]", '{"season": 2026}'):
			with open(self.path, "w", encoding="utf-8") as f:
				f.write(body)
			with self.assertRaisesRegex(lr.Problem, "delete it to start over"):
				lr.read_state(self.path)


class Webhook(unittest.TestCase):
	def test_only_discord_webhooks(self):
		for url in (HOOK, "https://discordapp.com/api/webhooks/1/abc", "https://ptb.discord.com/api/webhooks/1/a-b_c",
		            HOOK + "?thread_id=42"):
			with mock.patch.dict(os.environ, {"LEAGUE_WEBHOOK_URL": url}):
				self.assertEqual(lr.webhook(), url)
		for url in ("https://hooks.slack.com/services/T/B/x", "https://ntfy.sh/topic", "http://discord.com/api/webhooks/1/a",
		            "https://discord.com.evil.example/api/webhooks/1/a"):
			with mock.patch.dict(os.environ, {"LEAGUE_WEBHOOK_URL": url}):
				with self.assertRaises(lr.Problem) as e:
					lr.webhook()
				self.assertNotIn(url, str(e.exception))
		with mock.patch.dict(os.environ, {"LEAGUE_WEBHOOK_URL": ""}):
			self.assertIsNone(lr.webhook())

	def test_post_sends_no_mentions_and_reports_no_url(self):
		sent = []

		def ok(url, **k):
			sent.append((url, k))
			return mock.Mock(ok=True, status_code=200)
		with mock.patch.object(lr.requests, "post", ok):
			self.assertIsNone(lr.post(HOOK, "hi"))
		self.assertEqual(sent, [(HOOK, {"params": {"wait": "true"}, "timeout": 15,
		                                "json": {"content": "hi", "allowed_mentions": {"parse": []}}})])
		with mock.patch.object(lr.requests, "post", lambda url, **k: mock.Mock(ok=False, status_code=404)):
			self.assertEqual(lr.post(HOOK, "hi"), "HTTP 404")

		def down(url, **k):
			raise lr.requests.ConnectionError(f"Max retries exceeded with url: {url}")
		with mock.patch.object(lr.requests, "post", down):
			self.assertEqual(lr.post(HOOK, "hi"), "ConnectionError")


class Auto(unittest.TestCase):
	"""--auto with the database replaced by made-up weeks 1-13 and a temporary state file."""

	def setUp(self):
		self.dir = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, self.dir)
		self.state = os.path.join(self.dir, "league_recap.state")
		self.sent, self.status = [], [200]

		def read_db(fn, *args):
			if fn is lr.stored_weeks:
				return list(range(1, 14))
			if fn is lr.read_week:
				return data(REGULAR)
			raise AssertionError(fn)

		def post(url, **k):
			self.sent.append(k["json"]["content"])
			code = self.status.pop(0) if self.status else 200
			return mock.Mock(ok=code < 400, status_code=code)

		for p in (mock.patch.object(lr, "read_db", read_db), mock.patch.object(lr.requests, "post", post),
		          mock.patch.object(lr, "STATE", self.state), mock.patch.dict(os.environ, {"LEAGUE_WEBHOOK_URL": HOOK})):
			p.start()
			self.addCleanup(p.stop)

	def run_main(self, *args):
		out = io.StringIO()
		with redirect_stdout(out):
			code = lr.auto(2026, "--new-week" in args, "--dry-run" in args, self.state)
		self.assertNotIn(HOOK, out.getvalue())
		self.assertNotIn("secret-token", out.getvalue())
		return code, out.getvalue().strip().splitlines()[-1]

	def test_first_run_with_a_new_week_posts_it(self):
		self.assertEqual(self.run_main("--new-week"), (0, "posted 2026 week 13"))
		self.assertEqual(len(self.sent), 1)
		self.assertEqual(lr.read_state(self.state), (2026, 13))

	def test_first_run_without_a_new_week_only_starts(self):
		code, last = self.run_main()
		self.assertEqual((code, self.sent, lr.read_state(self.state)), (2, [], (2026, 13)))
		self.assertTrue(last.startswith("start at 2026 week 13 without posting it"))

	def test_nothing_new(self):
		lr.write_state(2026, 13, "posted", self.state)
		self.assertEqual(self.run_main("--new-week"), (2, "nothing new: 2026 week 13 is the last posted"))
		self.assertEqual(self.sent, [])

	def test_failed_post_is_not_recorded(self):
		lr.write_state(2026, 11, "posted", self.state)
		self.status = [200, 500]
		code, last = self.run_main()
		self.assertEqual(code, 1)
		self.assertEqual(last, "ERROR: posting 2026 week 13 failed (HTTP 500); not recorded, so the next run tries "
		                       "again (posted: week 12)")
		self.assertEqual(lr.read_state(self.state), (2026, 12))

	def test_dry_run_posts_and_records_nothing(self):
		lr.write_state(2026, 12, "posted", self.state)
		self.assertEqual(self.run_main("--dry-run"), (0, "would post 2026 week 13"))
		self.assertEqual((self.sent, lr.read_state(self.state)), ([], (2026, 12)))

	def test_no_webhook_does_nothing(self):
		with mock.patch.dict(os.environ, {"LEAGUE_WEBHOOK_URL": ""}):
			self.assertEqual(self.run_main("--new-week"), (2, "LEAGUE_WEBHOOK_URL not set; nothing posted"))
		self.assertEqual((self.sent, lr.read_state(self.state)), ([], None))

	def test_bad_webhook_fails_without_showing_it(self):
		out = io.StringIO()
		with mock.patch.dict(os.environ, {"LEAGUE_WEBHOOK_URL": "https://ntfy.sh/secret-topic"}), redirect_stdout(out):
			self.assertEqual(lr.main(["--auto", "--season", "2026"]), 1)
		self.assertNotIn("secret-topic", out.getvalue())
		self.assertTrue(out.getvalue().startswith("ERROR: LEAGUE_WEBHOOK_URL is not a Discord webhook URL"))

	def test_post_by_hand_records_a_newer_week_only(self):
		lr.write_state(2026, 13, "posted", self.state)
		with redirect_stdout(io.StringIO()):
			self.assertEqual(lr.by_hand(2026, 12, True, self.state), 0)
		self.assertEqual((len(self.sent), lr.read_state(self.state)), (1, (2026, 13)))


@unittest.skipUnless(os.getenv("API_DATABASE_URL"), "API_DATABASE_URL not set in the environment or .env")
class Database(unittest.TestCase):
	"""Read-only, against the stored games."""

	def test_auto_catches_up_on_the_2025_semifinals_and_final(self):
		folder = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, folder)
		state, sent = os.path.join(folder, "league_recap.state"), []
		lr.write_state(2025, 15, "posted", state)
		post = lambda url, **k: sent.append(k["json"]["content"]) or mock.Mock(ok=True, status_code=200)
		with mock.patch.object(lr.requests, "post", post), mock.patch.dict(os.environ, {"LEAGUE_WEBHOOK_URL": HOOK}), \
		     redirect_stdout(io.StringIO()):
			self.assertEqual(lr.auto(2025, False, False, state), 0)
		self.assertEqual([t.splitlines()[0] for t in sent],
		                 ["**Rockwood · 2025 Week 16 · Semifinals**", "**Rockwood · 2025 Week 17 · Final**"])
		self.assertIn("**brian h is the 2025 champion.**", sent[1])
		self.assertEqual(lr.read_state(state), (2025, 17))

	def test_every_stored_week_of_the_last_two_seasons_makes_a_recap(self):
		for season in (2025, 2026):
			for week in lr.read_db(lr.stored_weeks, season):
				text = lr.recap(season, week, lr.read_db(lr.read_week, season, week))
				self.assertTrue(text.startswith(f"**Rockwood · {season} Week {week}"))
				self.assertLessEqual(len(text), lr.DISCORD_LIMIT)
