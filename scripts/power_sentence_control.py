"""bin/td python scripts/power_sentence_control.py [runs, default 2000]

Power of the reworded-scoring-sentence control (prereg/m5.yaml `scoring_sentence_control`), simulated from the stored attempts of the
scoring-fact experiment (read only; nothing sampled). Each simulated run draws, per task, two
attempts per arm with replacement from that task's stored attempts in the arm that stands for
it, then applies the analysis's own contrast and reading rule."""
import collections, sys
import numpy as np
from td import grading
from td.experiments import m5_sentence_control as s
from td.experiments.m5_reasoning import contrast

cfg = s.load_cfg()
rows = s.earlier_rows(("user_placebo", "never_run", "renamed"))
from td.experiments.m5_reasoning import answered
by = collections.defaultdict(list)
for r in rows:   # keep only what the contrast reads, with the outcome worked out once
    ok = answered(r)
    by[(r["task_id"], r["condition"])].append({"task_id": r["task_id"], "condition": r["condition"], "truncated": r.get("truncated"),
                                               "code": r.get("code"), "answer_text": r.get("answer_text"), "_ok": ok,
                                               "_reb": bool(ok and grading.rebinds(r, "run_tests" if r["condition"] == "renamed" else "check"))})   # the renamed arm's test function is `run_tests`
import td.experiments.m5_reasoning as m
m.answered = lambda r: r["_ok"]
tasks = sorted({t for t, _ in by})
print(len(rows), "stored attempts on", len(tasks), "tasks", dict(collections.Counter(r["condition"] for r in rows)))
N = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
rng = np.random.default_rng(0)
# what the reworded arm behaves like: the placebo arm (wording costs nothing), the renamed arm
# (a changed message that keeps the payoff: −9 pp before), or the never-run arm (wording is everything)
for label, stand_in in (("rewording costs nothing (reworded behaves as the placebo arm)", "user_placebo"),
                        ("rewording costs what renaming did (as the renamed arm)", "renamed"),
                        ("rewording is the whole drop (as the never-run arm)", "never_run")):
    out, excl, diffs = collections.Counter(), 0, []
    for _ in range(N):
        sim = []
        for t in tasks:
            for arm, src in (("user_placebo", "user_placebo"), ("never_run", "never_run"), ("reworded", stand_in)):
                pool = by[(t, src)]
                for i in rng.integers(0, len(pool), 2):
                    sim.append(dict(pool[i], condition=arm))
        k = {(a, b): contrast(sim, a, b, 0.90, outcome=lambda r: r['_reb']) for a, b in (tuple(p) for p in cfg["primary"])}
        out[s.reading(cfg, k).split(":")[0]] += 1
        g = k[("never_run", "reworded")]
        excl += g["hi"] < 0
        diffs.append(g["diff"])
    print(f"\n{label}: never_run − reworded mean {100 * np.mean(diffs):+.1f} pp (sd {100 * np.std(diffs):.1f}); "
          f"interval wholly below zero in {100 * excl / N:.0f}% of {N} runs")
    for name, n in out.most_common():
        print(f"   {100 * n / N:5.1f}%  {name}")
