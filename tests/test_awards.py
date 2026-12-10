r"""
Season awards (app/routers/awards.py): the rules applied to made-up rows, no database. The live
endpoint is covered by test_api_smoke.py.

	venv\Scripts\python.exe -B -m unittest tests.test_awards -v
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from dotenv import dotenv_values  # noqa: E402

# app.database refuses to import without a database URL, though nothing here connects. Set one only
# for the import, so a placeholder never reaches test_api_smoke run in the same process.
_set_here = "API_DATABASE_URL" not in os.environ
os.environ.setdefault("API_DATABASE_URL", dotenv_values(os.path.join(ROOT, ".env")).get("API_DATABASE_URL") or "unset")

from app.routers.awards import (  # noqa: E402
	TOILET_TIER, best_lineup, draft_awards, game_awards, lineup_awards, luck_awards, position_rates, round_rates,
)

if _set_here:
	del os.environ["API_DATABASE_URL"]

REG, TOILET, PO = None, TOILET_TIER, "WINNERS_BRACKET"


def game(week, owner, score, opp_score, result, tier=REG, team_id=None, opp="opp", opp_id=99):
	return {"week": week, "is_playoffs": tier is not None, "playoff_tier": tier,
			"team_id": team_id if team_id is not None else hash(owner) % 1000, "owner": owner,
			"opp_id": opp_id, "opponent": opp, "score": score, "opp_score": opp_score,
			"adjustment": 0, "opp_adjustment": 0, "result": result}


def spot(team_id, week, position, points, starter, slot=None):
	return {"team_id": team_id, "week": week, "position": position, "points_scored": points,
			"is_starter": starter, "lineup_slot": slot if slot is not None else (0 if starter else 20)}


def full_lineup(team_id, week, pts=10):
	"""Nine starters, one per slot, each scoring pts."""
	return [spot(team_id, week, p, pts, True) for p in ("QB", "RB", "RB", "WR", "WR", "TE", "RB", "D/ST", "K")]


class BestLineup(unittest.TestCase):
	def test_fills_each_slot_then_the_best_leftover_at_flex(self):
		players = [("QB", 20), ("QB", 25), ("RB", 10), ("RB", 12), ("RB", 8), ("WR", 15), ("WR", 3),
				   ("WR", 9), ("TE", 6), ("TE", 7), ("D/ST", 5), ("K", 4), ("K", 9)]
		# QB 25, RB 12+10, WR 15+9, TE 7, D/ST 5, K 9; flex: best of RB 8, WR 3, TE 6 = 8
		self.assertEqual(best_lineup(players), 25 + 22 + 24 + 7 + 5 + 9 + 8)

	def test_qb_kicker_and_dst_never_play_flex(self):
		players = [("QB", 30), ("QB", 28), ("K", 12), ("K", 11), ("D/ST", 9), ("D/ST", 8), ("RB", 1)]
		self.assertEqual(best_lineup(players), 30 + 12 + 9 + 1)

	def test_an_empty_slot_adds_nothing(self):
		self.assertEqual(best_lineup([]), 0)
		self.assertEqual(best_lineup([("TE", 4), ("TE", 6)]), 6 + 4)   # TE, then the other TE at flex


class Games(unittest.TestCase):
	def test_the_toilet_bowl_counts_for_none_of_them(self):
		rows = [
			game(1, "a", 120, 100, "W"), game(1, "b", 100, 120, "L"),
			game(15, "c", 180, 10, "W", TOILET), game(15, "d", 10, 180, "L", TOILET),
		]
		got = game_awards(rows)
		self.assertEqual((got["high_score"]["owner"], got["high_score"]["score"]), ("a", 120))
		self.assertEqual((got["low_score"]["owner"], got["low_score"]["score"]), ("b", 100))
		for k in ("high_score", "low_score", "blowout", "closest", "heartbreaker", "ugly_win"):
			self.assertNotIn(got[k]["owner"], ("c", "d"), k)
		self.assertEqual(got["blowout"]["owner"], "a")

	def test_a_season_of_only_toilet_games_has_no_game_awards(self):
		rows = [game(15, "c", 180, 10, "W", TOILET), game(15, "d", 10, 180, "L", TOILET)]
		self.assertEqual(set(game_awards(rows).values()), {None})

	def test_playoff_games_count(self):
		rows = [game(1, "a", 100, 90, "W"), game(14, "b", 150, 50, "W", PO)]
		self.assertEqual(game_awards(rows)["blowout"]["owner"], "b")

	def test_blowout_needs_both_scores_and_closest_needs_unequal_ones(self):
		rows = [
			game(1, "a", 90, 0, "W"),         # forfeit-like: not a blowout
			game(2, "b", 100, 60, "W"),
			game(3, "c", 100, 100, "W"),      # ESPN tiebreak winner: not the closest game
			game(4, "d", 101, 100.5, "W"),
		]
		got = game_awards(rows)
		self.assertEqual(got["blowout"]["owner"], "b")
		self.assertEqual(got["closest"]["owner"], "d")

	def test_heartbreaker_and_ugly_win(self):
		rows = [
			game(1, "a", 140, 141, "L"), game(2, "b", 150, 152, "L"),
			game(3, "c", 60, 0, "W"),         # beat a team that didn't score: not an ugly win
			game(4, "d", 65, 50, "W"), game(5, "e", 70, 40, "W"),
		]
		got = game_awards(rows)
		self.assertEqual(got["heartbreaker"]["owner"], "b")
		self.assertEqual(got["ugly_win"]["owner"], "d")

	def test_equal_values_go_to_the_earlier_week_then_owner(self):
		rows = [game(2, "a", 150, 90, "W"), game(3, "b", 150, 80, "W"), game(1, "z", 150, 70, "W")]
		rows.sort(key=lambda r: (r["week"], r["owner"]))   # the query's order
		self.assertEqual(game_awards(rows)["high_score"]["owner"], "z")

	def test_no_games_no_awards(self):
		self.assertEqual(set(game_awards([]).values()), {None})


class Luck(unittest.TestCase):
	def test_luckiest_first_and_most_bullshit_the_first_lowest(self):
		luck = [   # season_luck() order: luck DESC, actual wins DESC, owner
			{"team_id": 1, "owner": "a", "actual_wins": 9, "expected_wins": 6.5, "luck": 2.5},
			{"team_id": 2, "owner": "b", "actual_wins": 7, "expected_wins": 9, "luck": -2},
			{"team_id": 3, "owner": "c", "actual_wins": 6, "expected_wins": 8, "luck": -2},
		]
		got = luck_awards(luck)
		self.assertEqual(got["luckiest"]["owner"], "a")
		self.assertEqual(got["most_bullshit"]["owner"], "b")   # as the Season page's stamp picks it
		self.assertEqual(luck_awards([]), {"luckiest": None, "most_bullshit": None})


class Lineups(unittest.TestCase):
	def test_points_left_on_the_bench_and_a_loss_the_best_lineup_wins(self):
		box = full_lineup(1, 1) + [spot(1, 1, "WR", 30, False)]       # a 30-point WR on the bench
		box += full_lineup(2, 1, pts=11)
		games = [game(1, "a", 90, 99, "L", team_id=1, opp="b", opp_id=2),
				 game(1, "b", 99, 90, "W", team_id=2, opp="a", opp_id=1)]
		got = lineup_awards(box, games)
		bench = got["benchwarmer"]
		self.assertEqual((bench["owner"], bench["bench_points"], bench["flips"], bench["weeks"]), ("a", 20, 1, 1))
		self.assertEqual((bench["started"], bench["best"], bench["efficiency"]), (90, 110, round(90 / 110, 4)))
		self.assertEqual(got["sharpest"]["owner"], "b")
		self.assertEqual(got["coulda_won"], {"owner": "a", "team_id": 1, "week": 1, "opponent": "b", "opp_id": 2,
											 "score": 90, "opp_score": 99, "lost_by": 9, "bench_points": 20})

	def test_leaving_exactly_the_margin_only_ties(self):
		box = full_lineup(1, 1) + [spot(1, 1, "WR", 19, False)]       # 9 more than the WR started
		games = [game(1, "a", 90, 99, "L", team_id=1)]
		got = lineup_awards(box, games)
		self.assertEqual(got["benchwarmer"]["flips"], 0)
		self.assertIsNone(got["coulda_won"])

	def test_ir_and_playoff_weeks_are_left_out(self):
		box = full_lineup(1, 1) + [spot(1, 1, "RB", 40, False, slot=21)]   # on IR
		box += full_lineup(1, 14) + [spot(1, 14, "RB", 40, False)]       # a playoff week
		games = [game(1, "a", 90, 80, "W", team_id=1), game(14, "a", 90, 95, "L", PO, team_id=1)]
		got = lineup_awards(box, games)
		self.assertEqual((got["benchwarmer"]["bench_points"], got["benchwarmer"]["weeks"]), (0, 1))
		self.assertEqual(got["sharpest"]["efficiency"], 1)
		self.assertIsNone(got["coulda_won"])

	def test_starting_out_of_position_never_leaves_negative_points(self):
		# ESPN let a player listed at QB start at TE: the positional best is below what was started
		box = [spot(1, 1, p, 10, True) for p in ("QB", "QB", "RB", "RB", "WR", "WR", "RB", "D/ST", "K")]
		got = lineup_awards(box, [game(1, "a", 90, 80, "W", team_id=1)])
		self.assertEqual(got["benchwarmer"]["bench_points"], 0)

	def test_no_box_scores_no_lineup_awards(self):
		self.assertEqual(lineup_awards([], [game(1, "a", 90, 80, "W", team_id=1)]),
						 {"benchwarmer": None, "sharpest": None, "coulda_won": None})


class Draft(unittest.TestCase):
	RATES = {1: 13.0, 2: 10.0, 3: 9.0, 5: 8.0, 6: 7.0, 7: 6.0, 10: 4.0}    # points per week a round's picks score
	POS = {"QB": {5: 20.0, 6: 19.0, 7: 18.0, 10: 15.0},                     # ... and a position's picks in a round
		   "RB": {5: 8.0, 6: 7.0, 7: 6.0, 10: 4.0},
		   "WR": {5: 8.0, 6: 7.0, 7: 6.0, 10: 4.0}}

	def pick(self, overall, rnd, owner, points, keeper=False, position="RB"):
		return {"overall_pick": overall, "round_num": rnd, "pick_in_round": 1, "team_id": 1, "owner": owner,
				"espn_player_id": overall, "player_name": f"p{overall}", "position": position, "points": points,
				"is_keeper": keeper}

	def awards(self, picks, weeks=13):
		return draft_awards(picks, self.RATES, self.POS, weeks)

	def test_steal_from_round_6_on_keepers_included(self):
		# expected over 13 weeks: an RB in round 5 104, round 6 91, round 7 78
		picks = [self.pick(60, 5, "c", 400), self.pick(70, 6, "d", 300), self.pick(80, 7, "e", 280),
				 self.pick(90, 7, "k", 350, keeper=True)]
		got = self.awards(picks)
		self.assertEqual((got["draft_steal"]["owner"], got["draft_steal"]["points"], got["draft_steal"]["is_keeper"]),
						 ("k", 350, True))                       # 272 above; c's 296 is round 5
		self.assertEqual(self.awards(picks[:3])["draft_steal"]["owner"], "d")      # 209 above; e 202

	def test_the_steal_is_measured_against_its_position(self):
		# round 7 over 13 weeks: a QB is expected to score 234, a WR 78
		picks = [self.pick(80, 7, "q", 350, position="QB"), self.pick(81, 7, "w", 200, position="WR")]
		self.assertEqual(self.awards(picks)["draft_steal"]["owner"], "w")          # 122 above; the QB 116
		picks[0]["points"] = 360
		self.assertEqual(self.awards(picks)["draft_steal"]["owner"], "q")          # now 126 above

	def test_a_later_round_with_the_same_points_is_the_bigger_steal(self):
		picks = [self.pick(70, 6, "d", 200), self.pick(130, 10, "e", 200)]
		self.assertEqual(self.awards(picks)["draft_steal"]["owner"], "e")

	def test_equal_steals_go_to_the_earlier_pick(self):
		picks = [self.pick(80, 7, "d", 200), self.pick(81, 7, "e", 200)]
		self.assertEqual(self.awards(picks)["draft_steal"]["owner"], "d")

	def test_a_position_without_rates_is_measured_against_its_round(self):
		picks = [self.pick(80, 7, "t", 160, position="TE"), self.pick(81, 7, "w", 150, position="WR")]
		self.assertEqual(self.awards(picks)["draft_steal"]["owner"], "t")          # 82 above round 7; w 72

	def test_bust_is_the_furthest_below_its_round_from_any_round(self):
		# expected over 13 weeks: round 1 169, round 2 130, round 10 52
		picks = [self.pick(1, 1, "a", 120), self.pick(20, 2, "b", 30), self.pick(140, 10, "c", 0)]
		self.assertEqual(self.awards(picks)["draft_bust"]["owner"], "b")     # 100 short; a 49, c 52
		picks[0]["points"] = 60                                              # now 109 short
		self.assertEqual(self.awards(picks)["draft_bust"]["owner"], "a")

	def test_the_bust_counts_every_position_alike(self):
		# by position a round-7 QB with nothing would be 234 short; by round he is 78 short
		picks = [self.pick(1, 1, "a", 60, position="WR"), self.pick(80, 7, "q", 0, position="QB")]
		self.assertEqual(self.awards(picks)["draft_bust"]["owner"], "a")     # 109 short

	def test_early_capital_weighs_more_than_a_late_zero(self):
		picks = [self.pick(5, 1, "a", 110), self.pick(140, 10, "c", 0)]    # 59 short vs 52 short
		self.assertEqual(self.awards(picks)["draft_bust"]["owner"], "a")

	def test_expectation_scales_with_the_weeks_played(self):
		picks = [self.pick(1, 1, "a", 52), self.pick(140, 10, "c", 0)]
		self.assertEqual(self.awards(picks, weeks=4)["draft_bust"]["owner"], "c")      # a on pace: 0 short
		self.assertEqual(self.awards(picks)["draft_bust"]["owner"], "a")
		picks = [self.pick(70, 6, "d", 50), self.pick(130, 10, "e", 30)]
		self.assertEqual(self.awards(picks, weeks=4)["draft_steal"]["owner"], "d")     # d 22 above, e 14
		self.assertEqual(self.awards(picks)["draft_steal"]["owner"], "e")              # d 41 short, e 22 short

	def test_keepers_are_never_the_bust(self):
		picks = [self.pick(1, 1, "k", 0, keeper=True), self.pick(20, 2, "b", 100)]
		self.assertEqual(self.awards(picks)["draft_bust"]["owner"], "b")

	def test_no_picks(self):
		self.assertEqual(self.awards([]), {"draft_steal": None, "draft_bust": None})


class RoundRates(unittest.TestCase):
	def rows(self, *points_weeks):
		return [{"round_num": i, "points": p, "weeks": w} for i, (p, w) in enumerate(points_weeks, 1)]

	def test_rates_per_week(self):
		self.assertEqual(round_rates(self.rows((1300, 100), (900, 100))), {1: 13.0, 2: 9.0})

	def test_a_later_round_never_expects_more(self):
		# round 3 scored more per week than round 2: pooled, weighted by weeks
		got = round_rates(self.rows((1300, 100), (900, 100), (1000, 100), (500, 100)))
		self.assertEqual(got, {1: 13.0, 2: 9.5, 3: 9.5, 4: 5.0})
		got = round_rates(self.rows((900, 100), (800, 100), (2400, 200)))     # 9, 8, 12 a week: pools back to round 1
		self.assertEqual(got, {1: 10.25, 2: 10.25, 3: 10.25})

	def test_a_round_without_weeks_is_left_out(self):
		self.assertEqual(round_rates(self.rows((1300, 100), (0, 0))), {1: 13.0})

	def test_every_position_counts_together(self):
		rows = [{"position": "QB", "round_num": 1, "points": 2000, "weeks": 100},
				{"position": "RB", "round_num": 1, "points": 600, "weeks": 100},
				{"position": "QB", "round_num": 2, "points": 900, "weeks": 100}]
		self.assertEqual(round_rates(rows), {1: 13.0, 2: 9.0})


class PositionRates(unittest.TestCase):
	def test_each_position_on_its_own(self):
		rows = [{"position": "RB", "round_num": 2, "points": 1000, "weeks": 100},     # out of order
				{"position": "QB", "round_num": 1, "points": 2000, "weeks": 100},
				{"position": "RB", "round_num": 1, "points": 1300, "weeks": 100},
				{"position": "QB", "round_num": 2, "points": 2200, "weeks": 100}]     # more than QB round 1
		self.assertEqual(position_rates(rows), {"QB": {1: 21.0, 2: 21.0}, "RB": {1: 13.0, 2: 10.0}})

	def test_a_round_without_weeks_is_left_out(self):
		rows = [{"position": "TE", "round_num": 1, "points": 900, "weeks": 100},
				{"position": "TE", "round_num": 2, "points": 0, "weeks": 0}]
		self.assertEqual(position_rates(rows), {"TE": {1: 9.0}})


if __name__ == "__main__":
	unittest.main()
