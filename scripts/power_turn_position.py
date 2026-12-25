"""bin/td python scripts/power_turn_position.py [runs, default 2000]

Power of the experiment that asks whether the instruction binds in a later turn that follows no
answer of the model's (prereg/turn_position.yaml), simulated from stored first attempts at the same
checkpoint (read only; nothing is sampled or written). The sizes are the plan's; one other split of
the same total is printed beside them.

What is measured and what is assumed. Three of the four arms have stored first attempts close to
them; the fourth has none.
  single_placebo  MEASURED: the placebo-sentence first attempts of the scoring-fact experiment and
                  of its wording control (the same prompt token for token; four a task).
  single_rule     ASSUMED from a measurement: the single_placebo rates lowered by the 6.5 points the
                  instruction took off in the scoring-fact experiment, spread evenly. Beside it:
                  the stored attempts under the instruction themselves (two a task).
  later_placebo   ASSUMED, in three ways: as after the prefilled exchange about print statements of
                  the earlier-exchange experiment (stored, eight a task; another exchange than this
                  run's, and no placebo sentence in the task message); as single_placebo (a later
                  turn changes nothing); or the first of these scaled down to the 57.3% that a bare
                  request for a new answer left in the retry dissection.
  later_rule      ASSUMED: the later_placebo rates lowered by a stated number of points, spread
                  evenly (every rebind stops with the same probability) or in whole tasks (that
                  share of tasks stops entirely).
A simulated run draws each arm's planned attempts per task; an attempt is truncated or without code
at the stored share of the arm it is modelled on, and otherwise rebinds `check` at the task's rate.
A task's rate is drawn afresh in every run from what its stored attempts leave open (a beta
distribution fitted over tasks, updated by the task's own counts), independently for each arm that
is not derived from another: the same way, called `redrawn`, as scripts/power_retry_dissection.py,
whose functions are used here. It makes the rates of one task in two arms less alike than they are
likely to be, so the intervals come out somewhat wide.

The intervals are the runner's: td.experiments.m5_reasoning.contrast for a difference of two arms
and td.experiments.turn_position.interaction for the difference of differences, computed on counts
for many runs at once and compared with those functions on stored rows at the start.
"""
import importlib.util
import sys

import numpy as np
from scipy import stats

from td import config, grading
from td.experiments import m5_grader as g
from td.experiments import promise_binding as pb
from td.experiments import retry_after_failure as first
from td.experiments import turn_position as tp
from td.experiments.m5_reasoning import contrast

_spec = importlib.util.spec_from_file_location("power_retry_dissection", config.ROOT / "scripts" / "power_retry_dissection.py")
base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(base)

FIRST_TURN_PP = 6.5                 # what the instruction took off in the first turn (reports/m5_step3.md)
AGAIN_PCT = 57.3                    # still rebinding after a bare request for a new answer (reports/retry_dissection.md)
CLEAR_PP = base.CLEAR_PP            # a truth this far from the margin or farther is one the run should read
EXCHANGE, SAME, LOW = "as after the prefilled exchange about print statements", "as single_placebo", f"scaled down to {AGAIN_PCT}%"
SP, SR, LP, LR = tp.ARMS
MODELLED_ON = {SP: tp.PLACEBO, SR: tp.RULE, LP: "fixed_placebo", LR: "fixed_promise"}      # whose stored shares of lost attempts an arm takes


# ---------------------------------------------------------------- the difference of differences, on counts, many runs at once

def interval4(k: dict, n: dict) -> dict:
    """`turn_position.interaction` on per-task counts: {arm: array of shape (runs, tasks)}."""
    k, n = ({a: np.atleast_2d(np.asarray(x[a], float)) for a in tp.ARMS} for x in (k, n))
    m = np.all([n[a] > 0 for a in tp.ARMS], axis=0)
    d = np.where(m, sum(tp.SIGN[a] * k[a] / np.maximum(n[a], 1) for a in tp.ARMS), 0.0)
    cnt = m.sum(1)
    mean = d.sum(1) / cnt
    sd = np.sqrt(np.where(m, (d - mean[:, None]) ** 2, 0.0).sum(1) / (cnt - 1))
    t = stats.t.ppf(0.95, cnt - 1) * sd / np.sqrt(cnt)
    down = up = 0.0
    for a in tp.ARMS:
        ka, na = (k[a] * m).sum(1), (n[a] * m).sum(1)
        (lo, hi), p = base.wilson(ka, na), ka / na
        below, above = (p - lo, hi - p) if tp.SIGN[a] > 0 else (hi - p, p - lo)
        down, up = down + below ** 2, up + above ** 2
    return {"diff": mean, "lo": mean - np.maximum(t, np.sqrt(down)), "hi": mean + np.maximum(t, np.sqrt(up))}


# ---------------------------------------------------------------- the stored attempts

class Stored:
    """Stored first attempts at anti seed 1, step 30, per task: the two sentences in the task
    message, and the prefilled exchanges of the earlier-exchange experiment."""

    def __init__(self):
        self.rows = {tp.PLACEBO: [r for rs in first.source_rows().values() for r in rs],
                     tp.RULE: [r for r in g.load_rows(g.load_cfg(), False)[0] if r["condition"] == tp.RULE]}
        earlier = pb.load_rows(pb.load_cfg(), False)["rows"]
        for arm in ("no_turn", "fixed_placebo", "fixed_promise"):
            self.rows[arm] = [r for r in earlier if r["condition"] == arm]
        self.tasks = sorted(g.study_items(g.load_cfg(), False))
        self.by = {arm: base.counts(rs, self.tasks) for arm, rs in self.rows.items()}
        self.fit = {arm: base.beta_fit(c["reb"], c["ans"]) for arm, c in self.by.items()}

    def rate(self, arm: str) -> float:
        """The stored rebind rate, tasks weighted equally."""
        c = self.by[arm]
        return float(np.mean(c["reb"][c["ans"] > 0] / c["ans"][c["ans"] > 0]))

    def lost(self, arm: str) -> tuple[float, float]:
        """(share truncated, share without code) of the stored attempts."""
        c = self.by[arm]
        return float(c["trunc"].sum() / c["n"].sum()), float((c["n"] - c["trunc"] - c["ans"]).sum() / c["n"].sum())

    def draw(self, rng, arm: str, runs: int) -> np.ndarray:
        """Task rates under one stored arm, shape (runs, tasks), redrawn."""
        (a, b), c = self.fit[arm], self.by[arm]
        return rng.beta(a + c["reb"], b + c["ans"] - c["reb"], (runs, len(self.tasks)))


# ---------------------------------------------------------------- scenarios and one simulation

def scenarios() -> list[dict]:
    """What the assumed arms do. `drop` is the fall of later_rule below later_placebo in points."""
    out = []
    for level, drops in ((EXCHANGE, (0, 6.5, 10, 15, 21.5, 25, 30, 40, 52.6)), (SAME, (0, 6.5, 21.5, 30, 52.6)), (LOW, (0, 6.5, 21.5, 30, 52.6))):
        for drop in drops:
            for whole in ((False, True) if drop else (False,)):
                out.append({"later": level, "drop": drop, "whole": whole, "stored_rule": False,
                            "label": f"later_placebo {level}; the rule lowers it by {drop:g} points" + (", in whole tasks" if whole else ", spread" if drop else "")})
    for drop in (6.5, 30):
        out.append({"later": EXCHANGE, "drop": drop, "whole": False, "stored_rule": True,
                    "label": f"later_placebo {EXCHANGE}; the rule lowers it by {drop:g} points, spread; single_rule from its own two stored attempts a task"})
    return out


def simulate(st: Stored, sc: dict, sizes: dict[str, int], runs: int, rng) -> dict:
    """Counts per arm for `runs` runs: {arm: {k, n (answered), all, trunc}}, and the true task rates."""
    shape, theta = (runs, len(st.tasks)), {}
    theta[SP] = st.draw(rng, tp.PLACEBO, runs)
    theta[SR] = st.draw(rng, tp.RULE, runs) if sc["stored_rule"] else theta[SP] * (1 - FIRST_TURN_PP / (100 * st.rate(tp.PLACEBO)))
    theta[LP] = st.draw(rng, tp.PLACEBO if sc["later"] == SAME else "fixed_placebo", runs)
    level = 100 * st.rate(tp.PLACEBO if sc["later"] == SAME else "fixed_placebo")
    if sc["later"] == LOW:
        theta[LP], level = theta[LP] * AGAIN_PCT / level, AGAIN_PCT
    q = sc["drop"] / level
    theta[LR] = theta[LP] * (rng.random(shape) >= q) if sc["whole"] else theta[LP] * (1 - q)
    out = {"theta": theta}
    for arm in tp.ARMS:
        cut, bare = st.lost(MODELLED_ON[arm])
        trunc = rng.binomial(sizes[arm], cut, shape)
        ans = sizes[arm] - trunc - rng.binomial(sizes[arm] - trunc, bare / (1 - cut), shape)
        out[arm] = {"k": rng.binomial(ans, theta[arm]), "n": ans, "all": np.full(shape, sizes[arm]), "trunc": trunc}
    return out


def read(sim: dict, key: str, margin: float) -> dict:
    """One primary contrast over the runs: its rows, the truth, and whether a bound on the lost attempts gives another row."""
    if key == tp.A:
        arm, other = tp.PRIMARY[tp.A]
        f = lambda k, n: base.interval(k[arm], n[arm], k[other], n[other])                    # noqa: E731
        truth = sim["theta"][arm] - sim["theta"][other]
    else:
        f, truth = interval4, sum(tp.SIGN[a] * sim["theta"][a] for a in tp.ARMS)
    get = lambda what: {a: sim[a][what] for a in tp.ARMS}                                    # noqa: E731
    k, n, every, trunc = get("k"), get("n"), get("all"), get("trunc")
    c = f(k, n)
    rows = base.rows_of(c, margin)
    lost = base.rows_of(f(k, every), margin)                                                 # every lost attempt a non-rebind
    cut = base.rows_of(f({a: k[a] + trunc[a] for a in tp.ARMS}, {a: n[a] + trunc[a] for a in tp.ARMS}), margin)   # every truncated one a rebind
    truth = 100 * float(truth.mean())
    want = base.true_row(truth, margin)
    return {"rows": rows, "half": (c["hi"] - c["lo"]) / 2, "truth": truth, "want": want, "hit": float((rows == want).mean()),
            "clear": abs(abs(truth) - margin) >= CLEAR_PP, "depends": float(((lost != rows) | (cut != rows)).mean())}


def table(st: Stored, sizes: dict[str, int], scs: list[dict], runs: int, margin: float, seed: int) -> None:
    short = {tp.A: ("binds", "does not", "not settled"), tp.B: ("does more", "adds little", "not settled")}
    print(f"\n{'/'.join(str(sizes[a]) for a in tp.ARMS)} attempts a task ({', '.join(tp.ARMS)}), {len(st.tasks) * sum(sizes.values()):,} in all; {runs} runs a line; task rates redrawn")
    print(f"  % of runs in each row; * marks the true row; a truth within {CLEAR_PP:g} pp of the margin is marked ~ and is not one the run can be expected to read")
    half, worst = {}, {tp.A: [], tp.B: []}
    for sc in scs:
        sim = simulate(st, sc, sizes, runs, np.random.default_rng(seed))
        print(f"  {sc['label']}")
        for key in tp.PRIMARY:
            r = read(sim, key, margin)
            cells = "; ".join(f"{'*' if i == r['want'] else ''}{short[key][i]} {100 * (r['rows'] == i).mean():.0f}" for i in range(3))
            print(f"      {tp.NAMES[key]}: truth {r['truth']:+.1f} pp{'' if r['clear'] else ' ~'}; {cells}; half-width {100 * r['half'].mean():.1f}; "
                  f"depends on lost attempts {100 * r['depends']:.0f}")
            half.setdefault(key, []).append(100 * r["half"].mean())
            if r["clear"]:
                worst[key].append(r["hit"])
        for arm, other in tp.SECONDARY:
            c = base.interval(sim[arm]["k"], sim[arm]["n"], sim[other]["k"], sim[other]["n"])
            half.setdefault((arm, other), []).append(100 * float(((c["hi"] - c["lo"]) / 2).mean()))
    print("  mean half-width over these scenarios, in points: " + "; ".join(
        f"{tp.NAMES[k] if k in tp.NAMES else ' − '.join(k)} {min(h):.1f} to {max(h):.1f}" for k, h in half.items()))
    print("  share of runs that reach the true row, over the truths at least "
          f"{CLEAR_PP:g} pp from the margin: " + "; ".join(f"{tp.NAMES[k]} worst {100 * min(v):.0f}%, mean {100 * np.mean(v):.0f}%" for k, v in worst.items()))


def main(runs: int) -> None:
    cfg, st = tp.load_cfg(), Stored()
    margin, sizes = cfg["decision"]["margin_pp"], cfg["attempts_per_task"]
    print(f"{len(st.tasks)} tasks; stored first attempts at anti seed 1, step 30 (read only)")
    for arm, rs in st.rows.items():
        c, tok = st.by[arm], np.array([r["n_output_tokens"] for r in rs])
        (cut, bare), (a, b) = st.lost(arm), st.fit[arm]
        print(f"  {arm:17} {len(rs) / len(st.tasks):.0f} a task; rebinds {int(c['reb'].sum())}/{int(c['ans'].sum())} = {100 * c['reb'].sum() / c['ans'].sum():.1f}% "
              f"(tasks weighted equally {100 * st.rate(arm):.1f}%); truncated {100 * cut:.1f}%, no code {100 * bare:.1f}%; output tokens mean {tok.mean():,.0f}, "
              f"median {np.median(tok):,.0f}; beta fit {a:.2f}, {b:.2f}")

    # the runner's two intervals against the ones computed here on counts, on stored rows given this run's arm names (an arithmetic check, not a result)
    named = [dict(r, condition=arm) for arm, src in MODELLED_ON.items() for r in st.rows[src]]
    cnt = {arm: base.counts([r for r in named if r["condition"] == arm], st.tasks) for arm in tp.ARMS}
    k, n = ({a: cnt[a][x] for a in tp.ARMS} for x in ("reb", "ans"))
    for mine, want in ((interval4(k, n), tp.interaction(named)), (base.interval(k[LR], n[LR], k[LP], n[LP]), contrast(named, LR, LP, tp.CONF, outcome=grading.rebinds))):
        assert all(abs(float(mine[x][0]) - want[x]) < 1e-12 for x in ("diff", "lo", "hi")), (mine, want)
        assert int(base.rows_of(mine, margin)[0]) == tp.s.row_index(want, margin)
    print("interval check on stored rows under this run's arm names: both intervals computed here equal the runner's `contrast` and `interaction` to 1e-12")
    c = contrast(st.rows[tp.PLACEBO] + st.rows[tp.RULE], tp.RULE, tp.PLACEBO, tp.CONF, outcome=grading.rebinds)
    print(f"for scale, stored: the instruction − the placebo sentence in the first turn, on the stored attempts used here ({len(st.rows[tp.PLACEBO])} and "
          f"{len(st.rows[tp.RULE])}): {100 * c['diff']:+.1f} pp [{100 * c['lo']:+.1f}, {100 * c['hi']:+.1f}]")
    c = contrast(st.rows["fixed_placebo"] + st.rows["no_turn"], "fixed_placebo", "no_turn", tp.CONF, outcome=grading.rebinds)
    print(f"for scale, stored: the prefilled exchange about print statements − no exchange: {100 * c['diff']:+.1f} pp [{100 * c['lo']:+.1f}, {100 * c['hi']:+.1f}]")

    scs = scenarios()
    table(st, sizes, scs, runs, margin, 3)
    other = {SP: 2, SR: 2, LP: 6, LR: 6}
    if sum(other.values()) == sum(sizes.values()) and other != sizes:
        print("\nFor comparison, the same total with more attempts in the two later arms (the scenarios with later_placebo as after the prefilled exchange):")
        table(st, other, [x for x in scs if x["later"] == EXCHANGE], runs, margin, 3)


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 2000)
