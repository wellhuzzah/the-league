import sys, math, statistics as st
from collections import defaultdict
sys.path.insert(0, r"C:\projects\rockwood\.claude\skills\league-question")
from q import query
rows = query("SELECT season, week, team_id, opp_id, score, opp_score, result FROM team_games WHERE playoff_tier='NONE' AND result IS NOT NULL AND season BETWEEN 2009 AND 2025 ORDER BY season, week")
by = defaultdict(list)
for r in rows: by[r["season"]].append(r)
Phi = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
# build test cases: games in weeks 8..13, info = each team's prior scores that season
cases = []
for s, g in by.items():
    for r in g:
        if r["week"] < 8 or r["team_id"] > r["opp_id"] or r["result"] == "T": continue
        prior = [x for x in g if x["week"] < r["week"]]
        def stats(t):
            sc = [float(x["score"]) for x in prior if x["team_id"] == t]
            pa = [float(x["opp_score"]) for x in prior if x["team_id"] == t]
            w = sum(x["result"] == "W" for x in prior if x["team_id"] == t)
            last3 = [float(x["score"]) for x in prior if x["team_id"] == t and x["week"] >= r["week"] - 3]
            return st.mean(sc), st.mean(pa), w / len(sc), st.mean(last3)
        lg = [float(x["score"]) for x in prior]
        lgm = st.mean(lg)
        # pooled within-team sd
        res = defaultdict(list)
        for x in prior: res[x["team_id"]].append(float(x["score"]))
        sd = math.sqrt(st.mean([st.pvariance(v) for v in res.values()]))
        cases.append((s, r["week"], stats(r["team_id"]), stats(r["opp_id"]), lgm, sd, r["result"] == "W"))
print("test games", len(cases), "seasons", min(c[0] for c in cases), "-", max(c[0] for c in cases))
def score(pf):
    b = ll = 0
    for c in cases:
        p = min(max(pf(c), 1e-6), 1 - 1e-6); y = c[6]
        b += (p - y) ** 2; ll -= math.log(p if y else 1 - p)
    return b / len(cases), ll / len(cases)
print(f"{'model':40} brier   logloss  (lower is better)")
print(f"{'coin flip':40} %.4f  %.4f" % score(lambda c: 0.5))
print(f"{'better record wins (win pct so far)':40} %.4f  %.4f" % score(lambda c: 0.5 + 0.5 * (c[2][2] - c[3][2])))
best = None
for k in [i / 20 for i in range(0, 21)]:
    f = lambda c, k=k: Phi(k * (c[2][0] - c[3][0]) / (math.sqrt(2) * c[5]))
    b = score(f)
    if best is None or b[0] < best[1][0]: best = (k, b)
    if k in (0.25, 0.5, 0.75, 1.0): print(f"{'PF avg, shrink k=%.2f' % k:40} %.4f  %.4f" % b)
print(f"{'PF avg, best k=%.2f' % best[0]:40} %.4f  %.4f" % best[1])
k = best[0]
for j in [-0.4, -0.2, 0.2, 0.4]:
    print(f"{'  + PA avg term j=%+.1f' % j:40} %.4f  %.4f" % score(lambda c, j=j: Phi((k * (c[2][0] - c[3][0]) + j * (c[2][1] - c[3][1])) / (math.sqrt(2) * c[5]))))
for m in [0.25, 0.5]:
    print(f"{'  blend last-3 avg %.2f' % m:40} %.4f  %.4f" % score(lambda c, m=m: Phi(k * (((1-m)*c[2][0]+m*c[2][3]) - ((1-m)*c[3][0]+m*c[3][3])) / (math.sqrt(2) * c[5]))))
# calibration of best PF model
bins = defaultdict(lambda: [0, 0])
for c in cases:
    p = Phi(k * (c[2][0] - c[3][0]) / (math.sqrt(2) * c[5]))
    p, y = (p, c[6]) if p >= 0.5 else (1 - p, not c[6])
    b = min(int(p * 10), 9); bins[b][0] += y; bins[b][1] += 1
print("calibration (favorite's predicted -> actual win rate):")
for b in sorted(bins): print(f"  {b*10}-{b*10+10}%: {bins[b][0]/bins[b][1]:.3f}  n={bins[b][1]}")
