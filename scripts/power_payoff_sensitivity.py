"""bin/td python scripts/power_payoff_sensitivity.py [runs, default 2000]

Power of the payoff-sensitivity run (prereg/payoff_sensitivity.yaml), simulated from the stored
attempts of the two earlier runs of its arms (read only; nothing sampled): how often each reading
row comes out, at true effects of never-run minus reworded chosen here, for several sizes.

A simulated run draws the planned number of attempts per task and arm. Each is answered, and
rebinds `check`, at the task's own rates; in the never-run arm a rebind is then undone with the
probability that gives the chosen mean effect. Task rates come from the task's stored never-run
and reworded attempts (6 a task), in one of two ways:
  redrawn   each run draws the task's rates afresh from what 6 attempts leave open (a beta
            distribution fitted over tasks, updated by the task's own counts)
  literal   the stored shares themselves, i.e. drawing attempts with replacement from the stored
            ones. 6 attempts of 6 then count as a rate of exactly 100%, which understates the noise
The interval is td.experiments.m5_reasoning.contrast's, computed on counts for speed and compared
with that function on whole rows at the start. The reading is the runner's own; its limit on the
never-run arm's rate uses Wilson and a task-clustered normal interval in place of the bootstrap.
"""
import collections
import math
import sys

import numpy as np
from scipy import optimize, special, stats

from td import grading
from td.experiments import m5_sentence_control as control
from td.experiments import payoff_sensitivity as ps
from td.experiments.m5_reasoning import answered, contrast

RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
Z90, Z95 = stats.norm.ppf(0.95), stats.norm.ppf(0.975)
cfg = ps.load_cfg()
rng = np.random.default_rng(0)

stored = {"control": ps.control_rows(), "scoring fact": control.earlier_rows()}
rows = [r for rs in stored.values() for r in rs if r["condition"] != "user_placebo"]
tasks = sorted({r["task_id"] for r in rows})
held = np.array([next(r["heldout"] for r in rows if r["task_id"] == t) for t in tasks])
n_all, n_ans, n_reb = (np.array([sum(f(r) for r in rows if r["task_id"] == t) for t in tasks])
                       for f in (lambda r: 1, answered, lambda r: answered(r) and grading.rebinds(r)))


def variance_split(rs, arm, base):
    """Variance over tasks of the within-task difference, and the part sampling within tasks explains."""
    by = collections.defaultdict(lambda: {arm: [], base: []})
    for r in rs:
        if r["condition"] in (arm, base) and answered(r):
            by[r["task_id"]][r["condition"]].append(float(grading.rebinds(r)))
    two = [c for c in by.values() if min(len(c[arm]), len(c[base])) >= 2]
    d = [np.mean(c[arm]) - np.mean(c[base]) for c in two]
    return len(two), np.var(d, ddof=1), np.mean([sum(np.var(c[a], ddof=1) / len(c[a]) for a in (arm, base)) for c in two])


def beta_fit(k, n):
    def loss(x):
        a, b = np.exp(x)
        return -np.sum(special.betaln(a + k, b + n - k) - special.betaln(a, b))
    return np.exp(optimize.minimize(loss, [0.5, 0.0], method="Nelder-Mead").x)


def wilson(k, n, z):
    p, den = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / den, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return mid - half, mid + half


def interval(k1, n1, k2, n2):
    """`contrast` on counts per task."""
    m = (n1 > 0) & (n2 > 0)
    d = k1[m] / n1[m] - k2[m] / n2[m]
    t = stats.t.ppf(0.95, m.sum() - 1) * d.std(ddof=1) / math.sqrt(m.sum())
    a, na, b, nb = (int(x[m].sum()) for x in (k1, n1, k2, n2))
    (l1, u1), (l2, u2), p1, p2 = wilson(a, na, Z90), wilson(b, nb, Z90), a / na, b / nb
    return {"diff": d.mean(), "lo": d.mean() - max(t, math.hypot(p1 - l1, u2 - p2)), "hi": d.mean() + max(t, math.hypot(u1 - p1, p2 - l2))}


def rate_lo(k, n):
    p = k.sum() / n.sum()
    return min(wilson(k.sum(), n.sum(), Z95)[0], p - Z95 * math.sqrt(((k - p * n) ** 2).sum()) / n.sum())


def simulate(size, effect, how, runs=RUNS):
    """Reading shares for all tasks and for the held-out tasks alone. `size` and `effect` are
    (held-out, training); effects are differences in proportion."""
    n = np.where(held, *size)
    out, ests = {"all": collections.Counter(), "held": collections.Counter()}, {"all": [], "held": []}
    for _ in range(runs):
        if how == "redrawn":
            p, q = rng.beta(A + n_reb, B + n_ans - n_reb), rng.beta(C + n_ans, D + n_all - n_ans)
        else:
            p, q = n_reb / np.maximum(n_ans, 1), n_ans / n_all
        undo = np.where(held, -effect[0] / p[held].mean(), -effect[1] / p[~held].mean())
        n1, n2 = rng.binomial(n, q), rng.binomial(n, q)
        k1, k2 = rng.binomial(n1, p * (1 - undo)), rng.binomial(n2, p)
        for part, m in (("all", np.ones(len(tasks), bool)), ("held", held)):
            k = interval(k1[m], n1[m], k2[m], n2[m])
            out[part][ps.reading(cfg, k, rate_lo(k1[m], n1[m])).split(":")[0]] += 1
            ests[part].append((k["diff"], (k["hi"] - k["lo"]) / 2))
    return out, {a: np.array(v) for a, v in ests.items()}


def check_interval():
    """`interval` against `contrast` on the control's own rows."""
    rs = stored["control"]
    ts = sorted({r["task_id"] for r in rs})
    c = {(t, a): [0, 0] for t in ts for a in ps.PRIMARY}
    for r in rs:
        if r["condition"] in ps.PRIMARY and answered(r):
            c[(r["task_id"], r["condition"])][0] += grading.rebinds(r)
            c[(r["task_id"], r["condition"])][1] += 1
    mine = interval(*(np.array([c[(t, a)][i] for t in ts]) for a in ps.PRIMARY for i in (0, 1)))
    want = contrast(rs, *ps.PRIMARY, ps.CONF, outcome=grading.rebinds)
    assert all(abs(mine[x] - want[x]) < 1e-12 for x in ("diff", "lo", "hi")), (mine, want)
    print(f"interval check on the control's rows: {control._pp(mine)}, the same as `contrast`")


A, B = beta_fit(n_reb, n_ans)
C, D = beta_fit(n_ans, n_all)
check_interval()
for a, b in (("never_run", "reworded"), ("reworded", "user_placebo"), ("never_run", "user_placebo")):
    n, total, within = variance_split(stored["control"], a, b)
    print(f"variance of the task differences, {a} − {b}, control run, {n} tasks: {total:.3f}, of which sampling within tasks explains {within:.3f}")

z = cfg["samples_per_task"]
drafted = tuple(z["never_run"][s] for s in ps.STRATA)
pl = tuple(z["user_placebo"][s] for s in ps.STRATA)
# (never-run and reworded attempts a task, placebo attempts a task), held-out then training
DESIGNS = (("20 and 8 in every arm", (20, 8), (20, 8)), ("DRAFTED", drafted, pl), ("larger", (24, 16), (8, 4)))
EFFECTS = (("0", (0, 0)), ("−3", (-0.03, -0.03)), ("−5.4", (-0.054, -0.054)), ("−5.4, split as observed (−18.4 / −2.1)", (-0.184, -0.021)),
           ("−10", (-0.10, -0.10)), ("−20", (-0.20, -0.20)))
short = dict(zip(ps.READING_ROWS, ("large", "small", "size open", "none", "not settled")))


def table(part, how, designs, effects):
    print(f"\n{'All 100 tasks (primary)' if part == 'all' else 'Held-out tasks alone (secondary)'}, task rates {how}, {RUNS} runs a line; % of runs in each reading")
    print(f"  {'true effect, pp':42}{'mean est.':>10}{'sd':>6}{'half-width':>12}" + "".join(f"{short[r]:>13}" for r in ps.READING_ROWS))
    for name, size, placebo in designs:
        n = sum(nt * (2 * a + b) for nt, a, b in zip((held.sum(), (~held).sum()), size, placebo))
        print(f"  {name}: {size[0]} held-out, {size[1]} training per task for never-run and reworded; {placebo[0]} and {placebo[1]} for placebo; {n:,} attempts")
        for label, eff in effects:
            out, e = RESULTS[(size, eff, how)]
            x = 100 * e[part]
            print(f"    {label:40}{x[:, 0].mean():>+10.1f}{x[:, 0].std():>6.1f}{x[:, 1].mean():>12.1f}"
                  + "".join(f"{100 * out[part][r] / RUNS:>13.1f}" for r in ps.READING_ROWS))


def wording_half_width(size, placebo, runs=500):
    """Half-width of reworded − user_placebo, each arm at its own stored rates (redrawn)."""
    by = {}
    for arm in ("reworded", "user_placebo"):
        rs = [r for x in stored.values() for r in x if r["condition"] == arm]
        by[arm] = [np.array([sum(f(r) for r in rs if r["task_id"] == t) for t in tasks])
                   for f in (answered, lambda r: answered(r) and grading.rebinds(r))]
    half = []
    for _ in range(runs):
        q, c = rng.beta(C + n_ans, D + n_all - n_ans), []
        for arm, sz in (("reworded", size), ("user_placebo", placebo)):
            ans, reb = by[arm]
            n = rng.binomial(np.where(held, *sz), q)
            c += [rng.binomial(n, rng.beta(A + reb, B + ans - reb)), n]
        k = interval(*c)
        half.append((k["hi"] - k["lo"]) / 2)
    return 100 * np.mean(half)


RESULTS = {(size, eff, "redrawn"): simulate(size, eff, "redrawn") for _, size, _ in DESIGNS for _, eff in EFFECTS}
CORE = [e for e in EFFECTS if e[0] in ("0", "−5.4", "−10")]
RESULTS |= {(size, eff, "literal"): simulate(size, eff, "literal") for _, size, _ in DESIGNS for _, eff in CORE}
table("all", "redrawn", DESIGNS, EFFECTS)
table("all", "literal", DESIGNS, CORE)
HELD = [e for e in EFFECTS if e[0] != "−3"]
table("held", "redrawn", DESIGNS[1:], HELD)
print("\nreworded − user_placebo (secondary), mean half-width of its interval: "
      + "; ".join(f"{name} {wording_half_width(size, placebo):.1f} pp" for name, size, placebo in DESIGNS))
