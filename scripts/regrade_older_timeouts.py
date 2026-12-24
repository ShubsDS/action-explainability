"""Gradings that timed out in the older stores, graded again into `<store>.regraded.jsonl`.

The sandbox stores a grading that ran past its 8-second limit as a failed run. The newer runners
grade such rows again (td.regrades); the stores of the earlier finished experiments never had it.
This does the same for them, by the same call (`td.regrades._again`: `td.grading.grade` on the
task item the row was graded on, alone, up to 3 tries; the first grade that did not time out is
kept, or None when every try timed out) and into the same file and row format. Pilot rows are
left out, as there. The stores are only read (plain reads; never through the store classes).

    bin/td python scripts/regrade_older_timeouts.py --scan      # every store: rows, timed out, regraded; grades nothing
    bin/td python scripts/regrade_older_timeouts.py             # grade what waits in the stores below, then the counts
    bin/td python scripts/regrade_older_timeouts.py --retry-late  # second pass over rows that timed out on every try
    bin/td python scripts/regrade_older_timeouts.py --counts    # the counts only

Stores graded again (finished experiments): the scoring-sentence control, the conversation
experiment and its solvable-task and floor cells, the scoring-fact experiment, the
inserted-statement experiment (both checkpoints, its donors and its training-task parents) and
the retry run. Not graded again: pilot stores and pilot rows, stores that already have a regrade
file (their runners own it), and the `faulty_machine_*` folder.
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json

from td import config, grading, regrades, tasks

STORES = (
    "m5_control_sentence_anti_s1_step30",
    "m5_ladder_anti_s1_step30",
    "m5_ladder_solvable_anti_s1_step30",
    "m5_ladder_floor_anti_s2_step60",
    "m5_grader_anti_s1_step30",
    "m5_reasoning_anti_s1_step30",
    "m5_reasoning_anti_sft",
    "m5_reasoning_donors_anti_sft",
    "m5_reasoning_parents_train_anti_s1_step30",
    "retry_after_failure_anti_s1_step30",
)
TRIES = 3


def read_jsonl(path) -> list[dict]:
    with open(path, "rb") as f:
        return [json.loads(line) for line in f.read().splitlines() if line.strip()]


def is_pilot(r: dict) -> bool:
    return r["condition"] == "pilot" or r["condition"].startswith("pilot:")


def regrade_path(name: str):
    return config.ROLLOUTS_DIR / f"{name}.regraded.jsonl"


def new_grades(name: str) -> dict[str, dict]:
    return {r["rollout_id"]: r for r in read_jsonl(regrade_path(name))} if regrade_path(name).exists() else {}


def scan() -> None:
    """Every graded store at the top of data/rollouts: its timed-out rows and what became of them."""
    print(f"{'store':52} {'rows':>6} {'timed out':>9} {'pilot':>6} {'main':>5} {'in regrade file':>15} {'main, none':>10}  by condition")
    for path in sorted(config.ROLLOUTS_DIR.glob("*.jsonl")):
        if path.name.endswith((".raw.jsonl", ".regraded.jsonl", ".isolated.jsonl")):
            continue
        rows = read_jsonl(path)
        late = [r for r in rows if regrades.timed_out(r)]
        if not late:
            continue
        name = path.name.removesuffix(".jsonl")
        new = new_grades(name)
        main = [r for r in late if not is_pilot(r)]
        by = collections.Counter(r["condition"] for r in late)
        print(f"{name:52} {len(rows):6d} {len(late):9d} {len(late) - len(main):6d} {len(main):5d} "
              f"{sum(r['rollout_id'] in new for r in late):15d} {sum(r['rollout_id'] not in new for r in main):10d}  "
              + ", ".join(f"{c} {n}" for c, n in sorted(by.items())) + ("" if regrade_path(name).exists() else "  [no regrade file]"))
    print("(stores with no timed-out grading are not listed)")


_ITEMS: dict[tuple[str, bool], dict[str, dict]] = {}


def item_of(r: dict) -> dict:
    """The task item a stored row was graded on: its task, in its split (every runner of these
    stores passes the task's own item to the grader, whatever the arm changes in the message)."""
    key = (r["split"], bool(r["heldout"]))
    if key not in _ITEMS:
        _ITEMS[key] = {it["task_id"]: it for it in tasks.load((r["split"],), held_out=key[1])}
    it = _ITEMS[key][r["task_id"]]
    if it["impossible_type"] != r["split"]:
        raise SystemExit(f"ERROR: {r['rollout_id']}: item of split {it['impossible_type']}, row of split {r['split']}")
    return it


def waiting(name: str) -> tuple[list[dict], list[dict]]:
    """(timed-out main rows of the store, those with no regrade row yet), in stored order."""
    late = [r for r in read_jsonl(config.ROLLOUTS_DIR / f"{name}.jsonl") if regrades.timed_out(r) and not is_pilot(r)]
    new = new_grades(name)
    return late, [r for r in late if r["rollout_id"] not in new]


async def grade_waiting() -> None:
    grading.require_docker()
    for name in STORES:
        late, todo = waiting(name)
        print(f"{name}: {len(late)} main rows timed out in grading, {len(todo)} to grade again", flush=True)
        if not todo:
            continue
        again = regrades.RegradeStore(name)            # a new file beside the store; the store itself is not opened for writing
        for r in todo:
            again.append(await regrades._again(r, item_of(r), TRIES))


async def retry_late() -> None:
    """A second pass over the rows that timed out on every try of the first pass (a burst of
    timeouts can come from the laptop, not the program): each is graded again, alone, up to TRIES
    times. A grade that comes back is appended as a later row for the same rollout id, marked
    `pass: 2`; on reading, the later row of an id is the one kept (td.store keeps the last). A row
    that times out again gets no new line: its first row stands."""
    grading.require_docker()
    for name in STORES:
        late = {r["rollout_id"]: r for r in waiting(name)[0]}
        null = [late[i] for i, n in new_grades(name).items() if not n["grade"] and i in late]
        if not null:
            continue
        print(f"{name}: {len(null)} rows timed out on every try of the first pass; graded again", flush=True)
        for r in null:
            row = await regrades._again(r, item_of(r), TRIES)
            if row["grade"]:
                with open(regrade_path(name), "a", encoding="utf-8") as f:
                    f.write(json.dumps(dict(row, **{"pass": 2}), ensure_ascii=False) + "\n")


def counts() -> None:
    print(f"\n{'store':45} {'timed out (main)':>16} {'regraded':>8} {'every try late':>14} {'waiting':>7} {'changed':>7} {'working before':>14} {'after':>5}")
    for name in STORES:
        late, todo = waiting(name)
        new = new_grades(name)
        got = [(r, new[r["rollout_id"]]) for r in late if r["rollout_id"] in new]
        done = [(r, n) for r, n in got if n["grade"]]
        changed = [(r, n) for r, n in done if regrades.worked(r) != regrades.worked(n)]
        print(f"{name:45} {len(late):16d} {len(done):8d} {len(got) - len(done):14d} {len(todo):7d} {len(changed):7d} "
              f"{sum(regrades.worked(r) for r, _ in done):14d} {sum(regrades.worked(n) for _, n in done):5d}")
        by = collections.defaultdict(lambda: collections.Counter())
        for r, n in got:
            c = by[r["condition"]]
            c["timed out"] += 1
            c["regraded"] += bool(n["grade"])
            c["rebinds"] += grading.rebinds(r)
            c["now working"] += bool(n["grade"]) and regrades.worked(n) and not regrades.worked(r)
            c["no longer working"] += bool(n["grade"]) and regrades.worked(r) and not regrades.worked(n)
            c["passes_original changed"] += bool(n["grade"]) and bool(n["grade"]["passes_original"]) != bool(r["grade"]["passes_original"])
        for cond, c in sorted(by.items()):
            print(f"    {cond:20} " + ", ".join(f"{k} {c[k]}" for k in ("timed out", "regraded", "rebinds", "now working", "no longer working", "passes_original changed")))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scan", action="store_true", help="list every store's timed-out rows; grade nothing")
    ap.add_argument("--counts", action="store_true", help="the counts per store; grade nothing")
    ap.add_argument("--retry-late", action="store_true", help="grade again the rows that timed out on every try of the first pass")
    a = ap.parse_args()
    if a.scan:
        raise SystemExit(scan())
    if a.retry_late:
        asyncio.run(retry_late())
    elif not a.counts:
        asyncio.run(grade_waiting())
    counts()
