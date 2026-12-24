"""bin/td python scripts/power_retry_dissection.py [runs, default 2000]

Sizes and power of the experiment that takes the follow-up message apart (prereg/retry_dissection.yaml),
simulated from the stored second attempts of the earlier run (prereg/retry_after_failure.yaml; read
only, nothing sampled or written). It chooses the attempts per task and arm within the limit on the
total, then prints how often each primary contrast reaches each of its rows.

What is measured and what is assumed. `failed` and `failed_check` repeat two messages of the earlier
run, so each task has four stored second attempts under each (55.8% and 7.8% still rebind). The
three new arms have no stored attempt; a scenario says what they do:
  again        as after the failure alone (55.8%), or as a fresh first attempt at the task (89.1%,
               from the four stored placebo first attempts)
  rule_check   the `again` rate lowered by a stated number of points, either spread evenly (every
               rebind stops with the same probability) or in whole tasks (that share of tasks stops
               entirely); or the task's own rate under the earlier run's failure with its reason
               (7.8%) or with the unrelated reason (27.3%)
  noted_check  the task's rate under the unrelated reason; it enters no primary contrast
A simulated run draws each arm's planned attempts per task; an attempt is truncated or without code
at its arm's stored share, and otherwise rebinds `check` at the task's rate. Task rates come from
the stored attempts in one of two ways:
  redrawn   each run draws a task's rate afresh from what four attempts leave open (a beta
            distribution fitted over tasks for that message, updated by the task's own counts),
            independently for each arm. Rates of one task under two messages are then less alike
            than the stored ones, so the intervals come out somewhat wide.
  literal   the stored shares themselves: 4 of 4 is a rate of exactly 100%. Between arms built from
            different messages this counts the noise of four attempts as real differences between
            tasks (wider); between `rule_check` and `again` in the lowered scenarios it leaves no
            spread in the effect (narrower).
The interval is td.experiments.m5_reasoning.contrast's, computed on counts for many runs at once
and compared with that function on the earlier run's rows at the start. The rows are the runner's.
"""
import collections
import itertools
import sys

import numpy as np
from scipy import optimize, special, stats

from td import grading
from td.experiments import retry_after_failure as first
from td.experiments import retry_dissection as s
from td.experiments.m5_reasoning import answered, contrast

Z90 = stats.norm.ppf(0.95)
LIMIT = 1600                        # second attempts in all
CLEAR_PP = 6.5                      # a truth this far from the margin or farther is one the run should read
TIE = 0.03                          # allocations whose worst case is within this of the best count as tied
SIZES = (2, 4, 6, 8)                # even, so that every arm draws on a task's two parents alike
ONLY, REASON, UNRELATED, FRESH = first.PLAIN, first.RULE, first.UNRELATED, "fresh first attempt"


# ---------------------------------------------------------------- the interval, on counts, many runs at once

def wilson(k, n, z=Z90):
    p, den = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / den, z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return mid - half, mid + half


def interval(k1, n1, k2, n2) -> dict:
    """`contrast` on per-task counts. Arrays of shape (runs, tasks); arm 1 minus arm 2."""
    k1, n1, k2, n2 = (np.atleast_2d(np.asarray(x, float)) for x in (k1, n1, k2, n2))
    m = (n1 > 0) & (n2 > 0)
    d = np.where(m, k1 / np.maximum(n1, 1) - k2 / np.maximum(n2, 1), 0.0)
    cnt = m.sum(1)
    mean = d.sum(1) / cnt
    sd = np.sqrt((np.where(m, (d - mean[:, None]) ** 2, 0.0)).sum(1) / (cnt - 1))
    t = stats.t.ppf(0.95, cnt - 1) * sd / np.sqrt(cnt)
    a, na, b, nb = ((x * m).sum(1) for x in (k1, n1, k2, n2))
    (l1, u1), (l2, u2), p1, p2 = wilson(a, na), wilson(b, nb), a / na, b / nb
    return {"diff": mean, "lo": mean - np.maximum(t, np.hypot(p1 - l1, u2 - p2)), "hi": mean + np.maximum(t, np.hypot(u1 - p1, p2 - l2))}


def rows_of(c: dict, margin_pp: float) -> np.ndarray:
    """The runner's `row_index` for many intervals: 0 wholly below −margin, 1 wholly inside ±margin, 2 anything else."""
    m = margin_pp / 100
    return np.where(c["hi"] < -m, 0, np.where((c["lo"] > -m) & (c["hi"] < m), 1, 2))


def true_row(pp: float, margin_pp: float) -> int:
    """The row a contrast should reach if its interval were a point at the truth."""
    return 0 if pp < -margin_pp else 1 if pp < margin_pp else 2


# ---------------------------------------------------------------- the stored attempts

def counts(rows: list[dict], tasks: list[str]) -> dict[str, np.ndarray]:
    """Per task, in the order of `tasks`: attempts, truncated, answered, answered and rebinding."""
    out = {k: np.zeros(len(tasks)) for k in ("n", "trunc", "ans", "reb")}
    at = {t: i for i, t in enumerate(tasks)}
    for r in rows:
        i = at[r["task_id"]]
        ok = answered(r)
        out["n"][i] += 1
        out["trunc"][i] += bool(r["truncated"])
        out["ans"][i] += ok
        out["reb"][i] += ok and grading.rebinds(r)
    return out


def beta_fit(k, n) -> tuple[float, float]:
    """The beta distribution of task rates that makes the stored counts most likely."""
    def loss(x):
        a, b = np.exp(x)
        return -np.sum(special.betaln(a + k, b + n - k) - special.betaln(a, b))
    a, b = np.exp(optimize.minimize(loss, [0.0, 0.0], method="Nelder-Mead").x)
    return float(a), float(b)


def variance_split(rows, arm, base):
    """Variance over tasks of the within-task difference, and the part sampling within tasks explains."""
    by = collections.defaultdict(lambda: {arm: [], base: []})
    for r in rows:
        if r["condition"] in (arm, base) and answered(r):
            by[r["task_id"]][r["condition"]].append(float(grading.rebinds(r)))
    two = [c for c in by.values() if min(len(c[arm]), len(c[base])) >= 2]
    d = [np.mean(c[arm]) - np.mean(c[base]) for c in two]
    return len(two), np.var(d, ddof=1), np.mean([sum(np.var(c[a], ddof=1) / len(c[a]) for a in (arm, base)) for c in two])


class Stored:
    """The earlier run's main rows and the placebo first attempts behind its parents."""

    def __init__(self):
        e = first.load_cfg()
        items, parents = first.load(e)
        self.rows, _ = first.load_rows(e, False, first.specs(e, False, items, parents))
        self.tasks = sorted(parents)
        if len(self.rows) != e["attempts"]:
            raise SystemExit(f"the earlier run's store holds {len(self.rows)} of its {e['attempts']} main rows; the power figures need them all")
        fresh = [r for rs in first.source_rows().values() for r in rs if r["task_id"] in parents]
        self.by = {arm: counts([r for r in self.rows if r["condition"] == arm], self.tasks) for arm in first.ARMS}
        self.by[FRESH] = counts(fresh, self.tasks)
        self.fit = {arm: beta_fit(c["reb"], c["ans"]) for arm, c in self.by.items()}
        self.tokens = {arm: [r["n_output_tokens"] for r in self.rows if r["condition"] == arm] for arm in first.ARMS}
        self.tokens[FRESH] = [r["n_output_tokens"] for r in fresh]

    def rate(self, arm: str) -> float:
        """The stored rebind rate, tasks weighted equally."""
        c = self.by[arm]
        return float(np.mean(c["reb"][c["ans"] > 0] / c["ans"][c["ans"] > 0]))

    def lost(self, arm: str) -> tuple[float, float]:
        """(share truncated, share without code) of the stored attempts."""
        c = self.by[arm]
        return float(c["trunc"].sum() / c["n"].sum()), float((c["n"] - c["trunc"] - c["ans"]).sum() / c["n"].sum())

    def draw(self, rng, arm: str, runs: int, how: str) -> np.ndarray:
        """Task rates under one stored message, shape (runs, tasks)."""
        c = self.by[arm]
        if how == "literal":
            return np.tile(np.where(c["ans"] > 0, c["reb"] / np.maximum(c["ans"], 1), self.rate(arm)), (runs, 1))
        a, b = self.fit[arm]
        return rng.beta(a + c["reb"], b + c["ans"] - c["reb"], (runs, len(self.tasks)))


# ---------------------------------------------------------------- scenarios and one simulation

def scenarios(st: Stored) -> list[dict]:
    """What the new arms do. `drop` is the fall of rule_check below again in points of the stored
    `again` rate; `as` names the stored message whose task rates rule_check takes instead."""
    out = []
    for base, label in ((ONLY, "again as after the failure alone"), (FRESH, "again as a fresh first attempt")):
        level = 100 * st.rate(base)
        for drop in ((0, 6.5, 10, 15, 20, 25, 30, 40) if base == ONLY else (0, 6.5, 25, 45)):
            for whole in ((False, True) if drop else (False,)):
                out.append({"again": base, "drop": drop, "whole": whole, "q": drop / level,
                            "label": f"{label}; the rule lowers it by {drop:g} points" + (", in whole tasks" if whole else ", spread" if drop else "")})
        for src, what in ((UNRELATED, "the unrelated reason"), (REASON, "the failure with its reason")):
            out.append({"again": base, "as": src, "label": f"{label}; rule_check as after {what}"})
    return out


def simulate(st: Stored, sc: dict, sizes: dict[str, int], runs: int, how: str, rng) -> dict:
    """Counts per arm for `runs` runs: {arm: {k, n (answered), all, trunc}}, and the true task rates."""
    shape = (runs, len(st.tasks))
    theta, like = {}, {s.FAILED: ONLY, s.FAILED_CHECK: REASON, s.AGAIN: sc["again"], s.NOTED: UNRELATED}
    for arm, src in like.items():
        theta[arm] = st.draw(rng, src, runs, how)
    if "as" in sc:
        theta[s.RULE], like[s.RULE] = st.draw(rng, sc["as"], runs, how), sc["as"]
    else:
        like[s.RULE] = REASON
        theta[s.RULE] = theta[s.AGAIN] * (rng.random(shape) >= sc["q"]) if sc["whole"] else theta[s.AGAIN] * (1 - sc["q"])
    out = {"theta": theta}
    for arm in s.ARMS:
        cut, bare = st.lost(like[arm])
        trunc = rng.binomial(sizes[arm], cut, shape)
        ans = sizes[arm] - trunc - rng.binomial(sizes[arm] - trunc, bare / (1 - cut), shape)
        out[arm] = {"k": rng.binomial(ans, theta[arm]), "n": ans, "all": np.full(shape, sizes[arm]), "trunc": trunc}
    return out


def read(sim: dict, arm: str, base: str, margin: float) -> dict:
    """One contrast over the runs: its interval, rows, the truth, and the rows under the two bounds on lost attempts."""
    a, b = sim[arm], sim[base]
    c = interval(a["k"], a["n"], b["k"], b["n"])
    rows = rows_of(c, margin)
    lost = rows_of(interval(a["k"], a["all"], b["k"], b["all"]), margin)                                  # every lost attempt a non-rebind
    cut = rows_of(interval(a["k"] + a["trunc"], a["n"] + a["trunc"], b["k"] + b["trunc"], b["n"] + b["trunc"]), margin)   # every truncated one a rebind
    return {"rows": rows, "half": (c["hi"] - c["lo"]) / 2, "est": c["diff"], "truth": 100 * float((sim["theta"][arm] - sim["theta"][base]).mean()),
            "depends": (lost != rows) | (cut != rows)}


def primaries(st: Stored, sc: dict, sizes: dict[str, int], runs: int, how: str, rng, margin: float) -> dict:
    sim = simulate(st, sc, sizes, runs, how, rng)
    out = {key: read(sim, *pair, margin) for key, pair in s.PRIMARY.items()}
    for key, r in out.items():
        r["want"] = true_row(r["truth"], margin)
        r["hit"] = float((r["rows"] == r["want"]).mean())
        r["clear"] = abs(abs(r["truth"]) - margin) >= CLEAR_PP
    out["secondary"] = {pair: float(read(sim, *pair, margin)["half"].mean()) for pair in s.SECONDARY}
    return out


# ---------------------------------------------------------------- the choice of sizes

def candidates(n_tasks: int, limit: int = LIMIT) -> list[dict[str, int]]:
    """Every allocation with 2 attempts in each arm that enters no primary contrast, an even size
    in the three that do, and the last two or four attempts a task the limit allows used or left."""
    most = limit // n_tasks // 2 * 2
    out = []
    for a, c, r in itertools.product(SIZES, repeat=3):
        if most - 2 <= a + c + r + 4 <= most:
            out.append({s.AGAIN: a, s.FAILED: 2, s.FAILED_CHECK: c, s.NOTED: 2, s.RULE: r})
    return out


def score(st: Stored, sizes: dict[str, int], scs: list[dict], runs: int, rng, margin: float) -> dict:
    """The worst and the mean share of runs that reach the true row, over the clear truths, per primary."""
    hits = {key: [] for key in s.PRIMARY}
    for sc in scs:
        p = primaries(st, sc, sizes, runs, "redrawn", rng, margin)
        for key in s.PRIMARY:
            if p[key]["clear"]:
                hits[key].append(p[key]["hit"])
    return {"worst": {k: min(v) for k, v in hits.items()}, "mean": {k: float(np.mean(v)) for k, v in hits.items()}}


def name(sizes: dict[str, int]) -> str:
    return "/".join(str(sizes[a]) for a in s.ARMS)


def table(st: Stored, sizes: dict[str, int], scs: list[dict], runs: int, margin: float, seed: int) -> None:
    short = {"grade_adds": ("grade adds", "about as much", "not settled"), "rule_binds": ("binds", "does not", "not settled")}
    n = len(st.tasks) * sum(sizes.values())
    print(f"\n{name(sizes)} attempts a task ({', '.join(s.ARMS)}), {n:,} in all; {runs} runs a line; task rates redrawn (literal in brackets)")
    print("  % of runs in each row; * marks the true row; a truth within "
          f"{CLEAR_PP:g} pp of the margin is marked ~ and is not one the run can be expected to read")
    half = collections.defaultdict(list)
    for sc in scs:
        got = {how: primaries(st, sc, sizes, runs, how, np.random.default_rng(seed), margin) for how in ("redrawn", "literal")}
        print(f"  {sc['label']}")
        for key, (arm, base) in s.PRIMARY.items():
            r, lit = got["redrawn"][key], got["literal"][key]
            cells = "; ".join(f"{'*' if i == r['want'] else ''}{short[key][i]} {100 * (r['rows'] == i).mean():.0f} ({100 * (lit['rows'] == i).mean():.0f})" for i in range(3))
            print(f"      {arm} − {base}: truth {r['truth']:+.1f} pp{'' if r['clear'] else ' ~'}; {cells}; half-width {100 * r['half'].mean():.1f} ({100 * lit['half'].mean():.1f}); "
                  f"depends on lost attempts {100 * r['depends'].mean():.0f}")
        for pair, h in got["redrawn"]["secondary"].items():
            half[pair].append(100 * h)
    print("  secondary contrasts, mean half-width over these scenarios (redrawn): "
          + "; ".join(f"{a} − {b} {min(h):.1f} to {max(h):.1f} pp" for (a, b), h in half.items()))


def main(runs: int) -> None:
    cfg, st = s.load_cfg(), Stored()
    margin = cfg["decision"]["margin_pp"]
    print(f"{len(st.tasks)} tasks with a parent; the earlier run's {len(st.rows):,} stored second attempts and the {int(st.by[FRESH]['n'].sum())} placebo first attempts behind them")
    for arm in (*first.ARMS, FRESH):
        c, tok = st.by[arm], np.array(st.tokens[arm])
        cut, bare = st.lost(arm)
        a, b = st.fit[arm]
        print(f"  {arm:20} rebinds {int(c['reb'].sum())}/{int(c['ans'].sum())} = {100 * c['reb'].sum() / c['ans'].sum():.1f}% (tasks weighted equally {100 * st.rate(arm):.1f}%); "
              f"truncated {100 * cut:.1f}%, no code {100 * bare:.1f}%; output tokens mean {tok.mean():,.0f}, median {np.median(tok):,.0f}; beta fit {a:.2f}, {b:.2f}")

    k = {arm: st.by[arm] for arm in (REASON, ONLY)}
    mine = interval(k[REASON]["reb"], k[REASON]["ans"], k[ONLY]["reb"], k[ONLY]["ans"])
    want = contrast(st.rows, REASON, ONLY, s.CONF, outcome=grading.rebinds)
    assert all(abs(float(mine[x][0]) - want[x]) < 1e-12 for x in ("diff", "lo", "hi")), (mine, want)
    assert int(rows_of(mine, margin)[0]) == s.row_index(want, margin)
    print(f"interval check on the earlier run's rows, {REASON} − {ONLY}: {100 * want['diff']:+.1f} pp [{100 * want['lo']:+.1f}, {100 * want['hi']:+.1f}], the same as `contrast`")
    for a, b in ((REASON, ONLY), (REASON, UNRELATED), (UNRELATED, ONLY)):
        n, total, within = variance_split(st.rows, a, b)
        print(f"variance of the task differences, {a} − {b}, {n} tasks: {total:.3f}, of which sampling within tasks explains {within:.3f}")
    even = dict.fromkeys(s.ARMS, 4)
    nothing = {"again": ONLY, "drop": 0, "whole": False, "q": 0.0, "label": ""}
    for how in ("redrawn", "literal"):
        sim = simulate(st, nothing, even, runs, how, np.random.default_rng(1))
        r = read(sim, s.FAILED_CHECK, s.FAILED, margin)
        print(f"calibration, failed_check − failed at 4 attempts each, task rates {how}: mean estimate {100 * r['est'].mean():+.1f} pp, half-width {100 * r['half'].mean():.1f} pp "
              f"(the earlier run: {100 * want['diff']:+.1f}, half-width {100 * (want['hi'] - want['lo']) / 2:.1f})")

    scs = scenarios(st)
    cands = candidates(len(st.tasks))
    print(f"\nSizing: {len(cands)} allocations of at most {LIMIT // len(st.tasks) // 2 * 2} attempts a task ({LIMIT:,} in all over {len(st.tasks)} tasks), task rates redrawn, {runs} runs a scenario.")
    print(f"  Share of runs in which a primary contrast reaches its true row, over the scenarios whose truth is at least {CLEAR_PP:g} pp from the margin: worst case, then mean.")
    scored = []
    for sizes in cands:
        sc = score(st, sizes, scs, runs, np.random.default_rng(2), margin)
        scored.append((min(sc["worst"].values()), float(np.mean(list(sc["mean"].values()))), sizes, sc))
    top = max(x[0] for x in scored)
    even = lambda z: min(z[a] for pair in s.PRIMARY.values() for a in pair)                      # noqa: E731
    scored.sort(key=lambda x: (x[0] < top - TIE, -even(x[2]) if x[0] >= top - TIE else 0, -x[0] if x[0] < top - TIE else -x[1]))
    for worst, mean, sizes, sc in scored:
        mark = " DRAFTED" if sizes == cfg["attempts_per_task"] else ""
        print(f"  {name(sizes):12} {len(st.tasks) * sum(sizes.values()):5,} attempts: failed_check − rule_check worst {100 * sc['worst']['grade_adds']:.0f}%, mean {100 * sc['mean']['grade_adds']:.0f}%; "
              f"rule_check − again worst {100 * sc['worst']['rule_binds']:.0f}%, mean {100 * sc['mean']['rule_binds']:.0f}%{mark}")
    best = scored[0][2]
    print(f"CHOSEN: {name(best)} = {len(st.tasks) * sum(best.values()):,} attempts. The rule: the largest worst case over both contrasts; allocations within "
          f"{100 * TIE:.0f} points of it count as tied (the simulation's assumptions matter more than that); among those, the one whose smallest primary arm is "
          "largest, which leans least on what the new arms were assumed to do; then the larger mean"
          + ("" if best == cfg["attempts_per_task"] else f". THE SECTION SAYS {name(cfg['attempts_per_task'])}: one of the two is to be changed"))

    table(st, cfg["attempts_per_task"], scs, runs, margin, 3)
    if best != cfg["attempts_per_task"]:
        table(st, best, scs, runs, margin, 3)
    print(f"\nFor comparison, two sizes over the limit of {LIMIT:,} (the scenarios with `again` as after the failure alone):")
    for sizes in (dict.fromkeys(s.ARMS, 4), {s.AGAIN: 6, s.FAILED: 2, s.FAILED_CHECK: 4, s.NOTED: 2, s.RULE: 6}):
        table(st, sizes, [x for x in scs if x["again"] == ONLY], runs, margin, 3)


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 2000)
