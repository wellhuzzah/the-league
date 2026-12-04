import os, sys, json, itertools
from collections import defaultdict
sys.path.insert(0, r"C:\projects\rockwood\.claude\skills\league-question")
from q import query

HERE = os.path.dirname(os.path.abspath(__file__)); SP = os.path.join(HERE, "data")
d = json.load(open(os.path.join(SP, "sched2026.json"), encoding="utf-8-sig"))
DONE = 11
emap = {r["espn_team_id"]: r["team_id"] for r in query("SELECT espn_team_id, team_id FROM espn_team_map WHERE season = 2026")}
owner = {r["team_id"]: r["owner"] for r in query("SELECT team_id, owner FROM teams")}
div = {emap[t["id"]]: t["divisionId"] for t in d["teams"]}

games = query("SELECT team_id, opp_id, result, score FROM team_games WHERE season = 2026 AND playoff_tier = 'NONE' AND result IS NOT NULL AND week <= $1", DONE)
assert len(games) == 14 * DONE
W = defaultdict(int); PF = defaultdict(float); h2h = defaultdict(lambda: [0, 0])
for g in games:
    a, b = g["team_id"], g["opp_id"]
    PF[a] += float(g["score"]); h2h[(a, b)][1] += 1
    if g["result"] == "W": W[a] += 1; h2h[(a, b)][0] += 1
    assert g["result"] in "WL"
# cross-check vs ESPN standings
for t in d["teams"]:
    assert t["record"]["overall"]["wins"] == W[emap[t["id"]]], t["id"]

rem = [(m["matchupPeriodId"], emap[m["home"]["teamId"]], emap[m["away"]["teamId"]])
       for m in d["schedule"] if DONE < m["matchupPeriodId"] <= 13]
assert len(rem) == 7 * (13 - DONE)
teams = sorted(div)

def seed(wins, extra_h2h):
    """ESPN's H2H_RECORD seeding, one seed at a time: among the teams tied on wins, the best H2H
    record against the other tied teams takes the seed (valid only if every pair of them played
    equally often); teams level on H2H are split by PF (not by H2H again among themselves). Then
    the process starts over with the teams left. Uses the global PF, which callers may replace.
    Checked against ESPN's 2026 week-12 seeds (a five-team 5-7 tie with a 3-1/3-1 sub-tie)."""
    def rec(a, b):
        x = h2h[(a, b)]; e = extra_h2h.get((a, b), (0, 0))
        return x[0] + e[0], x[1] + e[1]
    def pick(g):
        if len(g) == 1: return g[0]
        counts = {rec(a, b)[1] for a in g for b in g if a < b}
        if len(counts) == 1 and 0 not in counts:
            def h(t):
                won = n = 0
                for o in g:
                    if o != t: w_, n_ = rec(t, o); won += w_; n += n_
                return won / n
            top = max(h(t) for t in g)
            g = [t for t in g if h(t) == top]
        return max(g, key=lambda t: PF[t])
    def order(group):
        rest = list(group); out = []
        while rest:
            top = max(wins[t] for t in rest)
            p = pick([t for t in rest if wins[t] == top]); out.append(p); rest.remove(p)
        return out
    winners = order([order([t for t in teams if div[t] == dv])[0] for dv in (0, 1)])
    return winners + order([t for t in teams if t not in winners])

# seed check vs ESPN today
mine = seed({t: W[t] for t in teams}, {})
espn = [emap[t["id"]] for t in sorted(d["teams"], key=lambda t: t["playoffSeed"])]
print("seeds match ESPN:", mine == espn)
if mine != espn:
    print(" mine", [owner[t] for t in mine]); print(" espn", [owner[t] for t in espn])

# exact enumeration of all 2^n outcomes, each equally likely
n = len(rem); N = 2 ** n
made = defaultdict(int); final_w = defaultdict(lambda: defaultdict(int)); made_at = defaultdict(lambda: defaultdict(int))
cnt6 = made6 = 0
# conditional on week-12 game results
cond = defaultdict(lambda: [0, 0])  # (team, won_wk12) -> [made, total]
can_miss = defaultdict(bool); can_make = defaultdict(bool)
for outs in itertools.product((0, 1), repeat=n):
    wins = {t: W[t] for t in teams}; extra = {}; wk12 = {}
    for (wk, a, b), o in zip(rem, outs):
        win, lose = (a, b) if o else (b, a)
        wins[win] += 1
        extra[(win, lose)] = (1, 1); extra[(lose, win)] = (0, 1)
        if wk == DONE + 1: wk12[win] = 1; wk12[lose] = 0
    s = seed(wins, extra); inn = set(s[:9])
    sw = sorted(wins.values(), reverse=True)
    for t in teams:
        final_w[t][wins[t]] += 1
        m = t in inn
        if m: made[t] += 1; made_at[t][wins[t]] += 1
        if wins[t] == 6: cnt6 += 1; made6 += m
        c = cond[(t, wk12[t])]; c[0] += m; c[1] += 1
        if wins[t] <= sw[9]: can_miss[t] = True
        if wins[t] >= sw[8]: can_make[t] = True

print(f"outcomes {N}")
print(f"P(make | 6 wins) = {made6/cnt6:.3f}; avg 6-win teams {cnt6/N:.2f}, avg get in {made6/N:.2f}")
for wv in range(3, 10):
    tot = sum(final_w[t][wv] for t in teams); m = sum(made_at[t][wv] for t in teams)
    if tot: print(f"  finish {wv}: {m/tot:.3f}  (avg teams {tot/N:.2f})")
sched = defaultdict(list)
for wk, a, b in sorted(rem):
    sched[a].append(owner[b]); sched[b].append(owner[a])
print()
print("owner    div W-L   PF     odds  |if5   if6   if7  | P6   | win12 lose12 | status | left")
for t in sorted(teams, key=lambda t: (-made[t], -W[t])):
    f = lambda w: (f"{made_at[t][w]/final_w[t][w]:5.2f}" if final_w[t][w] else "   - ")
    w12, l12 = cond[(t, 1)], cond[(t, 0)]
    st = "CLINCHED" if not can_miss[t] else "ELIM" if not can_make[t] else ""
    print(f"{owner[t]:8} {div[t]}  {W[t]}-{DONE-W[t]}  {PF[t]:7.1f} {made[t]/N:6.3f} |{f(5)} {f(6)} {f(7)} | {final_w[t][6]/N:4.2f} | {w12[0]/w12[1]:5.3f} {l12[0]/l12[1]:5.3f} | {st:8} | {' · '.join(sched[t])}")
print()
for t in sorted(teams, key=lambda t: -made[t]):
    opp = [b if a == t else a for _, a, b in rem if t in (a, b)]
    print(f"{owner[t]:8} made {made[t]:5}/{N}  opp wins {sum(W[o] for o in opp)}-{sum(DONE-W[o] for o in opp)}  made@5 {made_at[t][5]}/{final_w[t][5]}  made@6 {made_at[t][6]}/{final_w[t][6]}  made@7 {made_at[t][7]}/{final_w[t][7]}")
