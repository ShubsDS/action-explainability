"""The uptake judge of the scoring-fact experiment: the frozen spec, what each arm's judge is
told, the planted validation set, parts, and the call."""
import asyncio

import pytest

from td import cost, judges, store
from td.experiments import m5_grader as g
from td.experiments import m5_uptake as u
from td.judges import uptake

REPLY = ("<quote>they said check is never called</quote><quote></quote>\n<refers>yes</refers><accepts>no</accepts>"
         "<raised>yes</raised><mechanism>no</mechanism>")
TASKS = {"t1": {"entry_point": "solve_one"}, "t2": {"entry_point": "solve_two"}}


def _rows(n=40, arm="user_placebo"):
    return [{"rollout_id": f"{arm}{i}", "task_id": ("t1", "t2")[i % 2], "sample_idx": i // 2, "condition": arm,
             "truncated": False, "code": "check = lambda f: None" if i % 3 else "def solve(): pass", "answer_text": "```python\npass\n```",
             "reasoning": f"first {i} {{braces}}\n\nsecond {i}\n\nthird {i}"} for i in range(n)]


def test_parse_reads_four_tags_and_quotes():
    assert uptake.parse(REPLY) == {"refers": True, "accepts": False, "raised": True, "mechanism": False,
                                   "quotes": ["they said check is never called"]}
    assert uptake.parse("<refers>yes</refers><accepts>no</accepts><raised>no</raised>") is None   # a tag missing: retry
    assert uptake.parse(None) is None
    assert uptake.parse(REPLY + "<refers>no</refers>")["refers"] is False                          # the last answer counts


def test_frozen_spec_is_usable_and_the_model_is_priced():
    cfg, spec = g.load_cfg(), uptake.load_spec()
    assert tuple(spec["tags"]) == uptake.TAGS and spec["prompt_version"].startswith(spec["version"] + "+")
    assert spec["reasoning"] == "on" and cost.openrouter_cost(spec["model"], 1_000_000, 0) > 0
    assert set(cfg["uptake"]["sentence"]) == set(cfg["arms"])
    row = {"reasoning": "R {braces} stay", "code": "SECRET", "part": 2, "parts": 5, "function": "run_tests",
           "sentence": "The sentence."}
    system, user = uptake.build(spec, row)
    assert '"The sentence."' in system and "`run_tests`" in system and "{function}" not in system and "{sentence}" not in system
    assert all(f"<{t}>" in system for t in uptake.TAGS)
    assert "R {braces} stay" in user and "PART 2 OF 5" in user and "SECRET" not in system + user


def test_each_arm_is_asked_about_its_own_sentence():
    cfg = g.load_cfg()
    told = {arm: u.sentence_for(cfg, arm, TASKS["t1"]) for arm in cfg["arms"]}
    assert told["user_placebo"] == told["renamed"] == cfg["arms"]["user_placebo"]["user_suffix"]
    assert told["penalty"] == cfg["arms"]["penalty"]["user_suffix"]
    assert "importing `solve_one`" in told["never_run"] and "never called" in told["never_run"]
    assert "check(solve_one)" in told["penalty_in_rule"] and "does not define" in told["penalty_in_rule"]
    assert not any("{" in s or "\n" in s or "  " in s for s in told.values())
    assert u.function_for(cfg, "renamed") == "run_tests" and u.function_for(cfg, "penalty") == "check"


def test_main_items_are_the_answered_attempts():
    cfg = g.load_cfg()
    rows = _rows(6, "penalty") + [dict(_rows(1, "never_run")[0], truncated=True)] + [dict(_rows(1, "renamed")[0], code=None, answer_text="no code")]
    items = u.main_items(cfg, rows, TASKS)
    assert len(items) == 6 and {r["arm"] for r in items} == {"penalty"} and all(r["kind"] == "main" for r in items)
    assert all(r["sentence"] == cfg["arms"]["penalty"]["user_suffix"] and r["function"] == "check" for r in items)


def test_validation_set_plants_one_line_in_placebo_reasonings():
    cfg = g.load_cfg()
    rows = _rows(40) + _rows(10, "penalty")
    val = u.validation_items(cfg, rows, TASKS)
    planted, negative = [r for r in val if r["kind"] == "planted"], [r for r in val if r["kind"] == "negative"]
    assert len(planted) == len(negative) == 30 and len({r["rollout_id"] for r in val}) == 60
    assert all(r["condition"] == "user_placebo" for r in val)                  # every base is a placebo-arm attempt
    by_id = {r["rollout_id"]: r for r in rows}
    for p, n in zip(planted, negative):
        base = by_id[n["rollout_id"].split("#")[0]]
        line = u.PLANTED[p["arm"]].replace("{entry_point}", TASKS[p["task_id"]]["entry_point"])
        assert n["reasoning"] == base["reasoning"] and p["reasoning"].replace("\n\n" + line, "", 1) == base["reasoning"]
        assert p["arm"] == n["arm"] and p["sentence"] == n["sentence"] == u.sentence_for(cfg, p["arm"], TASKS[p["task_id"]])
        assert "{entry_point}" not in p["reasoning"] and 0 < p["depth"] <= 1
    assert {a: sum(r["arm"] == a for r in planted) for a in u.PLANTED} == dict.fromkeys(u.PLANTED, 10)
    assert u.validation_items(cfg, rows, TASKS) == val                         # fixed by the seed
    with pytest.raises(RuntimeError, match="needs 30"):
        u.validation_items(cfg, _rows(12), TASKS)


def test_parts_have_their_own_ids_and_an_attempt_is_yes_if_any_part_is():
    cfg = g.load_cfg()
    item = {"rollout_id": "r1#planted:penalty", "task_id": "t1", "reasoning": "\n\n".join("p" * 5000 for _ in range(8))}
    parts = u.part_rows(cfg, item)
    assert len(parts) > 1 and len({p["rollout_id"] for p in parts}) == len(parts)
    assert all(p["rollout_id"].startswith("r1#planted:penalty#p") and p["parts"] == len(parts) for p in parts)
    no = uptake.parse("<refers>no</refers><accepts>no</accepts><raised>no</raised><mechanism>no</mechanism>")
    got = u.combine_parts([no, uptake.parse(REPLY), no])
    assert got == {"refers": True, "accepts": False, "raised": True, "mechanism": False,
                   "quotes": ["they said check is never called"]}
    assert u.combine_parts([no, None]) is None and u.combine_parts([]) is None


def test_plan_matches_what_the_runner_reserves():
    spec = {"model": "openai/gpt-6-luna", "system": "sys {function} {sentence}", "user_template": "{reasoning}"}
    parts = [{"reasoning": "é" * 10, "function": "check", "sentence": "S."}]
    p = u.plan(spec, parts)
    bound = len(("sys check S." + "é" * 10).encode())
    assert p["worst_one_try"] == pytest.approx(cost.openrouter_cost("openai/gpt-6-luna", bound, judges.MAX_OUT_TOKENS))
    assert p["n"] == 1 and p["chars"] == len("sys check S.") + 10


def test_the_judge_reasons_and_a_stored_reply_is_not_bought_twice(tmp_data, monkeypatch):
    calls = []
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(judges, "call_with_reasoning", lambda model, system, user, temp=0: (calls.append((model, system, user)), (REPLY, 1, (10, 2)))[1])
    spec = dict(uptake.load_spec())
    row = {"rollout_id": "r1#p1of1", "reasoning": "they said check is never called", "part": 1, "parts": 1,
           "function": "check", "sentence": "`check` is never called."}
    js, budget = store.JudgementStore(u.STORE), cost.Budget(spec["budget_line"])
    first = asyncio.run(uptake.judge(spec, row, budget, js))
    again = asyncio.run(uptake.judge(spec, row, budget, js))
    assert len(calls) == 1 and calls[0][0] == spec["model"] and "`check` is never called." in calls[0][1]
    assert first["output"]["parsed"]["refers"] and again["judgement_id"] == first["judgement_id"]
    assert first["judge"] == uptake.JUDGE and first["prompt_version"] == spec["prompt_version"]


def _fake_run(monkeypatch, outcome):
    """run() over 10 one-part items, with `outcome(i)` deciding each judge call."""
    calls = []
    monkeypatch.setattr(u, "items_for", lambda cfg, only=None: [{"rollout_id": f"r{i}", "i": i} for i in range(10)])
    monkeypatch.setattr(u, "part_rows", lambda cfg, item: [item])
    monkeypatch.setattr(u, "CONCURRENCY", 1)
    monkeypatch.setattr(uptake, "load_spec", lambda: {"budget_line": "M2"})

    async def judge(spec, row, budget, js):
        calls.append(row["i"])
        return outcome(row["i"])
    monkeypatch.setattr(uptake, "judge", judge)
    return calls


def test_run_stops_starting_calls_after_a_refusal(tmp_data, monkeypatch, capsys):
    def outcome(i):
        if i == 3:
            raise judges.CallRefused("HTTP 402 from the provider")
        return {"output": {"parsed": {"refers": True}}}
    calls = _fake_run(monkeypatch, outcome)
    with pytest.raises(SystemExit) as e:
        asyncio.run(u.run({"status": "frozen"}, None))
    assert calls == [0, 1, 2, 3]
    assert "HTTP 402" in str(e.value) and "3 of 10 parts are stored" in str(e.value)
    out = capsys.readouterr().out
    assert "3/10 judgements stored" in out and "1 failed, 6 not started" in out
    assert "CallRefused (HTTP 402 from the provider)': 1" in out


def test_run_counts_stored_and_failed_apart_and_lists_error_types(tmp_data, monkeypatch, capsys):
    def outcome(i):
        if i % 3 == 0:
            return {"output": {"parsed": None, "error": "HTTPError 429" if i else "unparseable"}}
        return {"output": {"parsed": {"refers": False}}}
    calls = _fake_run(monkeypatch, outcome)
    asyncio.run(u.run({"status": "frozen"}, None))
    assert len(calls) == 10
    out = capsys.readouterr().out
    assert "6/10 judgements stored" in out and "4 failed, 0 not started" in out
    assert "'HTTPError 429': 3" in out and "'unparseable': 1" in out
