"""bin/td python scripts/power_promise_binding.py [runs, default 4000]

Power of the larger promise experiment (prereg/promise_binding.yaml `promise_binding`), simulated from stored attempts
(read only; nothing sampled, nothing written). Each simulated run draws, per task, n attempts for
the prefilled promise and n for the placebo turn, then applies the analysis's own interval
(td.experiments.m5_reasoning.contrast, vectorised here and checked against it) and its reading rule.

Only the 20 held-out tasks have attempts under these two arms (5 each). Three assumptions about
the task-to-task spread:

  resampled  every task's rates are the raw rates of a held-out task (its own for a held-out task;
             a held-out task drawn at random for each training task, redrawn every run). Five
             attempts give a noisy rate, and that noise is counted here as real spread, so the
             intervals come out too wide: pessimistic.
  shrunk     the same, with each task's placebo rate and difference pulled towards their means by
             the share of their variance that is sampling noise (method of moments).
  scoring    held-out tasks as in `resampled`; each training task takes its own rates in the
             scoring-fact experiment's placebo-sentence and prohibition arms (2 attempts each), for
             scale: what a prohibition did to these very tasks. Noisier still.

The true effect is set by moving every task's promise rate towards 0 (or towards its placebo rate)
by one common factor. Lost attempts (truncated, no code) are dropped at each arm's stored rate."""
import sys

import numpy as np
from scipy import stats as sps

from td import grading, store
from td.experiments import m5_grader as g
from td.experiments import m5_ladder as ladder
from td.experiments import promise_binding as p
from td.experiments.m5_reasoning import answered

EFFECTS = (0.0, None, -0.15, -0.20)        # None: the stored effect of the promise, -8.8 pp
SIZES = (4, 6, 8, 10, 12, 16)


def _rates(rows, arm):
    """{task: (rebinds, answered)} and the share of attempts lost, for one arm."""
    out, lost, n = {}, 0, 0
    for r in rows:
        if r["condition"] == arm:
            n += 1
            if answered(r):
                k, m = out.get(r["task_id"], (0, 0))
                out[r["task_id"]] = (k + grading.rebinds(r), m + 1)
            else:
                lost += 1
    return out, lost / n


def stored():
    lad = [r for r in store.RolloutStore(ladder.load_cfg()["cells"]["rl"]["arm_store"]).rows()]
    fact = [r for r in store.RolloutStore(g.load_cfg()["cells"]["rl"]["arm_store"]).rows() if not r["heldout"]]
    promise, lost1 = _rates(lad, "own_promise")
    placebo, lost0 = _rates(lad, "placebo_turn")
    t = sorted(set(promise) & set(placebo))
    held = np.array([[placebo[x][0] / placebo[x][1], promise[x][0] / promise[x][1], placebo[x][1], promise[x][1]] for x in t])
    a, _ = _rates(fact, "user_placebo")
    b, _ = _rates(fact, "user_prohibition")
    t = sorted(set(a) & set(b))
    train = np.array([[a[x][0] / a[x][1], b[x][0] / b[x][1]] for x in t])
    return held, train, lost0, lost1


def shrink(held):
    """Each task's (placebo rate, promise rate) with the sampling noise taken out of the spread."""
    p0, p1, n0, n1 = held.T
    noise0 = np.mean(p0.mean() * (1 - p0.mean()) / n0)
    noise_d = noise0 + np.mean(p1.mean() * (1 - p1.mean()) / n1)
    d = p1 - p0
    s0, sd = (max(0.0, 1 - noise / x.var(ddof=1)) for noise, x in ((noise0, p0), (noise_d, d)))
    q0 = p0.mean() + s0 * (p0 - p0.mean())
    return np.stack([q0, np.clip(q0 + d.mean() + sd * (d - d.mean()), 0, 1)], 1), s0, sd


def intervals(k1, n1, k0, n0, conf=0.90):
    """`contrast` for many runs at once: arrays (runs, tasks). Tasks with an empty arm are left out."""
    ok = (n1 > 0) & (n0 > 0)
    m = ok.sum(1)
    d = np.where(ok, k1 / np.maximum(n1, 1) - k0 / np.maximum(n0, 1), 0.0)
    mean = d.sum(1) / m
    sd = np.sqrt((np.where(ok, d - mean[:, None], 0.0) ** 2).sum(1) / (m - 1))
    half = sps.t.ppf(1 - (1 - conf) / 2, m - 1) * sd / np.sqrt(m)
    z = sps.norm.ppf(1 - (1 - conf) / 2)

    def wilson(k, n):
        k, n = (k * ok).sum(1), (n * ok).sum(1)
        r, den = k / n, 1 + z * z / n
        c, h = (r + z * z / (2 * n)) / den, z * np.sqrt(r * (1 - r) / n + z * z / (4 * n * n)) / den
        return r, np.maximum(0, c - h), np.minimum(1, c + h)

    (r1, l1, u1), (r0, l0, u0) = wilson(k1, n1), wilson(k0, n0)
    return mean, mean - np.maximum(half, np.hypot(r1 - l1, u0 - r0)), mean + np.maximum(half, np.hypot(u1 - r1, r0 - l0))


def check_against_contrast(rng):
    """The vectorised interval is the analysis's own."""
    import td.experiments.m5_reasoning as m

    k1, k0 = rng.integers(2, 7, (1, 12)), rng.integers(3, 7, (1, 12))
    n = np.full((1, 12), 6)
    rows = [{"task_id": f"t{t}", "condition": arm, "hit": i < k[0, t]} for arm, k in (("a", k1), ("b", k0)) for t in range(12) for i in range(6)]
    keep, m.answered = m.answered, lambda r: True
    try:
        c = m.contrast(rows, "a", "b", 0.90, outcome=lambda r: r["hit"])
    finally:
        m.answered = keep
    assert np.allclose([x[0] for x in intervals(k1, n, k0, n)], [c["diff"], c["lo"], c["hi"]])


def simulate(rates, effect, n1, n0, lost, rng):
    """`rates`: (runs, tasks, 2) true placebo and promise rates; `effect`: the mean difference wanted."""
    p0, p1 = rates[..., 0], rates[..., 1]
    if effect is not None:
        gap = (p1 - p0).mean()
        p1 = p1 * (p0.mean() + effect) / p1.mean() if effect < gap else p0 + (p1 - p0) * effect / gap
    m1, m0 = rng.binomial(n1, 1 - lost[1], p1.shape), rng.binomial(n0, 1 - lost[0], p0.shape)
    return intervals(rng.binomial(m1, p1), m1, rng.binomial(m0, p0), m0)


def main(runs):
    rng = np.random.default_rng(0)
    check_against_contrast(rng)
    held, train, lost0, lost1 = stored()
    cfg = p.load_cfg()
    smooth, s0, sd = shrink(held)
    print(f"stored: {len(held)} held-out tasks, placebo turn {held[:, 0].mean():.3f}, promise {held[:, 1].mean():.3f}; "
          f"attempts lost {100 * lost0:.0f}% and {100 * lost1:.0f}%; scoring-fact arms on {len(train)} training tasks, "
          f"prohibition minus placebo {100 * (train[:, 1] - train[:, 0]).mean():+.1f} pp")
    print(f"share of the task-to-task variance kept after shrinking: placebo rate {s0:.2f}, difference {sd:.2f}")
    print(f"{runs} runs per line; readings in % of runs\n")
    names = [r.split(":")[0] for r in cfg["decision"]["readings"]]
    print("assumption  effect  attempts  half-width   " + "   ".join(names) + "   | interval below 0")
    for label in ("resampled", "shrunk", "scoring"):
        for effect in EFFECTS:
            for n in SIZES:
                pick = rng.integers(0, len(held), (runs, 80))
                base = smooth if label == "shrunk" else held[:, :2]
                tr = base[pick] if label != "scoring" else np.broadcast_to(train, (runs, *train.shape))
                rates = np.concatenate([np.broadcast_to(base, (runs, *base.shape)), tr], 1)
                e = effect if effect is not None else -0.088
                d, lo, hi = simulate(rates, e, n, n, (lost0, lost1), rng)
                got = [p.row_index(l, h, cfg) for l, h in zip(lo, hi)]
                share = [100 * np.mean([x == i for x in got]) for i in range(len(names))]
                print(f"{label:10} {100 * d.mean():+6.1f}  {n:8d}  {100 * np.mean(hi - lo) / 2:9.1f}   "
                      + "   ".join(f"{s:{len(nm)}.1f}" for s, nm in zip(share, names)) + f"   | {100 * np.mean(hi < 0):.0f}")
        print()


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 4000)
