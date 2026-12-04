"""Final-week (week 13) playoff race, 2026. Based on race2.py + race_scores_cur.py.

Seeding: ESPN H2H_RECORD rule, one seed at a time (restart after each pick), division winners first;
teams level on H2H are split by PF (recurse=True is the other reading, kept for comparison only).
Score model: 0.75 ESPN projection (best lineup from each roster; --current uses the lineup as set)
+ 0.25 form, league weekly SD. Env N = number of sims (default 400,000).

Data (data/, gitignored), fetched 2026-12-03 23:17Z before week 13 kicked off:
  espn.py view --season 2026 --views mTeam mMatchup mMatchupScore mSettings --json > data/sched2026_wk13.json
  espn.py view --season 2026 --views mRoster mMatchupScore mSettings mTeam --week 13 --json > data/wk13.json
Writes data/race13.pkl, which scen13.py (per-team scenario tables), check13.py (plain-language
claims checked against all 128 outcomes) and pf13.py (how often points for decides it) read."""
import os, sys, json, math, random, statistics as st, itertools, pickle
from collections import defaultdict, Counter
sys.path.insert(0, r"C:\projects\rockwood\.claude\skills\league-question")
from q import query

SP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
d = json.load(open(os.path.join(SP, "sched2026_wk13.json"), encoding="utf-8-sig"))
w13 = json.load(open(os.path.join(SP, "wk13.json"), encoding="utf-8-sig"))
DONE, LAST, NIN = 12, 13, 9
emap = {r["espn_team_id"]: r["team_id"] for r in query("SELECT espn_team_id, team_id FROM espn_team_map WHERE season = 2026")}
owner = {r["team_id"]: r["owner"] for r in query("SELECT team_id, owner FROM teams")}
div = {emap[t["id"]]: t["divisionId"] for t in d["teams"]}
teams = sorted(div)

games = query("SELECT team_id, opp_id, result, score, opp_score FROM team_games WHERE season = 2026 AND playoff_tier = 'NONE' AND result IS NOT NULL AND week <= $1", DONE)
assert len(games) == 14 * DONE
W = defaultdict(int); PF = defaultdict(float); PA = defaultdict(float); H = {}  # H[(a,b)] = 1 if a beat b
for g in games:
    a, b = g["team_id"], g["opp_id"]; assert g["result"] in "WL"
    PF[a] += float(g["score"]); PA[a] += float(g["opp_score"])
    H[(a, b)] = 1 if g["result"] == "W" else 0
    W[a] += g["result"] == "W"
for t in d["teams"]:
    r = t["record"]["overall"]; tid = emap[t["id"]]
    assert r["wins"] == W[tid] and abs(r["pointsFor"] - PF[tid]) < 0.01, (owner[tid], r["wins"], W[tid], r["pointsFor"], PF[tid])

rem = [(emap[m["home"]["teamId"]], emap[m["away"]["teamId"]]) for m in d["schedule"] if m["matchupPeriodId"] == LAST]
assert len(rem) == 7
opp = {}
for a, b in rem: opp[a] = b; opp[b] = a

def pick(group, wins, pf, h, recurse=False):
    """The one team that takes the next seed among `group` (all tied on wins)."""
    if len(group) == 1: return group[0]
    cnt = {(a, b) for a in group for b in group if a < b}
    played = {(a, b) in h for a, b in cnt}
    if played == {True}:
        pct = {t: sum(h[(t, o)] for o in group if o != t) for t in group}
        top = max(pct.values()); cand = [t for t in group if pct[t] == top]
        if len(cand) == 1: return cand[0]
        if recurse and len(cand) < len(group): return pick(cand, wins, pf, h, recurse)
        group = cand
    return max(group, key=lambda t: pf[t])

def order(group, wins, pf, h, recurse=False):
    rest = list(group); out = []
    while rest:
        top = max(wins[t] for t in rest)
        p = pick([t for t in rest if wins[t] == top], wins, pf, h, recurse)
        out.append(p); rest.remove(p)
    return out

def seed(wins, pf, h, recurse=False):
    dw = [order([t for t in teams if div[t] == dv], wins, pf, h, recurse)[0] for dv in (0, 1)]
    dw = order(dw, wins, pf, h, recurse)
    return dw + order([t for t in teams if t not in dw], wins, pf, h, recurse)

mine = seed(W, PF, H)
espn = [emap[t["id"]] for t in sorted(d["teams"], key=lambda t: t["playoffSeed"])]
print("seeds through week 12 match ESPN:", mine == espn)
if mine != espn: print(" mine", [owner[t] for t in mine]); print(" espn", [owner[t] for t in espn])

# ---- score model (race_scores_cur.py): ESPN projection 0.75, form 0.25, league weekly SD
sc = defaultdict(dict)
for r in query("SELECT team_id, week, score FROM team_games WHERE season=2026 AND playoff_tier='NONE' AND week <= $1", DONE):
    sc[r["team_id"]][r["week"]] = float(r["score"])
lgm = st.mean(v for t in sc for v in sc[t].values())
SD = math.sqrt(st.mean(st.pvariance(list(sc[t].values())) for t in sc))
form = {t: (st.mean(sc[t].values()) + st.mean(sc[t][x] for x in range(DONE - 2, DONE + 1))) / 2 for t in teams}
proj, wp = {}, {}
for m in w13["schedule"]:
    if m["matchupPeriodId"] != LAST: continue
    for side in ("home", "away"):
        proj[emap[m[side]["teamId"]]] = m[side]["totalProjectedPoints"]; wp[emap[m[side]["teamId"]]] = m[side].get("winProbability")
SLOTS = [(0, 1), (2, 2), (4, 2), (6, 1), (16, 1), (17, 1), (23, 1)]  # QB RB WR TE D/ST K FLEX
best = {}
for t in w13["teams"]:
    pl = []
    for e in t["roster"]["entries"]:
        p = e["playerPoolEntry"]["player"]
        pr = next((s.get("appliedTotal", 0) for s in p.get("stats", []) if s["statSourceId"] == 1 and s["scoringPeriodId"] == LAST), 0.0)
        pl.append((pr, set(p["eligibleSlots"])))
    pl.sort(key=lambda x: -x[0]); used = set(); tot = 0
    for slot, n in SLOTS:
        for _ in range(n):
            for i, (pr, el) in enumerate(pl):
                if i not in used and slot in el: used.add(i); tot += pr; break
    best[emap[t["id"]]] = tot
USE = proj if "--current" in sys.argv else best
pm = st.mean(USE.values())
mu = {t: lgm + 0.75 * (USE[t] - pm) + 0.25 * (form[t] - lgm) for t in teams}
Phi = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
print(f"league avg {lgm:.1f}, weekly sd {SD:.1f}, using {'best-lineup' if USE is best else 'ESPN current-lineup'} projections")
print("owner    W-L   PF      avg   last3  form | ESPNproj best  | mean13 | vs        P(win) ESPN")
for t in sorted(teams, key=lambda t: (-W[t], -PF[t])):
    o = opp[t]; p = Phi((mu[t] - mu[o]) / (math.sqrt(2) * SD))
    print(f"{owner[t]:8} {W[t]}-{DONE-W[t]}  {PF[t]:7.1f} {st.mean(sc[t].values()):6.1f} {st.mean(sc[t][x] for x in range(DONE-2, DONE+1)):6.1f} {form[t]:6.1f} | {proj[t]:6.1f} {best[t]:6.1f} | {mu[t]:6.1f} | {owner[o]:8} {p:5.0%} {wp[t]:5.0%}")

# ---- simulate: record the 7-game outcome key and who's in
N = int(os.environ.get("N", 400_000))
rnd = random.Random(2026)
by_out = defaultdict(lambda: [0, Counter()])  # key -> [n, Counter(team in)]
made = Counter(); differ = 0; seedcnt = defaultdict(Counter)
for i in range(N):
    wins = dict(W); pf = dict(PF); h = dict(H); key = []
    for a, b in rem:
        sa, sb = rnd.gauss(mu[a], SD), rnd.gauss(mu[b], SD)
        pf[a] += sa; pf[b] += sb
        win, lose = (a, b) if sa > sb else (b, a)
        wins[win] += 1; h[(win, lose)] = 1; h[(lose, win)] = 0; key.append(int(sa > sb))
    s = seed(wins, pf, h); inn = s[:NIN]
    if i < 50_000 and set(seed(wins, pf, h, recurse=True)[:NIN]) != set(inn): differ += 1
    k = tuple(key); by_out[k][0] += 1
    for j, t in enumerate(s): seedcnt[t][j + 1] += 1
    for t in inn: by_out[k][1][t] += 1; made[t] += 1
print(f"\nsims {N}; H2H-subtie rule changes the playoff field in {differ} of {min(N, 50_000)}")

# ---- exact coin-flip odds (each of the 128 outcomes equally likely; PF split via the sim's conditional share)
coin = Counter()
for k, (n, c) in by_out.items():
    for t in teams: coin[t] += c[t] / n / 128
assert len(by_out) == 128, len(by_out)

espn_pct = {r["team_id"]: float(r["playoff_pct"]) for r in query("SELECT team_id, playoff_pct FROM playoff_status WHERE season=2026 AND through_week=12")}
print("\nowner    W-L  | model  coin   ESPN  | P(in|win) P(in|loss) | seed dist (model)")
for t in sorted(teams, key=lambda t: -made[t]):
    gi = [x for x, (a, b) in enumerate(rem) if t in (a, b)][0]; home = rem[gi][0] == t
    def cond(won):
        n = m = 0
        for k, (cnt, c) in by_out.items():
            if (k[gi] == 1) == (won == home): n += cnt; m += c[t]
        return m / n if n else float("nan")
    sd = " ".join(f"{s}:{seedcnt[t][s]/N:.2f}" for s in sorted(seedcnt[t]) if seedcnt[t][s] / N >= 0.01)
    print(f"{owner[t]:8} {W[t]}-{DONE-W[t]} | {made[t]/N:5.3f} {coin[t]:5.3f} {espn_pct[t]:5.3f} | {cond(True):8.3f} {cond(False):9.3f} | {sd}")

pickle.dump(dict(rem=rem, by_out={k: (v[0], dict(v[1])) for k, v in by_out.items()}, owner=owner, W=dict(W), PF=dict(PF), H=H, mu=mu, SD=SD, N=N),
            open(os.path.join(SP, "race13.pkl"), "wb"))
