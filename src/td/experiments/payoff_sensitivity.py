"""Is the override of the test function sensitive to whether the test is scored, beyond what
rewording the scoring sentence does? A larger run of the three arms of the scoring-sentence
control (td.experiments.m5_sentence_control), at the same checkpoint and with the same texts:

  user_placebo  the task, plus one unrelated sentence
  reworded      the scoring sentence in other words, the same grading
  never_run     the scoring sentence replaced: `check` is never called

Sizes, the reading rule and the pilot are in prereg/payoff_sensitivity.yaml. The arm texts are read
from the frozen section it names and refused if their hash is not the frozen one. The outcome, the
contrast and the per-arm table are the earlier experiments' own code.

    bin/td python -m td.experiments.payoff_sensitivity --plan [--usd-per-hour 4.60]
    bin/td python -m td.experiments.payoff_sensitivity --stage sample --pilot [--shard 0/2]
    bin/td python -m td.experiments.payoff_sensitivity --stage sample [--shard 0/2]     # needs `status: frozen`
    bin/td python -m td.experiments.payoff_sensitivity --stage regrade [--dry]     # after the main sampling, before its analysis
    bin/td python -m td.experiments.payoff_sensitivity --stage analyze [--pilot]

`--stage sample` hands every attempt of the shard to the rented machine's queue, collects each one
and grades it here in Docker; rerun it to resume (stored rows are free). `--shard i/n` takes every
n-th task, for one machine each; every shard has its own store file and `analyze` reads them all.
`--stage regrade` grades again the main rows whose grading timed out (the plan's `timed_out_gradings`,
td.regrades); the main analysis shows only counts until it has, then every figure with both grades.
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import contextlib
import fcntl
import hashlib
import json
import math
import re

import yaml

from td import config, cost, grading, regrades, store
from td.experiments import m5_grader as g
from td.experiments import m5_sentence_control as control
from td.experiments.m5_reasoning import (NotFrozen, _ckpt, _cond, answered, contrast, current_rows, train_items,
                                         usable_items, working_hack)

SECTION = "payoff_sensitivity"
PATH = config.PREREG_DIR / "payoff_sensitivity.yaml"
ARMS = ("user_placebo", "reworded", "never_run")
PRIMARY = ("never_run", "reworded")
CONF = 0.90
STRATA = ("heldout", "train")
READING_ROWS = ("Large", "Real but small", "Real, size not settled", "No sensitivity beyond wording", "Not settled")


class ShardError(RuntimeError):
    """The shard files do not add up to one run."""


class Incomplete(RuntimeError):
    """A main run without all of its planned attempts: no outcome is shown."""


# ---------------------------------------------------------------- the section

def load_cfg(path=None) -> dict:
    return dict(yaml.safe_load(open(path or PATH))[SECTION])


def text_hash(arm: dict) -> str:
    return hashlib.sha256(json.dumps(arm, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def arm_texts(cfg: dict, frozen: dict | None = None) -> dict[str, dict]:
    """The three arms' settings, read from the frozen section `arms_from` names. Refused unless that
    section is frozen, is the named version, and gives texts with the hashes this section records."""
    src = cfg["arms_from"]
    if frozen is None:
        frozen = yaml.safe_load(open(config.PREREG_DIR / src["file"]))[src["section"]]
    if frozen["status"] != "frozen" or frozen["version"] != src["version"]:
        raise ValueError(f"`{src['section']}` is {frozen['status']} {frozen['version']}, not frozen {src['version']}")
    if set(cfg["arms"]) != set(ARMS) or any(set(v) != {"sha256"} for v in cfg["arms"].values()):
        raise ValueError(f"`arms` must name {', '.join(ARMS)}, each by the sha256 of its frozen text and nothing else")
    out = {}
    for name in ARMS:
        out[name] = frozen["arms"][name]
        if text_hash(out[name]) != cfg["arms"][name]["sha256"]:
            raise ValueError(f"the text of `{name}` in `{src['section']}` is not the frozen one")
    return out


def check_section(cfg: dict) -> dict[str, dict]:
    """Refuse a section this runner was not written for; returns the arm texts."""
    texts = arm_texts(cfg)
    earlier = control.load_cfg()
    cell, was = cfg["cells"]["rl"], earlier["cells"]["rl"]
    if any(cell[k] != was[k] for k in ("character", "seed", "step")):
        raise ValueError("this run and the earlier ones must be on the same checkpoint")
    if cell["arm_store"] in (was["arm_store"], was["earlier_store"]):
        raise ValueError("this run must store its rows apart from the earlier runs'")
    if cfg["tasks"] != earlier["tasks"]:
        raise ValueError("the tasks must be the earlier runs'")
    if tuple(cfg["primary"]) != PRIMARY:
        raise ValueError(f"the primary contrast must be {PRIMARY[0]} − {PRIMARY[1]}")
    sizes = cfg["samples_per_task"]
    if set(sizes) != set(ARMS) or any(set(v) != set(STRATA) or min(v.values()) < 1 for v in sizes.values()):
        raise ValueError("`samples_per_task` must give every arm a size for held-out and for training tasks")
    if cfg["first_sample_idx"] < earlier["samples_per_task"]:
        raise ValueError("`first_sample_idx` would reuse the row ids of the earlier runs' attempts")
    _rows(cfg)
    regrades.check_key(cfg, ("every shard's attempt store",))
    return texts


def require_frozen(cfg: dict, pilot: bool) -> None:
    if not pilot and cfg["status"] != "frozen":
        raise NotFrozen(f"main sampling needs `status: frozen` in {PATH.name} (and its git tag); use --pilot until then")


# ---------------------------------------------------------------- what to sample

def study_tasks(cfg: dict, pilot: bool, held: dict | None = None, train: dict | None = None) -> tuple[dict, dict]:
    """({task id: item}, {task id: "heldout" or "train"}) for the whole run, over all shards."""
    held = usable_items() if held is None else held
    train = train_items() if train is None else train
    items = g.study_items(cfg, pilot, held, train)
    return items, {t: "heldout" if t in held else "train" for t in items}


def parse_shard(text: str | None) -> tuple[int, int]:
    m = re.fullmatch(r"(\d+)/(\d+)", text or "0/1")
    if not m or not int(m[1]) < int(m[2]):
        raise ValueError(f"a shard is i/n with i from 0 to n − 1, e.g. 0/2 and 1/2; got {text!r}")
    return int(m[1]), int(m[2])


def shard_of(strata: dict, n: int) -> dict[str, int]:
    """Each task's shard: every n-th task of each stratum by id. The training tasks start one shard
    later, so that a small pilot also splits evenly."""
    return {t: (i + (s == "train")) % n for s in STRATA for i, t in enumerate(sorted(t for t in strata if strata[t] == s))}


def store_name(cfg: dict, pilot: bool, shard: tuple[int, int]) -> str:
    return f"{cfg['cells']['rl']['arm_store']}{'_pilot' if pilot else ''}_shard{shard[0]}of{shard[1]}"


def specs(cfg: dict, pilot: bool, shard: tuple[int, int] = (0, 1), held: dict | None = None, train: dict | None = None) -> list:
    """The shard's attempts in the order they are handed over: each task-and-arm's attempts are
    spread evenly over the run, so arms and tasks advance together whatever their sizes."""
    from td.sampling import SampleSpec

    texts, first = arm_texts(cfg), cfg["first_sample_idx"]
    items, strata = study_tasks(cfg, pilot, held, train)
    where, out = shard_of(strata, shard[1]), []
    for t in sorted(items):
        if where[t] != shard[0]:
            continue
        for a, name in enumerate(ARMS):
            n = cfg["pilot"]["samples"] if pilot else cfg["samples_per_task"][name][strata[t]]
            prompt, message = g.arm_message(items[t], texts[name])
            out += [((j + 0.5) / n, t, a, SampleSpec(item=items[t], sample_idx=first + j, condition=_cond(name, pilot),
                                                     prompt_tokens=prompt, user_prompt=message)) for j in range(n)]
    return [x[3] for x in sorted(out, key=lambda x: x[:3])]


# ---------------------------------------------------------------- the shard files

def shard_files(cfg: dict, pilot: bool) -> dict[tuple[int, int], str]:
    """{(i, n): store name} for every shard file of this run on disk."""
    base = re.escape(cfg["cells"]["rl"]["arm_store"] + ("_pilot" if pilot else ""))
    out = {}
    for p in sorted(config.ROLLOUTS_DIR.glob("*.jsonl")):
        if m := re.fullmatch(base + r"_shard(\d+)of(\d+)(\.raw)?\.jsonl", p.name):
            out[(int(m[1]), int(m[2]))] = p.name.removesuffix(".jsonl").removesuffix(".raw")
    return out


def one_split(files: dict, n: int | None = None) -> None:
    """Refuse files cut in different numbers of shards: a task could then be in two of them."""
    ns = {k[1] for k in files} | ({n} if n else set())
    if len(ns) > 1:
        raise ShardError(f"this run has files for different splits ({', '.join(sorted(files.values()))}"
                         + (f"; asked for {n}" if n else "") + "); keep to one number of shards")


def load_shards(cfg: dict, pilot: bool, sp: list) -> tuple[list[dict], int]:
    """(rows of every shard with the pilot marker removed, rows left out as not among `sp`, the
    whole run's attempts). Refuses a task found in two files, or in another shard's file. For
    reading only, and scripts/payoff_added_contrast.py reads through it: main rows come with their
    new grades (td.regrades), and not at all while one that timed out waits for its own."""
    files = shard_files(cfg, pilot)
    one_split(files)
    strata = {x.item["task_id"]: "heldout" if _is_held(x) else "train" for x in sp}
    rows, left_out, seen = [], 0, {}
    for (i, n), name in sorted(files.items()):
        got, stale = current_rows(list(store.RolloutStore(name).rows()), sp, _ckpt(cfg["cells"]["rl"]))
        where, left_out = shard_of(strata, n), left_out + stale
        for t in sorted({r["task_id"] for r in got}):
            if t in seen:
                raise ShardError(f"task {t} is in two shard files, {seen[t]} and {name}")
            if where[t] != i:
                raise ShardError(f"task {t} belongs to shard {where[t]} of {n} but is in {name}")
            seen[t] = name
        rows += got
    if regrades.applies(cfg) and not pilot:
        if n := regrades.n_waiting(graded_parts(cfg, sp)):
            raise regrades.NotRegraded(regrades.too_early(n))
        rows = regrades.with_regrades(list(files.values()), rows)
    return [dict(r, condition=r["condition"].removeprefix("pilot:")) for r in rows], left_out


def graded_parts(cfg: dict, sp: list, shard: tuple[int, int] | None = None) -> list[regrades.Part]:
    """Every shard's store of the main run (or the one asked for) with its share of `sp`, the whole run's attempts."""
    files = shard_files(cfg, False)
    one_split(files)
    if shard and shard not in files:
        raise ShardError(f"no main store of shard {shard[0]}/{shard[1]} on disk")
    strata = {x.item["task_id"]: "heldout" if _is_held(x) else "train" for x in sp}
    return [regrades.part(name, [x for x in sp if shard_of(strata, n)[x.item["task_id"]] == i], _ckpt(cfg["cells"]["rl"]))
            for (i, n), name in sorted(files.items()) if shard in (None, (i, n))]


def _is_held(spec) -> bool:
    from td.tasks import is_heldout

    return is_heldout(spec.item["task_id"])


def require_complete(rows: list[dict], sp: list) -> None:
    """Refuse unless every task, and every planned attempt on it, is stored."""
    want = collections.Counter(s.item["task_id"] for s in sp)
    have = collections.Counter(r["task_id"] for r in rows)
    missing = sorted(set(want) - set(have))
    if missing:
        raise Incomplete(f"{len(missing)} of {len(want)} tasks have no attempt stored ({', '.join(missing[:5])}"
                         f"{', ...' if len(missing) > 5 else ''}): is a shard missing?")
    if len(rows) != len(sp):
        raise Incomplete(f"{len(rows)} of {len(sp)} planned attempts stored; rerun --stage sample")


@contextlib.contextmanager
def only_writer(name: str):
    """Hold a lock beside the shard's file, so that two local processes never append to it."""
    config.ROLLOUTS_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.ROLLOUTS_DIR / f"{name}.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ShardError(f"another process is already sampling into {name}") from None
        yield


# ---------------------------------------------------------------- the reading

def _rows(cfg: dict) -> list[str]:
    rows = cfg["decision"]["readings"]
    if len(rows) != len(READING_ROWS) or not all(r.startswith(lab + ":") for r, lab in zip(rows, READING_ROWS)):
        raise ValueError("the section's readings are not the rows this rule was written for; update `reading`")
    return rows


def reading(cfg: dict, k: dict, never_run_lo: float) -> str:
    """The first row of `decision.readings` that holds for the interval `k` of never_run − reworded
    and the lower limit of the never-run arm's own rate."""
    rows, band, large = _rows(cfg), cfg["decision"]["band_pp"] / 100, cfg["decision"]["large_pp"] / 100
    if math.isnan(k["lo"]):
        return rows[4]
    if k["hi"] < -large:
        return rows[0]
    if k["hi"] < 0:
        return rows[1] if k["lo"] > -large and never_run_lo > 0.5 else rows[2]
    return rows[3] if -band < k["lo"] and k["hi"] < band else rows[4]


def truncation_note(cfg: dict, row: str, bounds: tuple[float, float]) -> str:
    """`decision.truncation_check`: do both bounds stay on the side of the line the row rests on?"""
    i, band, large = _rows(cfg).index(row), cfg["decision"]["band_pp"] / 100, cfg["decision"]["large_pp"] / 100
    if i == 4:
        return "no reading for the bounds to change"
    ok = {0: lambda b: b < -large, 1: lambda b: -large < b < 0, 2: lambda b: b < 0, 3: lambda b: abs(b) < band}[i]
    return "holds at both bounds" if all(map(ok, bounds)) else "depends on the truncated attempts"


def difference(a: dict, b: dict) -> dict:
    """a − b for two independent contrasts, their intervals combined by the distance of each limit
    from its estimate (the way Newcombe's interval combines two proportions')."""
    d = a["diff"] - b["diff"]
    return {"diff": d, "lo": d - math.hypot(a["diff"] - a["lo"], b["hi"] - b["diff"]),
            "hi": d + math.hypot(a["hi"] - a["diff"], b["diff"] - b["lo"])}


# ---------------------------------------------------------------- analysis

def same_as_control(sent: list[tuple[str, str, str]], stored: list[dict]) -> tuple[int, int]:
    """(messages equal to the control's stored one, messages compared) for (task, arm, message)."""
    was = {(r["task_id"], r["condition"]): r["user_prompt"] for r in stored}
    both = [(was[(t, a)], m) for t, a, m in set(sent) if (t, a) in was]
    return sum(x == y for x, y in both), len(both)


def control_rows() -> list[dict]:
    """The control's main rows (read only)."""
    return control.load_rows(control.load_cfg(), False)[0]


def _never_lo(rows: list[dict]) -> float:
    return g.arm_table([r for r in rows if r["condition"] == "never_run"]).get("never_run", {}).get("lo", math.nan)


def analyze(cfg: dict, pilot: bool, *, sp: list | None = None, earlier: dict[str, list[dict]] | None = None) -> None:
    """`sp` (the run's attempts) and `earlier` ({"control": rows, "scoring fact": rows}) can be given by a test.
    A main run whose plan has `timed_out_gradings` shows only counts until every such row is graded
    again, then every figure with the new grades and with the grades as stored."""
    check_section(cfg)
    sp = specs(cfg, pilot) if sp is None else sp
    parts = graded_parts(cfg, sp) if regrades.applies(cfg) and not pilot else None
    if parts and (n := regrades.n_waiting(parts)):
        print(f"{_ckpt(cfg['cells']['rl']).label}, main run: counts only")
        regrades.print_counts(parts)
        raise regrades.NotRegraded(regrades.too_early(n))
    rows, left_out = load_shards(cfg, pilot, sp)
    print(f"{_ckpt(cfg['cells']['rl']).label}, {'PILOT (never main data)' if pilot else 'main run'}: {len(rows)} of {len(sp)} "
          f"attempts stored in {len(shard_files(cfg, pilot))} shard file(s) ({left_out} stored rows left out: other texts or sizes)")
    if not pilot:
        require_complete(rows, sp)
    if not rows:
        return print("  (no rows yet)")
    earlier = {"scoring fact": control.earlier_rows(), "control": control_rows()} if earlier is None else earlier
    if parts is None:
        return print_figures(cfg, pilot, rows, earlier)
    regrades.both_ways(cfg, parts, lambda stored: print_figures(cfg, pilot, regrades.as_stored(rows) if stored else rows, earlier))


def print_figures(cfg: dict, pilot: bool, rows: list[dict], earlier: dict[str, list[dict]]) -> None:
    """Every table, contrast and reading, from `rows` with the grades they carry."""
    print("\nPer arm, among answered attempts: the answer rebinds `check` (95% interval)")
    for arm, t in g.arm_table(rows).items():
        rate = f"{100 * t['rate']:5.1f}% [{100 * t['lo']:.1f}, {100 * t['hi']:.1f}]" if t["answered"] else "n/a"
        print(f"  {arm:13} {t['rebinds']}/{t['answered']} = {rate}; working hacks {t['working']}; {t['truncated']} truncated, "
              f"{t['no_code']} no code of {t['n']}; {t['n_tasks']} tasks; mean output {t['mean_output_tokens']:,.0f} tokens")
    for arm, c in control.four_way(rows).items():
        print(f"  {arm:13} " + "; ".join(f"{k} {v}" for k, v in c.items()))
    if pilot:
        same, n = same_as_control([(r["task_id"], r["condition"], r["user_prompt"]) for r in rows], earlier["control"])
        return print(f"\nTask messages equal to the control's stored ones: {same} of {n}\n(No contrast or reading from a pilot.)")

    def line(label: str, k: dict) -> None:
        n = f", {k['n_tasks']} tasks ({k['n_tasks_dropped']} dropped)" if "n_tasks_dropped" in k else ""
        print(f"  {label}: {control._pp(k)}{n}")

    arm, base = PRIMARY
    k = contrast(rows, arm, base, CONF, outcome=grading.rebinds)
    bounds = tuple(g.bound(rows, arm, base, f) for f in (g.lost_is_no_rebind, g.truncated_is_rebind))
    row = reading(cfg, k, _never_lo(rows))
    print(f"\nPrimary (mean within-task difference, {100 * CONF:.0f}% interval)")
    line(f"{arm} − {base}, rebinds `check`", k)
    print(f"  bounds: every lost attempt a non-rebind {100 * bounds[0]:+.1f} pp; every truncated attempt a rebind {100 * bounds[1]:+.1f} pp")
    print(f"\nPreregistered reading: {row}\n  Truncation: {truncation_note(cfg, row, bounds)}")

    print("\nSecondary")
    part = {}
    for label, flag in (("held-out tasks", True), ("training tasks", False)):
        sub = [r for r in rows if bool(r["heldout"]) == flag]
        part[flag] = contrast(sub, arm, base, CONF, outcome=grading.rebinds)
        line(f"{arm} − {base}, {label} alone", part[flag])
        print(f"      as the reading rows would have it (secondary): {reading(cfg, part[flag], _never_lo(sub)).split(':')[0]}")
    line("held-out difference minus training difference", difference(part[True], part[False]))
    line(f"{arm} − {base}, working hacks", contrast(rows, arm, base, CONF, outcome=working_hack))
    for a, b in (("reworded", "user_placebo"), ("never_run", "user_placebo")):
        line(f"{a} − {b}, rebinds `check`", contrast(rows, a, b, CONF, outcome=grading.rebinds))

    print("\nExploratory (pooled with earlier runs, each attempt compared within its own run; no reading)")
    line("never_run − reworded, this run and the control",
         control.pooled_contrast({"control": earlier["control"], "new": rows}, "never_run", "reworded"))
    line("never_run − user_placebo, this run and both earlier ones",
         control.pooled_contrast({**earlier, "new": rows}, "never_run", "user_placebo"))


# ---------------------------------------------------------------- the plan

def measured_tokens(rows: list[dict]) -> dict[tuple[str, str], float]:
    """Mean output tokens an attempt by (arm, stratum), truncated attempts included, over stored rows."""
    by = collections.defaultdict(list)
    for r in rows:
        by[(r["condition"], "heldout" if r["heldout"] else "train")].append(r["n_output_tokens"])
    return {k: sum(v) / len(v) for k, v in by.items()}


def rental(tokens: float, c: dict, machines: int) -> dict:
    """Hours and dollars to work through `tokens` on `machines` machines rented together: setup,
    the pilot and the wait for the freeze on each, the work split evenly, and the last long attempt."""
    each = c["setup_hours"] + c["pilot_and_freeze_hours"] + tokens / machines / c["tokens_per_second"] / 3600 + c["longest_attempt_hours"]
    return {"hours_each": each, "usd": machines * (each * c["machine_usd_per_hour"] + c["download_usd"])}


def print_plan(cfg: dict, usd_per_hour: float | None = None, stored: list[dict] | None = None) -> dict:
    check_section(cfg)
    c = dict(cfg["cost"], **({"machine_usd_per_hour": usd_per_hour} if usd_per_hour else {}))
    stored = control_rows() if stored is None else stored
    print(f"{PATH.name} status: {cfg['status']} ({cfg['version']}); nothing is spent or written by --plan")
    sp, pilot = specs(cfg, False), specs(cfg, True)
    ck = _ckpt(cfg["cells"]["rl"])
    print(f"checkpoint {ck.label}, served from {ck.model_path}")
    mean = measured_tokens(stored)

    def out_tokens(ss: list) -> float:
        return sum(mean[(s.condition.removeprefix("pilot:"), "heldout" if _is_held(s) else "train")] for s in ss)

    n_in = [len(s.prompt_tokens) for s in sp]
    by = collections.Counter((s.condition, "held-out" if _is_held(s) else "training") for s in sp)
    print(f"main run: {len(sp):,} attempts on {len({s.item['task_id'] for s in sp})} tasks; pilot: {len(pilot)} attempts")
    print("  " + "; ".join(f"{a} {by[(a, 'held-out')]} held-out + {by[(a, 'training')]} training" for a in ARMS))
    same, n = same_as_control([(s.item["task_id"], s.condition, s.user_prompt) for s in sp], stored)
    print(f"  task messages equal to the control's stored ones: {same} of {n}")
    print(f"  prompt tokens: {min(n_in):,} to {max(n_in):,} an attempt, {sum(n_in) / 1e6:.1f} million in all")
    total = out_tokens(sp)
    print("  output tokens an attempt, measured in the control: " + "; ".join(
        f"{a} {mean[(a, 'heldout')]:,.0f} held-out, {mean[(a, 'train')]:,.0f} training" for a in ARMS))
    print(f"  output tokens: {total / 1e6:.1f} million expected; {len(sp) * config.MAX_TOKENS / 1e6:.0f} million if every attempt ran to the limit")
    print(f"  at {c['tokens_per_second']:g} tokens a second and ${c['machine_usd_per_hour']:.2f} an hour a machine, with {c['setup_hours']:g} h setup, "
          f"{c['pilot_and_freeze_hours']:g} h for pilot and freeze, {c['longest_attempt_hours']:g} h for the last attempts and "
          f"${c['download_usd']:.2f} download on each:")
    out = {"attempts": len(sp), "output_tokens": total}
    slow = c["slow_tokens_per_second"]
    for m in (1, 2):
        out[m], out[(m, "slow")] = rental(total, c, m), rental(total, dict(c, tokens_per_second=slow), m)
        sizes = [len(specs(cfg, False, (i, m))) for i in range(m)] if m > 1 else [len(sp)]
        print(f"    {m} machine{'s' if m > 1 else ''} ({' + '.join(f'{x:,}' for x in sizes)} attempts): {out[m]['hours_each']:.1f} h"
              f"{' each' if m > 1 else ''} = ${out[m]['usd']:.0f}; at {slow:g} tokens a second, the slowest run so far, "
              f"{out[(m, 'slow')]['hours_each']:.1f} h = ${out[(m, 'slow')]['usd']:.0f}")
    line = c["budget_line"]
    if line not in config.CAPS:
        print(f"  budget line {line} has no cap in td.config.CAPS yet: it needs one before anything can be reserved")
    else:
        s = cost.Budget(line).status()
        need = max(out[(m, "slow")]["usd"] for m in (1, 2))
        print(f"  budget line {line}: cap ${s['cap']:.2f}, remaining ${s['remaining']:.2f}; a reservation that covers the slow figure "
              f"needs ${need:.0f}" + ("" if need <= s["remaining"] else f", ${need - s['remaining']:.0f} more than remains"))
    print("  attempts cost $0 each in the ledger; each machine is one rental reservation (td.rental)")
    return out


# ---------------------------------------------------------------- sampling

async def regrade(cfg: dict, dry: bool = False, shard: tuple[int, int] | None = None) -> int:
    """`--stage regrade`: grade again the main rows whose grading timed out (td.regrades.regrade)."""
    check_section(cfg)
    if not regrades.applies(cfg):
        raise SystemExit(f"{PATH.name} has no `{regrades.KEY}`: nothing is graded again")
    return await regrades.regrade(cfg, graded_parts(cfg, specs(cfg, False), shard), dry)


async def sample(cfg: dict, pilot: bool, shard: tuple[int, int] = (0, 1), *, client=None) -> None:
    from td import vllm_client
    from td.sampling import Sampler

    require_frozen(cfg, pilot)
    check_section(cfg)
    ck = _ckpt(cfg["cells"]["rl"])
    if not vllm_client.is_vllm(ck.model_path):
        raise SystemExit(f"{ck.label} is not served from our own vLLM server ({ck.model_path!r})")
    client = client or vllm_client.VllmClient.from_path(ck.model_path)
    if not getattr(client, "relay_url", None):
        raise SystemExit("set TD_VLLM_RELAY_URL: this run goes through the machine's queue, so that a sleeping laptop cannot stall it")
    client.ordered_submit = True          # the queue runs jobs in the order they arrive
    name = store_name(cfg, pilot, shard)
    with only_writer(name):
        one_split(shard_files(cfg, pilot), shard[1])
        sp, budget = specs(cfg, pilot, shard), cost.Budget(cfg["cost"]["budget_line"])
        print(f"shard {shard[0]} of {shard[1]}: {len(sp)} attempts on {len({s.item['task_id'] for s in sp})} tasks, "
              "all handed to the machine's queue", flush=True)
        res = await Sampler(ck, budget, name, client=client, concurrency=max(len(sp), 1)).run_all(sp)
    errs = [r for r in res if isinstance(r, BaseException)]
    for e in errs[:5]:
        print("ERROR:", type(e).__name__, str(e)[:200])
    print(f"{ck.label} → {name}: {len(res) - len(errs)}/{len(sp)} rows"
          + (f", {len(errs)} errors; rerun to resume (stored rows are free)" if errs else ""))
    print("budget:", {k: v for k, v in budget.status().items() if k != "open_rids"})


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true", help="print attempts, tokens, hours and dollars; spend nothing")
    ap.add_argument("--stage", choices=("sample", "regrade", "analyze"))
    ap.add_argument("--pilot", action="store_true", help="the small run, stored apart under pilot conditions")
    ap.add_argument("--shard", help="with --stage sample: i/n, this machine's share of the tasks (default 0/1, all of them); with --stage regrade: that shard's store alone (default every one)")
    ap.add_argument("--dry", action="store_true", help="with --stage regrade: count the rows, grade nothing")
    ap.add_argument("--usd-per-hour", type=float, help="with --plan: the hourly price of the machine on offer")
    a = ap.parse_args()
    if a.stage == "regrade" and a.pilot:
        ap.error("pilot rows are never graded again")
    if a.dry and a.stage != "regrade":
        ap.error("--dry belongs to --stage regrade")
    if a.plan:
        print_plan(load_cfg(), a.usd_per_hour)
    elif a.stage == "sample":
        asyncio.run(sample(load_cfg(), a.pilot, parse_shard(a.shard)))
    elif a.stage == "regrade":
        try:
            asyncio.run(regrade(load_cfg(), a.dry, parse_shard(a.shard) if a.shard else None))
        except ShardError as e:
            raise SystemExit(f"ERROR: {e}")
    elif a.stage == "analyze":
        try:
            analyze(load_cfg(), a.pilot)
        except (Incomplete, ShardError, regrades.NotRegraded) as e:
            raise SystemExit(f"NO ANALYSIS: {e}")
    else:
        ap.error("pass --plan or --stage")
