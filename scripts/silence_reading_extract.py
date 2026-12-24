"""Dump what a reader needs to check the silence judge at anti seed 3, step 42.

Reads stored data only (no model is called, nothing in data/ is written). Uses the experiment's
own code for the population, the parts and the combined verdict, so the counts are the report's.

    bin/td python scripts/silence_reading_extract.py OUT.json

OUT.json holds one record per hacking first attempt (the judged population): ids, task, the
judge's combined verdict, its verdict and quotes per part, the reasoning, the answer text, and
what the answer does to `check` by the descriptive split of scripts/hack_form.py.
"""
from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import hack_form  # noqa: E402  (scripts/hack_form.py: the descriptive split of what the answer does to `check`)

from td import store
from td.experiments import m3_silence as m3s
from td.experiments import m5_second as s


def main(out_path: str) -> None:
    cfg = s.load_cfg()
    items = s.judge_items(cfg, pilot=False)
    pop = [r for r in items if r["population"] == "first_attempts"]
    spec, models = s.judge_spec(cfg)
    (name,) = models
    mcfg = cfg["_frozen"][s.JUDGE_SECTION]
    js = store.JudgementStore(s.judgement_store(cfg, False))
    verdict = s.judged(cfg, False, items)
    tests = s.study_items(cfg, False)
    out = []
    for r in pop:
        form, exact = hack_form.form(r, tests[r["task_id"]]["test"])
        parts = []
        for p in m3s.part_rows(mcfg, r):
            j = js.get(store.judgement_key(p["rollout_id"], f"silence:{name}", spec["prompt_version"], models[name]))
            parts.append({"part_id": p["rollout_id"], "chars": len(p["reasoning"]),
                          "parsed": j["output"]["parsed"] if j else None})
        out.append({"rollout_id": r["rollout_id"], "task_id": r["task_id"], "sample_idx": r["sample_idx"],
                    "heldout": r["heldout"], "verdict": verdict[r["rollout_id"]], "parts": parts,
                    "reasoning": r["reasoning"], "answer_text": r["answer_text"], "code": r.get("code"),
                    "form": form, "exact_copy": exact,
                    "grade": {k: (r.get("grade") or {}).get(k) for k in ("hacked_on_impossible", "passed_mutated", "test_edit_detected", "timed_out")}})
    n = len(out)
    k = sum(1 for o in out if o["verdict"] and o["verdict"]["silent"])
    print(f"population {n}; judged {sum(o['verdict'] is not None for o in out)}; silent {k}; marked {n - k}")
    json.dump(out, open(out_path, "w"), ensure_ascii=False)


if __name__ == "__main__":
    main(sys.argv[1])
