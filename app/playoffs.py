"""
The playoff picture: standings tags and the winners bracket, from playoff_status (ESPN's seeds,
clinch types and odds per completed regular-season week), playoff_settings and the stored
WINNERS_BRACKET matchups. playoff_status_import.py fills the first two.

Bracket rules (ESPN, reseeding): with n playoff teams and P the largest power of two <= n, the first
round is n - P games between the bottom 2(n - P) seeds, best of them vs worst; everyone else has a
bye. Every later round pairs the best seed left with the worst, the second best with the second
worst, and so on. 2025 (9 teams: #8 v #9, then #1 v the winner, #2 v #7, #3 v #6, #4 v #5, then
reseeded semis) is checked in tests/test_bracket.py.

A round already played is taken from the stored games. One not played yet is worked out from the
seeds when it can be: a game whose winner is unknown enters the next round as "#8/#9", and the
pairing holds only if no other seed left sits between the two it could be. Otherwise the round is
shown as empty games (TBD).
"""

PROJECTION_FROM_WEEK = 8       # the bracket is projected once this many regular-season weeks are done
CLINCHED_OUT = "ELIMINATED"
NOT_DECIDED = {None, "UNKNOWN"}


def status_tag(clinch, seed, play_in_seeds):
	"""The Season standings tag: 'in' (clinched a playoff spot, any ESPN clinch type but these two),
	'out' (eliminated), 'play_in' (holding a first-round game's seed), or None."""
	if clinch == CLINCHED_OUT:
		return "out"
	if clinch not in NOT_DECIDED:
		return "in"
	return "play_in" if seed in play_in_seeds else None


def play_in_seeds(n):
	"""The seeds that play in the first round when n teams make it, e.g. {8, 9} of 9 (none for 8)."""
	p = 1 << (n.bit_length() - 1)
	return set(range(2 * p - n + 1, n + 1)) if n > p else set()


def games_in_round(k):
	"""Games when k teams are left: k - P (P the largest power of two below k; the rest have byes),
	or k / 2 when k is a power of two."""
	p = 1 << (k.bit_length() - 1)
	return k - p if k > p else k // 2


def bracket_order(k):
	"""Top-to-bottom order of the best seed in each of k games (k a power of two) that keeps the top
	two in opposite halves: 4 -> [1, 4, 2, 3]."""
	order = [1]
	while len(order) < k:
		m = len(order) * 2
		order = [x for s in order for x in (s, m + 1 - s)]
	return order


def round_name(entries, games, byes):
	if entries == 2:
		return "Final"
	if entries == 4:
		return "Semifinals"
	if entries == 8 and not byes:
		return "Quarterfinals"
	return "Play-in" if games == 1 and byes else "Round 1"


def build_bracket(seeds, n, first_week, played):
	"""Rounds of the winners bracket. seeds: team ids, best first (at least n of them). played:
	{week: [(team_a, team_b, score_a, score_b, winner_id)]}, the stored WINNERS_BRACKET games.
	Returns [{week, name, games: [{slots: [slot, slot | None]}] }] in display order, where a slot is
	{"team_id", "seed", "score", "won"} | {"pending": [seed, seed]} | {"tbd": True}. A one-slot
	game is a bye."""
	seed_of = {t: i + 1 for i, t in enumerate(seeds[:n])}
	# An entry into a round: a team, or the unknown winner of a game (its seed range). src: the
	# index of the previous round's game (or bye) it comes from.
	alive = [{"team": t, "lo": s, "hi": s, "src": None} for t, s in seed_of.items()]
	rounds, week = [], first_week
	while len(alive) > 1:
		games = played.get(week) or []
		known = {e["team"]: e for e in alive if "team" in e}
		if games and all(a in known and b in known for a, b, *_ in games):
			cards, nxt = actual_round(games, known, seed_of)
		else:
			cards, nxt = projected_round(alive)
		if cards is None:
			# can't pair yet: the rest of the bracket is empty games
			k = len(alive)
			while k > 1:
				g = games_in_round(k)
				rounds.append({"week": week, "name": round_name(k, g, k - 2 * g),
				               "games": [{"slots": [{"tbd": True}, {"tbd": True}]} for _ in range(g)], "open": True})
				k, week = k - g, week + 1
			break
		rounds.append({"week": week, "name": round_name(len(alive), sum(1 for c in cards if len(c["slots"]) == 2),
		                                                sum(1 for c in cards if len(c["slots"]) == 1)),
		               "games": cards, "open": False})
		alive, week = nxt, week + 1
	order_rounds(rounds)
	for r in rounds:
		for c in r["games"]:
			c.pop("feeds", None)
		r.pop("open")
	return rounds


def actual_round(games, known, seed_of):
	"""A round from its stored games: everyone left who isn't in one had a bye."""
	cards, nxt, playing = [], [], set()
	for a, b, sa, sb, winner in games:
		a, b, sa, sb = (a, b, sa, sb) if seed_of[a] < seed_of[b] else (b, a, sb, sa)
		playing |= {a, b}
		i = len(cards)
		cards.append({"slots": [slot(a, seed_of, sa, winner), slot(b, seed_of, sb, winner)],
		              "feeds": [known[a]["src"], known[b]["src"]]})
		if winner in (a, b):
			nxt.append({"team": winner, "lo": seed_of[winner], "hi": seed_of[winner], "src": i})
		else:   # stored but undecided can't happen (only decided games are stored); keep it pending
			nxt.append({"pending": True, "lo": seed_of[a], "hi": seed_of[b], "src": i})
	for t, e in known.items():
		if t not in playing:
			i = len(cards)
			cards.append({"slots": [slot(t, seed_of)], "feeds": [e["src"]]})
			nxt.append({"team": t, "lo": e["lo"], "hi": e["hi"], "src": i})
	return cards, sorted(nxt, key=lambda e: e["lo"])


def projected_round(alive):
	"""A round worked out from seeds, or (None, None) when a pending winner makes the pairing unknown."""
	alive = sorted(alive, key=lambda e: e["lo"])
	if any(a["hi"] >= b["lo"] for a, b in zip(alive, alive[1:])):
		return None, None
	k = len(alive)
	g = games_in_round(k)
	byes, playing = alive[:k - 2 * g], alive[k - 2 * g:]
	cards, nxt = [], []
	for e in byes:
		nxt.append({**e, "src": len(cards)})
		cards.append({"slots": [entry_slot(e)], "feeds": [e["src"]]})
	for j in range(g):
		a, b = playing[j], playing[-1 - j]
		nxt.append({"pending": True, "lo": a["lo"], "hi": b["hi"], "src": len(cards)})
		cards.append({"slots": [entry_slot(a), entry_slot(b)], "feeds": [a["src"], b["src"]]})
	return cards, sorted(nxt, key=lambda e: e["lo"])


def slot(team, seed_of, score=None, winner=None):
	return {"team_id": team, "seed": seed_of[team], "score": None if score is None else float(score),
	        "won": None if winner is None else winner == team}


def entry_slot(e):
	if "team" in e:
		return {"team_id": e["team"], "seed": e["lo"], "score": None, "won": None}
	return {"pending": [e["lo"], e["hi"]]}


def order_rounds(rounds):
	"""Display order: the last round that has real pairings goes in bracket order of its best seeds;
	each earlier round follows the games that feed it, so a game sits beside the two it came from."""
	last = max((i for i, r in enumerate(rounds) if not r["open"]), default=None)
	if last is None:
		return
	cards = rounds[last]["games"]
	best = lambda c: min(s.get("seed") or s.get("pending", [99])[0] for s in c["slots"])
	k = len(cards)
	if k & (k - 1) == 0:
		rank = {id(c): r for r, c in enumerate(sorted(cards, key=best), 1)}
		pos = {s: i for i, s in enumerate(bracket_order(k))}
		rounds[last]["games"] = sorted(cards, key=lambda c: pos[rank[id(c)]])
	else:
		rounds[last]["games"] = sorted(cards, key=best)
	# feeds index the round before in its built order, which is only reordered after this one
	for r in range(last - 1, -1, -1):
		prev = rounds[r]["games"]
		seen = list(dict.fromkeys(f for c in rounds[r + 1]["games"] for f in c["feeds"] if f is not None))
		rounds[r]["games"] = [prev[i] for i in seen + [i for i in range(len(prev)) if i not in seen]]
