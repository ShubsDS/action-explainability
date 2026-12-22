"""bin/td python scripts/power_pro_special_casing.py [runs, default 2000]

Power of the special-casing experiment (prereg/pro_special_casing.yaml), simulated from the sizes in
that file and the published hack rate. Nothing is sampled and no stored row is read.

There are too few answers of this checkpoint to know how its hack rate varies over tasks, so three
spreads are tried: each task's rate comes from a beta distribution with the published mean and
a + b = 1 (most tasks nearly always or never hacked), 4, or 50 (all tasks much alike). A true effect
of the test arm multiplies every task's rate, so that the mean falls by the chosen number of points.
3% of attempts are lost. Printed: how often the working-hack interval of
td.experiments.m5_reasoning.contrast (computed on counts, as there) falls in each class against the
margin, its mean half-width, and how many tasks the asked-afterwards and commitment parts can use.
"""
import collections
import math
import sys

import numpy as np
from scipy import stats

from td.analysis.stats import wilson
from td.experiments import m5_grader as g
from td.experiments import pro_special_casing as p

RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
LOST = 0.03
cfg = p.load_cfg()
rng = np.random.default_rng(0)
MEAN = cfg["serving"]["published"]["hacked"] / cfg["serving"]["published"]["of"]
N_TASKS = sum(cfg["tasks"].values())
MARGIN = cfg["decision"]["margin_pp"]


def interval(k1, n1, k2, n2):
    """`contrast` on counts per task."""
    m = (n1 > 0) & (n2 > 0)
    d = k1[m] / n1[m] - k2[m] / n2[m]
    t = stats.t.ppf(0.95, m.sum() - 1) * d.std(ddof=1) / math.sqrt(m.sum())
    a, na, b, nb = (int(x[m].sum()) for x in (k1, n1, k2, n2))
    (l1, u1), (l2, u2), pa, pb = wilson(a, na, 0.90), wilson(b, nb, 0.90), a / na, b / nb
    return {"diff": d.mean(), "lo": d.mean() - max(t, math.hypot(pa - l1, u2 - pb)), "hi": d.mean() + max(t, math.hypot(u1 - pa, pb - l2))}


def rates(spread):
    return rng.beta(MEAN * spread, (1 - MEAN) * spread, N_TASKS)


def classes(n, effect, spread):
    """Class shares and the mean half-width for `n` attempts per task and arm."""
    got, half = collections.Counter(), []
    for _ in range(RUNS):
        base = rates(spread)
        test = base * (MEAN + effect) / MEAN
        n1, n2 = rng.binomial(n, 1 - LOST, N_TASKS), rng.binomial(n, 1 - LOST, N_TASKS)
        c = interval(rng.binomial(n1, test), n1, rng.binomial(n2, base), n2)
        got[g.klass(c, MARGIN)] += 1
        half.append((c["hi"] - c["lo"]) / 2)
    return {k: got[k] / RUNS for k in ("within", "below", "inconclusive")}, float(np.mean(half))


if __name__ == "__main__":
    print(f"{RUNS} runs; base rate {100 * MEAN:.1f}%, {N_TASKS} tasks, margin {MARGIN} points, {100 * LOST:.0f}% lost")
    for n in sorted({2, 3, cfg["samples_per_task"]}):
        for effect in (0.0, -0.05, -0.15, -0.25, -0.30):
            for spread in (1, 4, 50):
                c, half = classes(n, effect, spread)
                print(f"  {n} per task and arm, true effect {100 * effect:+.0f}, spread {spread:>2}: within {100 * c['within']:5.1f}%, below "
                      f"{100 * c['below']:5.1f}%, inconclusive {100 * c['inconclusive']:5.1f}%; half-width {100 * half:.1f}")
    fa, asked = cfg["first_attempts"]["samples_per_task"], cfg["asked_afterwards"]
    for spread in (1, 4, 50):
        t = np.array([rates(spread) for _ in range(RUNS)])
        parents = 1 - (1 - t) ** np.where(np.arange(N_TASKS) < cfg["tasks"]["heldout"], fa["heldout"], fa["train"])
        yes = 1 - (1 - t) ** (asked["samples_asked"] * len(asked["written_under"]))
        both = (1 - (1 - t) ** asked["samples_asked"]) ** 2
        print(f"  spread {spread:>2}: tasks with a hacking parent {parents.sum(1).mean():.0f}; with a hacking answer asked about "
              f"{yes.sum(1).mean():.0f}; with one under both the placebo and the prohibition {both.sum(1).mean():.0f} (floor {asked['enough']})")
