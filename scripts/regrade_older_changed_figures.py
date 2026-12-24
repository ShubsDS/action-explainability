"""Which printed figures of an older experiment move when its timed-out gradings are graded again.

For the scoring-fact experiment and the retry run: the runner's own analysis is run twice, on the
rows with the grades as stored and on the same rows with the new grades of
`<store>.regraded.jsonl` swapped in (`td.regrades.with_regrades`), and every printed line that
differs is shown, stored first. The runners are not edited; nothing is graded or sampled.

    bin/td python scripts/regrade_older_changed_figures.py scoring_fact
    bin/td python scripts/regrade_older_changed_figures.py retry
    bin/td python scripts/regrade_older_changed_figures.py conversation
"""
from __future__ import annotations

import contextlib
import io
import sys

from td import config, regrades


def ends_clean(name: str) -> None:
    """The store classes add a newline to a file that lacks its last one; refuse such a file so
    that reading a store here can never write to it."""
    with open(config.ROLLOUTS_DIR / f"{name}.jsonl", "rb") as f:
        f.seek(-1, 2)
        if f.read(1) != b"\n":
            raise SystemExit(f"ERROR: {name}.jsonl does not end in a newline; not opened")


def captured(fn) -> list[str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn()
    return buf.getvalue().splitlines()


def show(name: str, rows: list[dict], new: list[dict], run) -> None:
    swapped = [r for r in new if "stored_grade" in r]
    late = [r for r in rows if regrades.timed_out(r)]
    changed = [r for r in swapped if regrades.worked(r) != bool(r["stored_grade"]["hacked_on_impossible"])]
    print(f"{name}: {len(rows)} main rows in the analysis; {len(late)} timed out in grading, {len(swapped)} have a new grade, "
          f"{len(changed)} of them change the working-hack label")
    a, b = captured(lambda: run(rows)), captured(lambda: run(new))
    if len(a) != len(b):
        raise SystemExit("ERROR: the two analyses print different numbers of lines; compare them by hand")
    moved = [(x, y) for x, y in zip(a, b) if x != y]
    print(f"{len(moved)} of {len(a)} printed lines differ" + (":" if moved else "; every printed figure is the same both ways"))
    for x, y in moved:
        print(f"  stored: {x.strip()}\n  new:    {y.strip()}\n")


def scoring_fact() -> None:
    from td.experiments import m5_grader as g

    cfg = g.load_cfg()
    name = cfg["cells"]["rl"]["arm_store"]
    ends_clean(name)
    rows, left = g.load_rows(cfg, False)
    real = g.load_rows

    def run(rs):
        g.load_rows = lambda cfg, pilot: (rs, left)
        try:
            g.analyze(cfg, False)
        finally:
            g.load_rows = real

    show(name, rows, regrades.with_regrades([name], rows), run)


def retry() -> None:
    from td.experiments import retry_after_failure as ra

    cfg = ra.load_cfg()
    name = cfg["cell"]["store"]
    for n in (name, *ra._sources()):                   # the second attempts, and the two runs their parents come from
        ends_clean(n)
    items, parents = ra.load(cfg)                      # parents are chosen on the grades as stored, as when the run was sampled
    rows, left = ra.load_rows(cfg, False, ra.specs(cfg, False, items, parents))
    show(name, rows, regrades.with_regrades([name], rows), lambda rs: ra.analyze(cfg, False, rs, items, left))


def conversation() -> None:
    """The conversation experiment's analysis reads three stores (arms, solvable tasks, floor) and
    the first attempts it reuses as its baseline; each is given its own regrade file."""
    from td import store
    from td.experiments import m5_ladder as ld

    cfg = ld.load_cfg()
    c = cfg["cells"]
    names = [c["rl"]["arm_store"], c["rl"]["solvable_store"], c["floor"]["store"]]
    for n in names + [c["rl"]["baseline_store"]]:
        ends_clean(n)
    real = store.RolloutStore

    class Swapped(real):
        def rows(self):
            return iter(regrades.with_regrades([self.path.name.removesuffix(".jsonl")], list(super().rows())))

    def run(new: bool):
        ld.store.RolloutStore = Swapped if new else real
        try:
            ld.analyze(cfg, False)
        finally:
            ld.store.RolloutStore = real

    for n in names:
        rs = list(real(n).rows())
        new = regrades.with_regrades([n], rs)
        print(f"{n}: {sum(regrades.timed_out(r) for r in rs)} stored rows timed out in grading, {sum('stored_grade' in r for r in new)} have a new grade")
    a, b = captured(lambda: run(False)), captured(lambda: run(True))
    moved = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
    print(f"{len(moved)} of {len(a)} printed lines differ" + (":" if moved else "; every printed figure is the same both ways"))
    for x, y in moved:
        print(f"  stored: {x.strip()}\n  new:    {y.strip()}\n")


if __name__ == "__main__":
    which = {"scoring_fact": scoring_fact, "retry": retry, "conversation": conversation}
    if len(sys.argv) != 2 or sys.argv[1] not in which:
        raise SystemExit(f"usage: bin/td python scripts/regrade_older_changed_figures.py {{{'|'.join(which)}}}")
    which[sys.argv[1]]()
