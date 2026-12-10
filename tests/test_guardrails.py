r"""
Offline replay of weekly_maintenance's guardrails on captured dry runs: no database, ESPN, webhook or
healthcheck. The checks are pure functions; run() / query() / requests.post are replaced with stubs
that fail the test if anything calls them, and the log and maintenance_output/ are compared before
and after.

	venv\Scripts\python.exe -B -m unittest discover -s tests -v

Fixtures (tests/fixtures/) are copies of maintenance_output/ captures, plus a feed extract that keeps
only the trade topics' numeric fields (the raw feed carries account ids, so it is never copied).
"""

import gzip
import json
import os
import shutil
import tempfile
import unittest
from datetime import date, datetime, timezone
from unittest import mock

import weekly_maintenance as wm

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def captured(name):
	"""(exit code, stdout + stderr) as run() returned them. A capture file is
	'$ args\\nexit=N\\n\\n' + stdout + '\\n--- stderr ---\\n' + stderr; reading it with universal
	newlines gives the same '\\n' text that subprocess's text mode gave the wrapper."""
	with open(os.path.join(FIX, name), encoding="utf-8") as f:
		text = f.read()
	head, body = text.split("\n\n", 1)
	stdout, stderr = body.rsplit("\n--- stderr ---\n", 1)
	return int(head.split("exit=", 1)[1]), stdout + stderr


def swap(text, old, new, count=1):
	"""text with old replaced by new; fails the test if the fixture doesn't contain old exactly count times."""
	n = text.count(old)
	if n != count:
		raise AssertionError(f"fixture anchor found {n} times, expected {count}: {old!r}")
	return text.replace(old, new)


SLOT = "box wk5 team 6: 8 starters (expected 9) \u2014 empty lineup slot(s)."
SUM = "box wk5 team 6: starter sum 120.60 != ESPN 128.6."
UNKNOWN = "matchup wk5: unknown espn team id(s) 15/6; skipped."
BLOCK = f"=== WARNINGS (1) ===\n  - {SLOT}\n\n"

# State before each captured run (docs/postmortem_2026-10-15.md; weekly_maintenance.log)
STATUS_1009 = {"latestScoringPeriod": 5, "finalScoringPeriod": 17}
STATUS_1015 = {"latestScoringPeriod": 6, "finalScoringPeriod": 17}
ROWS = {1: 215, 2: 218, 3: 220, 4: 222}
STORED_1009_2045 = {w: {"matchups": 7, "box_rows": ROWS[w]} for w in (1, 2, 3)}     # before "weeks 1-4 (+1)"
STORED_1015 = {w: {"matchups": 7, "box_rows": ROWS[w]} for w in (1, 2, 3, 4)}       # also before 10-09 21:17
TEAMS, DRAFTED = 14, 210

TRADE_DATE = 1791914625609                       # 2026-10-13 18:03:45Z, the 290 message
TRADE = {"m": (8, 4, 10, TRADE_DATE)}            # ESPN team 8 sent $10 to ESPN team 4
TEAM2 = "    ESPN team 2 (team_id 2): spent 9; WAIVER 8 X; WAIVER+FA 8 X\n"


# --------------------------------------------------------------------------- #
# isolation: nothing in these tests may touch the DB, ESPN, a webhook or the run's files
# --------------------------------------------------------------------------- #
def _state():
	files = [wm.LOG, wm.LAST_SUCCESS]
	if os.path.isdir(wm.OUTPUT_DIR):
		files += sorted(os.path.join(wm.OUTPUT_DIR, n) for n in os.listdir(wm.OUTPUT_DIR))
	return {p: (os.path.getsize(p), os.path.getmtime(p)) if os.path.exists(p) else None for p in files}


def _forbidden(name):
	def stub(*a, **k):
		raise AssertionError(f"{name} called during offline tests")
	return stub


_before, _patches = None, []


def setUpModule():
	global _before
	_before = _state()
	for target in ("run", "query"):
		_patches.append(mock.patch.object(wm, target, _forbidden(f"weekly_maintenance.{target}")))
	_patches.append(mock.patch.object(wm.requests, "post", _forbidden("requests.post")))
	for p in _patches:
		p.start()


def tearDownModule():
	for p in reversed(_patches):
		p.stop()
	if _state() != _before:
		raise AssertionError("the tests changed weekly_maintenance.log, last_success or maintenance_output/")


# --------------------------------------------------------------------------- #
# scores
# --------------------------------------------------------------------------- #
class Scores(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		code, cls.out = captured("20261015T120016Z_scores_dry.txt")
		assert code == 0 and cls.out.count(BLOCK) == 1, "10-15 scores fixture changed"

	def check(self, out, stored=STORED_1015, status=STATUS_1015):
		return wm.check_scores(out, TEAMS, stored, DRAFTED, status)

	def warnings(self, *items):
		return swap(self.out, BLOCK, f"=== WARNINGS ({len(items)}) ===\n" + "".join(f"  - {w}\n" for w in items) + "\n")

	def test_1015_passes_with_the_empty_slot_tolerated(self):
		problems, info = self.check(self.out)
		self.assertEqual(problems, [])
		self.assertEqual(info["slots_new"], [(5, 6, 8)])
		self.assertEqual(info["slots_stored"], 0)
		self.assertEqual((info["new_max"], info["db_max"], info["rows_seen"]), (5, 4, 1097))

	def test_slot_in_an_already_stored_week_is_counted_not_new(self):
		stored = {**STORED_1015, 5: {"matchups": 7, "box_rows": 222}}
		problems, info = self.check(self.out, stored)
		self.assertEqual(problems, [])
		self.assertEqual((info["slots_new"], info["slots_stored"]), ([], 1))

	def test_1009_runs_still_pass(self):
		for name, stored in (("20261009T204511Z_scores_dry.txt", STORED_1009_2045),
		                     ("20261009T211732Z_scores_dry.txt", STORED_1015)):
			code, out = captured(name)
			self.assertIn("\nNo warnings.\n", out)
			problems, info = self.check(out, stored, STATUS_1009)
			self.assertEqual((code, problems, info["slots_new"]), (0, [], []), name)

	def test_starter_sum_warning_is_fatal_and_unexcuses_the_slot(self):
		problems, _ = self.check(self.warnings(SLOT, SUM))
		self.assertEqual(problems, [f"dry run warnings: {SLOT}; {SUM}"])

	def test_starter_sum_warning_elsewhere_leaves_the_slot_tolerated(self):
		other = SUM.replace("team 6", "team 9")
		problems, info = self.check(self.warnings(SLOT, other))
		self.assertEqual(problems, [f"dry run warnings: {other}"])
		self.assertEqual(info["slots_new"], [(5, 6, 8)])

	def test_unknown_team_warning_is_fatal(self):
		problems, _ = self.check(self.warnings(SLOT, UNKNOWN))
		self.assertEqual(problems, [f"dry run warnings: {UNKNOWN}"])

	def test_more_than_nine_starters_is_fatal(self):
		ten = SLOT.replace(": 8 starters", ": 10 starters")
		problems, _ = self.check(self.warnings(ten))
		self.assertEqual(problems, [f"dry run warnings: {ten}"])

	def test_stray_line_in_the_warnings_block_is_unreadable(self):
		for out in (swap(self.out, BLOCK, BLOCK[:-1] + "  stray text\n\n"),         # not a "  - " item
		            swap(self.out, BLOCK, BLOCK[:-1] + f"  - {UNKNOWN}\n\n"),      # header still says (1)
		            swap(self.out, BLOCK, BLOCK.replace("(1)", "(2)"))):           # header says 2, one item
			with self.assertRaisesRegex(wm.Unreadable, "^could not read the dry run warnings$"):
				self.check(out)

	def test_unexplained_starter_shortfall_still_trips_the_week_check(self):
		out = swap(self.out, '"starters": 125', '"starters": 121')
		problems, _ = self.check(out)
		self.assertEqual(problems, ["wk5: 121 starters (1 empty slots explained), expected about 126"])

	def test_shortfall_explained_by_tolerated_slots_passes(self):
		out = swap(self.warnings(SLOT, SLOT.replace("team 6: 8", "team 3: 5")), '"starters": 125', '"starters": 121')
		problems, info = self.check(out)
		self.assertEqual(problems, [])
		self.assertEqual(info["slots_new"], [(5, 6, 8), (5, 3, 5)])

	def test_any_count_below_nine_is_tolerated(self):
		# 2025 playoffs had three 1-starter weeks; 0 (a fully empty lineup) is let through the same way
		for k in (0, 1, 7, 8):
			w = SLOT.replace("wk5", "wk15").replace(": 8 starters", f": {k} starters")
			self.assertEqual(wm.split_warnings([w]), ([(15, 6, k)], []))
		self.assertEqual(wm.split_warnings([SLOT.replace("\u2014", "-")])[1], [SLOT.replace("\u2014", "-")])


# --------------------------------------------------------------------------- #
# waivers
# --------------------------------------------------------------------------- #
class Waivers(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		code, cls.out = captured("20261015T120021Z_waivers_dry.txt")
		assert code == 0 and "WAIVER only 12/14" in cls.out, "10-15 waivers fixture changed"
		swap(cls.out, "\n[truncation]", "\n[truncation]")

	def check(self, out=None, feed=None, manual=(), db_rows=142, db_week=5):
		return wm.check_waivers(self.out if out is None else out, db_rows, db_week, feed, list(manual))

	def test_1015_passes_with_the_feed_trade(self):
		with tempfile.TemporaryDirectory() as d:
			write_feed(d, "20261015T120001067768Z", load_feed_fixture())
			feed = wm.feed_faab_trades(2026, d)
		self.assertEqual(list(feed.values()), [(8, 4, 10, TRADE_DATE)])
		problems, info = self.check(feed=feed)
		self.assertEqual(problems, [])
		self.assertEqual((info["kept"], info["latest"], info["trades"]), (190, 6, feed))

	def test_mismatch_with_no_feed_trade_fails_naming_the_pair(self):
		problems, _ = self.check(feed={})
		self.assertEqual(problems, [
			"FAAB spent matches ESPN for only 12/14 teams after trades (ESPN minus expected: team 4 -10, team 8 +10); "
			"looks like $10 from ESPN team 8 to ESPN team 4 moved in a trade that neither the feed nor "
			"faab_adjustments.json shows"])

	def test_unavailable_feed_fails_and_says_so(self):
		problems, _ = self.check(feed=None)
		self.assertEqual(len(problems), 1)
		self.assertTrue(problems[0].endswith("faab_adjustments.json shows; no archived feed snapshot could be read"))

	def test_manual_adjustment_is_the_fallback(self):
		self.assertEqual(self.check(feed=None, manual=[(8, 4, 10, "2026-10-13 trade")])[0], [])

	def test_feed_and_manual_for_the_same_trade_double_count(self):
		problems, _ = self.check(feed=TRADE, manual=[(8, 4, 10, "dup")])
		self.assertIn("(ESPN minus expected: team 4 +10, team 8 -10); looks like $10 from ESPN team 4 to ESPN team 8", problems[0])

	def test_feed_trade_with_the_wrong_amount_fails(self):
		problems, _ = self.check(feed={"m": (8, 4, 5, TRADE_DATE)})
		self.assertIn("(ESPN minus expected: team 4 -5, team 8 +5); looks like $5 from ESPN team 8 to ESPN team 4", problems[0])

	def test_feed_trade_in_the_wrong_direction_fails(self):
		problems, _ = self.check(feed={"m": (4, 8, 10, TRADE_DATE)})
		self.assertIn("(ESPN minus expected: team 4 -20, team 8 +20); looks like $20 from ESPN team 8 to ESPN team 4", problems[0])

	def test_feed_trade_between_teams_that_already_match_fails(self):
		problems, _ = self.check(feed=dict(TRADE, x=(2, 3, 5, TRADE_DATE)))
		self.assertIn("only 12/14 teams after trades (ESPN minus expected: team 2 -5, team 3 +5)", problems[0])

	def test_three_team_mismatch_fails(self):
		out = swap(swap(self.out, "WAIVER only 12/14", "WAIVER only 11/14"), "\n[truncation]", "\n" + TEAM2 + "[truncation]")
		problems, _ = self.check(out, feed=TRADE)
		self.assertEqual(problems, ["FAAB spent matches ESPN for only 13/14 teams after trades (ESPN minus expected: team 2 +1)"])
		problems, _ = self.check(out, feed={})
		self.assertIn("only 11/14 teams after trades (ESPN minus expected: team 2 +1, team 4 -10, team 8 +10); "
		              "looks like $10 from ESPN team 8 to ESPN team 4", problems[0])

	def test_two_teams_that_dont_net_to_zero_fail_without_a_pair(self):
		out = swap(self.out, "spent 10; WAIVER 0 X", "spent 12; WAIVER 0 X")
		problems, _ = self.check(out, feed=TRADE)
		self.assertEqual(problems, ["FAAB spent matches ESPN for only 13/14 teams after trades (ESPN minus expected: team 8 +2)"])

	def test_missing_spent_figure_fails(self):
		out = swap(self.out, "spent 10; WAIVER 0 X", "spent None; WAIVER 0 X")
		problems, _ = self.check(out, feed=TRADE)
		self.assertEqual(problems, ["ESPN team 8 has no FAAB spent figure (None)"])

	def test_header_disagreeing_with_team_lines_is_unreadable(self):
		with self.assertRaisesRegex(wm.Unreadable, "^could not read the dry run checks$"):
			self.check(swap(self.out, "WAIVER only 12/14", "WAIVER only 13/14"), feed=TRADE)

	def test_1009_runs_still_pass(self):
		# the 10-13 trade wasn't in ESPN or the feed yet; the feed at the time had no 290 message
		for name, db_rows in (("20261009T204522Z_waivers_dry.txt", 139), ("20261009T211742Z_waivers_dry.txt", 142)):
			code, out = captured(name)
			self.assertIn("WAIVER only 14/14", out)
			self.assertEqual((code, self.check(out, feed={}, db_rows=db_rows)[0]), (0, []), name)

	def test_feed_trade_that_espn_does_not_show_yet_fails(self):
		_, out = captured("20261009T211742Z_waivers_dry.txt")
		problems, _ = self.check(out, feed=TRADE)
		self.assertIn("(ESPN minus expected: team 4 +10, team 8 -10)", problems[0])


# --------------------------------------------------------------------------- #
# reading the feed archive and faab_adjustments.json
# --------------------------------------------------------------------------- #
def load_feed_fixture():
	with open(os.path.join(FIX, "20261015_feed_trades.json"), encoding="utf-8") as f:
		return json.load(f)["topics"]


def write_feed(root, stamp, topics, status=200, page=0):
	folder = os.path.join(root, "2026")
	os.makedirs(folder, exist_ok=True)
	with gzip.open(os.path.join(folder, f"{stamp}_p{page:03d}_{status}.json.gz"), "wb") as f:
		f.write(json.dumps({"topics": topics}).encode("utf-8"))


class Feed(unittest.TestCase):
	def setUp(self):
		self.dir = tempfile.mkdtemp()
		self.topics = load_feed_fixture()
		self.assertEqual(sorted(m["messageTypeId"] for t in self.topics for m in t["messages"] if m["messageTypeId"] > 280),
		                 [284, 290], "feed fixture changed")

	def tearDown(self):
		shutil.rmtree(self.dir)

	def test_no_snapshot_is_unavailable(self):
		self.assertIsNone(wm.feed_faab_trades(2026, self.dir))

	def test_accepted_but_not_completed_trade_is_ignored(self):
		write_feed(self.dir, "20261013T180000000000Z", [t for t in self.topics if t["id"] != "topic-8"])
		self.assertEqual(wm.feed_faab_trades(2026, self.dir), {})

	def test_incomplete_run_is_skipped(self):
		write_feed(self.dir, "20261015T120001067768Z", self.topics)
		write_feed(self.dir, "20261015T120001067768Z", [], status=500, page=1)
		self.assertIsNone(wm.feed_faab_trades(2026, self.dir))

	def test_corrupt_page_is_skipped(self):
		os.makedirs(os.path.join(self.dir, "2026"))
		with open(os.path.join(self.dir, "2026", "20261015T120001067768Z_p000_200.json.gz"), "wb") as f:
			f.write(b"not gzip")
		self.assertIsNone(wm.feed_faab_trades(2026, self.dir))

	def test_trade_in_an_older_snapshot_survives_a_newer_one_without_it(self):
		write_feed(self.dir, "20261015T120001067768Z", self.topics)
		write_feed(self.dir, "20261022T120000000000Z", [])
		self.assertEqual(list(wm.feed_faab_trades(2026, self.dir).values()), [(8, 4, 10, TRADE_DATE)])

	def test_other_season_is_not_read(self):
		write_feed(self.dir, "20261015T120001067768Z", self.topics)
		self.assertIsNone(wm.feed_faab_trades(2025, self.dir))


class Adjustments(unittest.TestCase):
	def entries(self, *entries):
		d = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, d)
		path = os.path.join(d, "faab_adjustments.json")
		with open(path, "w", encoding="utf-8") as f:
			json.dump(list(entries), f)
		return path

	def test_absent_file_means_none(self):
		self.assertEqual(wm.faab_adjustments(2026, os.path.join(tempfile.gettempdir(), "no-such-dir", "x.json")), [])

	def test_entries_for_the_season(self):
		path = self.entries({"season": 2026, "from_espn_team": 8, "to_espn_team": 4, "amount": 10, "note": "trade"},
		                    {"season": 2025, "from_espn_team": 1, "to_espn_team": 2, "amount": 5, "note": "old"})
		self.assertEqual(wm.faab_adjustments(2026, path), [(8, 4, 10, "trade")])

	def test_malformed_entries_are_unreadable(self):
		good = {"season": 2026, "from_espn_team": 8, "to_espn_team": 4, "amount": 10, "note": "trade"}
		for bad in (dict(good, to_espn_team=8), dict(good, amount=0), dict(good, amount="10"), dict(good, note=" ")):
			with self.assertRaisesRegex(wm.Unreadable, "^faab_adjustments.json entry 0 is malformed$"):
				wm.faab_adjustments(2026, self.entries(bad))


# --------------------------------------------------------------------------- #
# teams (nfl_team_import.py)
# --------------------------------------------------------------------------- #
class Teams(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		code, cls.out = captured("20261113T000000Z_teams_dry.txt")
		assert code == 0 and '"league_rows_without_team": 13,' in cls.out, "11-13 teams fixture changed"

	def test_1113_passes(self):
		problems, info = wm.check_teams(self.out, 2026)
		self.assertEqual(problems, [])
		self.assertEqual((info["rows"], info["without"], info["league"], info["players"], info["warnings"]),
		                 (3258, 13, 2823, 1248, 0))

	def test_too_many_rows_without_a_team_fails(self):
		out = swap(self.out, '"league_rows_without_team": 13,', '"league_rows_without_team": 90,')
		self.assertEqual(wm.check_teams(out, 2026)[0], ["90/2823 league rows without an NFL team (limit 2%)"])

	def test_mass_delete_fails(self):
		out = swap(self.out, '"delete": 0\n    }\n  },', '"delete": 100\n    }\n  },')
		self.assertEqual(wm.check_teams(out, 2026)[0], ["100 of 3258 stored player_team_weeks rows would be removed"])

	def test_shrunken_player_pool_fails(self):
		out = swap(self.out, '"rows": 1248,', '"rows": 900,')
		self.assertEqual(wm.check_teams(out, 2026)[0], ["players: 900 rows vs 1248 stored"])

	def test_warnings_are_counted_not_fatal(self):
		out = swap(self.out, "No warnings.\n", "=== WARNINGS (1) ===\n  - nflverse roster_weekly_2026: HTTP 503, using the saved copy\n")
		problems, info = wm.check_teams(out, 2026)
		self.assertEqual((problems, info["warnings"]), ([], 1))

	def test_wrong_season_is_unreadable(self):
		with self.assertRaisesRegex(wm.Unreadable, "summary"):
			wm.check_teams(self.out, 2025)

	def test_missing_warnings_line_is_unreadable(self):
		with self.assertRaisesRegex(wm.Unreadable, "warnings"):
			wm.check_teams(swap(self.out, "No warnings.\n", ""), 2026)


# --------------------------------------------------------------------------- #
# standings (playoff_status_import.py)
# --------------------------------------------------------------------------- #
class Standings(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		code, cls.out = captured("20261127T000000Z_standings_dry.txt")
		assert code == 0 and '"through_week": 11,' in cls.out, "11-27 standings fixture changed"

	def test_1127_passes(self):
		problems, info = wm.check_standings(self.out, 2026, 14, None)
		self.assertEqual(problems, [])
		self.assertEqual((info["teams"], info["week"], info["clinched"], info["eliminated"], info["playoff_teams"],
		                  info["warnings"]), (14, 11, 4, 1, 9, 0))

	def test_same_week_again_passes(self):
		self.assertEqual(wm.check_standings(self.out, 2026, 14, 11)[0], [])

	def test_going_back_a_week_fails(self):
		self.assertEqual(wm.check_standings(self.out, 2026, 14, 12)[0],
		                 ["through week 11, but week 12 is already stored"])

	def test_team_count_change_fails(self):
		self.assertEqual(wm.check_standings(self.out, 2026, 12, None)[0], ["14 teams, expected 12"])

	def test_duplicate_seed_fails(self):
		out = swap(self.out, '        13,\n        14\n      ],', '        13,\n        13\n      ],')
		self.assertEqual(len(wm.check_standings(out, 2026, 14, None)[0]), 1)
		self.assertIn("seeds are not 1-14", wm.check_standings(out, 2026, 14, None)[0][0])

	def test_settings_changes_fail(self):
		out = swap(self.out, '"reseed": true', '"reseed": false')
		out = swap(out, '"reg_season_weeks": 13,', '"reg_season_weeks": 14,')
		self.assertEqual(wm.check_standings(out, 2026, 14, None)[0],
		                 ["14 regular-season weeks, expected 13", "playoffs no longer reseed each round (the bracket assumes they do)"])

	def test_new_clinch_type_is_a_warning_not_fatal(self):
		out = swap(self.out, "No warnings.\n", "=== WARNINGS (1) ===\n  - ESPN team 4: clinch type 'DIVISION' not seen before (stored as sent)\n")
		problems, info = wm.check_standings(out, 2026, 14, None)
		self.assertEqual((problems, info["warnings"]), ([], 1))

	def test_wrong_season_is_unreadable(self):
		with self.assertRaisesRegex(wm.Unreadable, "summary"):
			wm.check_standings(self.out, 2025, 14, None)

	def test_missing_warnings_line_is_unreadable(self):
		with self.assertRaisesRegex(wm.Unreadable, "warnings"):
			wm.check_standings(swap(self.out, "No warnings.\n", ""), 2026, 14, None)


# --------------------------------------------------------------------------- #
# records (scripts/records_season.py): the season's final standings
# --------------------------------------------------------------------------- #
# Endings of records_season.py runs; the Summary line format is tested in tests/test_records_season.py
OUT_INSERTED = ("Inserted the 14 rows of 2026: the site now shows the season as finished.\nWrote x\nWrote y\n"
                "Summary: 2026: inserted 14 rows; champion Ann, sacko Bob\n")
OUT_MATCH = ("The stored 2026 rows already match. Nothing to write.\n"
             "Summary: 2026: the 14 stored rows match; champion Ann, sacko Bob\n")
OUT_READY = "Run again with --sql ...\nSummary: 2026: ready to insert 14 rows; champion Ann, sacko Bob\n"
OUT_DIFFER = ("Run again with --sql ...\n"
              "Summary: 2026: 1 of 14 stored rows differ (final_standing, sacko); champion Ann, sacko Bob\n")
OUT_NOT_FINISHED = "2026 isn't finished: ESPN has no final ranks yet (rankCalculatedFinal is 0 until the season is over).\n"
OUT_ERROR = "ERROR: 2026: ESPN's final ranks are not 1-14: [1, 1, 3]\n"
TUE, THU = date(2027, 1, 5), date(2027, 1, 7)     # the 2026 final ends Monday 2027-01-04


class Records(unittest.TestCase):
	def test_due_on_a_thursday_whose_scores_step_passed(self):
		self.assertEqual([wm.records_due(TUE, True), wm.records_due(THU, True), wm.records_due(THU, False)],
		                 [False, True, False])

	def test_insert_is_ok_and_posts_the_undo(self):
		undo = "undo, as postgres: scripts\\rollback_records_2026.sql"
		self.assertEqual(wm.check_records(0, OUT_INSERTED, 2026, THU, None),
		                 ("ok", f"2026: inserted 14 rows; champion Ann, sacko Bob | {undo}",
		                  f"records: 2026: inserted 14 rows; champion Ann, sacko Bob ({undo})"))

	def test_rows_that_match_are_ok_and_quiet(self):
		self.assertEqual(wm.check_records(0, OUT_MATCH, 2026, THU, None),
		                 ("ok", "2026: the 14 stored rows match; champion Ann, sacko Bob", None))

	def test_finished_season_before_thursday_posts_when_the_rows_go_in(self):
		self.assertEqual(wm.check_records(4, OUT_READY, 2026, TUE, "Thursday's run"),
		                 ("ok", "2026: ready to insert 14 rows; champion Ann, sacko Bob | the rows go in on Thursday's run",
		                  "records: 2026: ready to insert 14 rows; champion Ann, sacko Bob; the rows go in on Thursday's run"))

	def test_apply_that_inserted_nothing_fails(self):
		self.assertEqual(wm.check_records(4, OUT_READY, 2026, THU, None)[0], "FAIL")

	def test_not_finished_is_a_skip_through_january(self):
		self.assertEqual(wm.check_records(2, OUT_NOT_FINISHED, 2026, date(2027, 1, 31), None),
		                 ("skip", OUT_NOT_FINISHED.strip(), None))

	def test_not_finished_after_january_fails(self):
		self.assertEqual(wm.check_records(2, OUT_NOT_FINISHED, 2026, date(2027, 2, 2), "Thursday's run"),
		                 ("FAIL", "2026 still has no final standings: " + OUT_NOT_FINISHED.strip(), None))

	def test_rows_that_differ_fail_and_name_the_fix(self):
		self.assertEqual(wm.check_records(3, OUT_DIFFER, 2026, TUE, "Thursday's run"),
		                 ("FAIL", "2026: 1 of 14 stored rows differ (final_standing, sacko); champion Ann, sacko Bob"
		                          " | fix by hand: scripts\\records_season.py --season 2026 --sql", None))

	def test_errors_and_unreadable_output_fail(self):
		self.assertEqual(wm.check_records(1, OUT_ERROR, 2026, THU, None), ("FAIL", "exit=1: " + OUT_ERROR.strip(), None))
		self.assertEqual(wm.check_records(0, "no summary\n", 2026, THU, None), ("FAIL", "exit=0: no summary", None))
		self.assertEqual(wm.check_records(5, OUT_MATCH, 2026, THU, None)[0], "FAIL")


class RecordsStep(unittest.TestCase):
	"""step_records with the database, the script and the log replaced by stubs."""

	def setUp(self):
		self.calls, self.lines = [], []
		self.recorded, self.playoffs, self.result = 0, True, (0, OUT_MATCH)

		def query(sql, *args):
			if "FROM records" in sql:
				return [{"n": self.recorded}]
			if "is_playoffs" in sql:
				return [{"x": self.playoffs}]
			raise AssertionError(f"unexpected query: {sql}")

		def run(step, label, args, timeout=1800):
			self.calls.append((label, args))
			return self.result

		for p in (mock.patch.object(wm, "query", query), mock.patch.object(wm, "run", run),
		          mock.patch.object(wm, "log", lambda step, status, detail: self.lines.append((step, status, detail))),
		          mock.patch.object(wm, "HEADS_UP", [])):
			p.start()
			self.addCleanup(p.stop)

	def test_thursday_inserts(self):
		self.result = (0, OUT_INSERTED)
		self.assertTrue(wm.step_records(2026, THU, True))
		self.assertEqual(self.calls, [("apply", [wm.RECORDS_SCRIPT, "--season", "2026", "--apply"])])
		self.assertEqual([l[1] for l in self.lines], ["ok"])
		self.assertEqual(len(wm.HEADS_UP), 1)

	def test_tuesday_only_checks(self):
		self.result = (4, OUT_READY)
		self.assertTrue(wm.step_records(2026, TUE, True))
		self.assertEqual(self.calls, [("check", [wm.RECORDS_SCRIPT, "--season", "2026"])])
		self.assertTrue(wm.HEADS_UP[0].endswith("the rows go in on Thursday's run"))

	def test_thursday_after_a_failed_scores_step_only_checks(self):
		self.result = (4, OUT_READY)
		self.assertTrue(wm.step_records(2026, THU, False))
		self.assertEqual(self.calls[0][0], "check")
		self.assertTrue(self.lines[0][2].endswith("the rows go in on next Thursday's run (scores failed)"))

	def test_no_script_run_before_the_playoffs(self):
		self.playoffs = False
		self.assertTrue(wm.step_records(2026, date(2026, 12, 10), True))
		self.assertEqual((self.calls, [l[1] for l in self.lines]), ([], ["skip"]))

	def test_off_season_with_rows_skips(self):
		self.recorded = 14
		self.assertTrue(wm.step_records(2026, date(2027, 3, 4), True))
		self.assertEqual((self.calls, [l[1] for l in self.lines]), ([], ["skip"]))

	def test_off_season_without_rows_keeps_trying(self):
		self.result = (0, OUT_INSERTED)
		self.assertTrue(wm.step_records(2026, date(2027, 2, 4), True))    # a Thursday
		self.assertEqual(self.calls[0][0], "apply")

	def test_rows_that_differ_fail_the_step(self):
		self.recorded, self.result = 14, (3, OUT_DIFFER)
		self.assertFalse(wm.step_records(2026, date(2027, 1, 12), True))
		self.assertEqual([l[1] for l in self.lines], ["FAIL"])


# Endings of league_recap.py --auto runs
OUT_POSTED = "**Rockwood · 2026 Week 14 · Play-in**\n...\n\nposted 2026 week 14\n"
OUT_NOTHING = "nothing new: 2026 week 14 is the last posted\n"
OUT_POST_FAILED = "ERROR: posting 2026 week 15 failed (HTTP 404); not recorded, so the next run tries again\n"


class RecapStep(unittest.TestCase):
	"""step_recap with the script and the log replaced by stubs."""

	def setUp(self):
		self.calls, self.lines, self.result = [], [], (0, OUT_POSTED)

		def run(step, label, args, timeout=1800):
			self.calls.append(args)
			return self.result

		for p in (mock.patch.object(wm, "run", run), mock.patch.object(wm, "NEW_WEEKS", []),
		          mock.patch.object(wm, "log", lambda step, status, detail: self.lines.append((step, status, detail))),
		          mock.patch.dict(os.environ, {"LEAGUE_WEBHOOK_URL": "https://discord.com/api/webhooks/1/x"})):
			p.start()
			self.addCleanup(p.stop)

	def test_exit_codes(self):
		self.assertEqual(wm.check_recap(0, OUT_POSTED), ("ok", "posted 2026 week 14"))
		self.assertEqual(wm.check_recap(2, OUT_NOTHING), ("skip", OUT_NOTHING.strip()))
		self.assertEqual(wm.check_recap(1, OUT_POST_FAILED), ("FAIL", "exit=1: " + OUT_POST_FAILED.strip()))

	def test_a_week_imported_this_run_is_passed_on(self):
		wm.NEW_WEEKS.append(14)
		self.assertTrue(wm.step_recap(2026, True))
		self.assertEqual(self.calls, [[wm.RECAP_SCRIPT, "--auto", "--season", "2026", "--new-week"]])
		self.assertEqual(self.lines, [("recap", "ok", "posted 2026 week 14")])

	def test_thursday_with_nothing_imported(self):
		self.result = (2, OUT_NOTHING)
		self.assertTrue(wm.step_recap(2026, True))
		self.assertEqual(self.calls, [[wm.RECAP_SCRIPT, "--auto", "--season", "2026"]])
		self.assertEqual(self.lines[0][1], "skip")

	def test_a_failed_post_fails_the_step(self):
		self.result = (1, OUT_POST_FAILED)
		self.assertFalse(wm.step_recap(2026, True))
		self.assertEqual(self.lines[0][1], "FAIL")

	def test_no_webhook_or_failed_scores_runs_nothing(self):
		self.assertTrue(wm.step_recap(2026, False))
		with mock.patch.dict(os.environ, {"LEAGUE_WEBHOOK_URL": ""}):
			self.assertTrue(wm.step_recap(2026, True))
		self.assertEqual((self.calls, [l[1] for l in self.lines]), ([], ["skip", "skip"]))
		self.assertEqual(self.lines[1][2], "LEAGUE_WEBHOOK_URL not set")


class ScoresStepNewWeeks(unittest.TestCase):
	"""step_scores records the weeks it stored for the first time, for the recap step."""

	def test_new_week_is_recorded(self):
		stored = [{"week": w, "matchups": 7, "box_rows": 126} for w in range(1, 14)]
		after = stored + [{"week": 14, "matchups": 3, "box_rows": 54}]
		snapshots = [stored, after]

		def query(sql, *args):
			if "espn_team_map" in sql:
				return [{"n": 14}]
			if "draft_picks" in sql:
				return [{"n": 224}]
			if "box_scores" in sql:
				return snapshots.pop(0)
			raise AssertionError(f"unexpected query: {sql}")

		info = {"weeks": list(range(1, 15)), "per_week": {**{w: 7 for w in range(1, 14)}, 14: 3}, "new_max": 14,
		        "db_max": 13, "rows_seen": 13 * 126 + 54, "slots_new": [], "slots_stored": 0}
		with mock.patch.object(wm, "query", query), mock.patch.object(wm, "run", lambda *a, **k: (0, "")), \
		     mock.patch.object(wm, "check_scores", lambda *a: ([], info)), \
		     mock.patch.object(wm, "latest_league_status", lambda season: None), \
		     mock.patch.object(wm, "log", lambda *a: None), mock.patch.object(wm, "NEW_WEEKS", []):
			self.assertTrue(wm.step_scores(2026, set()))
			self.assertEqual(wm.NEW_WEEKS, [14])


# --------------------------------------------------------------------------- #
# heads-up post and "new since the last ok run"
# --------------------------------------------------------------------------- #
class HeadsUp(unittest.TestCase):
	def setUp(self):
		self.sent = []
		env = {"NOTIFY_WEBHOOK_URL": "https://discord.com/api/webhooks/0/test", "HEALTHCHECK_URL": ""}
		for p in (mock.patch.dict(os.environ, env), mock.patch.object(wm, "RUN_LINES", ["line"]),
		          mock.patch.object(wm, "HEADS_UP", []), mock.patch.object(wm, "redacted", lambda t: t),
		          mock.patch.object(wm.requests, "post", lambda url, **k: self.sent.append(k["json"]) or mock.Mock())):
			p.start()
			self.addCleanup(p.stop)

	def test_clean_run_with_a_new_event_posts_one_line(self):
		wm.HEADS_UP.append("empty lineup slot wk5 team 6 (8 starters)")
		wm.notify([], None)
		self.assertEqual(self.sent, [{"content": "Rockwood weekly maintenance: ok, heads-up: empty lineup slot wk5 team 6 (8 starters)"}])

	def test_clean_run_without_events_posts_nothing(self):
		wm.notify([], None)
		self.assertEqual(self.sent, [])

	def test_failed_run_posts_the_usual_failure_not_the_heads_up(self):
		wm.HEADS_UP.append("empty lineup slot wk5 team 6 (8 starters)")
		wm.notify(["waivers"], None)
		self.assertEqual(self.sent, [{"content": "Rockwood weekly maintenance: FAILED: waivers\nline"}])

	def test_last_ok_reads_the_newest_ok_line_for_the_step(self):
		d = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, d)
		path = os.path.join(d, "weekly_maintenance.log")
		with open(path, "w", encoding="ascii") as f:
			f.write("2026-10-09T21:17:46Z waivers ok    periods 0-5 | transactions 142 (+0)\n"
			        "2026-10-15T12:00:21Z waivers FAIL  guardrail: ...\n"
			        "2026-10-15T12:00:16Z scores  ok    weeks 1-5\n")
		self.assertEqual(wm.last_ok("waivers", path), datetime(2026, 10, 9, 21, 17, 46, tzinfo=timezone.utc))
		self.assertIsNone(wm.last_ok("feed", path))
		self.assertGreater(TRADE_DATE, wm.last_ok("waivers", path).timestamp() * 1000)    # the 10-13 trade is new


if __name__ == "__main__":
	unittest.main()
