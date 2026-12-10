r"""
Draft value (app/draft_value.py), the steal and bust rule the Draft page and the Awards tab share,
applied to made-up rows, no database. The live endpoints are covered by test_api_smoke.py.

	venv\Scripts\python.exe -B -m unittest tests.test_draft_value -v
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from app.draft_value import GRID, Usual, bust, non_increasing, steal, values  # noqa: E402


class NonIncreasing(unittest.TestCase):
	def test_rates_per_week(self):
		self.assertEqual(non_increasing([(1, 1300, 100), (2, 900, 100)]), {1: 13.0, 2: 9.0})

	def test_a_later_key_never_rates_more(self):
		# round 3 scored more a week than round 2: the two pool, weighted by weeks
		got = non_increasing([(1, 1300, 100), (2, 900, 100), (3, 1000, 100), (4, 500, 100)])
		self.assertEqual(got, {1: 13.0, 2: 9.5, 3: 9.5, 4: 5.0})
		got = non_increasing([(1, 900, 100), (2, 800, 100), (3, 2400, 200)])    # 9, 8, 12: pools back to 1
		self.assertEqual(got, {1: 10.25, 2: 10.25, 3: 10.25})

	def test_a_key_without_weeks_is_left_out(self):
		self.assertEqual(non_increasing([(1, 1300, 100), (2, 0, 0)]), {1: 13.0})


class UsualCurve(unittest.TestCase):
	def test_the_mean_of_the_seasons_near_each_tier(self):
		u = Usual([(0.10, 10.0), (0.12, 8.0)])
		self.assertAlmostEqual(u.at(0.11), 9.0)          # both within 0.04
		self.assertAlmostEqual(u.at(0.07), 10.0)         # only 0.10
		self.assertAlmostEqual(u.at(0.16), 8.0)          # only 0.12

	def test_a_tier_without_seasons_takes_the_nearest(self):
		u = Usual([(0.10, 10.0), (0.12, 8.0)])
		self.assertAlmostEqual(u.at(0.01), 10.0)
		self.assertAlmostEqual(u.at(2.5), 8.0)

	def test_a_better_finish_never_usually_scores_less(self):
		u = Usual([(0.10, 5.0), (0.30, 9.0), (0.60, 2.0)])
		self.assertTrue(all(a >= b for a, b in zip(u.points, u.points[1:])))
		self.assertAlmostEqual(u.at(0.10), u.at(0.30))   # pooled

	def test_between_tiers_it_interpolates_and_the_ends_hold(self):
		u = Usual([(t / 100, 30.0 - t / 10) for t in range(1, 301)])    # 29.9 at 0.01 down to 0.0 at 3.00
		self.assertAlmostEqual(u.at(0.505), (u.at(0.50) + u.at(0.51)) / 2)
		self.assertEqual(u.at(0.001), u.points[0])
		self.assertEqual(u.at(9.0), u.points[-1])

	def test_tier_of_reads_the_curve_backwards(self):
		u = Usual([(t / 100, 30.0 - t / 10) for t in range(1, 301)])
		for tier in (0.2, 0.55, 1.37):
			self.assertAlmostEqual(u.tier_of(u.at(tier), 0.05), tier, places=6)

	def test_above_a_usual_number_one_is_a_number_one(self):
		u = Usual([(t / 100, 30.0 - t / 10) for t in range(1, 301)])
		self.assertEqual(u.tier_of(100.0, 0.05), 0.05)
		self.assertEqual(u.tier_of(u.at(0.05), 0.05), 0.05)

	def test_below_the_whole_curve_is_the_last_tier(self):
		u = Usual([(0.10, 10.0), (0.50, 4.0)])
		self.assertEqual(u.tier_of(1.0, 0.10), GRID[-1])


def pool_rows(season, position, points):
	return [{"season": season, "espn_player_id": f"{position}{season}-{i}", "position": position, "points": p}
			for i, p in enumerate(points)]


def pick(season, overall, rnd, position, i, keeper=False):
	"""A pick of the i-th player (0 = most points) in pool_rows(season, position, ...)."""
	return {"season": season, "overall_pick": overall, "round_num": rnd, "espn_player_id": f"{position}{season}-{i}",
			"position": position, "is_keeper": keeper}


class Values(unittest.TestCase):
	WEEKS = 10
	RB = [20.0 * (12 - i) for i in range(12)]              # 240, 220, ... 20: 4 start a week, so RB1 is tier 0.25

	def league(self, picks, seasons=(2020,), qb_scale=2.0):
		pool, starters = [], []
		for s in seasons:
			for pos, scale in (("QB", qb_scale), ("RB", 1.0), ("WR", 1.0), ("TE", 0.5)):
				pool += pool_rows(s, pos, [x * scale for x in self.RB])
				starters.append({"season": s, "position": pos, "per_week": 4.0})
		return values(pool, starters, [{"season": s, "weeks": self.WEEKS} for s in seasons], picks)

	def test_positions_share_one_scale(self):
		# QBs score twice what RBs do and TEs half: the second-best of each is worth the same
		got = self.league([pick(2020, 30, 3, "QB", 1), pick(2020, 31, 3, "RB", 1), pick(2020, 32, 3, "TE", 1)])
		self.assertEqual(len({v["value"] for v in got.values()}), 1, got)

	def test_a_better_finish_is_worth_more_in_the_same_round(self):
		got = self.league([pick(2020, 30, 3, "RB", 0), pick(2020, 31, 3, "RB", 5), pick(2020, 32, 3, "QB", 9)])
		self.assertGreater(got[(2020, 30)]["value"], got[(2020, 31)]["value"])
		self.assertGreater(got[(2020, 31)]["value"], got[(2020, 32)]["value"])

	def test_an_earlier_round_costs_more(self):
		# the same finish in two seasons: picked in round 1, where picks are usually worth more, and round 2
		picks = [pick(2020, 1, 1, "RB", 0), pick(2020, 2, 1, "RB", 1),
				 pick(2021, 15, 2, "RB", 1), pick(2021, 16, 2, "RB", 9)]
		got = self.league(picks, seasons=(2020, 2021))
		self.assertGreater(got[(2021, 15)]["value"], got[(2020, 2)]["value"])

	def test_finish_at_his_position(self):
		got = self.league([pick(2020, 1, 1, "RB", 0), pick(2020, 40, 4, "WR", 3), pick(2020, 50, 5, "QB", 11)])
		self.assertEqual([got[(2020, k)]["pos_rank"] for k in (1, 40, 50)], [1, 4, 12])

	def test_a_pick_who_never_played_finishes_last(self):
		p = {**pick(2020, 160, 16, "RB", 0), "espn_player_id": "nobody"}
		got = self.league([p])
		self.assertEqual(got[(2020, 160)]["pos_rank"], 13)     # after all 12 RBs with points

	def test_kickers_and_defenses_get_no_value(self):
		picks = [{**pick(2020, 150, 15, "RB", 0), "position": "K"}, {**pick(2020, 151, 15, "RB", 0), "position": "D/ST"},
				 pick(2020, 152, 15, "RB", 0)]
		self.assertEqual(list(self.league(picks)), [(2020, 152)])

	def test_a_season_without_weeks_gets_no_value(self):
		self.assertEqual(values([], [], [], [pick(2030, 1, 1, "RB", 0)]), {})


class StealAndBust(unittest.TestCase):
	def p(self, overall, value, keeper=False):
		return {"overall_pick": overall, "value": value, "is_keeper": keeper}

	def test_the_steal_is_the_highest_value_keepers_included(self):
		picks = [self.p(1, -50.0), self.p(80, 120.0, keeper=True), self.p(90, 100.0), self.p(100, None)]
		self.assertEqual(steal(picks)["overall_pick"], 80)

	def test_the_bust_is_the_lowest_value_keepers_included(self):
		picks = [self.p(1, -50.0), self.p(5, -80.0, keeper=True), self.p(100, None)]
		self.assertEqual(bust(picks)["overall_pick"], 5)
		self.assertEqual(bust(picks[:1] + picks[2:])["overall_pick"], 1)

	def test_equal_values_go_to_the_earlier_pick(self):
		picks = [self.p(90, 100.0), self.p(80, 100.0), self.p(20, -10.0), self.p(10, -10.0)]
		self.assertEqual((steal(picks)["overall_pick"], bust(picks)["overall_pick"]), (80, 10))

	def test_none_without_values(self):
		self.assertEqual((steal([self.p(1, None)]), bust([])), (None, None))


if __name__ == "__main__":
	unittest.main()
