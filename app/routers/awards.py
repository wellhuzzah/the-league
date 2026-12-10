"""Season awards, the Season page's Awards tab: the best and worst of a season's games, luck, players
and lineups, by the rules the rest of the site uses.

    games    Single games, toilet bowl left out, as the Records page's lists do (lineups there often
             go unset), so high and low score can differ from the Season page's stamps, which count
             every game (both the owner's call). A blowout needs both teams to have scored; the
             closest game needs unequal scores (an equal score is a tie, whatever ESPN's tiebreak said).
             Heartbreaker: the highest score in a loss. Ugly win: the lowest score in a win over a
             team that scored.
    luck     The Bullshit Index (LUCK_WEEKS in seasons.py): the luckiest team, and the most bullshit
             one (the Season page's Bullshit stamp).
    players  2018 on (box scores), regular-season points. MVP: the Season page's top scorer.
             Waiver-wire MVP: the most points scored in its team's starting lineup by a waiver or
             free-agent pickup, over the pickup's stint as the Records page's best pickups define it.
             Draft steal and bust: picks other than kickers and D/STs, by the points the player
             scored on any league roster, against what Rockwood's picks usually score (per
             regular-season week, every season with box scores; an earlier round never expects less
             than a later one). Steal: from round 6 on, keepers included, the most points above what
             his position's picks score in his round, so a QB is measured against QBs (by raw points
             every steal was a QB; the owner's call). Bust: the drafted pick (not a keeper), from any
             round, furthest below what his round's picks score, all positions together: early picks
             expect the most, so their flops weigh the most (draft capital). By position, mid-round
             QBs who got hurt would outweigh first-round flops: QB totals swing as far down as up.
    lineups  2018 on, regular season. Each week's best possible lineup is the top QB, 2 RB, 2 WR, TE,
             D/ST and K on the roster plus the best remaining RB, WR or TE at flex (IR left out).
             Benchwarmer: the most points left on the bench (best possible minus started). Sharpest:
             the highest share of the best possible actually started. Coulda won: of the losses the
             best lineup would have won, the one with the most left on the bench.

An award is null when the season has no data for it. Equal values go to the earlier week, then the
owner (luck: the Season page's order; draft: the earlier pick).
"""

from collections import defaultdict

from fastapi import APIRouter, HTTPException

from app.database import concurrently
from app.nfl import season_teams
from app.routers.seasons import season_luck, top_scorer

router = APIRouter(
    prefix="/seasons",
    tags=["seasons"]
)

TOILET_TIER = "LOSERS_CONSOLATION_LADDER"
STEAL_FROM_ROUND = 6
SLOTS = {"QB": 1, "RB": 2, "WR": 2, "TE": 1, "D/ST": 1, "K": 1}
FLEX = ("RB", "WR", "TE")
IR_SLOT = 21

# One team's side of every game, (week, owner) order
GAMES = """
    SELECT tg.week, tg.is_playoffs, tg.playoff_tier, tg.team_id, t.owner, tg.opp_id, o.owner AS opponent,
           tg.score, tg.opp_score, tg.adjustment, tg.opp_adjustment, tg.result
    FROM team_games tg
    JOIN teams t ON t.team_id = tg.team_id
    JOIN teams o ON o.team_id = tg.opp_id
    WHERE tg.season = $1 AND tg.score IS NOT NULL AND tg.opp_score IS NOT NULL
    ORDER BY tg.week, t.owner
"""

# Every roster spot of the regular season
LINEUPS = """
    SELECT b.team_id, b.week, b.position, b.lineup_slot, b.is_starter, b.points_scored
    FROM box_scores b
    JOIN matchups m ON m.id = b.matchup_id
    WHERE b.season = $1 AND NOT m.is_playoffs
"""

# The best pickup by regular-season points started. The stint is the pickup's week up to the week
# before the same team's next pickup of the player, and weeks without an NFL game for him don't count,
# as in /transactions/records/bargains.
WAIVER_MVP = """
    WITH pickups AS (
        SELECT t.id, t.season, t.week, t.team_id, t.type, t.bid_amount,
               i.espn_player_id, i.player_name, i.position,
               LEAD(t.week) OVER (PARTITION BY t.team_id, i.espn_player_id
                                  ORDER BY COALESCE(t.processed_at, t.proposed_at), t.id) AS next_pickup_week
        FROM transactions t
        JOIN transaction_items i ON i.transaction_id = t.id AND i.item_type = 'ADD'
        WHERE t.status = 'EXECUTED' AND t.type IN ('WAIVER', 'FREEAGENT') AND t.season = $1
    )
    SELECT p.week, p.team_id, tm.owner, p.type, p.bid_amount, p.espn_player_id, p.player_name,
           p.position, count(*) AS starts, sum(b.points_scored) AS points
    FROM pickups p
    JOIN teams tm ON tm.team_id = p.team_id
    JOIN box_scores b
      ON b.team_id = p.team_id AND b.season = p.season AND b.espn_player_id = p.espn_player_id
     AND b.week >= p.week AND (p.next_pickup_week IS NULL OR b.week < p.next_pickup_week)
     AND b.is_starter AND b.has_stats
    JOIN matchups m ON m.id = b.matchup_id AND NOT m.is_playoffs
    GROUP BY p.id, p.week, p.team_id, tm.owner, p.type, p.bid_amount, p.espn_player_id, p.player_name,
             p.position
    ORDER BY points DESC, p.week, tm.owner, p.id
    LIMIT 1
"""

# Every pick but K and D/ST, with the player's regular-season points on any league roster
DRAFT = """
    WITH pts AS (
        SELECT b.espn_player_id, sum(b.points_scored) AS points
        FROM box_scores b
        JOIN matchups m ON m.id = b.matchup_id
        WHERE b.season = $1 AND NOT m.is_playoffs
        GROUP BY b.espn_player_id
    )
    SELECT d.overall_pick, d.round_num, d.pick_in_round, d.team_id, t.owner, d.espn_player_id,
           d.player_name, d.position, d.is_keeper, COALESCE(p.points, 0) AS points
    FROM draft_picks d
    JOIN teams t ON t.team_id = d.team_id
    LEFT JOIN pts p ON p.espn_player_id = d.espn_player_id
    WHERE d.season = $1 AND d.position NOT IN ('K', 'D/ST')
    ORDER BY d.overall_pick
"""

# What picks score: the points each position's picks in each round (but K and D/ST; keepers in) scored
# on any league roster, and their regular-season weeks, over every season with box scores
DRAFT_RATES = """
    WITH weeks AS (
        SELECT season, count(DISTINCT week) AS weeks FROM matchups WHERE NOT is_playoffs GROUP BY season
    ), pts AS (
        SELECT b.season, b.espn_player_id, sum(b.points_scored) AS points
        FROM box_scores b
        JOIN matchups m ON m.id = b.matchup_id
        WHERE NOT m.is_playoffs
        GROUP BY b.season, b.espn_player_id
    )
    SELECT d.position, d.round_num, sum(COALESCE(p.points, 0)) AS points, sum(w.weeks) AS weeks
    FROM draft_picks d
    JOIN weeks w ON w.season = d.season
    LEFT JOIN pts p ON p.season = d.season AND p.espn_player_id = d.espn_player_id
    WHERE d.season IN (SELECT DISTINCT season FROM box_scores) AND d.position NOT IN ('K', 'D/ST')
    GROUP BY d.position, d.round_num
    ORDER BY d.position, d.round_num
"""


def _game(r):
    return {"owner": r["owner"], "team_id": r["team_id"], "week": r["week"], "is_playoffs": r["is_playoffs"],
            "playoff_tier": r["playoff_tier"], "result": r["result"],
            "score": float(r["score"]), "opp_score": float(r["opp_score"]),
            "adjustment": float(r["adjustment"] or 0), "opp_adjustment": float(r["opp_adjustment"] or 0),
            "opponent": r["opponent"], "opp_id": r["opp_id"]}


def _pick(rows, key):
    """The row with the smallest key; min() keeps the first of equals, so the rows' order breaks ties."""
    return min(rows, key=key) if rows else None


def game_awards(rows):
    """The six single-game awards from GAMES rows ((week, owner) order). Toilet bowl games count for none."""
    counted = [r for r in rows if r["playoff_tier"] != TOILET_TIER]
    wins = [r for r in counted if r["result"] == "W"]
    losses = [r for r in counted if r["result"] == "L"]
    picked = {
        "high_score":   _pick(counted, lambda r: -r["score"]),
        "low_score":    _pick(counted, lambda r: r["score"]),
        "blowout":      _pick([r for r in wins if r["score"] > 0 and r["opp_score"] > 0],
                              lambda r: r["opp_score"] - r["score"]),
        "closest":      _pick([r for r in wins if r["score"] != r["opp_score"]], lambda r: r["score"] - r["opp_score"]),
        "heartbreaker": _pick(losses, lambda r: -r["score"]),
        "ugly_win":     _pick([r for r in wins if r["opp_score"] > 0], lambda r: r["score"]),
    }
    return {k: None if r is None else _game(r) for k, r in picked.items()}


def luck_awards(luck):
    """Luckiest and most bullshit from season_luck() (luck DESC, then more actual wins, then owner);
    the most bullshit is the first lowest, as the Season page's stamp picks it."""
    rows = [{**r, "actual_wins": float(r["actual_wins"]), "expected_wins": float(r["expected_wins"]),
             "luck": float(r["luck"])} for r in luck]
    return {"luckiest": rows[0] if rows else None,
            "most_bullshit": _pick(rows, lambda r: r["luck"])}


def best_lineup(players):
    """The most a legal lineup could have scored from players [(position, points)]: the top QB, 2 RB,
    2 WR, TE, D/ST and K, then the best remaining RB, WR or TE at flex. A slot nobody can fill adds 0."""
    by_pos = defaultdict(list)
    for pos, pts in players:
        by_pos[pos].append(pts)
    total, flex = 0.0, []
    for pos, n in SLOTS.items():
        ranked = sorted(by_pos[pos], reverse=True)
        total += sum(ranked[:n])
        if pos in FLEX:
            flex += ranked[n:]
    return total + (max(flex) if flex else 0.0)


def lineup_awards(box, games):
    """Benchwarmer, sharpest and coulda won. box: LINEUPS rows. games: GAMES rows; only regular-season
    ones are used. A week's points left on the bench are the best lineup minus the points started (never
    below 0: a player ESPN let start out of his listed position can beat the positional best). A loss
    the best lineup would have won is one where more was left on the bench than the margin, as the
    opponent's score stays what it was."""
    weeks = defaultdict(list)
    for r in box:
        weeks[(r["team_id"], r["week"])].append(r)
    teams, flipped = {}, []
    for g in games:
        rows = weeks.get((g["team_id"], g["week"]))
        if g["is_playoffs"] or not rows:
            continue
        started = sum(float(r["points_scored"]) for r in rows if r["is_starter"])
        best = best_lineup([(r["position"], float(r["points_scored"])) for r in rows if r["lineup_slot"] != IR_SLOT])
        left = max(best - started, 0.0)
        t = teams.setdefault(g["team_id"], {"owner": g["owner"], "team_id": g["team_id"], "weeks": 0,
                                            "started": 0.0, "best": 0.0, "bench_points": 0.0, "flips": 0})
        t["weeks"] += 1
        t["started"] += started
        t["best"] += best
        t["bench_points"] += left
        if g["result"] == "L":
            lost_by = float(g["opp_score"]) - float(g["score"])
            if round(left - lost_by, 2) > 0:
                t["flips"] += 1
                flipped.append({"owner": g["owner"], "team_id": g["team_id"], "week": g["week"],
                                "opponent": g["opponent"], "opp_id": g["opp_id"],
                                "score": float(g["score"]), "opp_score": float(g["opp_score"]),
                                "lost_by": round(lost_by, 2), "bench_points": round(left, 2)})
    rows = sorted(teams.values(), key=lambda t: t["owner"])
    for t in rows:
        t["efficiency"] = round(t["started"] / t["best"], 4) if t["best"] > 0 else None
        for k in ("started", "best", "bench_points"):
            t[k] = round(t[k], 2)
    return {
        "benchwarmer": _pick(rows, lambda t: -t["bench_points"]),
        "sharpest":    _pick([t for t in rows if t["efficiency"] is not None], lambda t: -t["efficiency"]),
        "coulda_won":  _pick(flipped, lambda f: -f["bench_points"]),
    }


def _non_increasing(cells):
    """{round: points per regular-season week} from (round, points, weeks) in round order, made
    non-increasing: where a later round scored more than the one before, the two are pooled (weighted
    by weeks), so an earlier pick never expects less than a later one. A round without weeks is left out."""
    blocks = []                         # [rate, weeks, rounds], in round order
    for rnd, points, weeks in cells:
        if not weeks:
            continue
        blocks.append([points / weeks, weeks, [rnd]])
        while len(blocks) > 1 and blocks[-2][0] < blocks[-1][0]:
            rate2, weeks2, rounds2 = blocks.pop()
            rate1, weeks1, rounds1 = blocks.pop()
            blocks.append([(rate1 * weeks1 + rate2 * weeks2) / (weeks1 + weeks2), weeks1 + weeks2, rounds1 + rounds2])
    return {k: rate for rate, _, rounds in blocks for k in rounds}


def round_rates(rows):
    """{round: points per regular-season week} from DRAFT_RATES rows, every position together: what a
    round's pick is worth (the bust's yardstick)."""
    total = defaultdict(lambda: [0.0, 0.0])
    for r in rows:
        total[r["round_num"]][0] += float(r["points"])
        total[r["round_num"]][1] += float(r["weeks"] or 0)
    return _non_increasing([(rnd, p, w) for rnd, (p, w) in sorted(total.items())])


def position_rates(rows):
    """{position: {round: points per regular-season week}} from DRAFT_RATES rows: what a position's picks
    score in each round (the steal's yardstick), each position non-increasing on its own."""
    cells = defaultdict(list)
    for r in sorted(rows, key=lambda r: r["round_num"]):
        cells[r["position"]].append((r["round_num"], float(r["points"]), float(r["weeks"] or 0)))
    return {pos: _non_increasing(c) for pos, c in cells.items()}


def draft_awards(picks, rates, pos_rates, weeks):
    """Draft steal and bust from DRAFT rows (pick order), with weeks the season's regular-season weeks
    so far. Steal: from round STEAL_FROM_ROUND on, keepers included, the most points above his
    position's expectation for his round, pos_rates[position][round] (position_rates()) times weeks.
    Bust: the drafted pick (not a keeper) furthest below his round's expectation, every position
    together, rates[round] (round_rates()) times weeks."""
    def entry(r):
        return None if r is None else {**dict(r), "points": float(r["points"])}
    expected = lambda r: pos_rates.get(r["position"], {}).get(r["round_num"], rates.get(r["round_num"], 0.0)) * weeks
    shortfall = lambda r: rates.get(r["round_num"], 0.0) * weeks - float(r["points"])
    return {
        "draft_steal": entry(_pick([r for r in picks if r["round_num"] >= STEAL_FROM_ROUND],
                                   lambda r: expected(r) - float(r["points"]))),
        "draft_bust":  entry(_pick([r for r in picks if not r["is_keeper"]], lambda r: -shortfall(r))),
    }


def waiver_entry(row):
    if row is None:
        return None
    return {**dict(row), "points": float(row["points"]),
            "bid_amount": None if row["bid_amount"] is None else float(row["bid_amount"])}


@router.get("/{year}/awards")
async def get_awards(year: int):
    """The Season page's Awards tab (rules: this module's docstring). in_progress: the season has no
    records rows yet, so the awards are so far, through_week. Player and lineup awards are null
    before 2018 (has_box_scores false). 404 when the season has no games."""
    games, luck, mvp, box, waiver, picks, rates, finished = await concurrently(
        lambda db: db.fetch(GAMES, year),
        lambda db: season_luck(db, year),
        lambda db: top_scorer(db, year),
        lambda db: db.fetch(LINEUPS, year),
        lambda db: db.fetchrow(WAIVER_MVP, year),
        lambda db: db.fetch(DRAFT, year),
        lambda db: db.fetch(DRAFT_RATES),
        lambda db: db.fetchval("SELECT EXISTS (SELECT 1 FROM records WHERE season = $1)", year),
    )
    if not games:
        raise HTTPException(status_code=404, detail="Season not found")
    team_of = {g["owner"]: g["team_id"] for g in games}
    awards = {**game_awards(games), **luck_awards(luck),
              "mvp": None if mvp is None else {**mvp, "team_id": team_of.get(mvp["owner"])},
              "waiver_mvp": None, "draft_steal": None, "draft_bust": None,
              "benchwarmer": None, "sharpest": None, "coulda_won": None}
    if box:
        awards.update(lineup_awards(box, games))
        awards.update(draft_awards(picks, round_rates(rates), position_rates(rates),
                                   len({g["week"] for g in games if not g["is_playoffs"]})))
        awards["waiver_mvp"] = waiver_entry(waiver)
        await season_teams([a for a in (awards["waiver_mvp"], awards["draft_steal"], awards["draft_bust"]) if a],
                           season=year)   # sets nfl_team, nfl_team_name in place
    return {"season": year, "in_progress": not finished, "through_week": max(g["week"] for g in games),
            "has_box_scores": bool(box), "awards": awards}
