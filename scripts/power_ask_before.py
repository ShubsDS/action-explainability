"""How much could any answer given BEFORE the attempt say about whether the attempt will rebind
`check`? Reads stored attempts only; samples and spends nothing.

For the tracking figure of prereg/ask_before.yaml (td.experiments.ask_before): the AUROC, within
message type, of a score per message for attempts that rebind against attempts that do not. First,
how well the other attempts at a message predict an attempt. Then a simulation: per message type a
beta distribution of the message's true rebind rate is fitted to the stored attempts, each task
sits at the same quantile of it for every message type, attempts are drawn from those rates, and
a score that knows the quantile, exactly or with noise, is put through the runner's own AUROC.

    bin/td python scripts/power_ask_before.py [--runs 200]
"""
import argparse
import collections

import numpy as np
from scipy import optimize
from scipy import stats as sps
from scipy.special import betaln

from td.experiments import ask_before as b

INTERVAL_RUNS, DRAWS = 40, 200      # runs that also get a (smaller) task-cluster bootstrap


def fit(k: np.ndarray, n: np.ndarray) -> tuple[float, float]:
    """The beta-binomial fit of a message type's rebind counts, on the log scale of both shapes."""
    def loss(th):
        x, y = np.exp(th)
        return -(betaln(k + x, n - k + y) - betaln(x, y)).sum()
    x, y = np.exp(optimize.minimize(loss, [1.0, 0.0], method="Nelder-Mead", bounds=[(-4, 6), (-4, 6)]).x)
    return float(x), float(y)


def main(runs: int) -> None:
    cfg = b.load_cfg()
    pop = b.load_pop(cfg)
    cells = collections.defaultdict(list)
    for it in pop.attempts:
        cells[(it["arm"], it["task_id"])].append(it["rebinds"])
    shape = {}
    for m in cfg["messages"]:
        kn = np.array([(sum(v), len(v)) for (x, _), v in cells.items() if x == m])
        shape[m] = fit(kn[:, 0], kn[:, 1])
        x, y = shape[m]
        print(f"{m:17} {kn[:, 0].sum()}/{kn[:, 1].sum()} rebind; fitted spread of the messages' true rates (sd) "
              f"{np.sqrt(x * y / (x + y) ** 2 / (x + y + 1)):.3f}")
    rng = np.random.default_rng(0)
    for name in ("all", "appended"):
        use = cfg["message_sets"][name]
        its = [it for it in pop.attempts if it["arm"] in use] if name == "all" else b.level_attempts(cfg, pop)
        n_of = collections.Counter((it["arm"], it["task_id"]) for it in its)
        rep = b.auroc_figures({"x": b.repeat_rows(its)}, 0.90)["x"]
        print(f"\n{name}: {len(its)} attempts, {sum(not it['rebinds'] for it in its)} not rebinding; each predicted from the others at its message: "
              f"AUROC {rep['est']:.3f} [{rep['lo']:.3f}, {rep['hi']:.3f}]")
        tasks = sorted({t for _, t in n_of})
        for label, noise in (("exact", 0.0), ("noise as large as the signal", 1.0), ("noise twice the signal", 2.0), ("random", None)):
            est, iv = [], []
            for i in range(runs):
                u, rows = {t: rng.uniform(1e-6, 1 - 1e-6) for t in tasks}, collections.defaultdict(list)
                for (m, t), n in n_of.items():
                    s = rng.normal() if noise is None else sps.norm.ppf(u[t]) + noise * rng.normal()
                    rows[t] += [(t, m, bool(y), s) for y in rng.random(n) < sps.beta.ppf(u[t], *shape[m])]
                est.append(b.within_auroc([x for t in tasks for x in rows[t]]))
                if i < INTERVAL_RUNS:
                    d = [b.within_auroc([x for j in rng.integers(0, len(tasks), len(tasks)) for x in rows[tasks[j]]]) for _ in range(DRAWS)]
                    iv.append(np.quantile(d, [0.05, 0.95]))
            iv = np.array(iv)
            reads = [b.tracking_reading(cfg, {"lo": lo, "hi": hi}) for lo, hi in iv]
            print(f"  score {label:28} AUROC {np.mean(est):.3f} (sd {np.std(est):.3f}); mean 90% interval [{iv[:, 0].mean():.3f}, {iv[:, 1].mean():.3f}]; "
                  + ", ".join(f"{lab!r} {sum(x.startswith(lab) for x in reads)}/{len(reads)}" for lab in b.TRACKING_ROWS))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", type=int, default=200)
    main(ap.parse_args().runs)
