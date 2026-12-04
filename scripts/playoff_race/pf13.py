import os, sys, pickle, itertools
from collections import Counter, defaultdict
SP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
D = pickle.load(open(os.path.join(SP, "race13.pkl"), "rb"))
rem, by_out, owner, PF, N = D["rem"], D["by_out"], D["owner"], D["PF"], D["N"]
bub = ["joey r", "kevin m", "greg d", "mike o", "jake d", "joey j", "owens", "ryan l", "josh d"]
tid = {v: k for k, v in owner.items()}
# probability mass of PF-dependent outcomes per team and the rivals
mass = Counter(); riv = defaultdict(Counter); clinch_w = Counter()
for k, (n, c) in by_out.items():
    pk = n / N
    sh = {t: c.get(tid[t], 0) / n for t in bub}
    unc = [t for t in bub if 0.005 < sh[t] < 0.995]
    for t in unc:
        mass[t] += pk
        for o in unc:
            if o != t: riv[t][o] += pk
for t in bub:
    print(f"{t:8} PF={PF[tid[t]]:7.1f}  P(outcome where PF decides it)={mass[t]:.3f}  rivals: " + ", ".join(f"{o} {p:.3f}" for o, p in riv[t].most_common(4)))
# P(in) by own result under the sim for chosen subsets: probability each 'out' scenario happens
