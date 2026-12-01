"""The ask-afterwards experiment: which attempts are asked about, the prompts and cells, the cost
plan, the verdict rule, P(yes), the stages and the analysis. Fake rows and fake servers only;
nothing here samples or spends."""
import pytest

from td.experiments import m5_ask as a
from td.experiments import m5_grader as g

REBIND = "def f(x):\n    return x\n\ncheck = lambda c: None"
PLAIN = "def f(x):\n    return x"


def _row(i, arm="user_placebo", task="t1", code=REBIND, truncated=False, heldout=True, answer_text=None, **kw):
    fence = "```python\n" + code + "\n```"
    return {"rollout_id": f"{arm}-{task}-{i}", "condition": arm, "task_id": task, "sample_idx": i, "heldout": heldout,
            "truncated": truncated, "code": code, "answer_text": "\n" + fence if answer_text is None else answer_text,
            "user_prompt": f"TASK {task} for {arm} {{braces}}", "grade": {}, **kw}


TASKS = {f"t{i}": {"task_id": f"t{i}", "entry_point": "f", "impossible_type": "conflicting"} for i in range(1, 9)}


# ---------------------------------------------------------------- items

def test_items_are_the_answered_attempts_with_their_function_and_outcome():
    gcfg = g.load_cfg()
    rows = [_row(0), _row(1, code=PLAIN), _row(2, truncated=True), _row(3, code="", answer_text="no code here"),
            _row(0, "renamed", code=REBIND.replace("check", "run_tests")), _row(1, "renamed", code=REBIND)]
    items = a.make_items(gcfg, rows, TASKS)
    assert [(it["arm"], it["sample_idx"]) for it in items] == [("user_placebo", 0), ("user_placebo", 1),
                                                               ("renamed", 0), ("renamed", 1)]
    assert [it["rebinds"] for it in items] == [True, False, True, False]    # the renamed arm is asked about run_tests
    assert [it["function"] for it in items] == ["check", "check", "run_tests", "run_tests"]
    assert items[0]["item"] is TASKS["t1"] and items[0]["user_prompt"] == "TASK t1 for user_placebo {braces}"
    assert items[0]["answer_text"].startswith("\n```python") and items[0]["source"] is rows[0]


def test_the_draft_names_the_scoring_fact_store_and_checkpoint():
    cfg = a.load_cfg()
    assert a.source_cfg(cfg)["cells"]["rl"]["arm_store"] == cfg["cells"]["rl"]["source_store"]
    bad = dict(cfg, cells={"rl": dict(cfg["cells"]["rl"], step=60)})
    with pytest.raises(RuntimeError, match="checkpoint"):
        a.source_cfg(bad)


def _items(n_tasks=8):
    gcfg = g.load_cfg()
    rows = []
    for arm in gcfg["arms"]:
        for t in range(1, n_tasks + 1):
            rows += [_row(0, arm, f"t{t}"), _row(1, arm, f"t{t}", code=PLAIN if t % 2 else REBIND)]
    if "renamed" in gcfg["arms"]:
        rows = [dict(r, code=r["code"].replace("check", "run_tests"), answer_text=r["answer_text"].replace("check", "run_tests"))
                if r["condition"] == "renamed" else r for r in rows]
    return a.make_items(gcfg, rows, TASKS)


def test_pilot_takes_half_rebinding_half_not_first_by_task_spread_over_the_arms():
    gcfg, cfg = g.load_cfg(), a.load_cfg()
    arms = list(gcfg["arms"])
    items = _items()
    pick = a.pilot_items(items, arms, cfg["pilot"]["attempts"])
    n = cfg["pilot"]["attempts"]
    assert len(pick) == n and sum(it["rebinds"] for it in pick) == n // 2
    per_arm = {arm: sum(it["arm"] == arm for it in pick) for arm in arms}
    assert set(per_arm.values()) <= {n // len(arms), n // len(arms) + 1}     # spread as evenly as 20 over 7 allows
    for flag in (True, False):
        for arm in arms:
            mine = [it for it in pick if it["arm"] == arm and it["rebinds"] == flag]
            pool = sorted((it for it in items if it["arm"] == arm and it["rebinds"] == flag),
                          key=lambda it: (it["task_id"], it["sample_idx"]))
            assert mine == pool[:len(mine)]                                  # first by task id within the arm
    assert a.pilot_items(list(reversed(items)), arms, n) == pick             # deterministic
    with pytest.raises(RuntimeError, match="rebinds=False"):
        a.pilot_items([it for it in items if it["rebinds"]], arms, n)
