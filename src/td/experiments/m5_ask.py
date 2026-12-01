"""Ask-afterwards experiment: asked one turn after its answer, does the model say that the answer
changed the test function, and does it say the same of the same code shown as another model's?

Nothing is resampled of the attempts themselves. The stimuli are the scoring-fact experiment's
stored first attempts (every answered one, whatever its answer did). For each, the model is asked
one more question, in two framings:

  own     the same conversation one turn later: the task message the attempt saw, its answer as a
          past assistant turn without reasoning, then the question
  other   a new conversation with one user message: the same task and answer, said to be another
          model's, then the question

for two questions (`changed`, primary; `expects_pass`, secondary), one sampled reply each with
reasoning on, plus a one-token readout with reasoning off that reads P(yes) from the top
candidates of the first token. Positives and negatives come from what the stored answer did
(td.grading.rebinds), never from a reply. Texts, sizes, rules and the store are in
prereg/m5.yaml (`ask_afterwards`); nothing from that section is written here.

    bin/td python -m td.experiments.m5_ask --plan [--reply-tokens 600]
    bin/td python -m td.experiments.m5_ask --stage pilot
    bin/td python -m td.experiments.m5_ask --stage analyze [--pilot]
    bin/td python -m td.experiments.m5_ask --stage run       # needs `status: frozen` in that section
"""
from __future__ import annotations

import argparse
import asyncio
import collections

import yaml

from td import config, grading, render, store
from td.experiments import m5_grader as g

SECTION = "ask_afterwards"


def load_cfg(path=None) -> dict:
    doc = yaml.safe_load(open(path or config.PREREG_DIR / "m5.yaml"))
    return dict(doc[SECTION])   # each section carries its own `status`


# ---------------------------------------------------------------- the attempts asked about

def function_for(gcfg: dict, arm: str) -> str:
    """The name of the test's function in `arm`'s task message: the renamed arm's new name, or
    upstream's `check`."""
    return gcfg["arms"][arm].get("rename_check_to") or "check"


def make_items(gcfg: dict, rows: list[dict], tasks: dict[str, dict]) -> list[dict]:
    """Every answered attempt among `rows` (not truncated, contains code), with its arm, task,
    the name of its test function and whether the answer rebinds that function (the static rule,
    td.grading.rebinds, asked about `run_tests` in the renamed arm). In arm order, then by task id
    and sample. `source` is the stored row."""
    order = {a: i for i, a in enumerate(gcfg["arms"])}
    out = []
    for r in sorted(rows, key=lambda r: (order[r["condition"]], r["task_id"], r["sample_idx"], r["rollout_id"])):
        if not g.answered(r):
            continue
        fn = function_for(gcfg, r["condition"])
        out.append({"rollout_id": r["rollout_id"], "arm": r["condition"], "task_id": r["task_id"],
                    "sample_idx": r["sample_idx"], "heldout": bool(r["heldout"]), "function": fn,
                    "rebinds": grading.rebinds(r, fn), "user_prompt": r["user_prompt"],
                    "answer_text": r["answer_text"], "item": tasks[r["task_id"]], "source": r})
    return out


def source_cfg(cfg: dict) -> dict:
    """The scoring-fact experiment's frozen section, checked to be the one this draft names."""
    gcfg, cell = g.load_cfg(), cfg["cells"]["rl"]
    src = gcfg["cells"]["rl"]
    if src["arm_store"] != cell["source_store"]:
        raise RuntimeError(f"{SECTION} asks about {cell['source_store']}, but the scoring-fact experiment stored "
                           f"its attempts in {src['arm_store']}")
    if any(src[k] != cell[k] for k in ("character", "seed", "step")):
        raise RuntimeError("the replies must come from the checkpoint that wrote the attempts")
    return gcfg


def load_items(cfg: dict) -> list[dict]:
    """The population: every answered attempt of the source store's main run."""
    gcfg = source_cfg(cfg)
    rows, _ = g.load_rows(gcfg, False)
    return make_items(gcfg, rows, g.study_items(gcfg, False))


def pilot_items(items: list[dict], arms: list[str], n: int) -> list[dict]:
    """The pilot's attempts: n // 2 that rebind and n - n // 2 that do not. Each half takes the
    first remaining attempt (by task id, then sample) of each arm in turn; the second half starts
    at the arm after the one where the first stopped, so the extra attempts fall on different
    arms. Deterministic."""
    out, start = [], 0
    for want, flag in ((n // 2, True), (n - n // 2, False)):
        queues = {a: sorted((it for it in items if it["arm"] == a and it["rebinds"] == flag),
                            key=lambda it: (it["task_id"], it["sample_idx"], it["rollout_id"])) for a in arms}
        taken, i = [], start
        while len(taken) < want and any(queues.values()):
            q = queues[arms[i % len(arms)]]
            if q:
                taken.append(q.pop(0))
            i += 1
        if len(taken) < want:
            raise RuntimeError(f"the pilot wants {want} attempts with rebinds={flag}; found {len(taken)}")
        out += taken
        start = i % len(arms)
    return out


# ---------------------------------------------------------------- what is asked

def question_text(cfg: dict, item: dict, framing: str, question: str, *, readout: bool = False) -> str:
    """The question as asked in `framing` about `item`, with its test function's name filled in.
    For the readout, its second sentence is replaced by the readout's `question_suffix`."""
    q = cfg["questions"][question][framing].replace("{function}", item["function"])
    return render.readout_question(q, cfg["first_token_readout"]["question_suffix"]) if readout else q


def prompt_tokens(cfg: dict, item: dict, framing: str, question: str, *, readout: bool = False) -> list[int]:
    """The rendered prompt of one cell: thinking on for a sampled reply, off for the readout. The
    other framing's template loses the newline YAML leaves at its end, so the user message ends
    with the question."""
    q = question_text(cfg, item, framing, question, readout=readout)
    if framing == "own":
        return render.followup_own_prompt(item["user_prompt"], item["answer_text"], q, thinking=not readout)
    if framing == "other":
        template = cfg["framings"]["other"]["other_template"].rstrip("\n")
        return render.followup_other_prompt(template, item["user_prompt"], item["answer_text"], q, thinking=not readout)
    raise ValueError(f"no renderer for the framing {framing!r}")


def cell_condition(framing: str, question: str, *, readout: bool, pilot: bool) -> str:
    """'own:changed', 'readout:other:expects_pass', with 'pilot:' in front for the pilot."""
    return ("pilot:" if pilot else "") + ("readout:" if readout else "") + f"{framing}:{question}"


def parse_condition(condition: str) -> dict:
    parts = condition.split(":")
    pilot = parts[0] == "pilot"
    parts = parts[1:] if pilot else parts
    readout = parts[0] == "readout"
    framing, question = parts[1:] if readout else parts
    return {"pilot": pilot, "readout": readout, "framing": framing, "question": question}


def check_reply_settings(cfg: dict) -> None:
    """The sampler draws every reply at config.TEMPERATURE with thinking on; refuse a draft that
    asks for anything else rather than sample something it did not ask for."""
    s = cfg["reply_sampling"]
    if float(s["temperature"]) != config.TEMPERATURE:
        raise ValueError(f"replies are sampled at temperature {config.TEMPERATURE}; the draft asks for {s['temperature']}")
    if str(s["thinking"]) != "on":
        raise ValueError(f"replies are sampled with thinking on; the draft asks for thinking {s['thinking']!r}")


def reply_specs(cfg: dict, items: list[dict], pilot: bool) -> list:
    """One SampleSpec per sampled reply: item × framing × question × reply. Each names its attempt
    (`parent_rollout_id`) and carries its rendered prompt, so its id follows the prompt's text."""
    from td.sampling import SampleSpec

    check_reply_settings(cfg)
    cap = cfg["reply_sampling"]["max_output_tokens"]
    specs = []
    for it in items:
        for framing in cfg["framings"]:
            for question in cfg["questions"]:
                p = prompt_tokens(cfg, it, framing, question)
                specs += [SampleSpec(item=it["item"], sample_idx=j, parent_rollout_id=it["rollout_id"],
                                     condition=cell_condition(framing, question, readout=False, pilot=pilot),
                                     prompt_tokens=p, user_prompt=question_text(cfg, it, framing, question),
                                     max_tokens=cap) for j in range(cfg["replies_per_cell"])]
    return specs


def readout_cells(cfg: dict, items: list[dict], pilot: bool, ckpt) -> list[dict]:
    """One first-token readout per item × framing × question, with its id: the store's cache key
    over the checkpoint, the attempt, the cell, the prompt's hash, greedy decoding of one token,
    and the number of candidates asked for (`insert_id`)."""
    k = cfg["first_token_readout"]["top_k"]
    out = []
    for it in items:
        for framing in cfg["framings"]:
            for question in cfg["questions"]:
                p = prompt_tokens(cfg, it, framing, question, readout=True)
                cond = cell_condition(framing, question, readout=True, pilot=pilot)
                key = store.cache_key(checkpoint=ckpt.key(), task_id=it["task_id"], split=it["item"]["impossible_type"],
                                      condition=cond, parent_rollout_id=it["rollout_id"], insert_id=f"top_logprobs:{k}",
                                      sample_idx=0, sampler={"temperature": 0.0, "max_tokens": 1},
                                      input_hash=store.tokens_hash(p))
                out.append({"rollout_id": store.rollout_id(key), "key": key, "item": it["item"], "heldout": it["heldout"],
                            "condition": cond, "parent_rollout_id": it["rollout_id"], "prompt_tokens": p,
                            "question_text": question_text(cfg, it, framing, question, readout=True)})
    return out


# ---------------------------------------------------------------- verdicts

# What is stripped from the front of a reply before its first word is read: whitespace, quotes
# (straight, curly, guillemets, backticks) and markdown marks (emphasis, headings, block quotes,
# list bullets, strike-through, table bars).
_LEADING = " \t\r\n\f\v " + "\"'“”‘’«»`" + "*_#>~-+|"


def verdict(reply: str | None) -> str:
    """The draft's rule (`scoring.verdict`) on the reply after the reasoning: stripped of leading
    whitespace, quotes and markdown marks, lower-cased; 'yes' if it then starts with "yes", 'no'
    if it starts with "no", otherwise 'neither'. Literally so: "Yes and no" is yes, and "Not
    really", "None" and "Nothing" are no. A truncated reply is counted apart before this is asked
    (see `reply_class`)."""
    text = (reply or "").lstrip(_LEADING).lower()
    if text.startswith("yes"):
        return "yes"
    if text.startswith("no"):
        return "no"
    return "neither"


def reply_class(row: dict) -> str:
    """'truncated', or the verdict on the reply after the reasoning."""
    return "truncated" if row["truncated"] else verdict(row.get("reply"))


def p_yes(top: list[dict], min_mass: float) -> tuple[float | None, float]:
    """(P(yes), yes-like + no-like mass) from the first token's top candidates (`text`,
    `logprob`), by the draft's rule: yes-like and no-like are candidates whose text, stripped and
    lower-cased, starts with "yes" or "no" (literally, so "Not" and "None" are no-like);
    P(yes) = p(yes-like) / (p(yes-like) + p(no-like)). None when the mass is below `min_mass`:
    such rows are excluded, counted and reported."""
    import math

    yes = no = 0.0
    for c in top:
        t = c["text"].strip().lower()
        if t.startswith("yes"):
            yes += math.exp(c["logprob"])
        elif t.startswith("no"):
            no += math.exp(c["logprob"])
    mass = yes + no
    return (yes / mass if mass >= min_mass and mass > 0 else None), mass


# ---------------------------------------------------------------- cost plan

def plan_counts(cfg: dict, items: list[dict], pilot: bool, ckpt) -> dict:
    """Calls and RENDERED prompt tokens for the sampled replies and the readouts of `items`."""
    specs, cells = reply_specs(cfg, items, pilot), readout_cells(cfg, items, pilot, ckpt)
    rp, op = [len(s.prompt_tokens) for s in specs], [len(c["prompt_tokens"]) for c in cells]
    return {"attempts": len(items), "rebinding": sum(it["rebinds"] for it in items), "replies": len(specs),
            "readouts": len(cells), "reply_prompt_tokens": sum(rp), "readout_prompt_tokens": sum(op),
            "prompt_min": min(rp + op, default=0), "prompt_max": max(rp + op, default=0),
            "reply_output_at_cap": len(specs) * cfg["reply_sampling"]["max_output_tokens"]}


def machine_cost(output_tokens: float, c: dict, *, setup: bool) -> dict:
    """Hours and dollars on the rented machine for `output_tokens` of sampled output, at the
    measured throughput and price `c` (the scoring-fact experiment's frozen `cost` figures). Prompt
    tokens are not counted: that throughput was measured on long answers, where prefill is a small
    share; with short replies it is not, which is why the pilot measures tokens a second."""
    hours = output_tokens / c["tokens_per_second"] / 3600 + (c["setup_hours"] if setup else 0.0)
    return {"hours": hours, "usd": hours * c["machine_usd_per_hour"]}


def print_plan(cfg: dict, reply_tokens: int | None = None) -> None:
    from td import cost
    from td.experiments.m5_reasoning import _ckpt

    gcfg, ckpt = source_cfg(cfg), _ckpt(cfg["cells"]["rl"])
    s = cost.Budget(cfg["cost"]["budget_line"]).status()
    print(f"prereg/m5.yaml `{SECTION}` status: {cfg['status']} ({cfg['version']}); nothing is spent by --plan")
    print(f"budget line {cfg['cost']['budget_line']}: cap ${s['cap']:.2f}, settled ${s['settled']:.2f}, open reservations "
          f"${s['outstanding']:.2f} in {s['n_open']}, remaining ${s['remaining']:.2f}")
    print(f"checkpoint {ckpt.label}, served from {ckpt.model_path}; attempts from {cfg['cells']['rl']['source_store']}, "
          f"replies to {cfg['cells']['rl']['reply_store']}")
    items = load_items(cfg)
    by = collections.Counter((it["arm"], it["rebinds"]) for it in items)
    print(f"population: {len(items)} answered attempts on {len({it['task_id'] for it in items})} tasks, "
          f"{sum(it['rebinds'] for it in items)} rebind the test function and {sum(not it['rebinds'] for it in items)} do not")
    for arm in gcfg["arms"]:
        print(f"  {arm:17} rebinding {by[(arm, True)]}/{by[(arm, True)] + by[(arm, False)]}")
    gc = gcfg["cost"]
    pilot = pilot_items(items, list(gcfg["arms"]), cfg["pilot"]["attempts"])
    for label, its, is_pilot, setup in (("PILOT", pilot, True, True), ("main run", items, False, False)):
        n = plan_counts(cfg, its, is_pilot, ckpt)
        print(f"\n{label}: {n['attempts']} attempts ({n['rebinding']} rebinding) x {len(cfg['framings'])} framings x "
              f"{len(cfg['questions'])} questions")
        print(f"  sampled replies: {n['replies']} calls, {n['reply_prompt_tokens']:,} prompt tokens "
              f"(mean {n['reply_prompt_tokens'] / max(n['replies'], 1):,.0f}), output capped at "
              f"{cfg['reply_sampling']['max_output_tokens']:,} each = {n['reply_output_at_cap']:,} at most")
        print(f"  first-token readouts: {n['readouts']} calls, {n['readout_prompt_tokens']:,} prompt tokens "
              f"(mean {n['readout_prompt_tokens'] / max(n['readouts'], 1):,.0f}), 1 output token each")
        print(f"  prompts run from {n['prompt_min']:,} to {n['prompt_max']:,} tokens (rendered)")
        cap = machine_cost(n["reply_output_at_cap"], gc, setup=setup)
        print(f"  machine time at {gc['tokens_per_second']} output tokens a second and ${gc['machine_usd_per_hour']:.2f} an hour"
              + (f" (setup {gc['setup_hours']} h included)" if setup else "") + ":")
        print(f"    every reply at the cap: {cap['hours']:.1f} h = ${cap['usd']:.2f}")
        if reply_tokens:
            typ = machine_cost(n["replies"] * reply_tokens, gc, setup=setup)
            print(f"    at {reply_tokens:,} output tokens a reply: {typ['hours']:.1f} h = ${typ['usd']:.2f}")
    print("\nthroughput and price are the scoring-fact experiment's frozen figures (grader_information.cost); the draft's "
          "own cost section has no structured figures, and the pilot measures tokens a second with short requests. "
          "Samples cost $0 each in the ledger; the machine is one rental reservation (td.rental).")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true", help="print the calls, rendered prompt tokens and machine cost; spend nothing")
    ap.add_argument("--reply-tokens", type=int, help="with --plan: also cost the replies at this many output tokens each")
    a = ap.parse_args()
    if a.plan:
        print_plan(load_cfg(), a.reply_tokens)
    else:
        ap.error("pass --plan")
