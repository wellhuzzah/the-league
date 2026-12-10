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
	TOILET_TIER, best_lineup, draft_awards, game_awards, lineup_awards, luck_awards,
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


class DraftAwards(unittest.TestCase):
	# The rule itself is app/draft_value.py's (tests/test_draft_value.py); these check the Awards tab uses it.
	def row(self, overall, owner, points, keeper=False, position="RB"):
		return {"season": 2024, "overall_pick": overall, "round_num": 1 + (overall - 1) // 14, "pick_in_round": 1,
				"team_id": 1, "owner": owner, "espn_player_id": overall, "player_name": f"p{overall}",
				"position": position, "is_keeper": keeper, "season_points": points, "weeks_active": 13}

	def test_the_steal_and_bust_by_value_with_points_started(self):
		picks = [self.row(1, "a", 20.5), self.row(70, "k", 200.0, keeper=True), self.row(90, "c", 180.0),
				 self.row(100, "x", 150.0, position="K")]
		values = {(2024, 1): {"value": -120.0, "pos_rank": 40}, (2024, 70): {"value": 130.0, "pos_rank": 5},
				  (2024, 90): {"value": 110.0, "pos_rank": 7}, (2023, 100): {"value": 500.0, "pos_rank": 1}}
		got = draft_awards(picks, values)
		self.assertEqual({k: (v["owner"], v["points"], v["value"], v["pos_rank"], v["is_keeper"]) for k, v in got.items()},
						 {"draft_steal": ("k", 200.0, 130.0, 5, True), "draft_bust": ("a", 20.5, -120.0, 40, False)})

	def test_a_keeper_can_be_the_bust(self):
		picks = [self.row(1, "k", 0.0, keeper=True), self.row(20, "b", 100.0)]
		values = {(2024, 1): {"value": -150.0, "pos_rank": 60}, (2024, 20): {"value": -10.0, "pos_rank": 30}}
		got = draft_awards(picks, values)["draft_bust"]
		self.assertEqual((got["owner"], got["is_keeper"]), ("k", True))

	def test_no_values(self):
		self.assertEqual(draft_awards([self.row(1, "a", 10.0)], {}), {"draft_steal": None, "draft_bust": None})


if __name__ == "__main__":
	unittest.main()
