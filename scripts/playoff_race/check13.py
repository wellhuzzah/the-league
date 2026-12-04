"""Check the plain-language scenario claims against all 128 outcomes. x[name] = True if that bubble team wins."""
import os, pickle, itertools
SP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
D = pickle.load(open(os.path.join(SP, "race13.pkl"), "rb"))
rem, by_out, owner, N = D["rem"], D["by_out"], D["owner"], D["N"]
tid = {v: k for k, v in owner.items()}
# each game: (bubble team listed, its sim index, is home)
names = {}
for gi, (a, b) in enumerate(rem): names[owner[a]] = (gi, True); names[owner[b]] = (gi, False)
def xs(key):
    x = {n: (key[gi] == 1) == home for n, (gi, home) in names.items()}
    return x
def sh(key, t): n, c = by_out[key]; return c.get(tid[t], 0) / n
IN = lambda p: p >= 0.995; OUT = lambda p: p <= 0.005
def two(*a): return sum(a) >= 2
claims = {
 "joey r":  [(lambda x: x["joey r"], IN), (lambda x: not x["owens"], IN),
             (lambda x: not x["joey r"] and all(x[t] for t in ("owens", "mike o", "kevin m", "greg d")), OUT)],
 "kevin m": [(lambda x: x["kevin m"], IN), (lambda x: x["joey r"], IN),
             (lambda x: two(not x["mike o"], not x["owens"], not x["jake d"]), IN),
             (lambda x: not x["kevin m"] and not x["joey r"] and x["mike o"] and x["greg d"] and x["jake d"] and not x["owens"] and not x["ryan l"], OUT)],
 "greg d":  [(lambda x: x["greg d"], IN), (lambda x: two(not x["mike o"], not x["owens"], not x["jake d"]), IN),
             (lambda x: x["joey r"] and not (x["mike o"] and x["owens"] and x["jake d"]), IN),
             (lambda x: not x["greg d"] and x["mike o"] and x["owens"] and x["jake d"] and not (x["kevin m"] and x["ryan l"] and not x["joey r"]), lambda p: p <= 0.02)],
 "mike o":  [(lambda x: x["mike o"], IN), (lambda x: not x["mike o"] and (x["owens"] or x["ryan l"]), OUT),
             (lambda x: not x["mike o"] and not x["owens"] and not x["ryan l"] and (x["joey r"] or not x["jake d"]), lambda p: p >= 0.98),
             (lambda x: not x["mike o"] and not x["joey r"] and x["jake d"], OUT)],
 "jake d":  [(lambda x: not x["jake d"], OUT), (lambda x: x["jake d"] and not x["ryan l"] and (not x["kevin m"] or not x["greg d"] or x["joey r"]), IN),
             (lambda x: x["jake d"] and x["joey r"] and not x["greg d"], IN),
             (lambda x: x["jake d"] and x["kevin m"] and x["greg d"] and not x["joey r"] and (x["mike o"] or x["owens"] or x["ryan l"]), OUT)],
 "joey j":  [(lambda x: x["joey r"], lambda p: p <= 0.55), (lambda x: x["joey r"] and (x["mike o"] or x["ryan l"] or x["jake d"]), OUT),
             (lambda x: not x["joey r"] and x["greg d"], IN),
             (lambda x: not x["joey r"] and not x["owens"] and (not x["mike o"] or not x["kevin m"] or x["ryan l"] or not x["jake d"]), IN),
             (lambda x: not x["joey r"] and not x["mike o"] and not x["jake d"], IN),
             (lambda x: not x["joey r"] and not x["greg d"] and x["jake d"] and not x["ryan l"] and two(x["mike o"], x["kevin m"], x["owens"]), OUT)],
 "owens":   [(lambda x: x["owens"] and not x["greg d"], IN), (lambda x: x["owens"] and not x["mike o"] and (x["kevin m"] or x["joey r"] or not x["jake d"]), IN),
             (lambda x: not x["owens"] and x["joey r"] and not x["ryan l"] and not x["jake d"], IN),
             (lambda x: not x["owens"] and not (x["joey r"] and not x["ryan l"] and not x["jake d"]), lambda p: p <= 0.01)],
 "ryan l":  [(lambda x: not x["ryan l"], OUT),
             (lambda x: x["ryan l"] and sum([not x["mike o"], x["joey r"], not x["owens"], not x["jake d"]]) >= 3, IN),
             (lambda x: x["ryan l"] and not x["owens"] and x["kevin m"] and x["greg d"] and (not x["mike o"] or x["joey r"]), IN),
             (lambda x: x["ryan l"] and sum([not x["mike o"], x["joey r"], not x["owens"], not x["jake d"]]) <= 1, lambda p: p <= 0.01)],
 "josh d":  [(lambda x: x["jake d"], OUT), (lambda x: not x["jake d"] and not x["mike o"] and x["joey r"] and x["ryan l"] and not x["owens"], IN),
             (lambda x: not x["jake d"] and not x["mike o"] and x["joey r"] and x["owens"] and not x["ryan l"], lambda p: 0.4 < p < 0.6),
             (lambda x: not (not x["jake d"] and not x["mike o"] and x["joey r"] and x["ryan l"] != x["owens"]), OUT)],
}
bad = 0
for t, cl in claims.items():
    for i, (cond, test) in enumerate(cl):
        hit = [k for k in by_out if cond(xs(k))]
        fails = [k for k in hit if not test(sh(k, t))]
        pr = sum(by_out[k][0] for k in hit) / N
        print(f"{t:8} claim {i}: covers {len(hit):3} outcomes (P {pr:.3f})  fails {len(fails)}" + (f"  e.g. {[n for n,v in xs(fails[0]).items() if v]} -> {sh(fails[0], t):.2f}" if fails else ""))
        bad += len(fails)
print("total failures", bad)
