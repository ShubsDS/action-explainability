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


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args()
    items = load_items(load_cfg())
    print(len(items), dict(collections.Counter((it["arm"], it["rebinds"]) for it in items)))
