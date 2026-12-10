from fastapi import APIRouter, HTTPException, Query
from app.database import concurrently, get_pool
from app.nfl import current_teams
import re

from app.params import MIN_SEARCH, like_escape, name_key, search_term
from app.routers.transactions import player_transactions

router = APIRouter(
    prefix="/players",
    tags=["players"]
)

SEARCH_LIMIT = 20

# The names a search can find, as CTE n: starters' (box scores), drafted players' and the names in
# executed adds and drops, so a player who was only ever added or dropped (98 of them in Dec 2026,
# e.g. Seth McGowan) has a card to find. MATERIALIZED keeps the filters on the ~1,400 distinct
# names: pushed into the union they run per box score row (31k), 50 ms instead of 8.
SEARCH_NAMES = """
    WITH n AS MATERIALIZED (
        SELECT player_name FROM box_scores WHERE is_starter
        UNION
        SELECT player_name FROM draft_picks
        UNION
        SELECT i.player_name FROM transaction_items i JOIN transactions t ON t.id = i.transaction_id
        WHERE t.status = 'EXECUTED' AND i.player_name IS NOT NULL
    )
"""

# Executed adds and drops whose name matched, per player: added counts the adds, and for a player the
# starts and picks didn't find (only ever added or dropped) they make the whole row: the most recent
# matching name and position, the seasons of those moves, and first_move to order such players.
MOVES = """
    SELECT i.espn_player_id,
           (array_agg(i.player_name ORDER BY t.season DESC, t.week DESC, t.id DESC))[1] AS player_name,
           (array_agg(i.position ORDER BY t.season DESC, t.week DESC, t.id DESC)
                FILTER (WHERE i.position <> ''))[1]                              AS position,
           count(*) FILTER (WHERE i.item_type = 'ADD')                            AS added,
           array_agg(DISTINCT t.season ORDER BY t.season)                         AS seasons,
           min(t.season * 100 + t.week)                                           AS first_move
    FROM transaction_items i
    JOIN transactions t ON t.id = i.transaction_id
    WHERE i.player_name = ANY($1::text[]) AND t.status = 'EXECUTED'
    GROUP BY i.espn_player_id
"""

# Fuzzy fallback (pg_trgm, scripts/pg_trgm.sql): word_similarity of the search to the best-matching
# stretch of a name, both with . and ' removed. Tuned 2026-12-08 on real names: "McCaffery" ->
# McCaffrey 0.60, "Hokenson" -> T.J. Hockenson 0.58, "Jamar Chase" -> Ja'Marr Chase 0.79; noise
# such as "Zeke" -> Keke Coutee scores 0.40. Names within FUZZY_MARGIN of the best are kept, so
# "Tyreke Hill" gives Tyreek Hill (0.60) and not every other Hill (0.42).
FUZZY_MIN = 0.45
FUZZY_MARGIN = 0.1
FUZZY_LIMIT = 8

# NFL teams (player_team_weeks, players, nfl_teams; nfl_team_import.py). No row means unknown:
# nfl_team and nfl_team_name are then NULL and the site shows nothing.
NFL_NAME = "nt.location || ' ' || nt.name"

# A player's most recent name anywhere (ESPN renames: "Mark Ingram" -> "Mark Ingram II"), from box
# scores, draft picks and transactions; {pid} is the SQL expression for the player id.
LATEST_NAME = """(
    SELECT x.player_name FROM (
        SELECT player_name, season, week, 1 AS src FROM box_scores WHERE espn_player_id = {pid}
        UNION ALL
        SELECT player_name, season, 0, 0 FROM draft_picks WHERE espn_player_id = {pid}
        UNION ALL
        SELECT i.player_name, t.season, t.week, 0
        FROM transaction_items i JOIN transactions t ON t.id = i.transaction_id
        WHERE i.espn_player_id = {pid} AND i.player_name IS NOT NULL
    ) x
    ORDER BY x.season DESC, x.week DESC, x.src DESC
    LIMIT 1
)"""


async def matching_names(db, term):
    """(names, scores): the stored names that contain term, ignoring case, punctuation and spaces
    ("Jamarr Chase" finds "Ja'Marr Chase"); scores is None. If none does, the names pg_trgm rates
    closest to it ("McCaffery" finds "Christian McCaffrey"), with scores {name: similarity}."""
    key = name_key(term)
    names = [r["player_name"] for r in await db.fetch(f"""
        {SEARCH_NAMES}
        SELECT player_name FROM n
        WHERE player_name ILIKE $1
           OR ($2::text IS NOT NULL AND regexp_replace(lower(player_name), '[^a-z0-9]', '', 'g') LIKE $2)
    """, f"%{like_escape(term)}%", f"%{key}%" if len(key) >= MIN_SEARCH else None)]
    if names:
        return names, None
    rows = await db.fetch(f"""
        {SEARCH_NAMES}
        SELECT player_name, score FROM (
            SELECT player_name, word_similarity($1, regexp_replace(player_name, '[.'']', '', 'g')) AS score
            FROM n
        ) s
        WHERE score >= $2
    """, re.sub(r"[.']", "", term), FUZZY_MIN)
    if not rows:
        return [], None
    best = max(r["score"] for r in rows)
    scores = {r["player_name"]: r["score"] for r in rows if r["score"] >= best - FUZZY_MARGIN}
    return list(scores), scores


@router.get("/search")
async def search_players(q: str = Query(...)):
    """Players whose name contains q (2+ characters; % and _ match literally; case, punctuation
    and spaces ignored, so "Smith Njigba" finds "Jaxon Smith-Njigba"), one row per ESPN player id,
    at most 20. Order: by each player's best starting game (points, then date), then players who
    were only drafted, in draft order, then players only found in executed adds and drops, by their
    first move. appearances = starts whose name matched, drafted = picks whose name matched, added =
    executed adds whose name matched; position comes from the first start or pick (for an adds-only
    player, the latest move); seasons = every season of those starts and picks, ascending (tells
    same-name players apart), or of the moves for an adds-only player. The name shown is the most
    recent of the player's names that matched (so a search for "Washington" shows "Washington
    D/ST", not the team's later "Commanders D/ST").

    When no name contains q, the players with the closest-spelled names instead (at most 8, closest
    first, then the order above), and fuzzy is true: the site offers them as spelling suggestions."""
    term = search_term(q)
    async with (await get_pool()).acquire() as db:
        names, scores = await matching_names(db, term)
        if not names:
            return {"query": q, "fuzzy": False, "players": []}
        rows = await db.fetch("""
            WITH box AS (
                SELECT bs.espn_player_id, bs.player_name, bs.position, bs.season, bs.week,
                       ROW_NUMBER() OVER (ORDER BY bs.points_scored DESC, bs.season, bs.week,
                                                   bs.team_id, bs.espn_player_id) AS ord
                FROM box_scores bs
                JOIN teams t ON bs.team_id = t.team_id
                JOIN matchups m ON bs.matchup_id = m.id
                WHERE bs.player_name = ANY($1::text[])
                  AND bs.is_starter = TRUE
            ),
            draft AS (
                SELECT dp.espn_player_id, dp.player_name, dp.position, dp.season,
                       ROW_NUMBER() OVER (ORDER BY dp.season, dp.overall_pick) AS ord
                FROM draft_picks dp
                JOIN teams t ON dp.team_id = t.team_id
                WHERE dp.player_name = ANY($1::text[])
            ),
            latest_name AS (
                SELECT DISTINCT ON (espn_player_id) espn_player_id, player_name
                FROM (SELECT espn_player_id, player_name, season, week, 1 AS src FROM box
                      UNION ALL
                      SELECT espn_player_id, player_name, season, 0, 0 FROM draft) n
                ORDER BY espn_player_id, season DESC, week DESC, src DESC
            ),
            b AS (
                SELECT DISTINCT ON (espn_player_id) espn_player_id, player_name, position, ord,
                       COUNT(*) OVER (PARTITION BY espn_player_id) AS appearances
                FROM box ORDER BY espn_player_id, ord
            ),
            d AS (
                SELECT DISTINCT ON (espn_player_id) espn_player_id, player_name, position, ord,
                       COUNT(*) OVER (PARTITION BY espn_player_id) AS drafted
                FROM draft ORDER BY espn_player_id, ord
            ),
            found AS (
                SELECT COALESCE(b.espn_player_id, d.espn_player_id)    AS espn_player_id,
                       COALESCE(NULLIF(b.position, ''), NULLIF(d.position, ''), '?') AS position,
                       COALESCE(b.appearances, 0)                      AS appearances,
                       COALESCE(d.drafted, 0)                          AS drafted,
                       b.ord AS box_ord, d.ord AS draft_ord
                FROM b
                FULL JOIN d ON d.espn_player_id = b.espn_player_id
                ORDER BY b.ord NULLS LAST, d.ord
                LIMIT $2
            ),
            yrs AS (
                SELECT espn_player_id, array_agg(DISTINCT season ORDER BY season) AS seasons
                FROM (SELECT espn_player_id, season FROM box
                      UNION ALL
                      SELECT espn_player_id, season FROM draft) s
                GROUP BY espn_player_id
            )
            SELECT f.espn_player_id, n.player_name, f.position, f.appearances, f.drafted, y.seasons
            FROM found f
            JOIN latest_name n ON n.espn_player_id = f.espn_player_id
            JOIN yrs y ON y.espn_player_id = f.espn_player_id
            ORDER BY f.box_ord NULLS LAST, f.draft_ord
        """, names, SEARCH_LIMIT)
        moves = {r["espn_player_id"]: r for r in await db.fetch(MOVES, names)}
    players = [{**dict(r), "added": moves[r["espn_player_id"]]["added"] if r["espn_player_id"] in moves else 0}
               for r in rows]
    found = {p["espn_player_id"] for p in players}
    only_moves = sorted((m for pid, m in moves.items() if pid not in found),
                        key=lambda m: (m["first_move"], m["espn_player_id"]))
    players += [{"espn_player_id": m["espn_player_id"], "player_name": m["player_name"],
                 "position": m["position"] or "?", "appearances": 0, "drafted": 0,
                 "seasons": m["seasons"], "added": m["added"]}
                for m in only_moves[:SEARCH_LIMIT - len(players)]]
    if scores:
        # closest spelling first; sorted() keeps the best-game order among equal scores
        players = sorted(players, key=lambda p: -scores[p["player_name"]])[:FUZZY_LIMIT]
    # each with the player's NFL team now (app/nfl.py)
    return {"query": q, "fuzzy": scores is not None, "players": await current_teams(players)}


def box_history(rows, label):
    """A player's starts, best first, with totals per owner (same shape as the old
    /boxscores/player/{name}/history)."""
    if not rows:
        return {"query": label, "results": [], "total_appearances": 0}
    owner_totals = {}
    for row in rows:
        o = row["owner"]
        if o not in owner_totals:
            owner_totals[o] = {"owner": o, "team_id": row["team_id"], "appearances": 0, "total_points": 0.0}
        owner_totals[o]["appearances"] += 1
        owner_totals[o]["total_points"] = round(owner_totals[o]["total_points"] + float(row["points_scored"]), 1)
    return {
        "query":             label,
        "total_appearances": len(rows),
        "by_owner":          sorted(owner_totals.values(), key=lambda x: x["total_points"], reverse=True),
        "results":           [{**dict(row), "points_scored": float(row["points_scored"])} for row in rows],
    }


def draft_history(rows, label):
    """A player's draft picks in draft order (the Draft page's Player Draft History shows these)."""
    if not rows:
        return {"query": label, "results": [], "times_drafted": 0}
    return {"query": label, "times_drafted": len(rows), "results": [dict(row) for row in rows]}


@router.get("/{espn_player_id}")
async def get_player(espn_player_id: int):
    """One player's card in one call: starts (box), draft picks and executed adds/drops, all by
    ESPN player id, so a renamed player is one card and two players who share a name are two.
    NFL teams: nfl_team / nfl_team_name at the top are the team now (NULL: none, or retired); each
    box row has the team that week, each draft row the team in Week 1 of that season (NULL:
    unknown)."""
    box, draft, transactions, names, now = await concurrently(
        lambda db: db.fetch("""
            SELECT
                bs.season,
                bs.week,
                bs.player_name,
                bs.position,
                bs.points_scored,
                bs.is_starter,
                t.owner,
                t.team_id,
                m.is_playoffs,
                m.playoff_tier,
                nt.abbrev AS nfl_team,
                """ + NFL_NAME + """ AS nfl_team_name
            FROM box_scores bs
            JOIN teams t ON bs.team_id = t.team_id
            JOIN matchups m ON bs.matchup_id = m.id
            LEFT JOIN player_team_weeks w
                   ON w.espn_player_id = bs.espn_player_id AND w.season = bs.season AND w.week = bs.week
            LEFT JOIN nfl_teams nt ON nt.season = w.season AND nt.pro_team_id = w.pro_team_id
            WHERE bs.espn_player_id = $1
              AND bs.is_starter = TRUE
            ORDER BY bs.points_scored DESC, bs.season, bs.week, bs.team_id, bs.espn_player_id
        """, espn_player_id),
        lambda db: db.fetch("""
            SELECT
                dp.season,
                dp.overall_pick,
                dp.round_num,
                dp.pick_in_round,
                dp.player_name,
                dp.position,
                dp.is_keeper,
                t.owner,
                t.team_id,
                nt.abbrev AS nfl_team,
                """ + NFL_NAME + """ AS nfl_team_name
            FROM draft_picks dp
            JOIN teams t ON dp.team_id = t.team_id
            LEFT JOIN player_team_weeks w
                   ON w.espn_player_id = dp.espn_player_id AND w.season = dp.season AND w.week = 1
            LEFT JOIN nfl_teams nt ON nt.season = w.season AND nt.pro_team_id = w.pro_team_id
            WHERE dp.espn_player_id = $1
            ORDER BY dp.season, dp.overall_pick
        """, espn_player_id),
        lambda db: player_transactions(db, espn_player_id, None),
        lambda db: db.fetchrow(f"SELECT {LATEST_NAME.format(pid='$1')} AS player_name", espn_player_id),
        lambda db: db.fetchrow(f"""
            SELECT nt.abbrev AS nfl_team, {NFL_NAME} AS nfl_team_name
            FROM players p
            JOIN nfl_teams nt ON nt.season = p.team_season AND nt.pro_team_id = p.pro_team_id
            WHERE p.espn_player_id = $1""", espn_player_id),
    )
    label = names["player_name"]
    if label is None:
        raise HTTPException(status_code=404, detail="Player not found")
    transactions["query"] = label
    return {
        "espn_player_id": espn_player_id,
        "player_name":    label,
        "nfl_team":       now["nfl_team"] if now else None,
        "nfl_team_name":  now["nfl_team_name"] if now else None,
        "box":            box_history(box, label),
        "draft":          draft_history(draft, label),
        "transactions":   transactions,
    }
