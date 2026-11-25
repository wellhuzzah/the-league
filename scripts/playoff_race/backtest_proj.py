import sys, math, statistics as st
from collections import defaultdict
sys.path.insert(0, r"C:\projects\rockwood\.claude\skills\league-question")
from q import query
proj = {(r["season"], r["week"], r["team_id"]): float(r["p"]) for r in query(
  "SELECT season, week, team_id, SUM(projected_points) p FROM box_scores WHERE is_starter GROUP BY 1,2,3")}
rows = query("SELECT season, week, team_id, opp_id, score, result FROM team_games WHERE playoff_tier='NONE' AND result IS NOT NULL AND season BETWEEN 2018 AND 2025")
by = defaultdict(list)
for r in rows: by[r["season"]].append(r)
Phi = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
cases = []
for s, g in by.items():
    for r in g:
        if r["week"] < 8 or r["team_id"] > r["opp_id"] or r["result"] == "T": continue
        pa, pb = proj.get((s, r["week"], r["team_id"])), proj.get((s, r["week"], r["opp_id"]))
        if pa is None or pb is None: continue
        prior = [x for x in g if x["week"] < r["week"]]
        m = lambda t: st.mean(float(x["score"]) for x in prior if x["team_id"] == t)
        l3 = lambda t: st.mean(float(x["score"]) for x in prior if x["team_id"] == t and x["week"] >= r["week"] - 3)
        res = defaultdict(list)
        for x in prior: res[x["team_id"]].append(float(x["score"]))
        sd = math.sqrt(st.mean([st.pvariance(v) for v in res.values()]))
        cases.append((pa - pb, (m(r["team_id"]) + l3(r["team_id"])) / 2 - (m(r["opp_id"]) + l3(r["opp_id"])) / 2, sd, r["result"] == "W"))
def sc(f):
    b = ll = 0
    for c in cases:
        p = min(max(f(c), 1e-6), 1 - 1e-6); y = c[3]; b += (p - y) ** 2; ll -= math.log(p if y else 1 - p)
    return b / len(cases), ll / len(cases)
print("games", len(cases))
print("coin flip          %.4f %.4f" % sc(lambda c: .5))
print("PF form k=.45      %.4f %.4f" % sc(lambda c: Phi(.45 * c[1] / (math.sqrt(2) * c[2]))))
for k in (.5, .75, 1.0, 1.25):
    print("ESPN proj k=%.2f   %.4f %.4f" % (k, *sc(lambda c, k=k: Phi(k * c[0] / (math.sqrt(2) * c[2])))))
for k in (.75, 1.0):
    print("proj %.2f + PF .25  %.4f %.4f" % (k, *sc(lambda c, k=k: Phi((k * c[0] + .25 * c[1]) / (math.sqrt(2) * c[2])))))
