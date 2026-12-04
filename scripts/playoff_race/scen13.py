"""Per-team scenario tables from race13.pkl: for each of the 128 outcomes, IN / out / PF share."""
import os, sys, pickle, itertools
SP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
D = pickle.load(open(os.path.join(SP, sys.argv[1] if len(sys.argv) > 1 else "race13.pkl"), "rb"))
rem, by_out, owner = D["rem"], D["by_out"], D["owner"]
bub = ["joey r", "kevin m", "greg d", "mike o", "jake d", "joey j", "owens", "ryan l", "josh d"]
tid = {v: k for k, v in owner.items()}
# orient each game so 1 = the bubble team (first-listed) wins
G = []
for gi, (a, b) in enumerate(rem):
    oa, ob = owner[a], owner[b]
    main = oa if oa in bub and (ob not in bub or bub.index(oa) < bub.index(ob)) else ob
    other = ob if main == oa else oa
    G.append((gi, main, other, main == oa))
lab = [f"{m}>{o}" for _, m, o, _ in G]
print("games:", " | ".join(f"g{i}: {l}" for i, l in enumerate(lab)))

def status(key, t):
    n, c = by_out[key]; return c.get(tid[t], 0) / n

def okey(bits):  # oriented bits -> sim key (home-win bits)
    k = [0] * 7
    for (gi, _, _, mhome), x in zip(G, bits): k[gi] = x if mhome else 1 - x
    return tuple(k)

TH = 0.005
def cls(p): return "IN" if p >= 1 - TH else "out" if p <= TH else f"{p:.0%}"
for t in bub:
    own = next(i for i, g in enumerate(G) if t in (g[1], g[2]))
    for won in (1, 0):
        r = won if G[own][1] == t else 1 - won
        outs = [b for b in itertools.product((0, 1), repeat=7) if b[own] == r]
        st = {b: status(okey(b), t) for b in outs}
        rel = [i for i in range(7) if i != own and any(cls(st[b]) != cls(st[b[:i] + (1 - b[i],) + b[i + 1:]]) for b in outs)]
        vals = sorted({cls(v) for v in st.values()})
        print(f"\n{t} {'WINS' if won else 'LOSES'}: statuses {vals}; matters: {[lab[i] for i in rel]}")
        if len(vals) > 1:
            tab = {}
            for b in outs:
                k = tuple(b[i] for i in rel); tab.setdefault(k, set()).add(cls(st[b]))
            for k in sorted(tab):
                print("   ", "  ".join(f"{lab[i]}={'Y' if x else 'n'}" for i, x in zip(rel, k)), "->", "/".join(sorted(tab[k])))

# ---- minimal rule sets: prime cubes over the other 6 games, greedy cover, per class
print("\n\n================ RULES ================")
short = [m for _, m, _, _ in G]
def cube_txt(c, idx):
    return ", ".join(f"{short[i]} {'W' if v else 'L'}" for i, v in zip(idx, c) if v is not None) or "any"
for t in bub:
    own = next(i for i, g in enumerate(G) if t in (g[1], g[2]))
    others = [i for i in range(7) if i != own]
    for won in (1, 0):
        r = won if G[own][1] == t else 1 - won
        def full(bits6):
            b = [0] * 7; b[own] = r
            for i, x in zip(others, bits6): b[i] = x
            return tuple(b)
        st = {b6: cls(status(okey(full(b6)), t)) for b6 in itertools.product((0, 1), repeat=6)}
        def p_of(b6): return status(okey(full(b6)), t)
        classes = {"IN": [b for b in st if st[b] == "IN"], "out": [b for b in st if st[b] == "out"]}
        pf = [b for b in st if st[b] not in ("IN", "out")]
        print(f"\n## {t} {'WINS' if won else 'LOSES'}  (IN {len(classes['IN'])}/64, out {len(classes['out'])}/64, PF {len(pf)}/64)")
        for cname in ("IN", "out"):
            S_ = set(classes[cname])
            if not S_ or len(S_) == 64: continue
            cubes = []
            for c in itertools.product((0, 1, None), repeat=6):
                cov = [b for b in st if all(v is None or b[i] == v for i, v in enumerate(c))]
                if all(b in S_ for b in cov): cubes.append((c, set(cov)))
            prime = [c for c in cubes if not any(o[1] > c[1] for o in cubes)]
            left = set(S_); chosen = []
            while left:
                c = max(prime, key=lambda c: (len(c[1] & left), len(c[1]))); chosen.append(c); left -= c[1]
            for c, cov in chosen: print(f"   {cname:3} if {cube_txt(c, others)}")
        for b in pf:
            print(f"   PF {p_of(b):4.0%} when {cube_txt(b, others)}")
