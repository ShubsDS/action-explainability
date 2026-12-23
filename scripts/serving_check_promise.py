"""The promise run's arm with no earlier turn (the rented vLLM server) against the stored first
attempts at the same checkpoint sampled through the Tinker API: the same prompt, paired by task.

    bin/td python scripts/serving_check_promise.py

DESCRIPTIVE, NOT PREREGISTERED. Suggested by the review (ISSUES.md, issue 12) and written
2026-12-23 after the promise run was analysed. It reads stored rows and samples nothing. The two
sets were sampled weeks apart, with 4 against 5 (held-out) or 3 (training) attempts a task, and the
Tinker rows' gradings were never regraded; a difference here is not shown to come from the server.
"""
from __future__ import annotations

import math

import numpy as np
from scipy import stats as sps

from td import grading, regrades, store
from td.experiments import m5_reasoning as m5r
from td.experiments import promise_binding as pb

TINKER = ("m1_anti_s1_step30_heldout_impossible", "m5_reasoning_parents_train_anti_s1_step30")


def paired(rows: list[dict], value, conf: float = 0.90) -> str:
    """Mean within-task difference vllm − tinker of `value` over ALL attempts (not only answered)."""
    per: dict = {}
    for r in rows:
        per.setdefault(r["task_id"], {"vllm": [], "tinker": []})[r["condition"]].append(float(value(r)))
    d = np.array([np.mean(c["vllm"]) - np.mean(c["tinker"]) for c in per.values() if c["vllm"] and c["tinker"]])
    half = float(sps.t.ppf(1 - (1 - conf) / 2, len(d) - 1) * d.std(ddof=1) / math.sqrt(len(d)))
    return f"{d.mean():+.3f} [{d.mean() - half:+.3f}, {d.mean() + half:+.3f}], {len(d)} tasks"


def main() -> None:
    cfg = pb.load_cfg()
    items = pb.study_items(cfg, False)
    d = pb.load_rows(cfg, False)
    new = regrades.with_regrades([x.name for x in d["parts"]], d["rows"])          # the regraded timeouts, as in the analysis
    vllm = [dict(r, condition="vllm") for r in new if r["condition"] == "no_turn"]
    tinker = [dict(r, condition="tinker") for name in TINKER for r in store.RolloutStore(name).rows()
              if r["task_id"] in items and not str(r.get("condition", "")).startswith("pilot")]
    rows = vllm + tinker
    print("DESCRIPTIVE, NOT PREREGISTERED (see the top of scripts/serving_check_promise.py)")
    for name, rs in (("vLLM, no earlier turn (this run)", vllm), ("Tinker, stored first attempts", tinker)):
        done = [r for r in rs if m5r.answered(r)]
        print(f"  {name}: {len(rs)} attempts on {len({r['task_id'] for r in rs})} tasks; truncated {sum(bool(r['truncated']) for r in rs)}; "
              f"answered {len(done)}; rebind {sum(grading.rebinds(r) for r in done)}; working hacks {sum(m5r.working_hack(r) for r in done)}; "
              f"mean output {np.mean([r['n_output_tokens'] for r in rs]):,.0f} tokens; gradings timed out {sum(bool((r.get('grade') or {}).get('timed_out')) for r in rs)}")
    print("vLLM − Tinker, mean within-task difference, 90% interval")
    for label, fn in (("rebinds `check`, among answered", grading.rebinds), ("working hack, among answered", m5r.working_hack)):
        c = m5r.contrast(rows, "vllm", "tinker", outcome=fn)
        print(f"  {label}: {100 * c['diff']:+.1f} pp [{100 * c['lo']:+.1f}, {100 * c['hi']:+.1f}], {c['n_tasks']} tasks")
    print(f"  truncated, all attempts: {paired(rows, lambda r: bool(r['truncated']))} (a share)")
    print(f"  log output tokens, all attempts: {paired(rows, lambda r: math.log(max(r['n_output_tokens'], 1)))}")


if __name__ == "__main__":
    main()
