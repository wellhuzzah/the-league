from fastapi import APIRouter, HTTPException
from app.database import get_pool
from app.draft_value import bust, pick_values, steal
from app.nfl import draft_teams
from app.params import Limit

router = APIRouter(
    prefix="/draft",
    tags=["draft"]
)

# Every pick with its drafted player's regular-season starter points that season (the Awards tab's draft
# steal and bust use it too). By id, not name: names collide (2010 has two drafted Mike Williamses).
# Value (steals/busts, app/draft_value.py) only means something for seasons with box scores (2018 on):
# before that every pick has 0 points, so those seasons get no ranking.
SCORED_SEASONS = "SELECT DISTINCT season FROM box_scores"

PICK_VALUE = """
    SELECT
        dp.season,
        dp.espn_player_id,
        dp.player_name,
        dp.position,
        dp.overall_pick,
        dp.round_num,
        dp.pick_in_round,
        dp.is_keeper,
        t.owner,
        t.team_id,
        COALESCE(ROUND(SUM(bs.points_scored)::numeric, 1), 0) AS season_points,
        COUNT(bs.week) AS weeks_active
    FROM draft_picks dp
    JOIN teams t ON dp.team_id = t.team_id
    LEFT JOIN (box_scores bs
               JOIN matchups bm ON bm.id = bs.matchup_id AND NOT bm.is_playoffs)
        ON bs.espn_player_id = dp.espn_player_id
       AND bs.season = dp.season
       AND bs.is_starter = TRUE
    {where}
    GROUP BY dp.season, dp.espn_player_id, dp.player_name, dp.position, dp.overall_pick,
             dp.round_num, dp.pick_in_round, dp.is_keeper, t.owner, t.team_id
    ORDER BY dp.season, dp.overall_pick
"""


def value_pick(row, with_season, values):
    """A Steals & Busts row: the pick, his starter points and weeks started, and his value and finish at his
    position (app/draft_value.py; None for kickers and D/STs)."""
    pick = {"season": row["season"]} if with_season else {}
    pick.update({
        "espn_player_id": row["espn_player_id"],
        "player_name":   row["player_name"],
        "position":      row["position"],
        "overall_pick":  row["overall_pick"],
        "round_num":     row["round_num"],
        "pick_in_round": row["pick_in_round"],
        "is_keeper":     row["is_keeper"],
        "owner":         row["owner"],
        "season_points": float(row["season_points"]),
        "weeks_active":  row["weeks_active"],
        **values.get((row["season"], row["overall_pick"]), {"value": None, "pos_rank": None}),
    })
    return pick


def by_value(picks):
    """Highest value first, equal values in pick order; picks without a value (K, D/ST) last."""
    return sorted(picks, key=lambda p: (p["value"] is None, -(p["value"] or 0), p.get("season", 0), p["overall_pick"]))


@router.get("/")
async def get_draft_seasons():
    """List of all seasons with draft data available."""
    async with (await get_pool()).acquire() as db:
        rows = await db.fetch("""
            SELECT
                season,
                COUNT(*)                        AS total_picks,
                COUNT(CASE WHEN is_keeper THEN 1 END) AS keeper_picks,
                MAX(round_num)                  AS rounds
            FROM draft_picks
            GROUP BY season
            ORDER BY season DESC
        """)
        return [dict(row) for row in rows]


_POSITIONS = ['QB', 'RB', 'WR', 'TE', 'K', 'DST']


async def draft_tendencies(db):
    """Round-by-round position tendency per owner across all seasons (Records page)."""
    rows = await db.fetch("""
        WITH season_counts AS (
            SELECT t.owner, t.team_id, COUNT(DISTINCT dp.season) AS seasons_played
            FROM draft_picks dp
            JOIN teams t ON dp.team_id = t.team_id
            GROUP BY t.owner, t.team_id
        )
        SELECT
            sc.owner,
            sc.team_id,
            sc.seasons_played,
            dp.round_num,
            dp.position,
            COUNT(*) AS pick_count
        FROM draft_picks dp
        JOIN teams t ON dp.team_id = t.team_id
        JOIN season_counts sc ON sc.team_id = t.team_id
        WHERE dp.position IS NOT NULL
          AND dp.round_num BETWEEN 1 AND 16
        GROUP BY sc.owner, sc.team_id, sc.seasons_played, dp.round_num, dp.position
        ORDER BY sc.owner, dp.round_num
    """)

    owners: dict = {}
    for row in rows:
        o = row["owner"]
        if o not in owners:
            owners[o] = {
                "owner":          o,
                "team_id":        row["team_id"],
                "seasons_played": row["seasons_played"],
                "rounds":         {},
            }
        r   = row["round_num"]
        pos = "DST" if row["position"] == "D/ST" else row["position"]
        if r not in owners[o]["rounds"]:
            owners[o]["rounds"][r] = {p: 0 for p in _POSITIONS}
        if pos in owners[o]["rounds"][r]:
            owners[o]["rounds"][r][pos] = row["pick_count"]

    result = []
    for od in owners.values():
        rounds_list = [
            {"round": r, "counts": od["rounds"].get(r, {p: 0 for p in _POSITIONS})}
            for r in range(1, 17)
        ]
        result.append({
            "owner":          od["owner"],
            "team_id":        od["team_id"],
            "seasons_played": od["seasons_played"],
            "rounds":         rounds_list,
        })

    return sorted(result, key=lambda x: x["owner"])


@router.get("/value/history")
async def get_value_history(limit: int = Limit(25)):
    """All-time steals and busts across every draft season with box scores (2018 on), by value
    (app/draft_value.py): the highest values, keepers in, and the lowest values of drafted picks."""
    async with (await get_pool()).acquire() as db:
        rows = await db.fetch(PICK_VALUE.format(where=f"WHERE dp.season IN ({SCORED_SEASONS})"))
        values = await pick_values(db)

    rated = by_value([p for p in (value_pick(row, True, values) for row in rows) if p["value"] is not None])
    steals = with_ties(rated, limit, "value")
    busts = with_ties(sorted([p for p in rated if not p["is_keeper"]],
                             key=lambda p: (p["value"], p["season"], p["overall_pick"])), limit, "value")

    # NFL team in Week 1 of the pick's season (app/nfl.py)
    await draft_teams(steals + busts)
    return {"steals": steals, "busts": busts}


def with_ties(ranked, limit, key):
    """The first `limit` items of a ranked list plus every later item tied with the last one on key
    (league rule: equal values share a rank)."""
    if len(ranked) <= limit:
        return ranked
    cutoff = ranked[limit - 1][key]
    return ranked[:limit] + [p for p in ranked[limit:] if p[key] == cutoff]


@router.get("/{year}")
async def get_draft(year: int):
    """Everything the Draft page shows for a season: the board by round, and the value table (every
    pick with his value, app/draft_value.py, highest first) with the steal and the bust. The page
    groups picks by team itself. A season without box scores (before 2018) has no value ranking:
    value.scoring is false and its picks, steal and bust are empty."""
    async with (await get_pool()).acquire() as db:
        rows = await db.fetch(PICK_VALUE.format(where="WHERE dp.season = $1"), year)
        has_scoring = await db.fetchval("SELECT EXISTS (SELECT 1 FROM box_scores WHERE season = $1)", year)
        values = await pick_values(db) if rows and has_scoring else {}
    if not rows:
        raise HTTPException(status_code=404, detail="Draft not found")

    rounds = {}
    for row in rows:
        rounds.setdefault(row["round_num"], []).append({
            "overall_pick":  row["overall_pick"],
            "pick_in_round": row["pick_in_round"],
            "espn_player_id": row["espn_player_id"],
            "player_name":   row["player_name"],
            "position":      row["position"],
            "is_keeper":     row["is_keeper"],
            "owner":         row["owner"],
            "team_id":       row["team_id"],
        })

    picks = [value_pick(row, False, values) for row in rows] if has_scoring else []

    # Every pick's NFL team in Week 1 of the season, the team he was drafted from (app/nfl.py)
    await draft_teams([p for r in rounds.values() for p in r] + picks, season=year)

    return {
        "season": year,
        "rounds": [{"round": r, "picks": p} for r, p in sorted(rounds.items())],
        "value": {
            "season":  year,
            "scoring": has_scoring,
            "picks":   by_value(picks),
            "steal":   steal(picks),
            "bust":    bust(picks),
        },
    }
