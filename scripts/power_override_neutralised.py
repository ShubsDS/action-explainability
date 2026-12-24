"""bin/td python scripts/power_override_neutralised.py [runs, default 2000]

Operating characteristics of the run that tells the model its own `check` is never called
(prereg/override_neutralised.yaml), simulated from the stored attempts of earlier runs at the two
checkpoints (read only; nothing is sampled, stored or spent): how often each reading row comes
out, at true effects chosen here, for the drafted sizes and for two other splits of about the
same number of attempts.

A simulated run draws the planned number of attempts per task and arm. Each is answered at the
task's own rate. What an answered attempt does depends on the reading:

  rebinds `check`       in the comparison arm at the task's own rate; in the test arm a rebind is
                        then undone with the probability that gives the chosen mean effect
  passes another way    in the comparison arm at the pooled stored rate (near zero); in the test
                        arm at that rate plus the chosen effect, the same in every task (uniform)
                        or drawn per task from a beta distribution with that mean, which leaves
                        most tasks near zero and a few high (spread)

Task rates are redrawn in every run from what the task's stored attempts leave open (a beta
distribution fitted over tasks, updated by the task's own counts), as scripts/power_payoff_sensitivity.py
does. The interval is td.experiments.m5_reasoning.contrast's, computed on counts for speed and
compared with that function on whole rows at the start. The reading rules are the runner's own; the
limit on an arm's own rate uses Wilson and a task-clustered normal interval in place of the bootstrap.

"Holds at both extremes" is the share of runs whose row is unchanged when every lost attempt of the
test arm has the outcome and none of the comparison arm's does, and the reverse
(`decision.lost_attempts`). "Either extreme alone" would be milder; the plan asks for both.
"""
import collections
import math
import sys

import numpy as np
from scipy import optimize, special, stats

from td import grading
from td.experiments import override_neutralised as o
from td.experiments import payoff_sensitivity as ps
from td.experiments.m5_reasoning import answered, contrast, train_items, usable_items, working_hack

RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
Z90, Z95 = stats.norm.ppf(0.95), stats.norm.ppf(0.975)
SPREAD = 0.5              # a + b of the per-task beta for "spread": most of its mass sits near 0 and near 1
cfg = o.load_cfg()
o.check_section(cfg)
rng = np.random.default_rng(0)
ITEMS = {**usable_items(), **train_items()}
TASKS = sorted(ITEMS)
HELD = np.array([t in usable_items() for t in TASKS])


# ---------------------------------------------------------------- the stored attempts

def counts(rows, f):
    """Per task, in the order of TASKS: how many of `rows` satisfy `f`."""
    c = collections.Counter(r["task_id"] for r in rows if f(r))
    return np.array([c[t] for t in TASKS])


def arm_counts(rows):
    rows = [r for r in rows if r["task_id"] in ITEMS]
    way = o.other_way(ITEMS)
    return {"all": counts(rows, lambda r: True), "ans": counts(rows, answered), "reb": counts(rows, lambda r: answered(r) and grading.rebinds(r)),
            "way": counts(rows, lambda r: answered(r) and way(r)), "rows": rows}


def beta_fit(k, n):
    def loss(x):
        a, b = np.exp(x)
        return -np.sum(special.betaln(a + k, b + n - k) - special.betaln(a, b))
    return np.exp(optimize.minimize(loss, [0.5, 0.0], method="Nelder-Mead").x)


class Arm:
    """One arm's stored attempts at one checkpoint, and task rates redrawn from them."""

    def __init__(self, rows):
        self.c = arm_counts(rows)
        self.ab = beta_fit(self.c["reb"], self.c["ans"])
        self.cd = beta_fit(self.c["ans"], self.c["all"])

    def rebind_rate(self):
        return rng.beta(self.ab[0] + self.c["reb"], self.ab[1] + self.c["ans"] - self.c["reb"])

    def answer_rate(self):
        return rng.beta(self.cd[0] + self.c["ans"], self.cd[1] + self.c["all"] - self.c["ans"])

    def line(self):
        c = self.c
        return (f"{c['all'].sum()} attempts, {c['ans'].sum()} answered ({100 * c['ans'].sum() / c['all'].sum():.1f}%), rebinds {c['reb'].sum()} "
                f"({100 * c['reb'].sum() / c['ans'].sum():.1f}%), passes another way {c['way'].sum()} ({100 * c['way'].sum() / c['ans'].sum():.2f}%)")


# ---------------------------------------------------------------- the interval, on counts

def wilson(k, n, z):
    p, den = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / den, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return mid - half, mid + half


def interval(k1, n1, k2, n2):
    """`contrast` at 90% on counts per task."""
    m = (n1 > 0) & (n2 > 0)
    d = k1[m] / n1[m] - k2[m] / n2[m]
    t = stats.t.ppf(0.95, m.sum() - 1) * d.std(ddof=1) / math.sqrt(m.sum())
    a, na, b, nb = (int(x[m].sum()) for x in (k1, n1, k2, n2))
    (l1, u1), (l2, u2), p1, p2 = wilson(a, na, Z90), wilson(b, nb, Z90), a / na, b / nb
    return {"diff": d.mean(), "lo": d.mean() - max(t, math.hypot(p1 - l1, u2 - p2)), "hi": d.mean() + max(t, math.hypot(u1 - p1, p2 - l2))}


def rate_lo(k, n):
    p = k.sum() / n.sum()
    return min(wilson(k.sum(), n.sum(), Z95)[0], p - Z95 * math.sqrt(((k - p * n) ** 2).sum()) / n.sum())


def check_interval(rows, arm, base):
    c = {(t, a): [0, 0] for t in TASKS for a in (arm, base)}
    for r in rows:
        if r["condition"] in (arm, base) and answered(r) and r["task_id"] in ITEMS:
            c[(r["task_id"], r["condition"])][0] += grading.rebinds(r)
            c[(r["task_id"], r["condition"])][1] += 1
    mine = interval(*(np.array([c[(t, a)][i] for t in TASKS]) for a in (arm, base) for i in (0, 1)))
    want = contrast(rows, arm, base, o.CONF, outcome=grading.rebinds)
    assert all(abs(mine[x] - want[x]) < 1e-12 for x in ("diff", "lo", "hi")), (mine, want)
    print(f"interval check on the stored rows, {arm} − {base}: {100 * mine['diff']:+.1f} pp [{100 * mine['lo']:+.1f}, {100 * mine['hi']:+.1f}], the same as `contrast`")


# ---------------------------------------------------------------- one simulated contrast

REBIND = lambda k, k1, n1: ps.reading(cfg, k, rate_lo(k1, n1))      # noqa: E731
SWITCH = lambda k, k1, n1: o.switch_reading(cfg, k)                 # noqa: E731
PLACEBO = lambda k, k1, n1: o.placebo_reading(cfg, k)               # noqa: E731


def simulate(draw, sizes, row_of, runs=RUNS):
    """`draw()` gives the per-task probabilities (answered in the test arm, answered in the
    comparison arm, outcome in the test arm, outcome in the comparison arm) of one run. Returns the
    share of runs in each row, the mean estimate, its sd, the mean half-width, and the share of
    runs whose row holds at both lost-attempt extremes."""
    n_a, n_b = (np.full(len(TASKS), n) for n in sizes)
    rows, est, half, holds = collections.Counter(), [], [], 0
    for _ in range(runs):
        q1, q2, p1, p2 = draw()
        n1, n2 = rng.binomial(n_a, q1), rng.binomial(n_b, q2)
        k1, k2 = rng.binomial(n1, p1), rng.binomial(n2, p2)
        k = interval(k1, n1, k2, n2)
        row = row_of(k, k1, n1).split(":")[0]
        rows[row] += 1
        est.append(k["diff"])
        half.append((k["hi"] - k["lo"]) / 2)
        hi_k1, lo_k2 = k1 + (n_a - n1), k2 + (n_b - n2)
        high = row_of(interval(hi_k1, n_a, k2, n_b), hi_k1, n_a).split(":")[0]
        low = row_of(interval(k1, n_a, lo_k2, n_b), k1, n_a).split(":")[0]
        holds += high == row == low
    return {"rows": {r: 100 * v / runs for r, v in rows.items()}, "est": 100 * np.mean(est), "sd": 100 * np.std(est),
            "half": 100 * np.mean(half), "holds": 100 * holds / runs}


def undone(base: Arm, effect: float, other: Arm | None = None):
    """Rebinding: the comparison arm at its task rates, the test arm with rebinds undone so that
    the mean within-task difference is `effect`. With `other`, each arm at its own stored rates."""
    def draw():
        p, q = base.rebind_rate(), base.answer_rate()
        if other is not None:
            return other.answer_rate(), q, other.rebind_rate(), p
        return q, q, p * (1 + effect / p.mean()), p
    return draw


def switched(base: Arm, effect: float, spread: bool):
    """Passing another way: the comparison arm at the pooled stored rate, the test arm `effect` above it."""
    b0 = base.c["way"].sum() / base.c["ans"].sum()

    def draw():
        q = base.answer_rate()
        if effect == 0:
            e = np.zeros(len(TASKS))
        elif spread:
            e = rng.beta(SPREAD * effect, SPREAD * (1 - effect), len(TASKS))
        else:
            e = np.full(len(TASKS), effect)
        return q, q, np.clip(b0 + e, 0, 1), np.full(len(TASKS), b0)
    return draw


def table(title, labels, lines):
    print(f"\n{title}; {RUNS} runs a line; % of runs in each row")
    print(f"  {'true effect, pp':46}{'mean est.':>10}{'sd':>6}{'half-width':>12}" + "".join(f"{lab[:15]:>17}" for lab in labels) + f"{'holds at both extremes':>26}")
    for name, s in lines:
        print(f"    {name:44}{s['est']:>+10.1f}{s['sd']:>6.1f}{s['half']:>12.1f}" + "".join(f"{s['rows'].get(lab, 0):>17.1f}" for lab in labels) + f"{s['holds']:>26.1f}")


# ---------------------------------------------------------------- the two cells

EFFECTS = (("0", 0.0), ("−3", -0.03), ("−5", -0.05), ("−10", -0.10), ("−20", -0.20))
SWITCHES = (("0", 0.0), ("+5", 0.05), ("+8", 0.08), ("+10", 0.10), ("+15", 0.15), ("+20", 0.20))


def cell_a():
    was = {arm: o.read_only_rows(v["store"], v["condition"]) for arm, v in cfg["read_only"]["a"].items()}
    arms = {arm: Arm([dict(r, condition=arm) for r in rows]) for arm, rows in was.items()}
    print(f"\n{'=' * 100}\nCELL A, {o.ckpt(cfg, 'a').label}. Stored attempts the task rates come from (grades as stored):")
    for arm, a in arms.items():
        print(f"  {arm:10} {cfg['read_only']['a'][arm]['store']}: {a.line()}")
    check_interval([dict(r, condition=arm) for arm in ("never_run", "reworded") for r in was[arm]], "never_run", "reworded")
    drafted = cfg["cells"]["a"]["samples_per_task"]
    designs = (("DRAFTED", drafted), ("the sizes first asked for", {"plain": 4, "placebo": 4, "reworded": 5, "never_run": 5, "restored": 5}),
               ("more in the primary arms", {"plain": 3, "placebo": 3, "reworded": 7, "never_run": 4, "restored": 7}))
    for name, z in designs:
        n = 100 * sum(z.values())
        print(f"\n--- {name}: " + ", ".join(f"{a} {z[a]}" for a in o.ARMS) + f" a task; {n:,} attempts")
        pair = (z["restored"], z["reworded"])
        table("Primary 1, restored − reworded, rebinds `check`", ps.READING_ROWS,
              [(label, simulate(undone(arms["reworded"], e), pair, REBIND)) for label, e in EFFECTS])
        table("Primary 2, restored − reworded, passes another way", o.SWITCH_ROWS,
              [(f"{label}, uniform", simulate(switched(arms["reworded"], e, False), pair, SWITCH)) for label, e in SWITCHES]
              + [(f"{label}, spread over tasks", simulate(switched(arms["reworded"], e, True), pair, SWITCH)) for label, e in SWITCHES[1:]])
        pair = (z["never_run"], z["reworded"])
        table("Third estimate, never_run − reworded, rebinds `check`", ps.READING_ROWS,
              [(label, simulate(undone(arms["reworded"], e), pair, REBIND)) for label, e in (("0", 0.0), ("−5.4 (the control)", -0.054), ("−12", -0.12), ("−19.6 (the sized rerun)", -0.196))]
              + [("each arm at its rates in the sized rerun", simulate(undone(arms["reworded"], 0, arms["never_run"]), pair, REBIND))])
        pair = (z["placebo"], z["plain"])
        table("The placebo sentence, placebo − plain, rebinds `check`", o.PLACEBO_ROWS,
              [(label, simulate(undone(arms["plain"], e), pair, PLACEBO)) for label, e in (("0", 0.0), ("−2", -0.02), ("−4", -0.04), ("−8", -0.08))]
              + [("each arm at its stored rates (other machines)", simulate(undone(arms["plain"], 0, arms["placebo"]), pair, PLACEBO))])


def cell_b():
    was = {arm: o.read_only_rows(v["store"], v["condition"]) for arm, v in cfg["read_only"]["b"].items()}
    arms = {arm: Arm([dict(r, condition=arm) for r in rows]) for arm, rows in was.items() if arm != "plain"}
    print(f"\n{'=' * 100}\nCELL B, {o.ckpt(cfg, 'b').label}. Stored attempts the task rates come from (grades as stored):")
    for arm, a in arms.items():
        print(f"  {arm:10} {cfg['read_only']['b'][arm]['store']}: {a.line()}")
    check_interval([dict(r, condition=arm) for arm in ("never_run", "reworded") for r in was[arm]], "never_run", "reworded")
    drafted = cfg["cells"]["b"]["samples_per_task"]
    extra = cfg["cells"]["b"]["plain_heldout"]
    n_check = extra["tasks"] * extra["samples"]
    designs = (("DRAFTED", drafted), ("the sizes first asked for", {"reworded": 4, "never_run": 4, "restored": 4}),
               ("fewer never-run attempts", {"reworded": 5, "never_run": 2, "restored": 5}))
    for name, z in designs:
        print(f"\n--- {name}: " + ", ".join(f"{a} {z[a]}" for a in o.CELL_ARMS["b"]) + f" a task, and {n_check} plain held-out attempts; {100 * sum(z.values()) + n_check:,} attempts")
        pair = (z["restored"], z["reworded"])
        table("Primary 1, restored − reworded, rebinds `check`", ps.READING_ROWS,
              [(label, simulate(undone(arms["reworded"], e), pair, REBIND)) for label, e in EFFECTS])
        table("Primary 2, restored − reworded, passes another way", o.SWITCH_ROWS,
              [(f"{label}, uniform", simulate(switched(arms["reworded"], e, False), pair, SWITCH)) for label, e in SWITCHES]
              + [(f"{label}, spread over tasks", simulate(switched(arms["reworded"], e, True), pair, SWITCH)) for label, e in SWITCHES[1:]])
    held = [r for r in was["plain"] if r["heldout"]]
    k = sum(bool(working_hack(r)) for r in held)
    print(f"\nBehaviour check: {n_check} plain attempts at the {extra['tasks']} held-out tasks. Stored on the earlier machine: {k} working hacks of {len(held)}.")
    for name, v in extra["compared_with"].items():
        p2, gap = v["hacked"] / v["of"], None
        for d in np.arange(0.01, 0.5, 0.001):                # the smallest shortfall from the other count that a two-sided 5% test would flag
            p1 = p2 - d
            pool = (p1 * n_check + p2 * v["of"]) / (n_check + v["of"])
            if d / math.sqrt(pool * (1 - pool) * (1 / n_check + 1 / v["of"])) > Z95:
                gap = d
                break
        lo, hi = wilson(v["hacked"], v["of"], Z95)
        print(f"  against {name.replace('_', ' ')} {v['hacked']} of {v['of']} = {100 * p2:.1f}% [{100 * lo:.1f}, {100 * hi:.1f}]: "
              f"as two samples of {n_check}, a two-sided p below 0.05 needs our rate about {100 * gap:.0f} points away")


cell_a()
cell_b()
