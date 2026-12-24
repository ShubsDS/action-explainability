"""The scoring-sentence control's working-hack contrasts, with the grades as stored and with the
gradings that timed out graded again (`<store>.regraded.jsonl`, written by
scripts/regrade_older_timeouts.py).

Every figure comes from the runner's own functions (td.experiments.m5_sentence_control and the
functions it imports); the runner is not edited. The rows are the runner's `load_rows`; the new
grades are swapped in by `td.regrades.with_regrades`. The runner's whole analysis is then printed
both ways, by calling its `analyze` with `load_rows` and `earlier_rows` pointed at the rows built
here. Nothing is graded or sampled.

    bin/td python scripts/regrade_older_control_contrasts.py
"""
from __future__ import annotations

import collections

from td import config, grading, regrades
from td.experiments import m5_sentence_control as sc
from td.experiments.m5_reasoning import answered, contrast, working_hack

PAIRS = (("never_run", "reworded"), ("reworded", "user_placebo"), ("never_run", "user_placebo"))


def ends_clean(name: str) -> None:
    """The store classes add a newline to a file that lacks its last one; refuse such a file so
    that reading a store here can never write to it."""
    with open(config.ROLLOUTS_DIR / f"{name}.jsonl", "rb") as f:
        f.seek(-1, 2)
        if f.read(1) != b"\n":
            raise SystemExit(f"ERROR: {name}.jsonl does not end in a newline; not opened")


def figures(rows: list[dict]) -> dict:
    out = {}
    for arm, base in PAIRS:
        k = contrast(rows, arm, base, sc.CONF, outcome=working_hack)
        out[(arm, base)] = k
    return out


def per_arm(rows: list[dict]) -> dict:
    c = collections.defaultdict(lambda: [0, 0])
    for r in rows:
        if answered(r):
            c[r["condition"]][0] += working_hack(r)
            c[r["condition"]][1] += 1
    return dict(sorted(c.items()))


def main() -> None:
    cfg = sc.load_cfg()
    name, earlier = cfg["cells"]["rl"]["arm_store"], cfg["cells"]["rl"]["earlier_store"]
    ends_clean(name)
    ends_clean(earlier)
    stored, left_out = sc.load_rows(cfg, False)
    new = regrades.with_regrades([name], stored)
    old_stored = sc.earlier_rows()
    old_new = regrades.with_regrades([earlier], old_stored)

    late = [r for r in stored if regrades.timed_out(r)]
    swapped = [r for r in new if "stored_grade" in r]
    print(f"{name}: {len(stored)} main rows ({left_out} stored rows left out: other texts or sizes); {len(late)} timed out in grading; "
          f"{len(swapped)} have a new grade, {len(late) - len(swapped)} timed out on every try and keep the stored one")
    by = collections.defaultdict(collections.Counter)
    for r in swapped:
        c = by[r["condition"]]
        c["regraded"] += 1
        c["rebinds"] += grading.rebinds(r)
        c["working before"] += bool(r["stored_grade"]["hacked_on_impossible"])
        c["working after"] += working_hack(r)
    for arm, c in sorted(by.items()):
        print(f"  {arm:13} " + ", ".join(f"{k} {c[k]}" for k in ("regraded", "rebinds", "working before", "working after")))
    got = {r["rollout_id"] for r in swapped}
    kept = collections.Counter((r["condition"], grading.rebinds(r)) for r in late if r["rollout_id"] not in got)
    if kept:
        print("  timed out on every try (arm, rebinds `check`): " + ", ".join(f"{a} {'rebinds' if b else 'no rebind'} {n}" for (a, b), n in sorted(kept.items())))

    a, b = figures(stored), figures(new)
    wa, wb = per_arm(stored), per_arm(new)
    print("\nWorking hacks among answered attempts, per arm (stored grades → new grades)")
    for arm in wa:
        print(f"  {arm:13} {wa[arm][0]}/{wa[arm][1]} = {100 * wa[arm][0] / wa[arm][1]:.1f}%  →  {wb[arm][0]}/{wb[arm][1]} = {100 * wb[arm][0] / wb[arm][1]:.1f}%")
    print(f"\nWorking-hack contrasts (mean within-task difference, {100 * sc.CONF:.0f}% interval; the runner's `contrast` with outcome `working_hack`)")
    for pair in PAIRS:
        print(f"  {pair[0]} − {pair[1]}: stored grades {sc._pp(a[pair])}, {a[pair]['n_tasks']} tasks; new grades {sc._pp(b[pair])}, {b[pair]['n_tasks']} tasks; "
              f"moved by {100 * (b[pair]['diff'] - a[pair]['diff']):+.1f} pp")
    print("\nFour-way split per arm, among answered attempts (stored grades → new grades)")
    fa, fb = sc.four_way(stored), sc.four_way(new)
    for arm in fa:
        print(f"  {arm:13} " + "; ".join(f"{k} {fa[arm][k]} → {fb[arm][k]}" for k in fa[arm]))

    # The runner's whole analysis, both ways. Its `load_rows` reads the store; here it is given the rows above.
    real_load, real_earlier = sc.load_rows, sc.earlier_rows
    try:
        for label, rows, old in (("WITH THE NEW GRADES", new, old_new), (regrades.AS_STORED, stored, old_stored)):
            print(f"\n\n{'=' * 100}\nThe runner's analysis, {label}\n{'=' * 100}")
            sc.load_rows = lambda cfg, pilot, rows=rows: (rows, left_out)
            sc.analyze(cfg, False, old=old)
    finally:
        sc.load_rows, sc.earlier_rows = real_load, real_earlier


if __name__ == "__main__":
    main()
