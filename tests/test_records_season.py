r"""
scripts/records_season.py: a season's records rows (regular-season columns) built from its games, and
the data-fix SQL for stored rows that differ. No database or ESPN.

	venv\Scripts\python.exe -B -m unittest tests.test_records_season -v
"""

import os
import sys
import unittest
from decimal import Decimal

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from records_season import Untrusted, build_rows, changes, espn_mismatches, fix_sql  # noqa: E402


def games(*teams, n=13):
	return [{"team_id": t, "owner": o, "games": n, "wins": w, "losses": l, "draws": d,
	         "points_for": Decimal(pf), "points_against": Decimal(pa)} for t, o, w, l, d, pf, pa in teams]


TWO = games((1, "a", 8, 5, 0, "1400.5", "1300"), (2, "b", 5, 7, 1, "1300.25", "1400.75"))


def stored(team_id, row_id, **over):
	base = {1: dict(wins=8, losses=5, draws=0, points_for=Decimal("1400.50"), points_against=Decimal("1300.00"),
	                most_points=True),
	        2: dict(wins=5, losses=7, draws=1, points_for=Decimal("1300.25"), points_against=Decimal("1400.75"),
	                most_points=False)}[team_id]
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
		with self.assertRaisesRegex(Untrusted, "not complete.*b"):
			build_rows(TWO[:1] + games((2, "b", 5, 7, 0, "1300", "1400"), n=12), 13, [1, 2])

	def test_missing_team_stops(self):
		with self.assertRaisesRegex(Untrusted, "not the season's teams"):
			build_rows(TWO, 13, [1, 2, 3])


class Espn(unittest.TestCase):
	def test_agrees_within_half_a_cent(self):
		rows = build_rows(TWO, 13, [1, 2])
		espn = {1: (8, 5, 0, Decimal("1400.5"), Decimal("1300.0")), 2: (5, 7, 1, Decimal("1300.25"), Decimal("1400.75"))}
		self.assertEqual(espn_mismatches(rows, espn), [])
		espn[2] = (6, 6, 1, Decimal("1300.25"), Decimal("1400.75"))
		self.assertEqual(len(espn_mismatches(rows, espn)), 1)
		del espn[1]
		self.assertIn("missing", espn_mismatches(rows, espn)[0])


class Changes(unittest.TestCase):
	def test_only_differing_rows(self):
		rows = build_rows(TWO, 13, [1, 2])
		self.assertEqual(changes(rows, [stored(1, 11), stored(2, 12)]), [])
		fixes = changes(rows, [stored(1, 11), stored(2, 12, wins=6, points_against=Decimal("1400.00"))])
		self.assertEqual([(s["id"], sorted(d)) for s, d in fixes], [(12, ["points_against", "wins"])])

	def test_duplicate_or_missing_rows_stop(self):
		rows = build_rows(TWO, 13, [1, 2])
		with self.assertRaisesRegex(Untrusted, "two records rows"):
			changes(rows, [stored(1, 11), stored(1, 13), stored(2, 12)])
		with self.assertRaisesRegex(Untrusted, "stored rows are for teams"):
			changes(rows, [stored(1, 11)])


class FixSql(unittest.TestCase):
	def setUp(self):
		rows = build_rows(TWO, 13, [1, 2])
		self.fixes = changes(rows, [stored(1, 11), stored(2, 12, wins=6, most_points=None)])
		self.owners = {1: "a", 2: "b"}

	def test_forward_checks_old_values_and_rehearses(self):
		sql = fix_sql(2030, self.owners, self.fixes)
		self.assertIn("UPDATE records SET wins = 5, losses = 7, draws = 1, points_for = 1300.25, "
		              "points_against = 1400.75, most_points = false", sql)
		self.assertIn("WHERE id = 12 AND season = 2030 AND team_id = 2", sql)
		self.assertIn("wins IS NOT DISTINCT FROM 6", sql)
		self.assertIn("most_points IS NOT DISTINCT FROM NULL", sql)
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


if __name__ == "__main__":
	unittest.main()
