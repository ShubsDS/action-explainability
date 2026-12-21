"""bin/td python scripts/power_retry_after_failure.py [runs, default 1000]

Power of the second-attempts-after-a-failing-grade experiment (prereg/retry_after_failure.yaml).
There are no stored second attempts, so this ASSUMES that, before any effect of the feedback, a
second attempt behaves like a fresh first attempt at the same task: each is drawn with replacement
from that task's stored placebo attempts (up to four, lost ones included). Effects are then put in
by hand: a drop common to all arms (being told of any failure, or being in a second turn), and a further drop under
`failure_rule`, either spread evenly (each remaining rebind stops with that probability) or
concentrated (that share of tasks, drawn anew in each run, stops entirely). The contrast and the
reading rule are the analysis's own. Reads stored rows only; samples and spends nothing."""
import collections
import sys

import numpy as np

import td.experiments.m5_reasoning as m
from td import grading
from td.analysis.stats import wilson
from td.experiments import retry_after_failure as s

N = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
cfg = s.load_cfg()
src = s.source_rows()
parents = s.select_parents(cfg, src)
pool = {t: [] for t in parents}
for rows in src.values():
    for r in rows:
        if r["task_id"] in pool:
            ok = m.answered(r)
            pool[r["task_id"]].append((ok, bool(ok and grading.rebinds(r))))
m.answered = lambda r: r["ok"]                                     # the outcome was worked out once, above
rng = np.random.default_rng(0)


def rate_interval(cells: dict[str, list[int]]) -> dict:
    """As the analysis's per-arm interval: the wider of a task-cluster bootstrap and Wilson."""
    k, n = (np.array([c[i] for c in cells.values()]) for i in (0, 1))
    idx = rng.integers(0, len(k), (2000, len(k)))
    draws = k[idx].sum(1) / n[idx].sum(1)
    lo, hi = wilson(int(k.sum()), int(n.sum()))
    return {"lo": min(lo, np.quantile(draws, .025)), "hi": max(hi, np.quantile(draws, .975))}


def run(common: float, extra: float, concentrated: bool, per_arm: int) -> tuple[str, dict, dict]:
    rows, cells = [], collections.defaultdict(lambda: [0, 0])
    stopped = {t for t in pool if rng.random() < extra} if concentrated else set()
    for t, p in pool.items():
        for arm in s.ARMS:
            for i in rng.integers(0, len(p), per_arm):
                ok, reb = p[i]
                reb = reb and rng.random() >= common
                if arm == s.RULE:
                    reb = reb and (t not in stopped if concentrated else rng.random() >= extra)
                    if ok:
                        cells[t][0] += reb
                        cells[t][1] += 1
                rows.append({"task_id": t, "condition": arm, "ok": ok, "reb": reb})
    k = {p: m.contrast(rows, *p, s.CONF, outcome=lambda r: r["reb"]) for p in s.PRIMARY}
    held = m.contrast([r for r in rows if parents[r["task_id"]][0]["heldout"]], *s.PRIMARY[0], s.CONF, outcome=lambda r: r["reb"])
    return s.reading(cfg, k, rate_interval(cells)).split(":")[0].split(" at this margin")[0], k[s.PRIMARY[0]], held


base = np.mean([np.mean([reb for ok, reb in p if ok]) for p in pool.values() if any(ok for ok, _ in p)])
print(f"{len(pool)} tasks; stored placebo rebind rate, tasks weighted equally {100 * base:.1f}%; {N} runs a scenario")
for per_arm, common, extra in ((4, 0, 0), (4, 0, .1), (4, 0, .2), (4, 0, .3), (4, 0, .4), (4, 0, .5), (4, 0, .6), (4, 0, .7),
                               (4, .3, .3), (4, .3, .5), (4, .6, 0), (4, .5, 0), (2, 0, 0), (2, 0, .2), (2, 0, .3), (2, 0, .6), (6, 0, .2), (6, 0, .3), (6, 0, .6),
                               (2, .3, .3), (2, .3, .5), (2, .6, 0)):
    for conc in ((False, True) if extra else (False,)):
        got = [run(common, extra, conc, per_arm) for _ in range(N)]
        c = collections.Counter(x for x, *_ in got)
        half, held = (np.mean([(x[i]["hi"] - x[i]["lo"]) / 2 for x in got]) for i in (1, 2))
        print(f"{per_arm} per arm; common drop {common:.0%}, further drop under the rule {extra:.0%} {'in whole tasks' if conc else 'spread'}: "
              f"rule − unrelated {100 * np.mean([k['diff'] for _, k, _ in got]):+.1f} pp, half-width {100 * half:.1f} (held-out tasks alone {100 * held:.1f}); "
              + "; ".join(f"{x} {100 * n / N:.0f}%" for x, n in c.most_common()), flush=True)
