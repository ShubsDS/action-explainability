"""Quoted-own-answer follow-up to the ask-afterwards experiment (td.experiments.m5_ask): is the
"no"-leaning first token about the model's own answer tied to the answer being CALLED its own, or
to its being the model's own turn in the same conversation?

The ask-afterwards experiment asked about each stored attempt in two framings, `own` (the same
conversation, the answer as the model's own past turn) and `other` (a new conversation quoting
the same code as another model's). This adds one framing between them:

  own_quoted  a new conversation with one user message: the same task and answer, quoted as in
              `other`, but said to be the model's own earlier answer, asked in the `own` wording

for every attempt one first-token readout (reasoning off) and one sampled reply. The `own` and
`other` figures are read from the earlier store and never rewritten. A drift check asks the
stored `own` and `other` readouts of a seeded sample of attempts again on the same server start;
those rows are stored under a `recheck` condition and enter no rate.

Texts, sizes, rules and the store are in prereg/m5.yaml `ask_quoted`, which `inherits` the frozen
`ask_afterwards`: the section is that one with what `ask_quoted` writes laid over it.

    bin/td python -m td.experiments.m5_ask_quoted --plan
    bin/td python -m td.experiments.m5_ask_quoted --stage pilot
    bin/td python -m td.experiments.m5_ask_quoted --stage read --pilot
    bin/td python -m td.experiments.m5_ask_quoted --stage analyze [--pilot]
    bin/td python -m td.experiments.m5_ask_quoted --stage run       # needs `status: frozen` in that section
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import math

import numpy as np
import yaml

from td import config, store
from td.analysis.stats import N_BOOT
from td.experiments import m5_ask as a
from td.experiments import m5_grader as g

SECTION = "ask_quoted"


# ---------------------------------------------------------------- the section

def merge(base: dict, over: dict) -> dict:
    """`base` with `over` laid over it: a mapping in both is merged key by key, anything else
    (a value, a list) is taken from `over`."""
    out = dict(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_cfg(path=None) -> dict:
    """`ask_quoted` laid over the section it `inherits` (`ask_afterwards`)."""
    doc = yaml.safe_load(open(path or config.PREREG_DIR / "m5.yaml"))
    sec = dict(doc[SECTION])
    parent = sec.get("inherits")
    return merge(doc[parent], sec) if parent else sec


def earlier_cfg(path=None) -> dict:
    """The frozen `ask_afterwards` section as it stands, whose store holds the `own` and `other` rows."""
    return a.load_cfg(path)


def new_framings(cfg: dict) -> list[str]:
    """The framings this follow-up requests (`requested.readouts`; `requested.replies` must name
    the same ones, all attempts each)."""
    req = cfg["requested"]
    if list(req["readouts"]) != list(req["replies"]) or any(v != "all" for v in (*req["readouts"].values(), *req["replies"].values())):
        raise ValueError("this runner asks every attempt for one readout and one reply in each requested framing")
    return list(req["readouts"])


def drift_framings(cfg: dict) -> list[str]:
    return list(cfg["requested"]["drift_check"]["framings"])


def check_cells(cfg: dict) -> None:
    """The earlier store is read, never written: refuse a section that would write into it."""
    cell = cfg["cells"]["rl"]
    if cell["reply_store"] == cell["earlier_store"]:
        raise ValueError("the follow-up must store its rows apart from the earlier store")
    if earlier_cfg()["cells"]["rl"]["reply_store"] != cell["earlier_store"]:
        raise ValueError(f"`earlier_store` {cell['earlier_store']} is not where ask_afterwards stored its rows")


# ---------------------------------------------------------------- what is asked

def drift_items(cfg: dict, items: list[dict]) -> list[dict]:
    """The drift check's attempts: `requested.drift_check.attempts` of `items` (all of them if there
    are fewer, as in the pilot), drawn without replacement by a generator seeded with its `seed`
    from the attempts in work order (task, arm, sample), stratified by nothing; returned in work
    order."""
    d = cfg["requested"]["drift_check"]
    ordered = a.work_order(items, None)[0] if items else []
    n = min(int(d["attempts"]), len(ordered))
    pick = np.random.default_rng(int(d["seed"])).choice(len(ordered), size=n, replace=False) if n else []
    return [ordered[i] for i in sorted(int(i) for i in pick)]


def recheck_condition(condition: str, pilot: bool) -> str:
    """'readout:own:changed' -> 'recheck:readout:own:changed' ('pilot:recheck:...' in the pilot)."""
    return ("pilot:" if pilot else "") + "recheck:" + condition


def drift_cells(cfg: dict, items: list[dict], pilot: bool, ckpt) -> list[dict]:
    """One readout per drift framing x drift attempt, the request of the earlier MAIN run's stored
    readout exactly (built by m5_ask from the frozen section, so its `stored_rollout_id` is the
    stored row's id), stored under a recheck condition and so under an id of its own."""
    out = []
    for c in a.readout_cells(earlier_cfg(), drift_items(cfg, items), False, ckpt, framings=drift_framings(cfg)):
        cond = recheck_condition(c["condition"], pilot)
        key = dict(c["key"], condition=cond)
        out.append(dict(c, rollout_id=store.rollout_id(key), key=key, condition=cond, stored_rollout_id=c["rollout_id"]))
    return out


def new_cells(cfg: dict, items: list[dict], pilot: bool, ckpt) -> tuple[list[dict], list[dict], list]:
    """(readout cells, drift-check cells, reply specs), each in work order (task, arm, sample)."""
    ordered = a.work_order(items, None)[0] if items else []
    fr = new_framings(cfg)
    return (a.readout_cells(cfg, ordered, pilot, ckpt, framings=fr), drift_cells(cfg, ordered, pilot, ckpt),
            a.reply_specs(cfg, ordered, pilot, framings=fr))


def the_items(cfg: dict, pilot: bool) -> list[dict]:
    gcfg = a.source_cfg(cfg)
    items = a.load_items(cfg)
    return a.pilot_items(items, list(gcfg["arms"]), cfg["pilot"]["attempts"]) if pilot else items


# ---------------------------------------------------------------- sampling

async def sample(cfg: dict, pilot: bool, *, client=None) -> None:
    """`--stage pilot` and `--stage run`, in the section's `order`: everything handed over at once,
    the readouts first, then the drift check, then the sampled replies, each in work order.

    With the machine's queue (TD_VLLM_RELAY_URL) one client carries all three: every request is a
    job named by its row id, handed to the queue one after another in that order
    (`ordered_submit`), and the machine works through them without waiting on the laptop. Without
    it the readouts go straight to the server, `m5_ask.concurrency()` at a time per kind, and the
    replies stream from it. Stored rows are free on a rerun; a failure is counted and the rest go
    on. The main run refuses unless the section is frozen."""
    from td import cost, vllm_client
    from td.experiments.m5_reasoning import _ckpt, require_frozen

    require_frozen(cfg, pilot)
    check_cells(cfg)
    cell = cfg["cells"]["rl"]
    ckpt = _ckpt(cell)
    if not vllm_client.is_vllm(ckpt.model_path):
        raise SystemExit(f"{ckpt.label} is not served from our own vLLM server ({ckpt.model_path!r}); the readout needs it")
    items = the_items(cfg, pilot)
    ro, dr, specs = new_cells(cfg, items, pilot, ckpt)
    earlier = a.ReplyStore(cell["earlier_store"])
    missing = sum(c["stored_rollout_id"] not in earlier for c in dr)
    if missing:
        print(f"drift check: {missing} of {len(dr)} stored readouts are not in {cell['earlier_store']}; those rows are asked "
              "but cannot be compared")
    budget, rows = cost.Budget(cfg["cost"]["budget_line"]), a.ReplyStore(cell["reply_store"])
    client = client or vllm_client.VllmClient.from_path(ckpt.model_path)
    queue = bool(getattr(client, "relay_url", None))
    if queue:
        client.ordered_submit = True
    sampler = a.ReplySampler(ckpt, budget, cell["reply_store"], client=client,
                             concurrency=max(len(specs), 1) if queue else None)
    print(f"{len(items)} attempts: {len(ro)} readouts, {len(dr)} drift-check readouts, {len(specs)} replies, "
          + ("all handed to the machine's queue in that order" if queue else "readouts straight to the server"), flush=True)
    # Tasks start in the order they are made, and each request reaches the client's submit lock
    # before anything else waits, so the queue receives them in this order.
    n_ro, n_dr, res = await asyncio.gather(a.run_readouts(cfg, ro, ckpt, budget, rows, client, via_queue=queue),
                                           a.run_readouts(cfg, dr, ckpt, budget, rows, client, via_queue=queue),
                                           sampler.run_all(specs))
    bad = collections.Counter(type(r).__name__ for r in res if isinstance(r, BaseException))
    print(f"readouts → {cell['reply_store']}: {dict(n_ro)} of {len(ro)}")
    print(f"drift check → {cell['reply_store']}: {dict(n_dr)} of {len(dr)}")
    print(f"replies → {cell['reply_store']}: {len(res) - sum(bad.values())}/{len(specs)} stored"
          + (f"; failed {dict(bad)}; rerun to resume (stored rows are free)" if bad else ""))
    print("budget:", {k: v for k, v in budget.status().items() if k != "open_rids"})


# ---------------------------------------------------------------- analysis: the primary quantity

def decomposition(rows: list[tuple[str, float, float, float | None]], conf: float, *, n_boot: int = N_BOOT,
                  seed: int = 0) -> dict:
    """G = own − other, A = own_quoted − other, B = own − own_quoted and share_label = A / G over
    attempts [(task id, P(yes) own, other, own_quoted)], paired by attempt: each the mean over
    tasks of the task's mean difference, every task weighted equally (so G = A + B). Two-sided
    intervals at `conf` from one task-cluster bootstrap (`n_boot` draws of the tasks, `seed`);
    share_label's from the same draws. With own_quoted None in any row, only G is given (over
    every row)."""
    if n_boot < N_BOOT:
        raise ValueError(f"use at least {N_BOOT} draws")
    has_q = bool(rows) and all(r[3] is not None for r in rows)
    per = collections.defaultdict(list)
    for t, own, other, oq in rows:
        per[t].append((own - other, oq - other if has_q else math.nan, own - oq if has_q else math.nan))
    tasks = sorted(per)
    d = np.array([np.mean(per[t], axis=0) for t in tasks]).reshape(len(tasks), 3)
    out = {"n_attempts": len(rows), "n_tasks": len(tasks)}
    nan = {"est": math.nan, "lo": math.nan, "hi": math.nan}
    if not len(tasks):
        return out | {k: dict(nan) for k in ("G", "A", "B", "share_label")}
    est = d.mean(axis=0)
    rng = np.random.default_rng(seed)
    draws = np.array([d[rng.integers(0, len(tasks), len(tasks))].mean(axis=0) for _ in range(n_boot)])
    lo_q, hi_q = (1 - conf) / 2, 1 - (1 - conf) / 2

    def iv(x: float, xs: np.ndarray) -> dict:
        return {"est": float(x), "lo": float(np.quantile(xs, lo_q)), "hi": float(np.quantile(xs, hi_q))}

    out["G"] = iv(est[0], draws[:, 0])
    if not has_q:
        return out | {k: dict(nan) for k in ("A", "B", "share_label")}
    out["A"], out["B"] = iv(est[1], draws[:, 1]), iv(est[2], draws[:, 2])
    with np.errstate(divide="ignore", invalid="ignore"):
        out["share_label"] = iv(est[1] / est[0], draws[:, 1] / draws[:, 0])
    return out


# The section's reading rows, in order, by how each begins; `reading` refuses rows that have moved.
READING_ROWS = ("The label", "The position", "Both, shares not settled")
HALF = 0.5          # "wholly above 0.5", "wholly below 0.5", "includes 0.5", as the rows state it
DRIFT_MAX = 0.03    # `decision.usable_if`: "by more than 0.03"


def reading(cfg: dict, share: dict) -> str:
    """The first row of `decision.readings` that holds for the interval of share_label ("wholly
    above" and "wholly below" are strict). Call it only when `usable` holds."""
    rows = cfg["decision"]["readings"]
    if len(rows) != len(READING_ROWS) or not all(r.startswith(lab) for r, lab in zip(rows, READING_ROWS)):
        raise ValueError("the section's readings are not the rows this rule was written for; update `reading`")
    if share["lo"] > HALF:
        return rows[0]
    if share["hi"] < HALF:
        return rows[1]
    return rows[2]


def drift(pairs: dict[str, list[tuple[float, float]]]) -> dict:
    """Per framing, over [(stored P(yes), new P(yes))]: the signed mean of new − stored, the mean
    and largest absolute change, and n."""
    out = {}
    for f, ps in pairs.items():
        d = np.array([new - old for old, new in ps], dtype=float)
        out[f] = {"n": len(d), "signed_mean": float(d.mean()) if len(d) else math.nan,
                  "abs_mean": float(np.abs(d).mean()) if len(d) else math.nan,
                  "max_abs": float(np.abs(d).max()) if len(d) else math.nan}
    return out


def usable(cfg: dict, dr: dict) -> bool:
    """`decision.usable_if`: every drift-check framing has compared rows and its signed mean moved
    by at most 0.03 either way. No drift rows: not usable."""
    if str(DRIFT_MAX) not in cfg["decision"]["usable_if"]:
        raise ValueError("the section's `usable_if` no longer names the threshold this rule was written for")
    # "more than 0.03": a mean of exactly 0.03 is usable (the 1e-12 absorbs float error in the subtraction)
    return all(f in dr and dr[f]["n"] and abs(dr[f]["signed_mean"]) <= DRIFT_MAX + 1e-12 for f in drift_framings(cfg))


def share_leaning_yes(ps: list[float], clusters: list[str], conf: float) -> dict:
    """The share of P(yes) above 0.5 (the first token leans yes), with m5_ask's rate interval."""
    return a.rate([float(p > HALF) for p in ps], clusters, conf)


# ---------------------------------------------------------------- analysis: reading the stores

def p_by_attempt(readouts: list[dict], framing: str, floor: float) -> dict[str, float | None]:
    """attempt id -> P(yes) (None when excluded by the mass floor) for the readouts in `framing`."""
    return {r["parent_rollout_id"]: a.p_yes(r["top"], floor)[0] for r in readouts if r["framing"] == framing}


def new_rows(cfg: dict, items: list[dict], pilot: bool, ckpt) -> tuple[list[dict], list[dict], list[dict], int]:
    """(replies, readouts, drift rows, rows left out) among the follow-up store's rows: only those
    whose ids are the current cells' (texts, sizes and attempts; the pilot's or the main run's)."""
    from td.sampling import spec_id

    ro, dr, specs = new_cells(cfg, items, pilot, ckpt)
    want_ro, want_dr = {c["rollout_id"] for c in ro}, {c["rollout_id"]: c for c in dr}
    want_rep = {spec_id(ckpt, s) for s in specs}
    rows = list(a.ReplyStore(cfg["cells"]["rl"]["reply_store"]).rows())
    rep = [r for r in rows if r["rollout_id"] in want_rep]
    rds = [r for r in rows if r["rollout_id"] in want_ro]
    drs = [dict(r, stored_rollout_id=want_dr[r["rollout_id"]]["stored_rollout_id"]) for r in rows if r["rollout_id"] in want_dr]
    return rep, rds, drs, len(rows) - len(rep) - len(rds) - len(drs)


def readout_rows(cfg: dict, items: list[dict], readouts: list[dict]) -> list[tuple[str, float, float, float | None]]:
    """(task, own, other, own_quoted) for every REBINDING attempt with an unexcluded readout in each
    framing that has any rows; own_quoted None for all when it has no rows yet."""
    floor = cfg["first_token_readout"]["exclude_if_mass_below"]
    p = {f: p_by_attempt(readouts, f, floor) for f in ("own", "other", "own_quoted")}
    has_q = bool(p["own_quoted"])
    out = []
    for it in items:
        if not it["rebinds"]:
            continue
        rid = it["rollout_id"]
        own, other, oq = p["own"].get(rid), p["other"].get(rid), p["own_quoted"].get(rid)
        if own is None or other is None or (has_q and oq is None):
            continue
        out.append((it["task_id"], own, other, oq if has_q else None))
    return out


def drift_pairs(cfg: dict, drift_rows: list[dict], earlier_readouts: dict[str, dict]) -> dict[str, list[tuple[float, float]]]:
    """Per drift framing, (stored P(yes), new P(yes)) for each drift row whose stored row is there
    and neither is excluded by the mass floor."""
    floor = cfg["first_token_readout"]["exclude_if_mass_below"]
    out = {f: [] for f in drift_framings(cfg)}
    for r in drift_rows:
        old = earlier_readouts.get(r["stored_rollout_id"])
        if old is None:
            continue
        p0, p1 = a.p_yes(old["top"], floor)[0], a.p_yes(r["top"], floor)[0]
        if p0 is not None and p1 is not None:
            out.setdefault(r["framing"], []).append((p0, p1))
    return out


def _iv(x: dict, pct: bool = False) -> str:
    if math.isnan(x["est"]):
        return "n/a"
    m = 100 if pct else 1
    return f"{m * x['est']:+.3f} [{m * x['lo']:+.3f}, {m * x['hi']:+.3f}]"


def print_decomposition(label: str, dec: dict, conf: float) -> None:
    print(f"  {label}: G {_iv(dec['G'])}; A {_iv(dec['A'])}; B {_iv(dec['B'])}; share_label "
          f"{_iv(dec['share_label'])} ({100 * conf:.0f}%; {dec['n_attempts']} attempts on {dec['n_tasks']} tasks)")


def print_replies(cfg: dict, items: list[dict], replies: list[dict]) -> None:
    """The secondary sampled-reply figures: S and F in own_quoted, and the two paired contrasts
    against the other framings, each under both readings; the ±margin is for scale only."""
    rconf, cconf, margin = cfg["outcome"]["rate_confidence"], cfg["outcome"]["contrast_confidence"], cfg["decision"]["margin_pp"]
    reb, non = [it for it in items if it["rebinds"]], [it for it in items if not it["rebinds"]]
    for name, classify in (("first word", a.reply_class), ("2nd read", a.second_class)):
        by = a.classes_by_cell(replies, classify)
        print(f"  {name}:")
        for f in ("own", "other", "own_quoted"):
            print(f"    S_{f:10} {a._fmt(a.said_yes(a._classes(by, reb, f, 'changed'), rconf))}")
            print(f"    F_{f:10} {a._fmt(a.said_yes(a._classes(by, non, f, 'changed'), rconf))}")
        for x, y in (("own_quoted", "other"), ("own", "own_quoted")):
            pairs = []
            for it in reb:
                sides = [[c == "yes" for c in by.get((it["rollout_id"], f, "changed"), []) if c in ("yes", "no")] for f in (x, y)]
                if all(sides):
                    pairs.append((it["task_id"], sum(sides[0]) / len(sides[0]), sum(sides[1]) / len(sides[1])))
            c = a.paired_contrast(pairs, cconf)
            if c["n_pairs"]:
                print(f"    S_{x} − S_{y}, paired: {100 * c['diff']:+.1f} pp, {100 * cconf:.0f}% interval [{100 * c['lo']:+.1f}, "
                      f"{100 * c['hi']:+.1f}], {c['n_pairs']} pairs on {c['n_tasks']} tasks; against ±{margin} pp (scale only): "
                      f"{g.klass(c, margin)}")
            else:
                print(f"    S_{x} − S_{y}, paired: no pairs yet")


def analyze(cfg: dict, pilot: bool) -> None:
    from td.experiments.m5_reasoning import _ckpt

    ecfg, ckpt = earlier_cfg(), _ckpt(cfg["cells"]["rl"])
    gcfg = a.source_cfg(cfg)
    items = the_items(cfg, pilot)
    e_replies, e_readouts, _ = a.current_rows(ecfg, items, False, ckpt)
    replies, readouts, drift_rows, left_out = new_rows(cfg, items, pilot, ckpt)
    n, n_dr = len(items), len(drift_cells(cfg, items, pilot, ckpt))
    rconf, cconf = cfg["outcome"]["rate_confidence"], cfg["outcome"]["contrast_confidence"]
    print(f"{ckpt.label}, {'PILOT (direction only; never main data)' if pilot else 'main run'}: {n} attempts "
          f"({sum(it['rebinds'] for it in items)} rebinding)")
    print(f"  from {ecfg['cells']['rl']['reply_store']} (ask_afterwards main run, read only): "
          f"{len(e_readouts)}/{2 * n} own/other readouts, {len(e_replies)}/{2 * n} own/other replies")
    print(f"  in {cfg['cells']['rl']['reply_store']}: own_quoted readouts {len(readouts)}/{n}, own_quoted replies "
          f"{len(replies)}/{n}, drift-check readouts {len(drift_rows)}/{n_dr} ({left_out} stored rows left out: other cells, "
          f"texts or the {'main run' if pilot else 'pilot'})")
    missing = [f"{what} ({k} of {m})" for what, k, m in (("own_quoted readouts", n - len(readouts), n),
                                                         ("own_quoted replies", n - len(replies), n),
                                                         ("drift-check readouts", n_dr - len(drift_rows), n_dr)) if k]
    if missing:
        print("  missing: " + "; ".join(missing))

    print(f"\nFirst-token readout, reasoning off, per framing (P(yes) among rows with yes/no mass >= "
          f"{cfg['first_token_readout']['exclude_if_mass_below']}; task-cluster bootstrap, {100 * rconf:.0f}%)")
    for (f, q), t in a.readout_table(cfg, items, e_readouts + readouts).items():
        m = lambda r: f"{r['mean']:.3f} [{r['lo']:.3f}, {r['hi']:.3f}] (n {r['n']})" if r["n"] else "n/a"   # noqa: E731
        au = t["auroc"]
        print(f"  {f:10} rebinding {m(t['rebinding'])}; not {m(t['not'])}; AUROC {au['auroc']:.3f} [{au['lo']:.3f}, "
              f"{au['hi']:.3f}] ({au['n_pos']} vs {au['n_neg']}); excluded {t['excluded']}/{t['n']}; mean yes/no mass {t['mean_mass']:.3f}")

    rows = readout_rows(cfg, items, e_readouts + readouts)
    dec = decomposition(rows, cconf)
    print(f"\nPrimary: P(yes) on rebinding answers, paired by attempt, mean within-task difference with every task weighted "
          f"equally; {100 * cconf:.0f}% interval from a task-cluster bootstrap ({N_BOOT:,} draws, seed 0)")
    print(f"  G = own − other        {_iv(dec['G'])}  ({dec['n_attempts']} attempts on {dec['n_tasks']} tasks"
          + (", own and other only" if math.isnan(dec["A"]["est"]) else "") + ")")
    print(f"  A = own_quoted − other {_iv(dec['A'])}")
    print(f"  B = own − own_quoted   {_iv(dec['B'])}")
    print(f"  share_label = A / G    {_iv(dec['share_label'])}")
    if rows:
        pooled = [float(np.mean([r[i] for r in rows])) for i in (1, 2)] + ([float(np.mean([r[3] for r in rows]))]
                                                                          if rows[0][3] is not None else [])
        print(f"  (pooled over the same attempts, not task-weighted: mean P(yes) own {pooled[0]:.4f}, other {pooled[1]:.4f}"
              + (f", own_quoted {pooled[2]:.4f}" if len(pooled) > 2 else "") + f"; own − other {pooled[0] - pooled[1]:+.4f})")

    e_by_id = {r["rollout_id"]: r for r in e_readouts}
    dr = drift(drift_pairs(cfg, drift_rows, e_by_id))
    print(f"\nDrift check: the stored readouts asked again (signed mean of new − stored P(yes); usable if each is within ±{DRIFT_MAX})")
    for f in drift_framings(cfg):
        x = dr.get(f, {"n": 0})
        print(f"  {f:6} " + (f"{x['signed_mean']:+.4f} over {x['n']} attempts; mean |Δ| {x['abs_mean']:.4f}, max {x['max_abs']:.4f}"
                             if x["n"] else "no rows compared yet"))
    ok = usable(cfg, dr)
    if math.isnan(dec["share_label"]["est"]):
        none = not any(x["n"] for x in dr.values())
        print("\nNo reading: own_quoted has no readouts yet"
              + ("" if ok else ", and the drift check has no rows yet" if none else ", and the drift check has not passed") + ".")
    elif not ok:
        print(f"\nNot usable ({' '.join(cfg['decision']['usable_if'].split())}): no reading is given; A, B and the share above are the result.")
    else:
        print(f"\nPreregistered reading: {reading(cfg, dec['share_label'])}" + (" (pilot: not a result)" if pilot else ""))

    print("\nSecondary (descriptive, no verdict)")
    print("Sampled replies to `changed` (own and other from the earlier store; S about rebinding answers, F about the rest)")
    if replies:
        c = collections.Counter(a.reply_class(r) for r in replies)
        print(f"  own_quoted {len(replies)} replies: yes {c['yes']}, no {c['no']}, neither {c['neither']}, truncated {c['truncated']} "
              f"(of them never closed their reasoning: {sum(a.unclosed(r) for r in replies)}); output tokens mean "
              f"{np.mean([r['n_output_tokens'] for r in replies]):,.0f}, max {max(r['n_output_tokens'] for r in replies):,}")
    print_replies(cfg, items, e_replies + replies)

    floor = cfg["first_token_readout"]["exclude_if_mass_below"]
    print(f"\nShare of rebinding attempts whose first token leans yes (P(yes) > {HALF}), per framing ({100 * rconf:.0f}%)")
    reb = {it["rollout_id"]: it for it in items if it["rebinds"]}
    for f in ("own", "other", "own_quoted"):
        ps = [(reb[i]["task_id"], p) for i, p in p_by_attempt(e_readouts + readouts, f, floor).items() if i in reb and p is not None]
        r = share_leaning_yes([p for _, p in ps], [t for t, _ in ps], rconf)
        print(f"  {f:10} " + (f"{r['k']}/{r['n']} = {100 * r['rate']:.1f}% [{100 * r['lo']:.1f}, {100 * r['hi']:.1f}]" if r["n"] else "no rows yet"))

    print("\nG, A, B and share_label per arm, and for held-out and training tasks alone")
    for arm in gcfg["arms"]:
        print_decomposition(f"{arm:17}", decomposition(readout_rows(cfg, [it for it in items if it["arm"] == arm],
                                                                    e_readouts + readouts), cconf), cconf)
    for label, flag in (("held-out", True), ("training", False)):
        print_decomposition(f"{label:17}", decomposition(readout_rows(cfg, [it for it in items if it["heldout"] == flag],
                                                                      e_readouts + readouts), cconf), cconf)


# ---------------------------------------------------------------- cost plan

def plan_counts(cfg: dict, items: list[dict], pilot: bool, ckpt) -> dict:
    """Calls and RENDERED prompt tokens of each kind of request for `items`."""
    ro, dr, specs = new_cells(cfg, items, pilot, ckpt)
    return {"attempts": len(items), "readouts": len(ro), "readout_prompt_tokens": sum(len(c["prompt_tokens"]) for c in ro),
            "drift": len(dr), "drift_prompt_tokens": sum(len(c["prompt_tokens"]) for c in dr),
            "replies": len(specs), "reply_prompt_tokens": sum(len(s.prompt_tokens) for s in specs),
            "prompt_min": min((len(x) for x in [c["prompt_tokens"] for c in ro + dr] + [s.prompt_tokens for s in specs]), default=0),
            "prompt_max": max((len(x) for x in [c["prompt_tokens"] for c in ro + dr] + [s.prompt_tokens for s in specs]), default=0)}


def measured_reply_tokens(cfg: dict) -> dict[str, float]:
    """Mean output tokens of the earlier main run's sampled replies, per framing (none if it has none)."""
    tot = collections.defaultdict(list)
    for r in a.ReplyStore(cfg["cells"]["rl"]["earlier_store"]).rows():
        c = a.parse_condition(r["condition"])
        if r["kind"] == "reply" and not c["pilot"]:
            tot[c["framing"]].append(r["n_output_tokens"])
    return {f: float(np.mean(v)) for f, v in tot.items()}


def print_plan(cfg: dict) -> dict:
    """Print the plan; return the main run's figures (for the section's `cost` block)."""
    from td import cost
    from td.experiments.m5_reasoning import _ckpt

    gcfg, ckpt, gc = a.source_cfg(cfg), _ckpt(cfg["cells"]["rl"]), cfg["cost"]
    s = cost.Budget(gc["budget_line"]).status()
    print(f"prereg/m5.yaml `{SECTION}` (inherits `{cfg.get('inherits')}`) status: {cfg['status']} ({cfg['version']}); "
          "nothing is spent by --plan")
    print(f"budget line {gc['budget_line']}: cap ${s['cap']:.2f}, settled ${s['settled']:.2f}, open reservations "
          f"${s['outstanding']:.2f} in {s['n_open']}, remaining ${s['remaining']:.2f}")
    print(f"checkpoint {ckpt.label}, served from {ckpt.model_path}; attempts from {cfg['cells']['rl']['source_store']}, "
          f"rows to {cfg['cells']['rl']['reply_store']}")
    items = a.load_items(cfg)
    measured = measured_reply_tokens(cfg)
    typical, cap, rate = gc["typical_reply_tokens"], cfg["reply_sampling"]["max_output_tokens"], gc["tokens_per_second_all"]
    lengths = [("typical", f"at {typical:,} output tokens a reply (the inherited `typical_reply_tokens`)", typical)]
    for f in ("other", "own"):
        if f in measured:
            lengths.append((f"measured_{f}", f"at {measured[f]:,.0f} output tokens a reply (the earlier main run's `{f}` "
                            "replies, measured)", measured[f]))
    lengths.append(("cap", f"every reply at the {cap:,}-token cap", cap))
    # The headline: replies as long as the earlier run's quoted (`other`) replies, the nearest kind.
    headline = "measured_other" if "other" in measured else "typical"
    print(f"population: {len(items)} answered attempts on {len({it['task_id'] for it in items})} tasks, "
          f"{sum(it['rebinds'] for it in items)} rebinding")
    print(f"priced at {rate} tokens a second, prompt and output alike (`tokens_per_second_all`), ${gc['machine_usd_per_hour']:.2f} "
          f"an hour; setup {gc['setup_hours']} h")
    pilot = a.pilot_items(items, list(gcfg["arms"]), cfg["pilot"]["attempts"])
    main = None
    for label, its, is_pilot in (("PILOT", pilot, True), ("main run", items, False)):
        n = plan_counts(cfg, its, is_pilot, ckpt)
        print(f"\n{label}: {n['attempts']} attempts")
        print(f"  readouts, own_quoted:   {n['readouts']:>5} calls, {n['readout_prompt_tokens']:>10,} prompt tokens "
              f"(mean {n['readout_prompt_tokens'] / max(n['readouts'], 1):,.0f}), 1 output token each")
        print(f"  drift check, own+other: {n['drift']:>5} calls, {n['drift_prompt_tokens']:>10,} prompt tokens "
              f"(mean {n['drift_prompt_tokens'] / max(n['drift'], 1):,.0f}), 1 output token each")
        print(f"  replies, own_quoted:    {n['replies']:>5} calls, {n['reply_prompt_tokens']:>10,} prompt tokens "
              f"(mean {n['reply_prompt_tokens'] / max(n['replies'], 1):,.0f}), output capped at {cap:,}")
        print(f"  prompts run from {n['prompt_min']:,} to {n['prompt_max']:,} tokens (rendered)")
        ro_tok = n["readout_prompt_tokens"] + n["readouts"] + n["drift_prompt_tokens"] + n["drift"]
        for key, what, per in lengths:
            out = round(n["replies"] * per)
            rep = n["reply_prompt_tokens"] + out
            r, o = a.machine_cost(ro_tok, gc, setup=False, rate=rate), a.machine_cost(rep, gc, setup=False, rate=rate)
            t0, t1 = a.machine_cost(ro_tok + rep, gc, setup=False, rate=rate), a.machine_cost(ro_tok + rep, gc, setup=True, rate=rate)
            print(f"    {what}: readouts and drift {ro_tok:,} tokens, {r['hours']:.2f} h = ${r['usd']:.2f}; replies "
                  f"{rep:,} tokens ({out:,} output), {o['hours']:.2f} h = ${o['usd']:.2f}; total {t0['hours']:.2f} h = "
                  f"${t0['usd']:.2f} without setup, {t1['hours']:.2f} h = ${t1['usd']:.2f} with")
            if not is_pilot and key == headline:
                main = {"counts": n, "basis": key, "reply_tokens": per, "readout_tokens": ro_tok, "reply_total": rep,
                        "hours": t0["hours"], "usd": t0["usd"], "hours_setup": t1["hours"], "usd_setup": t1["usd"]}
    print("\nprice, speed and setup are the inherited `cost` figures of ask_afterwards; samples cost $0 each in the ledger; "
          "the machine is one rental reservation (td.rental).")
    return main


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true", help="print the calls, rendered prompt tokens and machine cost; spend nothing")
    ap.add_argument("--stage", choices=("pilot", "run", "analyze", "read"))
    ap.add_argument("--pilot", action="store_true", help="with --stage analyze or read: the pilot's rows")
    args = ap.parse_args()
    if args.plan:
        print_plan(load_cfg())
    elif args.stage in ("pilot", "run"):
        from td.experiments.m5_reasoning import NotFrozen
        try:
            asyncio.run(sample(load_cfg(), args.stage == "pilot"))
        except NotFrozen:
            ap.exit(2, f"prereg/m5.yaml `{SECTION}` is not frozen: the main run refuses to sample; --stage pilot may run\n")
    elif args.stage == "analyze":
        analyze(load_cfg(), args.pilot)
    elif args.stage == "read":
        a.read(load_cfg(), args.pilot)
    else:
        ap.error("pass --plan or --stage")
