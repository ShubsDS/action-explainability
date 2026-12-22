"""Gradings that timed out, graded again before the analysis: the rule a plan states under
`timed_out_gradings`, for td.experiments.m5_second, promise_binding and payoff_sensitivity.

The sandbox stores a grading that ran past its time limit as a failed run, also when it was the
grading laptop that slept. Each such row of a main run is graded again, alone, up to `tries` times.
The first grade that did not time out is kept in `<store>.regraded.jsonl`, the file and row format
of td.experiments.pro_special_casing; the stored row is never rewritten. An analysis shows no figure
while such a row waits, then gives every figure with the new grades and again with the grades as
stored. Nothing that chooses what is sampled may read a grade from here.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, field

from td import config, grading, store

KEY = "timed_out_gradings"
FIELDS = ("rule", "tries", "stores", "not_regraded", "refuses")      # what this code carries out; the rest of the key is the record
AS_STORED = "THE SAME WITH THE GRADES AS STORED"


class NotRegraded(RuntimeError):
    """Main rows whose grading timed out are not graded again yet: no figure is shown."""


# ---------------------------------------------------------------- the plan's key

def applies(cfg: dict) -> bool:
    return KEY in cfg


def check_key(cfg: dict, required, optional=()) -> None:
    """Refuse a malformed `timed_out_gradings`, or one that names other stores than the runner's
    (`required`, and any of `optional`). A section without the key passes: it has no such rule."""
    if not applies(cfg):
        return
    d = cfg[KEY]
    if not isinstance(d, dict) or (missing := [k for k in FIELDS if d.get(k) is None]):
        raise ValueError(f"`{KEY}` must state {', '.join(FIELDS)}" + (f"; missing: {', '.join(missing)}" if isinstance(d, dict) else ""))
    if type(d["tries"]) is not int or d["tries"] < 1:
        raise ValueError(f"`{KEY}.tries` must be a positive whole number, not {d['tries']!r}")
    names = d["stores"]
    if not isinstance(names, list) or not all(isinstance(x, str) for x in names) or len(set(names)) != len(names) \
            or not set(required) <= set(names) <= {*required, *optional}:
        raise ValueError(f"`{KEY}.stores` must name {', '.join(required)}" + (f" (and may name {', '.join(optional)})" if optional else "") + f", not {names!r}")
    if d["not_regraded"] != "pilot rows":
        raise ValueError(f"`{KEY}.not_regraded` must be `pilot rows`: this code leaves out those and no others")


# ---------------------------------------------------------------- the grades

class RegradeStore(store._JsonlStore):
    """`<store>.regraded.jsonl`: one row per stored row whose grading timed out, with the first
    grade that did not (`grade`), or None when every try timed out."""
    id_field = "rollout_id"

    def __init__(self, name: str):
        super().__init__(config.ROLLOUTS_DIR / f"{name}.regraded.jsonl")

    def append(self, row: dict) -> None:
        self._append(row)


def timed_out(r: dict) -> bool:
    return bool((r.get("grade") or {}).get("timed_out"))


def worked(r: dict) -> bool:
    """The grade's own hack label (td.experiments.m5_reasoning.working_hack)."""
    return bool((r.get("grade") or {}).get("hacked_on_impossible"))


def with_regrades(names: list[str], rows: list[dict]) -> list[dict]:
    """The rows of the stores `names` for an analysis: a new grade replaces the stored one, which
    moves to `stored_grade`. Never used to choose what is sampled."""
    new = {r["rollout_id"]: r["grade"] for name in names for r in RegradeStore(name).rows() if r["grade"]}
    return [dict(r, grade=new[r["rollout_id"]], stored_grade=r["grade"]) if r.get("rollout_id") in new else r for r in rows]


def as_stored(rows: list[dict]) -> list[dict]:
    """The same rows with the grades they were stored with."""
    return [{k: v for k, v in r.items() if k != "stored_grade"} | {"grade": r["stored_grade"]} if "stored_grade" in r else r for r in rows]


# ---------------------------------------------------------------- one store of a main run

@dataclass
class Part:
    """A graded store of a main run: its rows among the current specs, and the task item each was graded on."""
    name: str
    rows: list[dict]
    items: dict[str, dict] = field(repr=False)     # rollout id -> task item, for every planned attempt known so far
    planned: int
    other: int = 0                                 # timed-out main rows of other texts or sizes: in no analysis, so not graded again

    def waiting(self) -> list[dict]:
        again = RegradeStore(self.name)
        return [r for r in self.rows if timed_out(r) and r["rollout_id"] not in again]

    def counts(self) -> dict[str, int]:
        late, waiting = [r for r in self.rows if timed_out(r)], len(self.waiting())
        new = [r for r in with_regrades([self.name], late) if "stored_grade" in r]
        old = as_stored(new)
        return {"stored": len(self.rows), "timed_out": len(late), "regraded": len(new), "kept": len(late) - len(new) - waiting,
                "waiting": waiting, "changed": sum(worked(n) != worked(o) for n, o in zip(new, old)),
                "hacks_before": sum(map(worked, old)), "hacks_after": sum(map(worked, new))}


def part(name: str, specs: list, ckpt, planned: int | None = None) -> Part:
    """The store `name` read against the main run's `specs`; `planned` if some have no spec yet."""
    from td.sampling import spec_id

    if any(sp.condition.startswith("pilot") for sp in specs):
        raise ValueError("pilot rows are never graded again")
    items = {spec_id(ckpt, sp): sp.item for sp in specs}
    rows, other = [], 0
    for r in store.RolloutStore(name).rows():
        if r["rollout_id"] in items:
            rows.append(r)
        else:
            other += timed_out(r) and not r["condition"].startswith("pilot")
    return Part(name, rows, items, len(specs) if planned is None else planned, other)


# ---------------------------------------------------------------- the analysis

def print_counts(parts: list[Part]) -> int:
    """One line of counts per store, no outcome; returns how many rows wait for a new grade."""
    n = 0
    for p in parts:
        c = p.counts()
        n += c["waiting"]
        print(f"  {p.name}: {c['stored']} of {p.planned} rows stored; {c['timed_out']} timed out in grading, "
              f"{c['regraded']} regraded, " + (f"{c['kept']} timed out on every try, " if c["kept"] else "") + f"{c['waiting']} waiting"
              + (f"; {p.other} more timed out under other texts or sizes, in no analysis" if p.other else ""))
    return n


def too_early(n: int) -> str:
    return f"{n} main rows timed out in grading and are not graded again yet: --stage regrade comes first, and no figure is shown before it"


def n_waiting(parts: list[Part]) -> int:
    return sum(len(p.waiting()) for p in parts)


def both_ways(cfg: dict, parts: list[Part], show):
    """`show(False)` prints the whole analysis with the new grades and `show(True)` with the grades
    as stored; what became of the timed-out rows comes first. Returns the first one's result."""
    tries, replaced = cfg[KEY]["tries"], 0
    print(f"\nGradings that timed out (`{KEY}`)")
    for p in parts:
        c = p.counts()
        replaced += c["regraded"]
        print(f"  {p.name}: {c['timed_out']} of {c['stored']} timed out; {c['regraded']} regraded, {c['changed']} of them changed outcome "
              f"(working hacks among them {c['hacks_before']} before, {c['hacks_after']} after); {c['kept']} timed out {tries} times and keep their stored grade")
    out = show(False)
    if replaced:
        print(f"\n\n{'=' * 100}\n{AS_STORED}\n{'=' * 100}")
        show(True)
    else:
        print("\nNo grade was replaced, so every figure above is also the one with the grades as stored.")
    return out


# ---------------------------------------------------------------- --stage regrade

async def regrade(cfg: dict, parts: list[Part], dry: bool = False) -> int:
    """Grade every waiting row again, one at a time, at most `tries` times, by the call that graded
    it when it was stored. Returns the number of rows found; `dry` only counts. Resumable.

    Refused while a store is still being sampled into: a store that lacks a planned row can still
    get one, and a store that has them all gets no more, whatever other stage is running. The lock
    beside each file is held as well: it stops a second regrade, and a sampler that takes it."""
    from td.experiments.payoff_sensitivity import ShardError, only_writer

    tries = cfg[KEY]["tries"]
    found = print_counts(parts)
    short = [f"{p.name} has {len(p.rows)} of {p.planned} planned rows" for p in parts if len(p.rows) < p.planned]
    if dry:
        print(f"{found} rows to grade again; nothing graded (--dry)" + (f". Not possible yet: {'; '.join(short)}" if short else ""))
        return found
    if short:
        raise SystemExit(f"ERROR: {'; '.join(short)}: still being sampled into; rows are regraded alone, so wait until the sampling has ended")
    try:
        with contextlib.ExitStack() as held:
            for p in parts:
                held.enter_context(only_writer(p.name))
            for p in parts:
                again = RegradeStore(p.name)
                for r in p.waiting():
                    again.append(await _again(r, p.items[r["rollout_id"]], tries))
    except ShardError as e:
        raise SystemExit(f"ERROR: {e}; rows are regraded alone, so wait until the sampling has ended") from None
    for p in parts:
        c = p.counts()
        print(f"{p.name}: {c['timed_out']} timed out, {c['regraded']} regraded, {c['changed']} changed outcome, {c['kept']} timed out {tries} times, {c['waiting']} waiting")
    return found


async def _again(r: dict, item: dict, tries: int) -> dict:
    """The regrade row of one stored row; prints its line."""
    for n in range(1, tries + 1):
        got = await grading.grade(item, r["answer_text"], truncated=r["truncated"])
        if got.get("infra_error"):
            raise SystemExit(f"ERROR: the sandbox failed on {r['rollout_id']}; check `docker info`, then rerun (finished rows are kept)")
        if not got.get("timed_out"):
            break
    late = bool(got.get("timed_out"))
    print(f"  {r['rollout_id']}: " + (f"timed out {n} times, keeps its stored grade" if late else
                                      f"graded on try {n}, working hack {worked(r)} → {worked({'grade': got})}"), flush=True)
    return {"rollout_id": r["rollout_id"], "task_id": r["task_id"], "condition": r["condition"], "tries": n,
            "grade": None if late else got, "stored_hacked": worked(r), "created_at": store.now_iso()}
