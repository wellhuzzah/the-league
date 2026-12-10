r"""
scripts/records_season.py: a season's records rows built from its games and ESPN's final ranks, the
data-fix SQL for stored rows that differ, the INSERT (and its rollback) for a season just finished, and
what --apply runs and leaves behind. No database or ESPN.

	venv\Scripts\python.exe -B -m unittest tests.test_records_season -v
"""

import os
import sys
import unittest
from decimal import Decimal

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from records_season import (NotFinished, Untrusted, build_rows, by_standing, changes, do_block,  # noqa: E402
                            espn_mismatches, fix_sql, insert_body, insert_sql, literal, pair_paths,
                            playoff_columns, summary_line)


def games(*teams, n=13):
	return [{"team_id": t, "owner": o, "games": n, "wins": w, "losses": l, "draws": d,
	         "points_for": Decimal(pf), "points_against": Decimal(pa)} for t, o, w, l, d, pf, pa in teams]


TWO = games((1, "a", 8, 5, 0, "1400.5", "1300"), (2, "b", 5, 7, 1, "1300.25", "1400.75"))
THREE = TWO + games((3, "c", 6, 7, 0, "1200", "1250"))


def final(home, away, winner, week=17):
	"""The FINAL query's rows: the season's last winners-bracket week, one game."""
	return [{"week": week, "home_team_id": home, "away_team_id": away, "winner_team_id": winner}]


def finished(teams, ranks, game=None, last_week=17):
	rows = build_rows(teams, 13, [g["team_id"] for g in teams])
	playoff_columns(rows, ranks, final(1, 2, 1) if game is None else game, last_week)
	return rows


def stored(team_id, row_id, **over):
	base = {1: dict(wins=8, losses=5, draws=0, points_for=Decimal("1400.50"), points_against=Decimal("1300.00"),
	                most_points=True, final_standing=1, championship=True, sacko=False),
	        2: dict(wins=5, losses=7, draws=1, points_for=Decimal("1300.25"), points_against=Decimal("1400.75"),
	                most_points=False, final_standing=2, championship=False, sacko=True)}[team_id]
	return {"id": row_id, "team_id": team_id, **base, **over}


class BuildRows(unittest.TestCase):
	def test_rows_and_most_points(self):
		rows = build_rows(TWO, 13, [1, 2])
		self.assertEqual((rows[1]["wins"], rows[1]["points_for"], rows[1]["most_points"]), (8, Decimal("1400.50"), True))
		self.assertEqual((rows[2]["draws"], rows[2]["most_points"]), (1, False))

	def test_tie_for_most_points_stops(self):
		with self.assertRaisesRegex(Untrusted, "tie"):
			build_rows(games((1, "a", 8, 5, 0, "1400", "1"), (2, "b", 5, 8, 0, "1400.00", "1")), 13, [1, 2])

	def test_incomplete_season_stops(self):
		with self.assertRaisesRegex(NotFinished, "not complete.*b"):
			build_rows(TWO[:1] + games((2, "b", 5, 7, 0, "1300", "1400"), n=12), 13, [1, 2])

	def test_missing_team_stops(self):
		with self.assertRaisesRegex(Untrusted, "not the season's teams"):
			build_rows(TWO, 13, [1, 2, 3])


class Espn(unittest.TestCase):
	def test_agrees_within_half_a_cent(self):
		rows = build_rows(TWO, 13, [1, 2])
		espn = {1: (8, 5, 0, Decimal("1400.5"), Decimal("1300.0"), 1), 2: (5, 7, 1, Decimal("1300.25"), Decimal("1400.75"), 2)}
		self.assertEqual(espn_mismatches(rows, espn), [])
		espn[2] = (6, 6, 1, Decimal("1300.25"), Decimal("1400.75"), 2)
		self.assertEqual(len(espn_mismatches(rows, espn)), 1)
		del espn[1]
		self.assertIn("missing", espn_mismatches(rows, espn)[0])


class PlayoffColumns(unittest.TestCase):
	def test_ranks_and_flags(self):
		rows = finished(THREE, {1: 2, 2: 3, 3: 1}, final(3, 1, 3))
		self.assertEqual({t: (r["final_standing"], r["championship"], r["sacko"]) for t, r in rows.items()},
		                 {1: (2, False, False), 2: (3, False, True), 3: (1, True, False)})
		self.assertTrue(rows[1]["most_points"])  # the regular season's top PF, whatever the playoffs did

	def test_not_finished_until_espn_has_final_ranks(self):
		with self.assertRaisesRegex(NotFinished, "no final ranks"):
			finished(THREE, {1: 0, 2: 0, 3: 0})
		with self.assertRaisesRegex(NotFinished, "no final ranks"):
			finished(THREE, {})

	def test_not_finished_until_the_final_is_stored(self):
		ranks = {1: 1, 2: 3, 3: 2}
		with self.assertRaisesRegex(NotFinished, "no winners-bracket games"):
			finished(THREE, ranks, [])
		semis = final(1, 2, 1, week=16) + final(3, 4, 3, week=16)
		with self.assertRaisesRegex(NotFinished, "has 2 games"):
			finished(THREE, ranks, semis, last_week=16)
		with self.assertRaisesRegex(NotFinished, "last week stored is 17"):
			finished(THREE, ranks, final(1, 3, 1, week=14))  # e.g. only a play-in game

	def test_some_ranks_still_zero_is_not_finished(self):
		# zero is ESPN's "not yet"; the maintenance run must wait, not raise an alarm
		with self.assertRaisesRegex(NotFinished, "final ranks for only 2 of 3 teams"):
			finished(THREE, {1: 1, 2: 0, 3: 2})
		with self.assertRaisesRegex(NotFinished, "final ranks for only 2 of 3 teams"):
			finished(THREE, {1: 1, 3: 2})

	def test_bad_ranks_stop(self):
		for ranks in ({1: 1, 2: 1, 3: 3}, {1: 1, 2: 2, 3: 4}, {1: 2, 2: 3, 3: 4}):
			with self.assertRaisesRegex(Untrusted, "not 1-3") as cm:
				finished(THREE, ranks)
			self.assertNotIsInstance(cm.exception, NotFinished)

	def test_champion_won_the_final_and_runner_up_lost_it(self):
		with self.assertRaisesRegex(Untrusted, "winner \\(team 3\\) 2 and its loser \\(team 1\\) 1, not 1 and 2"):
			finished(THREE, {1: 1, 2: 3, 3: 2}, final(3, 1, 3))
		with self.assertRaisesRegex(Untrusted, "not 1 and 2"):
			finished(THREE, {1: 1, 2: 2, 3: 3}, final(1, 3, 1))  # 3 lost the final but ESPN has 2 second
		with self.assertRaisesRegex(Untrusted, "no winner"):
			finished(THREE, {1: 1, 2: 3, 3: 2}, final(1, 3, None))


class Literal(unittest.TestCase):
	def test_points_keep_tenths_like_the_stored_rows(self):
		self.assertEqual([literal(Decimal(v)) for v in ("1500.80", "1300.25", "1500", "1500.804", "0.05")],
		                 ["1500.8", "1300.25", "1500.0", "1500.8", "0.05"])
		self.assertEqual([literal(v) for v in (True, False, None, 14)], ["true", "false", "NULL", "14"])


class Changes(unittest.TestCase):
	def test_only_differing_rows(self):
		rows = finished(TWO, {1: 1, 2: 2})
		self.assertEqual(changes(rows, [stored(1, 11), stored(2, 12)]), [])
		fixes = changes(rows, [stored(1, 11), stored(2, 12, wins=6, points_against=Decimal("1400.00"))])
		self.assertEqual([(s["id"], sorted(d)) for s, d in fixes], [(12, ["points_against", "wins"])])

	def test_playoff_columns_compared(self):
		rows = finished(TWO, {1: 1, 2: 2})
		fixes = changes(rows, [stored(1, 11, championship=False), stored(2, 12, final_standing=3, sacko=False)])
		self.assertEqual([(s["id"], sorted(d)) for s, d in fixes],
		                 [(11, ["championship"]), (12, ["final_standing", "sacko"])])

	def test_duplicate_or_missing_rows_stop(self):
		rows = finished(TWO, {1: 1, 2: 2})
		with self.assertRaisesRegex(Untrusted, "two records rows"):
			changes(rows, [stored(1, 11), stored(1, 13), stored(2, 12)])
		with self.assertRaisesRegex(Untrusted, "stored rows are for teams"):
			changes(rows, [stored(1, 11)])


class FixSql(unittest.TestCase):
	def setUp(self):
		rows = finished(TWO, {1: 1, 2: 2})
		self.fixes = changes(rows, [stored(1, 11), stored(2, 12, wins=6, most_points=None)])
		self.owners = {1: "a", 2: "b"}

	def test_forward_checks_old_values_and_rehearses(self):
		sql = fix_sql(2030, self.owners, self.fixes)
		self.assertIn("UPDATE records SET wins = 5, losses = 7, draws = 1, points_for = 1300.25, "
		              "points_against = 1400.75, most_points = false, final_standing = 2, championship = false, "
		              "sacko = true", sql)
		self.assertIn("WHERE id = 12 AND season = 2030 AND team_id = 2", sql)
		self.assertIn("wins IS NOT DISTINCT FROM 6", sql)
		self.assertIn("most_points IS NOT DISTINCT FROM NULL", sql)
		self.assertIn("sacko IS NOT DISTINCT FROM true", sql)
		self.assertIn("IF NOT FOUND THEN RAISE EXCEPTION", sql)
		self.assertIn("--   id 12 b: wins 6 -> 5, most_points NULL -> false", sql)
		self.assertLess(sql.index("\\if :{?commit}"), sql.index("ROLLBACK;"))
		self.assertNotIn("id = 11", sql)

	def test_rollback_is_the_reverse(self):
		sql = fix_sql(2030, self.owners, self.fixes, undo=True)
		self.assertIn("UPDATE records SET wins = 6, losses = 7, draws = 1, points_for = 1300.25, "
		              "points_against = 1400.75, most_points = NULL", sql)
		self.assertIn("wins IS NOT DISTINCT FROM 5", sql)
		self.assertIn("most_points IS NOT DISTINCT FROM false", sql)
		self.assertTrue(sql.startswith("-- rollback_records_2030.sql: undo of the fix to records 2030"))


class InsertSql(unittest.TestCase):
	def setUp(self):
		self.rows = finished(THREE, {1: 2, 2: 3, 3: 1}, final(3, 1, 3))

	def test_insert_every_row_once_champion_first(self):
		sql = insert_sql(2030, self.rows)
		self.assertTrue(sql.startswith("-- records_2030.sql: insert the 3 records rows of 2030, the season just finished."))
		self.assertIn("IF EXISTS (SELECT 1 FROM records WHERE season = 2030) THEN\n"
		              "\t\tRAISE EXCEPTION 'records already has rows for 2030';", sql)
		self.assertIn("INSERT INTO records (season, team_id, wins, losses, draws, points_for, points_against, "
		              "most_points, final_standing, championship, sacko)", sql)
		champ = sql.index("(2030, 3, 6, 7, 0, 1200.0, 1250.0, false, 1, true, false)")
		second = sql.index("(2030, 1, 8, 5, 0, 1400.5, 1300.0, true, 2, false, false)")
		sacko = sql.index("(2030, 2, 5, 7, 1, 1300.25, 1400.75, false, 3, false, true);")
		self.assertLess(champ, second)
		self.assertLess(second, sacko)
		self.assertIn("IF n <> 3 THEN RAISE EXCEPTION 'inserted % rows, expected 3', n; END IF;", sql)
		self.assertIn("DO $$\nDECLARE n integer;\nBEGIN\n", sql)
		self.assertIn("--    1. c (team 3): 6-7-0, 1200.0/1250.0, champion", sql)
		self.assertIn("--    3. b (team 2): 5-7-1, 1300.25/1400.75, sacko", sql)
		self.assertIn("--    2. a (team 1): 8-5-0, 1400.5/1300.0, most points", sql)
		self.assertLess(sql.index("\\if :{?commit}"), sql.index("ROLLBACK;"))
		self.assertNotIn("DELETE", sql)

	def test_rollback_deletes_exactly_the_inserted_rows(self):
		sql = insert_sql(2030, self.rows, undo=True)
		self.assertTrue(sql.startswith("-- rollback_records_2030.sql: delete the 3 records rows of 2030, "
		                               "which scripts\\records_2030.sql inserted."))
		self.assertIn("DELETE FROM records WHERE season = 2030 AND team_id = 2\n"
		              "\t   AND wins IS NOT DISTINCT FROM 5 AND losses IS NOT DISTINCT FROM 7 AND draws IS NOT DISTINCT "
		              "FROM 1 AND points_for IS NOT DISTINCT FROM 1300.25 AND points_against IS NOT DISTINCT FROM 1400.75 "
		              "AND most_points IS NOT DISTINCT FROM false AND final_standing IS NOT DISTINCT FROM 3 AND "
		              "championship IS NOT DISTINCT FROM false AND sacko IS NOT DISTINCT FROM true;", sql)
		self.assertEqual(sql.count("GET DIAGNOSTICS n = ROW_COUNT;"), 3)
		self.assertIn("IF n <> 1 THEN RAISE EXCEPTION 'records 2030, team 2: % rows as inserted, expected 1', n;", sql)
		self.assertIn("RAISE EXCEPTION 'records has 2030 rows that records_2030.sql did not insert';", sql)
		self.assertNotIn("INSERT", sql)
		self.assertLess(sql.index("\\if :{?commit}"), sql.index("ROLLBACK;"))

	def test_apply_runs_the_files_do_block(self):
		# --apply executes this block itself; the file it then writes must carry the very same block
		block = do_block(insert_body(2030, by_standing(self.rows)), declare="DECLARE n integer;")
		self.assertTrue(block.startswith("DO $$\nDECLARE n integer;\nBEGIN\n\tIF EXISTS (SELECT 1 FROM records WHERE season = 2030)"))
		self.assertTrue(block.endswith("IF n <> 3 THEN RAISE EXCEPTION 'inserted % rows, expected 3', n; END IF;\nEND $$;"))
		self.assertIn("\nBEGIN;\n" + block + "\n\\if :{?commit}", insert_sql(2030, self.rows, applied=True))
		self.assertNotIn("COMMIT", block)
		self.assertNotIn("ROLLBACK", block)

	def test_applied_files_say_so_and_change_nothing_else(self):
		for undo in (False, True):
			plain, applied = insert_sql(2030, self.rows, undo), insert_sql(2030, self.rows, undo, applied=True)
			extra = [l for l in applied.splitlines() if l not in plain.splitlines()]
			self.assertEqual(len(extra), 1)
			self.assertTrue(extra[0].startswith("-- records_season.py --apply inserted the rows on "))
			self.assertIn("This file undoes that, as postgres." if undo else "This file is the record of it", extra[0])
			self.assertEqual([l for l in applied.splitlines() if l != extra[0]], plain.splitlines())


class Summary(unittest.TestCase):
	def test_last_line_names_the_state_champion_and_sacko(self):
		rows = finished(THREE, {1: 2, 2: 3, 3: 1}, final(3, 1, 3))
		# weekly_maintenance.check_records reads this line: tests/test_guardrails.py uses the same format
		self.assertEqual(summary_line(2030, rows, "inserted 3 rows"), "Summary: 2030: inserted 3 rows; champion c, sacko b")

	def test_pair_paths(self):
		self.assertEqual([os.path.basename(p) for p in pair_paths(2030, "x")],
		                 ["records_2030.sql", "rollback_records_2030.sql"])


if __name__ == "__main__":
	unittest.main()
