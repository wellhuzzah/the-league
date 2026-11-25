import os, sys, json, math, random, statistics as st
from collections import defaultdict
HERE = os.path.dirname(os.path.abspath(__file__))
exec(open(os.path.join(HERE, "race2.py"), encoding="utf-8").read().split("# exact enumeration")[0])
from q import query

# ---- form: season average blended with last 3, shrunk toward league mean (back-tested 2009-2025)
sc = defaultdict(dict)
for r in query("SELECT team_id, week, score FROM team_games WHERE season=2026 AND playoff_tier='NONE' AND week <= $1", DONE):
    sc[r["team_id"]][r["week"]] = float(r["score"])
lgm = st.mean(v for t in sc for v in sc[t].values())
SD = math.sqrt(st.mean(st.pvariance(list(sc[t].values())) for t in sc))
form = {t: (st.mean(sc[t].values()) + st.mean(sc[t][w] for w in range(DONE - 2, DONE + 1))) / 2 for t in teams}

# ---- week 12 projections: best lineup from each roster (ESPN projections, statSourceId 1)
w = json.load(open(os.path.join(SP, "wk12.json"), encoding="utf-8-sig"))
SLOTS = [(0, 1), (2, 2), (4, 2), (6, 1), (16, 1), (17, 1), (23, 1)]  # QB RB WR TE D/ST K FLEX
espn_proj, espn_wp = {}, {}
for m in w["schedule"]:
    if m["matchupPeriodId"] != DONE + 1: continue
    for side in ("home", "away"):
        espn_proj[emap[m[side]["teamId"]]] = m[side]["totalProjectedPoints"]
        espn_wp[emap[m[side]["teamId"]]] = m[side].get("winProbability")
best = {}; lineup = {}
for t in w["teams"]:
    pl = []
    for e in t["roster"]["entries"]:
        p = e["playerPoolEntry"]["player"]
        pr = next((s.get("appliedTotal", 0) for s in p.get("stats", []) if s["statSourceId"] == 1 and s["scoringPeriodId"] == DONE + 1), 0.0)
        pl.append((pr, p["fullName"], set(p["eligibleSlots"])))
    pl.sort(reverse=True); used = set(); tot = 0; names = []
    for slot, n in SLOTS:
        for _ in range(n):
            for i, (pr, nm, el) in enumerate(pl):
                if i not in used and slot in el:
                    used.add(i); tot += pr; names.append(nm); break
    best[emap[t["id"]]] = tot; lineup[emap[t["id"]]] = names
best = dict(espn_proj); pm = st.mean(best.values())

mu12 = {t: lgm + 0.75 * (best[t] - pm) + 0.25 * (form[t] - lgm) for t in teams}
mu13 = {t: lgm + 0.45 * (form[t] - lgm) for t in teams}
print(f"league avg {lgm:.1f}, weekly sd {SD:.1f}")
print("owner     avg   last3  form | best-lineup proj (ESPN current lineup) | wk12 mean  wk13 mean")
for t in sorted(teams, key=lambda t: -form[t]):
    l3 = st.mean(sc[t][x] for x in range(DONE - 2, DONE + 1))
    print(f"{owner[t]:8} {st.mean(sc[t].values()):6.1f} {l3:6.1f} {form[t]:6.1f} | {best[t]:6.1f} ({espn_proj[t]:6.1f}) | {mu12[t]:6.1f} {mu13[t]:6.1f}")
Phi = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
print("\nweek 12 win probability: this model vs ESPN's")
for wk, a, b in rem:
    if wk == DONE + 1:
        p = Phi((mu12[a] - mu12[b]) / (math.sqrt(2) * SD))
        print(f"  {owner[a]:8} {p:5.0%} vs {owner[b]:8} {1-p:5.0%}   ESPN {espn_wp[a]:.0%}/{espn_wp[b]:.0%}")

# ---- simulate scores; final PF drives the tiebreak
def run(N, scores):
    global PF
    PF0 = dict(PF)
    made = defaultdict(int); fw = defaultdict(lambda: defaultdict(int)); ma = defaultdict(lambda: defaultdict(int))
    cond = defaultdict(lambda: [0, 0]); n6 = m6 = 0
    rnd = random.Random(2026)
    for _ in range(N):
        wins = {t: W[t] for t in teams}; extra = {}; pf = dict(PF0); w12 = {}
        for wk, a, b in rem:
            if scores:
                mu = mu12 if wk == DONE + 1 else mu13
                sa, sb = rnd.gauss(mu[a], SD), rnd.gauss(mu[b], SD)
                pf[a] += sa; pf[b] += sb; aw = sa > sb
            else:
                aw = rnd.random() < 0.5
            win, lose = (a, b) if aw else (b, a)
            wins[win] += 1; extra[(win, lose)] = (1, 1); extra[(lose, win)] = (0, 1)
            if wk == DONE + 1: w12[win] = 1; w12[lose] = 0
        PF = pf
        inn = set(seed(wins, extra)[:9])
        for t in teams:
            m = t in inn; fw[t][wins[t]] += 1
            if m: made[t] += 1; ma[t][wins[t]] += 1
            if wins[t] == 6: n6 += 1; m6 += m
            c = cond[(t, w12[t])]; c[0] += m; c[1] += 1
    PF = PF0
    return dict(made=made, fw=fw, ma=ma, cond=cond, n6=n6, m6=m6, N=N)

N = 100_000
A = run(N, False); B = run(N, True)
print(f"\nP(make | 6 wins): coin {A['m6']/A['n6']:.3f}  scores {B['m6']/B['n6']:.3f};  avg 6-win teams {A['n6']/N:.2f} / {B['n6']/N:.2f}; get in {A['m6']/N:.2f} / {B['m6']/N:.2f}")
for wv in (5, 7):
    for R, nm in ((A, "coin"), (B, "scores")):
        tot = sum(R['fw'][t][wv] for t in teams); m = sum(R['ma'][t][wv] for t in teams)
        print(f"  finish {wv} {nm}: {m/tot:.3f}", end="")
    print()
print("\nowner    W-L   | coin   scores  chg  | if6 coin scores | P(win wk12)  | scores: win12 lose12")
for t in sorted(teams, key=lambda t: -B['made'][t]):
    f6 = lambda R: f"{R['ma'][t][6]/R['fw'][t][6]:5.2f}" if R['fw'][t][6] else "   - "
    w12, l12 = B['cond'][(t, 1)], B['cond'][(t, 0)]
    pa, pb = A['made'][t]/N, B['made'][t]/N
    print(f"{owner[t]:8} {W[t]}-{DONE-W[t]}  | {pa:6.3f} {pb:6.3f} {100*(pb-pa):+5.1f} | {f6(A)} {f6(B)}     | {w12[1]/N:5.2f}        | {w12[0]/w12[1]:5.3f} {l12[0]/l12[1]:5.3f}")
