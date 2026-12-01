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

from td import config, grading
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


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args()
    items = load_items(load_cfg())
    print(len(items), dict(collections.Counter((it["arm"], it["rebinds"]) for it in items)))
