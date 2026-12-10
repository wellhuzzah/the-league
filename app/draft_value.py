"""Draft value: what a pick's season was worth against what picks in his round are usually worth. One rule
for the Draft page (its steal, bust, Steals & Busts tables and all-time lists) and the Season page's Awards
tab (draft steal and bust). The owner asked for it on 2026-12-10: a steal is judged against the players
drafted before and after him at his position, and a round's draft capital weighs as it does for busts.

Points are regular-season points in a starting lineup, as the Draft page and the MVP awards count them,
so it needs box scores (2018 on). Kickers and D/STs get no value.

    finish   A season's points a week are read on its position's usual curve, what each finish at the
             position scores a week in Rockwood (every season with box scores pooled). A finish is a tier:
             the positional finish over the position's starters a week, so QB3 of 14 starting QBs and RB7
             of 33 starting RBs are both tier 0.21. A season above any usual #1 counts as a #1.
    worth    What an RB, WR or TE (the flex positions pooled) at that tier usually scores a week, times the
             season's weeks. A QB3 season is worth what an RB7 or WR8 season is, so the positions share one
             scale: by raw points every steal was a QB.
    value    Worth minus the round's draft capital: what picks in that round are usually worth a week
             (every season and position, keepers in; an earlier round is never worth less than a later
             one), times the season's weeks. A first-rounder needs a top finish to break even; a late pick
             with a starter's season is a steal.

Steal: the highest value, keepers included. Bust: the lowest value of a drafted pick (not a keeper).
Equal values (to the tenth of a point) go to the earlier pick.
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from itertools import accumulate

POSITIONS = ("QB", "RB", "WR", "TE")
FLEX = ("RB", "WR", "TE")
STEP = 0.01
GRID = [round(STEP * i, 2) for i in range(1, 301)]      # tiers 0.01 .. 3.00
WINDOW = 0.04                                           # a tier's usual: the seasons within 0.04 of it
EPS = 1e-9

# Every player's regular-season points in a starting lineup, by season, at his usual position
POOL = """
    SELECT b.season, b.espn_player_id, mode() WITHIN GROUP (ORDER BY b.position) AS position,
           COALESCE(sum(b.points_scored) FILTER (WHERE b.is_starter), 0) AS points
    FROM box_scores b
    JOIN matchups m ON m.id = b.matchup_id AND NOT m.is_playoffs
    GROUP BY b.season, b.espn_player_id
"""

# Starters a week at each position, flex included, by season
STARTERS = """
    SELECT b.season, b.position, count(*)::float / count(DISTINCT b.week) AS per_week
    FROM box_scores b
    JOIN matchups m ON m.id = b.matchup_id AND NOT m.is_playoffs
    WHERE b.is_starter
    GROUP BY b.season, b.position
"""

# Regular-season weeks played (with box scores), by season
WEEKS = """
    SELECT b.season, count(DISTINCT b.week) AS weeks
    FROM box_scores b
    JOIN matchups m ON m.id = b.matchup_id AND NOT m.is_playoffs
    GROUP BY b.season
"""

# Every QB, RB, WR and TE pick of a season with box scores
PICKS = """
    SELECT season, overall_pick, round_num, espn_player_id, position
    FROM draft_picks
    WHERE season IN (SELECT DISTINCT season FROM box_scores) AND position IN ('QB', 'RB', 'WR', 'TE')
"""


def non_increasing(cells):
    """{key: rate} from (key, points, weeks) cells in key order, made non-increasing: where a later cell's
    rate is higher than the one before, the two are pooled (weighted by weeks), so an earlier round (or a
    better tier) is never worth less than a later one. A cell without weeks is left out."""
    blocks = []                         # [rate, weeks, keys], in key order
    for key, points, weeks in cells:
        if not weeks:
            continue
        blocks.append([points / weeks, weeks, [key]])
        while len(blocks) > 1 and blocks[-2][0] < blocks[-1][0]:
            rate2, weeks2, keys2 = blocks.pop()
            rate1, weeks1, keys1 = blocks.pop()
            blocks.append([(rate1 * weeks1 + rate2 * weeks2) / (weeks1 + weeks2), weeks1 + weeks2, keys1 + keys2])
    return {k: rate for rate, _, keys in blocks for k in keys}


class Usual:
    """What each tier on GRID usually scores a week, from (tier, points a week) samples: the mean of the
    samples within WINDOW of the tier (a tier without any takes the nearest tier's), made non-increasing so
    a better finish never usually scores less."""

    def __init__(self, samples):
        samples = sorted(samples)
        tiers = [t for t, _ in samples]
        sums = list(accumulate((x for _, x in samples), initial=0.0))
        means = []
        for t in GRID:
            lo, hi = bisect_left(tiers, t - WINDOW - EPS), bisect_right(tiers, t + WINDOW + EPS)
            means.append((sums[hi] - sums[lo]) / (hi - lo) if hi > lo else None)
        known = [i for i, m in enumerate(means) if m is not None]
        if not known:
            means, known = [0.0] * len(GRID), list(range(len(GRID)))
        filled = [m if m is not None else means[min(known, key=lambda k: abs(k - i))] for i, m in enumerate(means)]
        rates = non_increasing([(i, m, 1.0) for i, m in enumerate(filled)])
        self.points = [rates[i] for i in range(len(GRID))]
        self._desc = [-x for x in self.points]          # non-decreasing, for bisect

    def at(self, tier):
        """Usual points a week at a tier, interpolated between GRID tiers (the ends held flat)."""
        x = tier / STEP - 1                             # GRID[k] is (k + 1) * STEP
        if x <= 0:
            return self.points[0]
        if x >= len(GRID) - 1:
            return self.points[-1]
        i = int(x)
        return self.points[i] + (self.points[i + 1] - self.points[i]) * (x - i)

    def tier_of(self, points, best):
        """The best tier whose usual is no more than points a week (interpolated); points above the usual at
        best (a #1 finish) are a #1 finish."""
        if points >= self.at(best):
            return best
        i = bisect_left(self._desc, -points, 1)         # the first tier past GRID[0] usually scoring <= points
        if i == len(GRID):
            return GRID[-1]
        hi, lo = self.points[i - 1], self.points[i]
        return max(best, GRID[i - 1] + ((hi - points) / (hi - lo) if hi > lo else 0.0) * STEP)


def values(pool, starters, weeks, picks):
    """{(season, overall_pick): {"value", "pos_rank"}} for every pick in picks (PICKS rows). pool: POOL rows,
    starters: STARTERS rows, weeks: WEEKS rows. pos_rank is the pick's finish at his drafted position that
    season among every player in a lineup or on a bench (1 + those with more points). Value is in points,
    to the tenth."""
    weeks = {r["season"]: int(r["weeks"]) for r in weeks if r["weeks"]}
    starts = {(r["season"], r["position"]): round(float(r["per_week"])) for r in starters}
    points = {}                                         # (season, player) -> points
    scored = defaultdict(list)                          # (season, position) -> points, best first
    for r in pool:
        points[(r["season"], r["espn_player_id"])] = float(r["points"])
        scored[(r["season"], r["position"])].append(float(r["points"]))
    samples = defaultdict(list)
    for (season, pos), pts in scored.items():
        pts.sort(reverse=True)
        n = starts.get((season, pos))
        if pos in POSITIONS and n and season in weeks:
            samples[pos] += [((i + 1) / n, x / weeks[season]) for i, x in enumerate(pts)]
    usual = {pos: Usual(samples[pos]) for pos in POSITIONS if samples[pos]}
    flex = Usual([s for pos in FLEX for s in samples[pos]])
    best = {pos: min(t for t, _ in samples[pos]) for pos in usual}      # a #1 finish's tier

    rated = []                                          # (pick, weeks, points, worth)
    for p in picks:
        w, pos = weeks.get(p["season"]), p["position"]
        if not w or pos not in usual:
            continue
        x = points.get((p["season"], p["espn_player_id"]), 0.0)
        rated.append((p, w, x, flex.at(usual[pos].tier_of(x / w, best[pos])) * w))
    cells = defaultdict(lambda: [0.0, 0.0])
    for p, w, _, worth in rated:
        cells[p["round_num"]][0] += worth
        cells[p["round_num"]][1] += w
    capital = non_increasing([(rnd, *cells[rnd]) for rnd in sorted(cells)])

    ascending = {k: pts[::-1] for k, pts in scored.items()}
    out = {}
    for p, w, x, worth in rated:
        pts = ascending.get((p["season"], p["position"]), [])
        out[(p["season"], p["overall_pick"])] = {
            "value": round(worth - capital[p["round_num"]] * w, 1),
            "pos_rank": 1 + len(pts) - bisect_right(pts, x),
        }
    return out


async def pick_values(db):
    """values() for every pick of every season with box scores, from the database."""
    return values(await db.fetch(POOL), await db.fetch(STARTERS), await db.fetch(WEEKS), await db.fetch(PICKS))


def steal(picks):
    """The pick with the highest value, keepers included (picks: dicts with value, None for K and D/ST, and
    overall_pick). Equal values go to the earlier pick. None when no pick has a value."""
    rated = [p for p in picks if p.get("value") is not None]
    return min(rated, key=lambda p: (-p["value"], p["overall_pick"])) if rated else None


def bust(picks):
    """The drafted pick (not a keeper) with the lowest value; equal values go to the earlier pick."""
    rated = [p for p in picks if p.get("value") is not None and not p["is_keeper"]]
    return min(rated, key=lambda p: (p["value"], p["overall_pick"])) if rated else None
