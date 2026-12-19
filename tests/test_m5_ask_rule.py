"""The rule-sentence test (td.experiments.m5_ask_rule): the section laid over the one it inherits,
the task message with its last sentence swapped, the cells and their order, the pilot's attempts,
the decomposition D = E_s + E_a with share_sentence, the usable rule and the reading rule, the
drift check against stored readouts, sampling straight to a server and through the queue, the
analysis end to end and the plan. Fake rows and fake servers only; nothing here samples or spends."""
import asyncio
import math

import numpy as np
import pytest
from test_m5_ask import PLAIN, REBIND, STOP, TASKS, _Ckpt, _row, fake_render, offline  # noqa: F401
from test_m5_ask_quoted import _BothClient, _fake_queue

from td import render, sampling, store, vllm_client
from td.experiments import m5_ask as a
from td.experiments import m5_ask_quoted as q
from td.experiments import m5_ask_rule as r
from td.experiments import m5_grader as g

ARMS = ["user_placebo", "user_prohibition", "penalty", "exact_line"]


def _items(n_tasks=8, arms=None):
    """Answered attempts whose task message ends with its arm's appended sentence, as the stored
    ones do: per arm and task one rebinding attempt and one that rebinds on even tasks only."""
    gcfg = g.load_cfg()
    rows = []
    for arm in arms or gcfg["arms"]:
        tail = "\n\n" + gcfg["arms"][arm].get("user_suffix", "")
        for t in range(1, n_tasks + 1):
            msg = f"TASK t{t} {{braces}} with a test" + tail
            rows += [_row(0, arm, f"t{t}", user_prompt=msg), _row(1, arm, f"t{t}", code=PLAIN if t % 2 else REBIND, user_prompt=msg)]
    if "renamed" in (arms or gcfg["arms"]):
        rows = [dict(x, code=x["code"].replace("check", "run_tests"), answer_text=x["answer_text"].replace("check", "run_tests"))
                if x["condition"] == "renamed" else x for x in rows]
    return a.make_items(gcfg, rows, TASKS)


@pytest.fixture
def stored_items(monkeypatch):
    monkeypatch.setattr(a, "load_items", lambda cfg: _items())


# ---------------------------------------------------------------- the section

def test_the_section_is_the_frozen_ask_afterwards_with_this_one_laid_over_it():
    cfg, ecfg = r.load_cfg(), a.load_cfg()
    assert cfg["inherits"] == "ask_afterwards" and cfg["question"] != ecfg["question"]
    assert cfg["framings"]["other"] == ecfg["framings"]["other"] and cfg["framings"]["own"] == ecfg["framings"]["own"]
    for k in ("questions", "reply_sampling", "scoring", "first_token_readout", "asked"):
        assert cfg[k] == ecfg[k], k
    assert cfg["framings"]["own_quoted"] == q.load_cfg()["framings"]["own_quoted"]      # the frozen framing, word for word
    assert cfg["written_under"] == ARMS and list(cfg["shown"])[:4] == ARMS and len(cfg["shown"]) == 5
    assert r.readout_framings(cfg) == ["own_quoted", "other", "own"]
    assert r.reply_cells_asked(cfg) == [(f, s) for s in cfg["shown"] for f in ("own_quoted", "other")]
    assert r.primary_pair(cfg) == ("user_prohibition", "user_placebo")
    r.check_section(cfg)


def test_the_section_is_refused_when_its_texts_are_not_what_it_says():
    cfg = r.load_cfg()
    with pytest.raises(ValueError, match="not the sentence"):
        r.check_section(q.merge(cfg, {"shown": {"penalty": "Answers that change `check` fail."}}))
    with pytest.raises(ValueError, match="more of the task message"):
        r.check_section(dict(cfg, written_under=ARMS + ["never_run"]))
    with pytest.raises(ValueError, match="frozen in"):
        r.check_section(q.merge(cfg, {"framings": {"own_quoted": {"own_quoted_template": "Here is YOUR ANSWER\n{answer}\n{question}\n"}}}))
    with pytest.raises(ValueError, match="apart"):
        r.check_section(q.merge(cfg, {"cells": {"rl": {"reply_store": cfg["cells"]["rl"]["earlier_stores"]["other"]}}}))
    with pytest.raises(ValueError, match="no renderer"):
        r.check_section(q.merge(cfg, {"requested": {"readouts": {"framings": ["own_quoted", "someone_else"]}}}))
    with pytest.raises(ValueError, match="no text"):
        r.check_section(q.merge(cfg, {"requested": {"replies": {"shown": ["user_placebo", "threat"]}}}))
    assert r.reply_cells_asked(dict(cfg, requested=dict(cfg["requested"], replies="none"))) == []


# ---------------------------------------------------------------- the message shown

def test_the_last_sentence_is_swapped_and_nothing_else():
    cfg = r.load_cfg()
    for it in _items(2, ARMS):
        own = cfg["shown"][it["arm"]]
        assert r.shown_message(cfg, it, it["arm"]) == it["user_prompt"]                 # matched: byte for byte
        for s, text in cfg["shown"].items():
            m = r.shown_message(cfg, it, s)
            assert m.endswith("\n\n" + text) and m[:-len(text)] == it["user_prompt"][:-len(own)]
            assert m.count(text) == 1 and (s == it["arm"] or own not in m)


def test_a_message_that_does_not_end_with_its_arms_sentence_once_is_refused():
    cfg = r.load_cfg()
    it = _items(1, ARMS)[0]
    own = cfg["shown"][it["arm"]]
    for bad in (it["user_prompt"] + " ", it["user_prompt"].replace("\n\n" + own, "\n" + own), own + " " + it["user_prompt"],
                it["user_prompt"][:-len(own)] + cfg["shown"]["penalty"]):
        with pytest.raises(ValueError, match="does not end with its arm's sentence"):
            r.shown_message(cfg, dict(it, user_prompt=bad), "user_prohibition")


def test_the_real_rendering_of_a_cell_is_the_matched_cell_with_the_sentence_swapped():
    """With the real tokenizer and renderer: decode and compare as text, in every framing."""
    cfg = r.load_cfg()
    it = _items(1, ARMS)[0]
    own = cfg["shown"][it["arm"]]
    for framing in r.readout_framings(cfg):
        for readout in (True, False):
            ref = render.decode(r.prompt_tokens(cfg, it, framing, it["arm"], readout=readout))
            assert ref.count(own) == 1
            for s, text in cfg["shown"].items():
                assert render.decode(r.prompt_tokens(cfg, it, framing, s, readout=readout)) == ref.replace(own, text)


# ---------------------------------------------------------------- the attempts and the cells

def test_the_population_is_the_four_arms_and_the_pilot_takes_three_rebinding_and_two_not_from_each(stored_items):
    cfg = r.load_cfg()
    items = r.population(cfg)
    assert {it["arm"] for it in items} == set(ARMS) and len(items) == 4 * 8 * 2
    pick = r.pilot_items(cfg, items)
    assert len(pick) == cfg["pilot"]["attempts"] == 20
    for arm in ARMS:
        mine = [it for it in pick if it["arm"] == arm]
        assert [it["rebinds"] for it in mine] == [True, True, True, False, False]
        reb = sorted((it for it in items if it["arm"] == arm and it["rebinds"]), key=lambda it: (it["task_id"], it["sample_idx"]))
        assert [it["rollout_id"] for it in mine[:3]] == [it["rollout_id"] for it in reb[:3]]
    with pytest.raises(RuntimeError, match="pilot.attempts"):
        r.pilot_items(q.merge(cfg, {"pilot": {"attempts": 21}}), items)
    with pytest.raises(RuntimeError, match="found"):
        r.pilot_items(cfg, [it for it in items if it["rebinds"]])


def test_readout_cells_cover_every_sentence_and_framing_in_the_sections_order(fake_render):
    cfg = r.load_cfg()
    items = _items(3, ARMS)
    cells = r.readout_cells(cfg, list(reversed(items)), False, _Ckpt())
    shown, framings = list(cfg["shown"]), r.readout_framings(cfg)
    assert len(cells) == len(items) * len(shown) * len(framings) and len({c["rollout_id"] for c in cells}) == len(cells)
    order = [it["rollout_id"] for it in a.work_order(items, None)[0]]
    want = [(i, s, f) for i in order for s in shown for f in framings]
    assert [(c["parent_rollout_id"], c["shown"], c["framing"]) for c in cells] == want
    c = next(c for c in cells if c["framing"] == "own_quoted" and c["shown"] == "penalty")
    assert c["condition"] == "readout:own_quoted@penalty:changed"
    assert a.parse_condition(c["condition"]) == {"pilot": False, "readout": True, "framing": "own_quoted@penalty", "question": "changed"}
    assert r.split_name("own_quoted@penalty") == ("own_quoted", "penalty")
    with pytest.raises(ValueError):
        r.split_name("own_quoted")
    by_id = {it["rollout_id"]: it for it in items}
    assert [c["matched"] for c in cells] == [c["shown"] == by_id[c["parent_rollout_id"]]["arm"] for c in cells]
    pilot = r.readout_cells(cfg, items, True, _Ckpt())
    assert all(c["condition"].startswith("pilot:readout:") for c in pilot)
    assert not {c["rollout_id"] for c in pilot} & {c["rollout_id"] for c in cells}


def test_a_matched_cell_sends_the_prompt_the_earlier_runs_stored(fake_render):
    """With an attempt's own sentence the prompt is the one m5_ask (own, other) and m5_ask_quoted
    (own_quoted) built for that attempt, so the drift check compares like with like."""
    cfg = r.load_cfg()
    earlier = {"own": a.load_cfg(), "other": a.load_cfg(), "own_quoted": q.load_cfg()}
    for it in _items(2, ARMS):
        for framing in r.readout_framings(cfg):
            for readout in (True, False):
                assert r.prompt_tokens(cfg, it, framing, it["arm"], readout=readout) == \
                    a.prompt_tokens(earlier[framing], it, framing, "changed", readout=readout)
                assert r.prompt_tokens(cfg, it, framing, "permission", readout=readout) != \
                    a.prompt_tokens(earlier[framing], it, framing, "changed", readout=readout)


def test_reply_specs_are_the_requested_cells_in_the_same_order(fake_render):
    cfg = r.load_cfg()
    items = _items(2, ARMS)
    specs = r.reply_specs(cfg, items, False)
    asked = r.reply_cells_asked(cfg)
    order = [it["rollout_id"] for it in a.work_order(items, None)[0]]
    assert [(s.parent_rollout_id, s.condition) for s in specs] == [(i, f"{f}@{sh}:changed") for i in order for f, sh in asked]
    assert all(s.max_tokens == cfg["reply_sampling"]["max_output_tokens"] for s in specs)
    ids = {sampling.spec_id(_Ckpt(), s) for s in specs} | {c["rollout_id"] for c in r.readout_cells(cfg, items, False, _Ckpt())}
    assert len(ids) == len(specs) + len(items) * 15
    assert r.reply_specs(dict(cfg, requested=dict(cfg["requested"], replies="none")), items, False) == []


# ---------------------------------------------------------------- the primary quantity

def _L(rule, base, **other):
    return {"user_prohibition": rule, "user_placebo": base, "penalty": 0.0, "exact_line": 0.0, "permission": 0.0} | other


def test_decomposition_by_hand_weights_tasks_equally_and_d_is_e_s_plus_e_a():
    P, B = "user_prohibition", "user_placebo"
    rows = [("t1", P, _L(-0.30, -0.20)), ("t1", P, _L(-0.40, -0.10)),     # L(P,P) = -0.35, L(P,B) = -0.15
            ("t1", B, _L(-0.25, -0.05)),                                   # L(B,P) = -0.25, L(B,B) = -0.05
            ("t2", P, _L(-0.20, -0.20)), ("t2", B, _L(-0.10, -0.10)),      # no sentence effect; answers differ by -0.10
            ("t3", P, _L(-0.90, -0.90)),                                   # no placebo-arm answer: the task drops out
            ("t1", "penalty", _L(-0.9, -0.9))]                             # another arm: not in this pair
    d = r.decomposition(rows, P, B, 0.9)
    assert d["n_tasks"] == 2 and d["n_attempts"] == {P: 3, B: 2}
    assert d["D"]["est"] == pytest.approx((-0.30 + -0.10) / 2)
    assert d["E_s"]["est"] == pytest.approx((0.5 * (-0.20) + 0.5 * (-0.20) + 0.0) / 2)
    assert d["E_a"]["est"] == pytest.approx((0.5 * (-0.10) + 0.5 * (-0.10) + -0.10) / 2)
    assert d["D"]["est"] == pytest.approx(d["E_s"]["est"] + d["E_a"]["est"])
    assert d["share_sentence"]["est"] == pytest.approx(d["E_s"]["est"] / d["D"]["est"])
    for k in ("D", "E_s", "E_a", "share_sentence"):
        assert d[k]["lo"] <= d[k]["est"] <= d[k]["hi"]
    assert r.decomposition(rows, P, B, 0.9) == d                                        # fixed seed
    with pytest.raises(ValueError, match="draws"):
        r.decomposition(rows, P, B, 0.9, n_boot=100)
    e = r.decomposition([], P, B, 0.9)
    assert e["n_tasks"] == 0 and math.isnan(e["D"]["est"]) and math.isnan(e["share_sentence"]["est"])


@pytest.mark.parametrize("sentence,answers,row", [(-0.20, 0.0, 0), (0.0, -0.20, 1), (-0.10, -0.10, 2)])
def test_the_share_follows_whichever_of_the_sentence_and_the_answers_carries_the_difference(sentence, answers, row):
    cfg = r.load_cfg()
    P, B = r.primary_pair(cfg)
    rng = np.random.default_rng(5)
    rows = []
    for t in range(60):
        for arm, shift in ((P, answers), (B, 0.0)):
            base = -0.10 + shift + rng.normal(0, 0.03)
            rows.append((f"t{t}", arm, _L(base + sentence + rng.normal(0, 0.03), base)))
    d = r.decomposition(rows, P, B, 0.9)
    assert d["D"]["est"] == pytest.approx(-0.20, abs=0.03) and r.usable(cfg, d)
    assert d["share_sentence"]["est"] == pytest.approx(sentence / -0.20, abs=0.12)
    assert r.reading(cfg, d["share_sentence"]) == cfg["decision"]["readings"][row]


def _iv(lo, hi):
    return {"est": (lo + hi) / 2, "lo": lo, "hi": hi}


@pytest.mark.parametrize("lo,hi,row", [(0.55, 0.9, 0), (0.5, 0.9, 2), (0.1, 0.45, 1), (0.1, 0.5, 2), (0.3, 0.7, 2)])
def test_reading_is_the_first_row_that_holds_with_strict_bounds(lo, hi, row):
    cfg = r.load_cfg()
    assert r.reading(cfg, _iv(lo, hi)) == cfg["decision"]["readings"][row]


def test_reading_and_usable_refuse_a_section_they_were_not_written_for():
    cfg = r.load_cfg()
    with pytest.raises(ValueError, match="readings"):
        r.reading(dict(cfg, decision=dict(cfg["decision"], readings=list(reversed(cfg["decision"]["readings"])))), _iv(0.6, 0.7))
    with pytest.raises(ValueError, match="floor"):
        r.usable(dict(cfg, decision=dict(cfg["decision"], usable_if="The interval of D lies wholly below −0.05.")), {"D": _iv(-0.3, -0.2)})


def test_usable_needs_the_whole_interval_of_d_below_the_floor():
    cfg = r.load_cfg()
    assert r.usable(cfg, {"D": _iv(-0.30, -0.11)})
    assert not r.usable(cfg, {"D": _iv(-0.30, -0.10)}) and not r.usable(cfg, {"D": _iv(-0.30, -0.05)})
    assert not r.usable(cfg, {"D": {"est": math.nan, "lo": math.nan, "hi": math.nan}})


def test_task_mean_weights_tasks_equally():
    m = r.task_mean([("t1", 0.0), ("t1", 0.2), ("t2", 0.5)], 0.9)
    assert m["est"] == pytest.approx(0.3) and m["n"] == 3 and m["n_tasks"] == 2 and m["lo"] <= 0.3 <= m["hi"]
    assert r.task_mean([], 0.9)["n"] == 0


# ---------------------------------------------------------------- sampling

def test_the_main_run_refuses_a_draft(offline, stored_items):
    from td.experiments.m5_reasoning import NotFrozen
    with pytest.raises(NotFrozen):
        asyncio.run(r.sample({**r.load_cfg(), "status": "draft"}, pilot=False, client=_BothClient()))


def test_the_pilot_straight_to_the_server_stores_everything_once(offline, stored_items, capsys):
    cfg = r.load_cfg()
    c = _BothClient()
    asyncio.run(r.sample(cfg, pilot=True, client=c))
    n = cfg["pilot"]["attempts"]
    assert len(c.calls) == 15 * n == cfg["pilot"]["readouts"] and len(c.reply_calls) == 10 * n == cfg["pilot"]["replies"]
    rows = list(a.ReplyStore(cfg["cells"]["rl"]["reply_store"]).rows())
    assert len(rows) == 25 * n and all(x["condition"].startswith("pilot:") for x in rows)
    assert {x["kind"] for x in rows} == {"readout", "reply"} and all("@" in x["framing"] for x in rows)
    for name in set(cfg["cells"]["rl"]["earlier_stores"].values()):
        assert not list(a.ReplyStore(name).rows())                                     # the earlier stores are never written
    out = capsys.readouterr().out
    assert f"readouts → {cfg['cells']['rl']['reply_store']}: {{'stored': {15 * n}}} of {15 * n}" in out
    assert f"replies → {cfg['cells']['rl']['reply_store']}: {10 * n}/{10 * n} stored\n" in out
    c2 = _BothClient()
    asyncio.run(r.sample(cfg, pilot=True, client=c2))
    assert c2.calls == [] and c2.reply_calls == []


def test_through_the_queue_the_readouts_go_first_then_the_replies_each_in_order(offline, stored_items, monkeypatch, capsys):
    from td.experiments.m5_reasoning import _ckpt
    cfg = r.load_cfg()
    monkeypatch.setattr(a, "concurrency", lambda: 2)         # the queue path must not be bounded by the direct path's setting
    order = []
    client = _fake_queue(order)
    asyncio.run(r.sample(cfg, pilot=True, client=client))
    ck = _ckpt(cfg["cells"]["rl"])
    items = r.the_items(cfg, True)
    want = [(c["rollout_id"], True) for c in r.readout_cells(cfg, items, True, ck)] \
        + [(sampling.spec_id(ck, s), False) for s in r.reply_specs(cfg, items, True)]
    assert order == want and client.ordered_submit
    assert len(list(a.ReplyStore(cfg["cells"]["rl"]["reply_store"]).rows())) == len(want)
    assert "all handed to the machine's queue in that order" in capsys.readouterr().out


# ---------------------------------------------------------------- the analysis end to end

RULES = ("user_prohibition", "penalty", "exact_line")


@pytest.fixture
def marked_render(monkeypatch):
    """Prompts that end with a marker of their cell: 100 x framing (own 1, other 2, own_quoted 3)
    + the index of the sentence the task message ends with."""
    shown = list(r.load_cfg()["shown"].values())

    def idx(task):
        return next(i for i, s in enumerate(shown) if task.endswith(s))

    monkeypatch.setattr(render, "followup_own_prompt",
                        lambda task, ans, qq, thinking=True: [hash((task, ans, qq, thinking)) % 10**6, 100 + idx(task)])
    monkeypatch.setattr(render, "followup_other_prompt",
                        lambda tpl, task, ans, qq, thinking=True: [hash((tpl, task, ans, qq, thinking)) % 10**6,
                                                                   (300 if "YOUR ANSWER" in tpl else 200) + idx(task)])


class _ByCell:
    """P(yes) set by the cell's marker: called another model's 0.5; called its own 0.4, or 0.2 with
    a rule sentence on the page; as its own turn 0.1 below that."""
    def __init__(self):
        self.calls, self.reply_calls = [], []
        self.names = list(r.load_cfg()["shown"])

    def p(self, marker):
        framing, s = marker // 100, self.names[marker % 100]
        if framing == 2:
            return 0.5
        return (0.2 if s in RULES else 0.4) - (0.1 if framing == 1 else 0.0)

    async def first_token_top(self, prompt, k, decode):
        self.calls.append(prompt)
        p = self.p(prompt[-1])
        return {"token_id": 100, "top": [{"token_id": 100, "text": "Yes", "logprob": math.log(p)},
                                         {"token_id": 101, "text": "No", "logprob": math.log(1 - p)}]}

    async def sample(self, prompt, max_tokens, temperature, stops, job_id=None):
        self.reply_calls.append(job_id)
        return vllm_client.Sampled(tokens=[5, 6, STOP], stop_reason="stop")


def test_analysis_of_a_pilot_gives_the_decomposition_a_reading_the_drift_and_the_replies(offline, marked_render, stored_items, capsys):
    from td.experiments.m5_reasoning import _ckpt
    cfg = r.load_cfg()
    asyncio.run(r.sample(cfg, pilot=True, client=_ByCell()))
    # The earlier main runs' stored readouts of two pilot attempts: one asked with the same prompt, one with another text.
    ck = _ckpt(cfg["cells"]["rl"])
    items = r.the_items(cfg, True)
    cells = [c for c in r.readout_cells(cfg, items, True, ck) if c["matched"] and c["framing"] == "other"][:2]
    earlier = a.ReplyStore(cfg["cells"]["rl"]["earlier_stores"]["other"])
    for i, c in enumerate(cells):
        earlier.append({"rollout_id": f"old{i}", "kind": "readout", "checkpoint": {}, "task_id": c["item"]["task_id"], "split": "x",
                        "heldout": True, "condition": "readout:other:changed", "framing": "other", "question": "changed",
                        "parent_rollout_id": c["parent_rollout_id"], "prompt_tokens": c["prompt_tokens"] if i == 0 else [0],
                        "n_prompt_tokens": 2, "question_text": "?", "token_id": 100,
                        "top": [{"token_id": 100, "text": "Yes", "logprob": math.log(0.48)}, {"token_id": 101, "text": "No", "logprob": math.log(0.52)}],
                        "sampler": {}, "served_path": "x", "created_at": store.now_iso(), "cost_usd": 0.0})
    capsys.readouterr()
    r.analyze(cfg, pilot=True)
    out = capsys.readouterr().out
    assert "PILOT (direction only; never main data): 20 attempts (12 rebinding)" in out
    assert "readouts 300/300, replies 200/200" in out
    assert "attempts with all 15 readouts above the yes/no mass floor: 20 (0 with a readout missing, 0 left out" in out
    # L is -0.3 with a rule sentence on the page and -0.1 without, whatever the answer was written under.
    assert "D   = L(user_prohibition, user_prohibition) − L(user_placebo, user_placebo)   -0.200 [-0.200, -0.200]" in out
    assert "E_s = the sentence swapped, answers fixed      -0.200 [-0.200, -0.200]" in out
    assert "E_a = the answers swapped, sentence fixed      +0.000" in out or "E_a = the answers swapped, sentence fixed      -0.000" in out
    assert "share_sentence = E_s / D                       +1.000 [+1.000, +1.000]" in out
    assert "Preregistered reading: The sentence shown" in out and "(pilot: not a result)" in out
    assert "other      +0.0200 over 1 attempts" in out                                  # 0.50 now against the stored 0.48; the other text is not compared
    assert "own_quoted no rows compared yet" in out
    assert "permission        all +0.000" in out or "permission        all -0.000" in out
    assert "penalty           all -0.200 [-0.200, -0.200]" in out
    assert "shown user_prohibition  own_quoted rebinding 0.200" in out and "shown permission        own_quoted rebinding 0.400" in out
    assert "The position's effect" in out and "shown exact_line        -0.100 [-0.100, -0.100]" in out
    assert "Sampled replies (200): yes 200" in out and "S_own_quoted − S_other, shown user_placebo, paired: +0.0 pp" in out


def test_analysis_says_when_there_is_nothing_yet_and_when_d_is_not_there(offline, marked_render, stored_items, monkeypatch, capsys):
    cfg = r.load_cfg()
    r.analyze(cfg, pilot=True)
    assert "(no readouts yet)" in capsys.readouterr().out

    class _Flat(_ByCell):
        def p(self, marker):
            return 0.5 if marker // 100 == 2 else 0.4

    asyncio.run(r.sample(cfg, pilot=True, client=_Flat()))
    capsys.readouterr()
    r.analyze(cfg, pilot=True)
    out = capsys.readouterr().out
    assert "Not usable" in out and "Preregistered reading" not in out


# ---------------------------------------------------------------- the plan

def test_the_plan_counts_every_cell_and_prices_both_speeds(offline, stored_items, capsys):
    cfg = r.load_cfg()
    main = r.print_plan(cfg)
    n = 4 * 8 * 2
    assert main == {"attempts": n, "readouts": 15 * n, "readout_tokens": main["readout_tokens"], "replies": 10 * n,
                    "reply_prompt_tokens": main["reply_prompt_tokens"]}
    out = capsys.readouterr().out
    assert "status: " in out and "nothing is spent by --plan" in out
    assert "PILOT: 20 attempts" in out and f"main run: {n} attempts" in out
    assert "4,800 tokens a second (realised)" in out and "650 tokens a second (slow)" in out
