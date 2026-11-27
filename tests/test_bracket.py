r"""
The winners bracket (app/playoffs.py) against 2025, the last finished season with the same format
(9 teams, reseeding, weeks 14-17). Seeds and games are the stored rows (playoff_status, matchups
WINNERS_BRACKET); no database is used.

	venv\Scripts\python.exe -B -m unittest tests.test_bracket -v
"""

import unittest

from app.playoffs import build_bracket, play_in_seeds, status_tag

SEEDS_2025 = [4, 7, 14, 11, 6, 12, 8, 9, 10, 5, 3, 13, 1, 2]       # team ids, seed 1 first
GAMES_2025 = {
	14: [(9, 10, 110.8, 75.9, 9)],
	15: [(4, 9, 93.8, 91.3, 4), (7, 8, 91.4, 122.6, 8), (14, 12, 126.0, 82.4, 14), (11, 6, 129.1, 107.8, 11)],
	16: [(4, 8, 131.9, 94.0, 4), (14, 11, 109.2, 108.2, 14)],
	17: [(4, 14, 74.7, 117.6, 14)],
}


def seeds_of(card):
	return [s.get("seed") or tuple(s.get("pending", ())) or "tbd" for s in card["slots"]]


class Projected(unittest.TestCase):
	def setUp(self):
		self.rounds = build_bracket(SEEDS_2025, 9, 14, {})

	def test_rounds(self):
		self.assertEqual([(r["week"], r["name"], len(r["games"])) for r in self.rounds],
		                 [(14, "Play-in", 8), (15, "Quarterfinals", 4), (16, "Semifinals", 2), (17, "Final", 1)])

	def test_quarterfinals_are_known_before_the_play_in(self):
		self.assertEqual([seeds_of(c) for c in self.rounds[1]["games"]],
		                 [[1, (8, 9)], [4, 5], [2, 7], [3, 6]])

	def test_play_in_cards_sit_beside_the_games_they_feed(self):
		self.assertEqual([seeds_of(c) for c in self.rounds[0]["games"]],
		                 [[1], [8, 9], [4], [5], [2], [7], [3], [6]])

	def test_later_rounds_are_empty(self):
		for r in self.rounds[2:]:
			self.assertTrue(all(seeds_of(c) == ["tbd", "tbd"] for c in r["games"]))


class Against2025(unittest.TestCase):
	def test_each_week_pairs_as_it_was_played(self):
		"""Knowing only the earlier weeks' results, every week's pairing is the one ESPN made."""
		for week, games in GAMES_2025.items():
			before = {w: g for w, g in GAMES_2025.items() if w < week}
			r = next(r for r in build_bracket(SEEDS_2025, 9, 14, before) if r["week"] == week)
			got = {frozenset(s["team_id"] for s in c["slots"]) for c in r["games"] if len(c["slots"]) == 2}
			self.assertEqual(got, {frozenset(g[:2]) for g in games}, f"week {week}")

	def test_finished_bracket(self):
		rounds = build_bracket(SEEDS_2025, 9, 14, GAMES_2025)
		final = rounds[-1]["games"][0]["slots"]
		self.assertEqual([(s["seed"], s["score"], s["won"]) for s in final], [(1, 74.7, False), (3, 117.6, True)])
		self.assertEqual([seeds_of(c) for c in rounds[2]["games"]], [[1, 7], [3, 4]])
		# each semifinal's two quarterfinals beside it, in slot order (#3's before #4's)
		self.assertEqual([seeds_of(c) for c in rounds[1]["games"]], [[1, 8], [2, 7], [3, 6], [4, 5]])
		# byes have one slot and no score
		self.assertEqual(sum(len(c["slots"]) == 1 for c in rounds[0]["games"]), 7)

	def test_after_the_play_in(self):
		rounds = build_bracket(SEEDS_2025, 9, 14, {14: GAMES_2025[14]})
		self.assertEqual([seeds_of(c) for c in rounds[1]["games"]], [[1, 8], [4, 5], [2, 7], [3, 6]])
		self.assertEqual(rounds[0]["games"][1]["slots"][0]["won"], True)


class Tags(unittest.TestCase):
	def test_play_in_seeds(self):
		self.assertEqual((play_in_seeds(9), play_in_seeds(8), play_in_seeds(6)), ({8, 9}, set(), {3, 4, 5, 6}))

	def test_status_tag(self):
		pi = {8, 9}
		self.assertEqual([status_tag(c, s, pi) for c, s in [("PLAYOFFS", 2), ("PLAYOFFS_BYE", 1), ("ELIMINATED", 14),
		                                                    ("UNKNOWN", 8), ("UNKNOWN", 7), (None, 9), ("DIVISION", 8)]],
		                 ["in", "in", "out", "play_in", None, "play_in", "in"])


if __name__ == "__main__":
	unittest.main()
