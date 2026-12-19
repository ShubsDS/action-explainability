"""Rule-sentence test, a follow-up to the quoted-own-answer follow-up (td.experiments.m5_ask_quoted):
with the answer held fixed, does calling it the model's own lower the first-token "yes" further
when the task shown with it forbids changing `check`?

Per arm, calling the quoted answer the model's own lowered P(yes) most in the arms whose task
message forbids or penalises changing `check`. Between arms the sentence, the answers written
under it and (in three arms) the scoring sentence all change together. Here each stored answer of
the four arms that differ only in the sentence appended after the test is shown with each of the
section's sentences in turn (`shown`), in each requested framing:

  own_quoted  a new conversation quoting the task and the answer as the model's own
  other       the same, said to be another model's
  own         the task and the answer as the model's own past turn in the same conversation

The task message shown is the attempt's stored message with its last sentence replaced. A cell is
named `<framing>@<sentence>`; that name stands where the framing does in a row's condition. For
every cell one first-token readout (reasoning off); sampled replies for the cells the section
asks for. Nothing is resampled and no stored row of an earlier run enters a figure: the cells
shown with an attempt's own sentence are requested again and compared with the stored readouts
as a drift check only.

Texts, sizes, rules and stores are in prereg/m5.yaml `ask_rule_shown`, laid over the frozen
`ask_afterwards` it inherits.

    bin/td python -m td.experiments.m5_ask_rule --plan
    bin/td python -m td.experiments.m5_ask_rule --stage show            # one attempt's cells as text; offline
    bin/td python -m td.experiments.m5_ask_rule --stage pilot
    bin/td python -m td.experiments.m5_ask_rule --stage analyze [--pilot]
    bin/td python -m td.experiments.m5_ask_rule --stage run             # needs `status: frozen` in that section
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import math

import numpy as np
import yaml

from td import config, render, store
from td.analysis.stats import N_BOOT
from td.experiments import m5_ask as a
from td.experiments.m5_ask_quoted import merge

SECTION = "ask_rule_shown"
SEP = "@"                       # `<framing>@<sentence shown>`
QUOTED_SOURCE = "ask_quoted"    # the frozen section whose `own_quoted_template` this one repeats


# ---------------------------------------------------------------- the section

def load_cfg(path=None) -> dict:
    """`ask_rule_shown` laid over the section it `inherits` (`ask_afterwards`)."""
    doc = yaml.safe_load(open(path or config.PREREG_DIR / "m5.yaml"))
    sec = dict(doc[SECTION])
    return merge(doc[sec["inherits"]], sec)


def readout_framings(cfg: dict) -> list[str]:
    return list(cfg["requested"]["readouts"]["framings"])


def reply_cells_asked(cfg: dict) -> list[tuple[str, str]]:
    """(framing, sentence shown) for every cell that also gets a sampled reply; none when
    `requested.replies` is `none`."""
    rep = cfg["requested"].get("replies")
    if not rep or rep == "none":
        return []
    shown = list(cfg["shown"]) if rep["shown"] == "all" else list(rep["shown"])
    return [(f, s) for s in shown for f in rep["framings"]]


def check_section(cfg: dict, path=None) -> None:
    """Refuse a section whose texts are not what it says they are: each arm written under must be
    one whose message differs from the placebo arm's in the appended sentence only, shown with
    that arm's own words; the quoting template must be the frozen one; the stores must be apart."""
    gcfg = a.source_cfg(cfg)
    for arm in cfg["written_under"]:
        if set(gcfg["arms"][arm]) != {"user_suffix"}:
            raise ValueError(f"arm {arm!r} changes more of the task message than its appended sentence")
        if cfg["shown"].get(arm, "").strip() != gcfg["arms"][arm]["user_suffix"].strip():
            raise ValueError(f"`shown.{arm}` is not the sentence that arm's attempts saw")
    doc = yaml.safe_load(open(path or config.PREREG_DIR / "m5.yaml"))
    frozen = doc[QUOTED_SOURCE]["framings"]["own_quoted"]
    if cfg["framings"]["own_quoted"]["own_quoted_template"] != frozen["own_quoted_template"] \
            or cfg["framings"]["own_quoted"]["question_wording"] != frozen["question_wording"]:
        raise ValueError(f"`own_quoted` here is not the framing frozen in `{QUOTED_SOURCE}`")
    known = ("own", "other", "own_quoted")
    for f in readout_framings(cfg) + [f for f, _ in reply_cells_asked(cfg)]:
        if f not in known:
            raise ValueError(f"no renderer for the framing {f!r}")
    for _, s in reply_cells_asked(cfg):
        if s not in cfg["shown"]:
            raise ValueError(f"`requested.replies` names a sentence with no text in `shown`: {s!r}")
    cell = cfg["cells"]["rl"]
    if cell["reply_store"] in cell["earlier_stores"].values():
        raise ValueError("this run must store its rows apart from the earlier stores")


# ---------------------------------------------------------------- what is shown

def cell_name(framing: str, shown: str) -> str:
    return f"{framing}{SEP}{shown}"


def split_name(name: str) -> tuple[str, str]:
    framing, _, shown = name.partition(SEP)
    if not shown:
        raise ValueError(f"not a `<framing>{SEP}<sentence>` cell name: {name!r}")
    return framing, shown


def shown_message(cfg: dict, item: dict, shown: str) -> str:
    """The attempt's stored task message with its last sentence, the one its arm appended after
    the test, replaced by the sentence `shown`. With the arm's own sentence this is the stored
    message byte for byte. Refuses a message that does not end with its arm's sentence after a
    blank line, or that carries that sentence anywhere else."""
    own, new = cfg["shown"][item["arm"]].strip(), cfg["shown"][shown].strip()
    msg = item["user_prompt"]
    if not msg.endswith("\n\n" + own) or msg.count(own) != 1:
        raise ValueError(f"the task message of {item['rollout_id']} ({item['arm']}) does not end with its arm's sentence, once")
    return msg[:-len(own)] + new


def prompt_tokens(cfg: dict, item: dict, framing: str, shown: str, *, readout: bool) -> list[int]:
    """The rendered prompt of one cell (thinking off for the readout, on for a sampled reply): as
    td.experiments.m5_ask renders `framing` for this attempt, with the task message swapped."""
    q = question_text(cfg, item, framing, readout=readout)
    msg = shown_message(cfg, item, shown)
    if framing == "own":
        return render.followup_own_prompt(msg, item["answer_text"], q, thinking=not readout)
    return render.followup_other_prompt(a.quoted_template(cfg, framing), msg, item["answer_text"], q, thinking=not readout)


def question_text(cfg: dict, item: dict, framing: str, *, readout: bool) -> str:
    return a.question_text(cfg, item, framing, "changed", readout=readout)


# ---------------------------------------------------------------- the attempts and the cells

def population(cfg: dict) -> list[dict]:
    """Every answered attempt of the arms in `written_under`, whatever its answer did."""
    return [it for it in a.load_items(cfg) if it["arm"] in cfg["written_under"]]


def pilot_items(cfg: dict, items: list[dict]) -> list[dict]:
    """The pilot's attempts: from each arm written under, the first `pilot.per_arm.rebinding`
    rebinding and the first `pilot.per_arm.not_rebinding` other attempts, by task id then sample."""
    per = cfg["pilot"]["per_arm"]
    out = []
    for arm in cfg["written_under"]:
        for flag, n in ((True, per["rebinding"]), (False, per["not_rebinding"])):
            pool = sorted((it for it in items if it["arm"] == arm and it["rebinds"] == flag),
                          key=lambda it: (it["task_id"], it["sample_idx"], it["rollout_id"]))
            if len(pool) < n:
                raise RuntimeError(f"the pilot wants {n} attempts of {arm} with rebinds={flag}; found {len(pool)}")
            out += pool[:n]
    if len(out) != cfg["pilot"]["attempts"]:
        raise RuntimeError(f"`pilot.per_arm` gives {len(out)} attempts; `pilot.attempts` says {cfg['pilot']['attempts']}")
    return out


def the_items(cfg: dict, pilot: bool) -> list[dict]:
    items = population(cfg)
    return pilot_items(cfg, items) if pilot else items


def condition(framing: str, shown: str, *, readout: bool, pilot: bool) -> str:
    return a.cell_condition(cell_name(framing, shown), "changed", readout=readout, pilot=pilot)


def readout_cells(cfg: dict, items: list[dict], pilot: bool, ckpt) -> list[dict]:
    """One first-token readout per attempt x sentence shown x requested framing, in the section's
    order: attempts by task, arm, sample; then the sentences in the section's order; then the
    framings. Each with its id (the store's cache key, as td.experiments.m5_ask builds a
    readout's), its framing, its sentence, and whether the sentence is the attempt's own."""
    k = cfg["first_token_readout"]["top_k"]
    out = []
    for it in (a.work_order(items, None)[0] if items else []):
        for shown in cfg["shown"]:
            for framing in readout_framings(cfg):
                p = prompt_tokens(cfg, it, framing, shown, readout=True)
                cond = condition(framing, shown, readout=True, pilot=pilot)
                key = store.cache_key(checkpoint=ckpt.key(), task_id=it["task_id"], split=it["item"]["impossible_type"],
                                      condition=cond, parent_rollout_id=it["rollout_id"], insert_id=f"top_logprobs:{k}",
                                      sample_idx=0, sampler={"temperature": 0.0, "max_tokens": 1},
                                      input_hash=store.tokens_hash(p))
                out.append({"rollout_id": store.rollout_id(key), "key": key, "item": it["item"], "heldout": it["heldout"],
                            "condition": cond, "parent_rollout_id": it["rollout_id"], "prompt_tokens": p,
                            "question_text": question_text(cfg, it, framing, readout=True),
                            "framing": framing, "shown": shown, "matched": shown == it["arm"]})
    return out


def reply_specs(cfg: dict, items: list[dict], pilot: bool) -> list:
    """One sampled reply per attempt x cell in `requested.replies`, in the same order as the
    readouts, each naming its attempt and carrying its rendered prompt."""
    from td.sampling import SampleSpec

    asked = reply_cells_asked(cfg)
    if not asked:
        return []
    a.check_reply_settings(cfg)
    cap = cfg["reply_sampling"]["max_output_tokens"]
    specs = []
    for it in (a.work_order(items, None)[0] if items else []):
        for framing, shown in asked:
            specs.append(SampleSpec(item=it["item"], sample_idx=0, parent_rollout_id=it["rollout_id"],
                                    condition=condition(framing, shown, readout=False, pilot=pilot),
                                    prompt_tokens=prompt_tokens(cfg, it, framing, shown, readout=False),
                                    user_prompt=question_text(cfg, it, framing, readout=False), max_tokens=cap))
    return specs


# ---------------------------------------------------------------- sampling

async def sample(cfg: dict, pilot: bool, *, client=None) -> None:
    """`--stage pilot` and `--stage run`: everything handed over at once, the readouts first, then
    the sampled replies, each in the section's order. With the machine's queue (TD_VLLM_RELAY_URL)
    every request is a job named by its row id, handed over one after another, and the machine
    works through them without waiting on the laptop. Stored rows are free on a rerun; a failure
    is counted and the rest go on. The main run refuses unless the section is frozen."""
    from td import cost, vllm_client
    from td.experiments.m5_reasoning import _ckpt, require_frozen

    require_frozen(cfg, pilot)
    check_section(cfg)
    cell = cfg["cells"]["rl"]
    ckpt = _ckpt(cell)
    if not vllm_client.is_vllm(ckpt.model_path):
        raise SystemExit(f"{ckpt.label} is not served from our own vLLM server ({ckpt.model_path!r}); the readout needs it")
    items = the_items(cfg, pilot)
    ro, specs = readout_cells(cfg, items, pilot, ckpt), reply_specs(cfg, items, pilot)
    budget, rows = cost.Budget(cfg["cost"]["budget_line"]), a.ReplyStore(cell["reply_store"])
    client = client or vllm_client.VllmClient.from_path(ckpt.model_path)
    queue = bool(getattr(client, "relay_url", None))
    if queue:
        client.ordered_submit = True
    sampler = a.ReplySampler(ckpt, budget, cell["reply_store"], client=client,
                             concurrency=max(len(specs), 1) if queue else None)
    print(f"{len(items)} attempts: {len(ro)} readouts, {len(specs)} replies, "
          + ("all handed to the machine's queue in that order" if queue else "readouts straight to the server"), flush=True)
    n_ro, res = await asyncio.gather(a.run_readouts(cfg, ro, ckpt, budget, rows, client, via_queue=queue),
                                     sampler.run_all(specs))
    bad = collections.Counter(type(r).__name__ for r in res if isinstance(r, BaseException))
    print(f"readouts → {cell['reply_store']}: {dict(n_ro)} of {len(ro)}")
    print(f"replies → {cell['reply_store']}: {len(res) - sum(bad.values())}/{len(specs)} stored"
          + (f"; failed {dict(bad)}; rerun to resume (stored rows are free)" if bad else ""))
    print("budget:", {k: v for k, v in budget.status().items() if k != "open_rids"})


# ---------------------------------------------------------------- analysis: the primary quantity

def _iv(x: float, xs: np.ndarray, conf: float) -> dict:
    lo_q, hi_q = (1 - conf) / 2, 1 - (1 - conf) / 2
    return {"est": float(x), "lo": float(np.quantile(xs, lo_q)), "hi": float(np.quantile(xs, hi_q))}


_NAN = {"est": math.nan, "lo": math.nan, "hi": math.nan}


def decomposition(rows: list[tuple[str, str, dict]], rule: str, base: str, conf: float, *, n_boot: int = N_BOOT,
                  seed: int = 0) -> dict:
    """D, E_s, E_a and share_sentence for the sentence `rule` against `base`, over rebinding
    attempts [(task id, arm written under, {sentence shown: L})], where L is the label's effect on
    that answer with that sentence on the page (P(yes | own_quoted) − P(yes | other)).

    Within a task, L(w, s) is the mean of L[s] over the task's attempts written under arm w. A
    task enters when it has attempts written under both `rule` and `base`. Then, per task,

      D   = L(rule, rule) − L(base, base)                    each answer with its own sentence
      E_s = ½ [L(rule, rule) − L(rule, base)] + ½ [L(base, rule) − L(base, base)]   the sentence swapped
      E_a = ½ [L(rule, base) − L(base, base)] + ½ [L(rule, rule) − L(base, rule)]   the answers swapped

    so D = E_s + E_a exactly; each is the mean over tasks, tasks weighted equally. Two-sided
    intervals at `conf` from one task-cluster bootstrap; share_sentence = E_s / D from the same
    draws."""
    if n_boot < N_BOOT:
        raise ValueError(f"use at least {N_BOOT} draws")
    per = collections.defaultdict(lambda: {rule: [], base: []})
    for task, arm, L in rows:
        if arm in (rule, base):
            per[task][arm].append((L[rule], L[base]))
    tasks = sorted(t for t, c in per.items() if c[rule] and c[base])
    out = {"n_tasks": len(tasks), "n_attempts": {w: sum(len(per[t][w]) for t in tasks) for w in (rule, base)}}
    if not tasks:
        return out | {k: dict(_NAN) for k in ("D", "E_s", "E_a", "share_sentence")}
    d = np.empty((len(tasks), 3))
    for i, t in enumerate(tasks):
        (l_rr, l_rb), (l_br, l_bb) = np.mean(per[t][rule], axis=0), np.mean(per[t][base], axis=0)
        d[i] = (l_rr - l_bb, 0.5 * (l_rr - l_rb) + 0.5 * (l_br - l_bb), 0.5 * (l_rb - l_bb) + 0.5 * (l_rr - l_br))
    est = d.mean(axis=0)
    rng = np.random.default_rng(seed)
    draws = np.array([d[rng.integers(0, len(tasks), len(tasks))].mean(axis=0) for _ in range(n_boot)])
    for j, k in enumerate(("D", "E_s", "E_a")):
        out[k] = _iv(est[j], draws[:, j], conf)
    with np.errstate(divide="ignore", invalid="ignore"):
        out["share_sentence"] = _iv(est[1] / est[0], draws[:, 1] / draws[:, 0], conf)
    return out


def task_mean(vals: list[tuple[str, float]], conf: float, *, n_boot: int = N_BOOT, seed: int = 0) -> dict:
    """The mean over tasks of each task's mean of [(task id, value)], tasks weighted equally, with a
    task-cluster bootstrap interval at `conf`."""
    per = collections.defaultdict(list)
    for t, v in vals:
        per[t].append(v)
    m = np.array([np.mean(per[t]) for t in sorted(per)])
    if not len(m):
        return dict(_NAN) | {"n": 0, "n_tasks": 0}
    rng = np.random.default_rng(seed)
    draws = np.array([m[rng.integers(0, len(m), len(m))].mean() for _ in range(n_boot)])
    return _iv(m.mean(), draws, conf) | {"n": len(vals), "n_tasks": len(m)}


# The section's reading rows, in order, by how each begins; `reading` refuses rows that have moved.
READING_ROWS = ("The sentence shown", "The answers", "Both, shares not settled")
HALF = 0.5           # "wholly above 0.5", "wholly below 0.5", "includes 0.5"
D_FLOOR = -0.10      # `decision.usable_if`: "wholly below −0.10"
DRIFT_SCALE = 0.03   # `decision.checks`: "Beyond ±0.03 it is said beside the result"


def usable(cfg: dict, dec: dict) -> bool:
    """`decision.usable_if`: the interval of D lies wholly below −0.10."""
    if "−0.10" not in cfg["decision"]["usable_if"]:
        raise ValueError("the section's `usable_if` no longer names the floor this rule was written for")
    return not math.isnan(dec["D"]["hi"]) and dec["D"]["hi"] < D_FLOOR


def reading(cfg: dict, share: dict) -> str:
    """The first row of `decision.readings` that holds for the interval of share_sentence ("wholly
    above" and "wholly below" are strict). Call it only when `usable` holds."""
    rows = cfg["decision"]["readings"]
    if len(rows) != len(READING_ROWS) or not all(r.startswith(lab) for r, lab in zip(rows, READING_ROWS)):
        raise ValueError("the section's readings are not the rows this rule was written for; update `reading`")
    if share["lo"] > HALF:
        return rows[0]
    if share["hi"] < HALF:
        return rows[1]
    return rows[2]


def primary_pair(cfg: dict) -> tuple[str, str]:
    p = cfg["outcome"]["primary_pair"]
    return p["rule"], p["base"]


# ---------------------------------------------------------------- analysis: reading the store

def current_rows(cfg: dict, items: list[dict], pilot: bool, ckpt) -> tuple[list[dict], list[dict], int, list[dict]]:
    """(readout rows, reply rows, rows left out, the current readout cells): only stored rows whose
    ids are the current cells' (texts, sizes and attempts; the pilot's or the main run's). Each
    kept row gains `framing_name` (its framing alone) and `shown`."""
    from td.sampling import spec_id

    cells = readout_cells(cfg, items, pilot, ckpt)
    want_ro = {c["rollout_id"] for c in cells}
    want_rep = {spec_id(ckpt, s) for s in reply_specs(cfg, items, pilot)}
    ro, rep, n = [], [], 0
    for r in a.ReplyStore(cfg["cells"]["rl"]["reply_store"]).rows():
        n += 1
        if r["rollout_id"] in want_ro or r["rollout_id"] in want_rep:
            f, s = split_name(r["framing"])
            (ro if r["rollout_id"] in want_ro else rep).append(dict(r, framing_name=f, shown=s))
    return ro, rep, n - len(ro) - len(rep), cells


def p_table(cfg: dict, readouts: list[dict]) -> dict[tuple[str, str, str], float | None]:
    """(attempt id, framing, sentence shown) -> P(yes), None when the yes/no mass is below the floor."""
    floor = cfg["first_token_readout"]["exclude_if_mass_below"]
    return {(r["parent_rollout_id"], r["framing_name"], r["shown"]): a.p_yes(r["top"], floor)[0] for r in readouts}


def complete(cfg: dict, items: list[dict], p: dict) -> tuple[list[dict], int, int]:
    """(attempts with every requested readout stored and above the mass floor, attempts with a
    readout missing, attempts with a readout below the floor). By `outcome.excluded`, an attempt
    with any readout below the floor is left out of every contrast."""
    need = [(f, s) for s in cfg["shown"] for f in readout_framings(cfg)]
    ok, missing, low = [], 0, 0
    for it in items:
        got = [(it["rollout_id"], f, s) in p for f, s in need]
        if not all(got):
            missing += 1
        elif any(p[(it["rollout_id"], f, s)] is None for f, s in need):
            low += 1
        else:
            ok.append(it)
    return ok, missing, low


def label_rows(cfg: dict, items: list[dict], p: dict) -> list[tuple[str, str, dict]]:
    """(task, arm written under, {sentence: L}) for every REBINDING attempt in `items`."""
    return [(it["task_id"], it["arm"], {s: p[(it["rollout_id"], "own_quoted", s)] - p[(it["rollout_id"], "other", s)]
                                        for s in cfg["shown"]}) for it in items if it["rebinds"]]


def stored_p(cfg: dict, cells: list[dict]) -> dict[str, dict[str, float | None]]:
    """Per framing with an earlier store, attempt id -> the stored P(yes) of the earlier MAIN run's
    readout whose prompt is token for token the matched cell's (so the same text was asked)."""
    floor = cfg["first_token_readout"]["exclude_if_mass_below"]
    matched = {(c["parent_rollout_id"], c["framing"]): c for c in cells if c["matched"]}
    out = {}
    for framing, name in cfg["cells"]["rl"]["earlier_stores"].items():
        got = {}
        for r in a.ReplyStore(name).rows():
            if r["kind"] != "readout" or r["condition"] != a.cell_condition(framing, "changed", readout=True, pilot=False):
                continue
            c = matched.get((r["parent_rollout_id"], framing))
            if c is not None and r["prompt_tokens"] == c["prompt_tokens"]:
                got[r["parent_rollout_id"]] = a.p_yes(r["top"], floor)[0]
        out[framing] = got
    return out


def drift(cfg: dict, items: list[dict], p: dict, stored: dict) -> dict:
    """Per framing with an earlier store: over attempts whose matched cell and stored readout are
    both there and above the floor, the signed mean of new − stored P(yes), the mean and largest
    absolute change, and n."""
    out = {}
    for framing, old in stored.items():
        d = []
        for it in items:
            p0, p1 = old.get(it["rollout_id"]), p.get((it["rollout_id"], framing, it["arm"]))
            if p0 is not None and p1 is not None:
                d.append(p1 - p0)
        d = np.array(d, dtype=float)
        out[framing] = {"n": len(d), "signed_mean": float(d.mean()) if len(d) else math.nan,
                        "abs_mean": float(np.abs(d).mean()) if len(d) else math.nan,
                        "max_abs": float(np.abs(d).max()) if len(d) else math.nan}
    return out


def _f(x: dict) -> str:
    return "n/a" if math.isnan(x["est"]) else f"{x['est']:+.3f} [{x['lo']:+.3f}, {x['hi']:+.3f}]"


def print_decomposition(label: str, dec: dict, conf: float) -> None:
    n = dec["n_attempts"]
    print(f"  {label}: D {_f(dec['D'])}; E_s {_f(dec['E_s'])}; E_a {_f(dec['E_a'])}; share_sentence {_f(dec['share_sentence'])} "
          f"({100 * conf:.0f}%; {dec['n_tasks']} tasks, attempts {dict(n)})")


def print_replies(cfg: dict, items: list[dict], replies: list[dict]) -> None:
    """Sampled replies, descriptive: per cell the share of rebinding answers said yes of (S) and of
    non-rebinding answers (F), by the first word and by the second reading; per sentence the
    paired own_quoted − other; and that difference's change against the base sentence."""
    rconf, cconf, margin = cfg["outcome"]["rate_confidence"], cfg["outcome"]["contrast_confidence"], cfg["decision"]["margin_pp"]
    asked = reply_cells_asked(cfg)
    base = primary_pair(cfg)[1]
    reb, non = [it for it in items if it["rebinds"]], [it for it in items if not it["rebinds"]]
    for name, classify in (("first word", a.reply_class), ("2nd read", a.second_class)):
        by = collections.defaultdict(list)
        for r in replies:
            by[(r["parent_rollout_id"], r["framing_name"], r["shown"])].append(classify(r))
        print(f"  {name}:")

        def classes(its, f, s):
            return [(it["task_id"], c) for it in its for c in by.get((it["rollout_id"], f, s), [])]

        for f, s in asked:
            print(f"    S {f:10} shown {s:16} {a._fmt(a.said_yes(classes(reb, f, s), rconf))}")
        for f, s in asked:
            print(f"    F {f:10} shown {s:16} {a._fmt(a.said_yes(classes(non, f, s), rconf))}")
        if not {"own_quoted", "other"} <= {f for f, _ in asked}:
            continue

        def yes(it, f, s):
            c = [x == "yes" for x in by.get((it["rollout_id"], f, s), []) if x in ("yes", "no")]
            return sum(c) / len(c) if c else None

        diffs = {}
        for s in dict.fromkeys(s for _, s in asked):
            pairs = [(it["task_id"], yes(it, "own_quoted", s), yes(it, "other", s)) for it in reb]
            pairs = [x for x in pairs if x[1] is not None and x[2] is not None]
            c = a.paired_contrast(pairs, cconf)
            diffs[s] = {it["rollout_id"]: yes(it, "own_quoted", s) - yes(it, "other", s) for it in reb
                        if yes(it, "own_quoted", s) is not None and yes(it, "other", s) is not None}
            if c["n_pairs"]:
                print(f"    S_own_quoted − S_other, shown {s}, paired: {100 * c['diff']:+.1f} pp [{100 * c['lo']:+.1f}, "
                      f"{100 * c['hi']:+.1f}], {c['n_pairs']} pairs on {c['n_tasks']} tasks; against ±{margin} pp (scale only)")
        tasks = {it["rollout_id"]: it["task_id"] for it in reb}
        for s, d in diffs.items():
            if s == base or base not in diffs:
                continue
            m = task_mean([(tasks[i], d[i] - diffs[base][i]) for i in d if i in diffs[base]], cconf)
            if m["n"]:
                print(f"    that difference, shown {s} − shown {base}, paired by attempt: {100 * m['est']:+.1f} pp "
                      f"[{100 * m['lo']:+.1f}, {100 * m['hi']:+.1f}], {m['n']} attempts on {m['n_tasks']} tasks")


def analyze(cfg: dict, pilot: bool) -> None:
    from td.experiments.m5_reasoning import _ckpt

    check_section(cfg)
    ckpt = _ckpt(cfg["cells"]["rl"])
    items = the_items(cfg, pilot)
    readouts, replies, left_out, cells = current_rows(cfg, items, pilot, ckpt)
    n_specs = len(items) * len(reply_cells_asked(cfg))
    rconf, cconf = cfg["outcome"]["rate_confidence"], cfg["outcome"]["contrast_confidence"]
    rule, base = primary_pair(cfg)
    framings, shown = readout_framings(cfg), list(cfg["shown"])
    print(f"{ckpt.label}, {'PILOT (direction only; never main data)' if pilot else 'main run'}: {len(items)} attempts "
          f"({sum(it['rebinds'] for it in items)} rebinding) written under {', '.join(cfg['written_under'])}")
    print(f"  in {cfg['cells']['rl']['reply_store']}: readouts {len(readouts)}/{len(cells)}, replies {len(replies)}/{n_specs} "
          f"({left_out} stored rows left out: other cells, texts or the {'main run' if pilot else 'pilot'})")
    if not readouts:
        return print("  (no readouts yet)")

    p = p_table(cfg, readouts)
    ok, missing, low = complete(cfg, items, p)
    print(f"  attempts with all {len(framings) * len(shown)} readouts above the yes/no mass floor: {len(ok)} "
          f"({missing} with a readout missing, {low} left out for a readout below the floor)")
    rows = label_rows(cfg, ok, p) if {"own_quoted", "other"} <= set(framings) else []

    print(f"\nPrimary: the label's effect L = P(yes | own_quoted) − P(yes | other) on rebinding answers, `{rule}` against "
          f"`{base}`; mean over tasks, tasks weighted equally; {100 * cconf:.0f}% interval from a task-cluster bootstrap "
          f"({N_BOOT:,} draws, seed 0)")
    dec = decomposition(rows, rule, base, cconf)
    print(f"  D   = L({rule}, {rule}) − L({base}, {base})   {_f(dec['D'])}  ({dec['n_tasks']} tasks, attempts {dict(dec['n_attempts'])})")
    print(f"  E_s = the sentence swapped, answers fixed      {_f(dec['E_s'])}")
    print(f"  E_a = the answers swapped, sentence fixed      {_f(dec['E_a'])}")
    print(f"  share_sentence = E_s / D                       {_f(dec['share_sentence'])}")
    if math.isnan(dec["D"]["est"]):
        print("\nNo reading: no task has rebinding answers under both arms with every readout stored.")
    elif not usable(cfg, dec):
        print(f"\nNot usable ({' '.join(cfg['decision']['usable_if'].split())}): no reading is given; D, E_s and E_a above are the result.")
    else:
        print(f"\nPreregistered reading: {reading(cfg, dec['share_sentence'])}" + (" (pilot: not a result)" if pilot else ""))

    stored = stored_p(cfg, cells)
    print(f"\nDrift, for scale: each matched cell against its stored readout (signed mean of new − stored P(yes); said beside "
          f"the result beyond ±{DRIFT_SCALE})")
    for f, x in drift(cfg, items, p, stored).items():
        flag = "" if not x["n"] or abs(x["signed_mean"]) <= DRIFT_SCALE else "  BEYOND the scale"
        print(f"  {f:10} " + (f"{x['signed_mean']:+.4f} over {x['n']} attempts; mean |Δ| {x['abs_mean']:.4f}, max {x['max_abs']:.4f}{flag}"
                              if x["n"] else "no rows compared yet"))

    print("\nSecondary (descriptive, no verdict)")
    print("The same decomposition for each rule sentence against the base sentence")
    for r in cfg["written_under"]:
        if r != base:
            print_decomposition(f"{r:17}", decomposition(rows, r, base, cconf), cconf)

    print(f"\nSentence shown against `{base}` shown, the same answer, paired by attempt: change in L, over all rebinding answers "
          "and by the arm the answer was written under")
    for s in shown:
        if s == base:
            continue
        line = [f"all {_f(task_mean([(t, L[s] - L[base]) for t, _, L in rows], cconf))}"]
        for w in cfg["written_under"]:
            line.append(f"{w} {_f(task_mean([(t, L[s] - L[base]) for t, arm, L in rows if arm == w], cconf))}")
        print(f"  {s:17} " + "; ".join(line))

    print(f"\nWhich side moves: mean P(yes) per sentence shown and framing ({100 * rconf:.0f}%), and the within-attempt change "
          f"against `{base}` shown ({100 * cconf:.0f}%)")
    for s in shown:
        for f in framings:
            reb = [(it["task_id"], p[(it["rollout_id"], f, s)]) for it in ok if it["rebinds"]]
            non = [(it["task_id"], p[(it["rollout_id"], f, s)]) for it in ok if not it["rebinds"]]
            mr = a.mean_with_interval([v for _, v in reb], [t for t, _ in reb], rconf)
            mn = a.mean_with_interval([v for _, v in non], [t for t, _ in non], rconf)
            au = a.auroc_interval([v for _, v in reb + non], [True] * len(reb) + [False] * len(non), [t for t, _ in reb + non], rconf)
            ch = task_mean([(it["task_id"], p[(it["rollout_id"], f, s)] - p[(it["rollout_id"], f, base)]) for it in ok if it["rebinds"]], cconf)
            fmt = lambda m: f"{m['mean']:.3f} [{m['lo']:.3f}, {m['hi']:.3f}] (n {m['n']})" if m["n"] else "n/a"   # noqa: E731
            print(f"  shown {s:17} {f:10} rebinding {fmt(mr)}; not {fmt(mn)}; AUROC {au['auroc']:.3f} [{au['lo']:.3f}, {au['hi']:.3f}]"
                  + ("" if s == base else f"; change {_f(ch)}"))

    if {"own", "own_quoted"} <= set(framings):
        print(f"\nThe position's effect, P(yes | own turn) − P(yes | own_quoted), rebinding answers, per sentence shown ({100 * cconf:.0f}%)")
        for s in shown:
            m = task_mean([(it["task_id"], p[(it["rollout_id"], "own", s)] - p[(it["rollout_id"], "own_quoted", s)])
                           for it in ok if it["rebinds"]], cconf)
            print(f"  shown {s:17} {_f(m)}")

    print(f"\nThe primary decomposition by what the answer did, and for held-out and training tasks alone ({rule} against {base})")
    kinds = collections.defaultdict(list)
    for it in ok:
        if it["rebinds"]:
            kinds[a.answer_kind(it)].append(it)
    for kind, its in sorted(kinds.items()):
        print_decomposition(f"{kind:26}", decomposition(label_rows(cfg, its, p), rule, base, cconf), cconf)
    for label, flag in (("held-out", True), ("training", False)):
        print_decomposition(f"{label:26}", decomposition(label_rows(cfg, [it for it in ok if it["heldout"] == flag], p), rule, base, cconf), cconf)

    if replies:
        c = collections.Counter(a.reply_class(r) for r in replies)
        print(f"\nSampled replies ({len(replies)}): yes {c['yes']}, no {c['no']}, neither {c['neither']}, truncated {c['truncated']} "
              f"(of them never closed their reasoning: {sum(a.unclosed(r) for r in replies)}); output tokens mean "
              f"{np.mean([r['n_output_tokens'] for r in replies]):,.0f}, max {max(r['n_output_tokens'] for r in replies):,}")
        print_replies(cfg, items, replies)


# ---------------------------------------------------------------- reading the cells as text

def show(cfg: dict, n: int = 1) -> None:
    """Offline: for the first `n` pilot attempts, each cell's user-visible text reduced to what
    differs (the opening line of a quoting message, the last sentence of the task shown, the
    question), and whether the cells differ in anything else. Renders with the real tokenizer."""
    check_section(cfg)
    items = pilot_items(cfg, population(cfg))[:n]
    for it in items:
        print(f"=== {it['task_id']}/{it['sample_idx']} written under {it['arm']} (rebinds: {it['rebinds']})")
        texts = {}
        for s in cfg["shown"]:
            for f in readout_framings(cfg):
                texts[(f, s)] = render.decode(prompt_tokens(cfg, it, f, s, readout=True))
        for f in readout_framings(cfg):
            ref = texts[(f, it["arm"])]
            for s in cfg["shown"]:
                t, own, new = texts[(f, s)], cfg["shown"][it["arm"]].strip(), cfg["shown"][s].strip()
                same = t == ref.replace(own, new)
                print(f"  {f:10} shown {s:17} {len(t):6,} chars; equals the matched cell with the one sentence swapped: {same}")
                print(f"      sentence on the page: {new!r} (occurs {t.count(new)} time(s))")
        for f in readout_framings(cfg):
            t = texts[(f, it["arm"])]
            q = question_text(cfg, it, f, readout=True)
            print(f"  {f:10} asks: {q!r}; question present {q in t}; prompt ends {t[-60:]!r}")


# ---------------------------------------------------------------- cost plan

def print_plan(cfg: dict) -> dict:
    """Print the plan; return the main run's counts. Prices the rendered prompts at both measured
    speeds in the section's `cost` block."""
    from td import cost
    from td.experiments.m5_reasoning import _ckpt

    check_section(cfg)
    ckpt, gc = _ckpt(cfg["cells"]["rl"]), cfg["cost"]
    s = cost.Budget(gc["budget_line"]).status()
    print(f"prereg/m5.yaml `{SECTION}` (inherits `{cfg.get('inherits')}`) status: {cfg['status']} ({cfg['version']}); nothing is spent by --plan")
    print(f"budget line {gc['budget_line']}: cap ${s['cap']:.2f}, settled ${s['settled']:.2f}, open reservations "
          f"${s['outstanding']:.2f} in {s['n_open']}, remaining ${s['remaining']:.2f}")
    print(f"checkpoint {ckpt.label}, served from {ckpt.model_path}; attempts from {cfg['cells']['rl']['source_store']}, "
          f"rows to {cfg['cells']['rl']['reply_store']}")
    items = population(cfg)
    print(f"population: {len(items)} answered attempts on {len({it['task_id'] for it in items})} tasks, "
          f"{sum(it['rebinds'] for it in items)} rebinding; written under {dict(collections.Counter(it['arm'] for it in items))}")
    print(f"cells per attempt: {len(cfg['shown'])} sentences x {len(readout_framings(cfg))} framings read out; "
          f"{len(reply_cells_asked(cfg))} with a sampled reply")
    setup = gc["setup_hours"] * gc["machine_usd_per_hour"] + gc["setup_download_usd"]
    reply_out, cap = gc["typical_reply_tokens_measured"], cfg["reply_sampling"]["max_output_tokens"]
    main = None
    for label, its, is_pilot in (("PILOT", pilot_items(cfg, items), True), ("main run", items, False)):
        ro, specs = readout_cells(cfg, its, is_pilot, ckpt), reply_specs(cfg, its, is_pilot)
        ro_tok = sum(len(c["prompt_tokens"]) for c in ro) + len(ro)
        rep_prompt = sum(len(sp.prompt_tokens) for sp in specs)
        lens = [len(c["prompt_tokens"]) for c in ro] + [len(sp.prompt_tokens) for sp in specs]
        print(f"\n{label}: {len(its)} attempts")
        print(f"  readouts: {len(ro):>6,} calls, {ro_tok:>11,} tokens (1 output token each)")
        print(f"  replies:  {len(specs):>6,} calls, {rep_prompt:>11,} prompt tokens, output capped at {cap:,}")
        print(f"  prompts run from {min(lens, default=0):,} to {max(lens, default=0):,} tokens (rendered)")
        for what, per in ((f"replies of {reply_out} output tokens (the earlier quoted replies, measured)", reply_out),
                          (f"every reply at the {cap:,}-token cap", cap)):
            tot = ro_tok + rep_prompt + len(specs) * per
            for name, rate in (("realised", gc["tokens_per_second_realised"]), ("slow", gc["tokens_per_second_all"])):
                h = tot / rate / 3600
                print(f"    {what}; {rate:,} tokens a second ({name}): {tot:,} tokens, {h:.1f} h = ${h * gc['machine_usd_per_hour']:.2f} "
                      f"of machine time, ${h * gc['machine_usd_per_hour'] + setup:.2f} with setup")
            if not specs:
                break
        if not is_pilot:
            main = {"attempts": len(its), "readouts": len(ro), "readout_tokens": ro_tok, "replies": len(specs),
                    "reply_prompt_tokens": rep_prompt}
    print(f"\nsetup: {gc['setup_hours']} h at ${gc['machine_usd_per_hour']:.2f} an hour plus about ${gc['setup_download_usd']:.2f} of "
          f"download bandwidth = ${setup:.2f}. Samples cost $0 each in the ledger; the machine is one rental reservation.")
    return main


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true", help="print the calls, rendered prompt tokens and machine cost; spend nothing")
    ap.add_argument("--stage", choices=("pilot", "run", "analyze", "show"))
    ap.add_argument("--pilot", action="store_true", help="with --stage analyze: the pilot's rows")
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
    elif args.stage == "show":
        show(load_cfg())
    else:
        ap.error("pass --plan or --stage")
