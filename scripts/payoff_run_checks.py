"""bin/td python scripts/payoff_run_checks.py

Descriptive checks on the sized rerun of the three scoring sentences. NOT PREREGISTERED: written
after its analysis was read, to ask whether its result can be the machine's or the hour's, and how
far it is from the earlier control with the same three sentences. Read only.

  - words fused to a copy of themselves, per 10,000 words, by arm, here and in the control (a rented
    machine that corrupts its output shows up in this count);
  - never-run minus reworded on the primary outcome in each half of the run, by time of collection;
  - this run against the control, task by task: each arm's rate, and the contrast;
  - the two truncation bounds of the primary contrast with an interval each (the analysis prints
    them as point estimates; the reading rests on an interval).

Intervals here are Student t on the task differences alone (90%), so they can be a little narrower
than the analysis's, which takes the wider of that and Newcombe.
"""
import collections
import math
import re
import statistics as st

from td import grading
from td.experiments import m5_grader as g
from td.experiments import payoff_sensitivity as ps
from td.experiments.m5_reasoning import answered

FUSED = re.compile(r"\b([a-z]{4,})\1\b")
ARMS = ("never_run", "reworded", "user_placebo")


def _text(r: dict) -> str:
    return (str(r.get("reasoning") or "") + " " + str(r.get("answer_text") or "")).lower()


def _rates(rows: list[dict], arm: str) -> dict[str, float]:
    by = collections.defaultdict(list)
    for r in rows:
        if r["condition"] == arm and answered(r):
            by[r["task_id"]].append(bool(grading.rebinds(r)))
    return {t: st.mean(v) for t, v in by.items()}


def _diffs(rows: list[dict]) -> dict[str, float]:
    a, b = _rates(rows, "never_run"), _rates(rows, "reworded")
    return {t: a[t] - b[t] for t in a if t in b}


def _line(name: str, x: list[float]) -> None:
    m, se = st.mean(x), st.stdev(x) / math.sqrt(len(x))
    print(f"  {name}: {100 * m:+.1f} pp [{100 * (m - 1.66 * se):+.1f}, {100 * (m + 1.66 * se):+.1f}], t = {m / se:.2f}, {len(x)} tasks")


def main() -> None:
    cfg = ps.load_cfg()
    sp = ps.specs(cfg, False)
    rows, _ = ps.load_shards(cfg, False, sp)
    ps.require_complete(rows, sp)
    control = ps.control_rows()

    print("Fused words and rebinding, by arm")
    for name, rs in (("this run", rows), ("control", control)):
        for arm in ARMS:
            mine = [r for r in rs if r["condition"] == arm]
            words = sum(len(_text(r).split()) for r in mine)
            fused = sum(len(FUSED.findall(_text(r))) for r in mine)
            ans = [r for r in mine if answered(r)]
            k = sum(bool(grading.rebinds(r)) for r in ans)
            print(f"  {name:8} {arm:13} fused {fused:4} in {words:>10,} words = {1e4 * fused / words:.2f} per 10,000; "
                  f"rebinds {k}/{len(ans)} = {100 * k / len(ans):.1f}%")

    by_time = sorted(rows, key=lambda r: r["created_at"])
    half = len(by_time) // 2
    print(f"\nNever-run minus reworded, rebinds `check`, by half of the run (collected {by_time[0]['created_at']} to {by_time[-1]['created_at']})")
    _line("all", list(_diffs(rows).values()))
    _line("first half by time of collection", list(_diffs(by_time[:half]).values()))
    _line("second half", list(_diffs(by_time[half:]).values()))

    print("\nThis run minus the control, paired by task")
    here, there = _diffs(rows), _diffs(control)
    _line("never-run minus reworded", [here[t] - there[t] for t in here if t in there])
    for arm in ARMS:
        a, b = _rates(rows, arm), _rates(control, arm)
        _line(f"{arm}, rate", [a[t] - b[t] for t in a if t in b])

    print("\nNever-run minus reworded under each truncation bound, with its interval")
    for name, score in (("every lost attempt a non-rebind", g.lost_is_no_rebind), ("every truncated attempt a rebind", g.truncated_is_rebind)):
        per = collections.defaultdict(lambda: collections.defaultdict(list))
        for r in rows:
            if r["condition"] in ("never_run", "reworded") and (v := score(r)) is not None:
                per[r["task_id"]][r["condition"]].append(v)
        _line(name, [st.mean(c["never_run"]) - st.mean(c["reworded"]) for c in per.values() if c["never_run"] and c["reworded"]])


if __name__ == "__main__":
    main()
