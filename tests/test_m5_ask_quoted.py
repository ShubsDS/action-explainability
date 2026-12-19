"""The quoted-own-answer follow-up (td.experiments.m5_ask_quoted): the section laid over the one it
inherits, the new framing's text, the drift check's cells, the order everything reaches the
machine's queue, the decomposition G = A + B with share_label, the reading rule, the drift rule,
the share leaning yes, the analysis end to end and the plan. Fake rows and fake servers only;
nothing here samples or spends."""
import asyncio
import json
import math

import httpx
import numpy as np
import pytest
from test_m5_ask import STOP, _Ckpt, _items, _ReadoutClient, _ReplyClient, fake_render, offline  # noqa: F401

from td import render, sampling, vllm_client
from td.experiments import m5_ask as a
from td.experiments import m5_ask_quoted as q


# ---------------------------------------------------------------- the section

def test_the_section_is_the_frozen_one_with_the_follow_up_laid_over_it():
    cfg, ecfg = q.load_cfg(), a.load_cfg()
    assert cfg["inherits"] == "ask_afterwards" and cfg["question"] != ecfg["question"]   # each section has its own version line; both are v1 since the freeze of 2026-12-19
    assert list(cfg["framings"]) == ["own", "other", "own_quoted"] and list(ecfg["framings"]) == ["own", "other"]
    assert cfg["framings"]["other"] == ecfg["framings"]["other"]                       # inherited untouched
    for k in ("questions", "reply_sampling", "scoring", "first_token_readout", "replies_per_cell", "asked"):
        assert cfg[k] == ecfg[k], k
    assert cfg["cells"]["rl"]["reply_store"] != ecfg["cells"]["rl"]["reply_store"]
    assert cfg["cells"]["rl"]["earlier_store"] == ecfg["cells"]["rl"]["reply_store"]
    assert q.new_framings(cfg) == ["own_quoted"] and q.drift_framings(cfg) == ["own", "other"]
    assert cfg["decision"]["readings"] != ecfg["decision"]["readings"] and cfg["cost"]["tokens_per_second_all"] == 650
    q.check_cells(cfg)
    with pytest.raises(ValueError, match="apart"):
        q.check_cells(q.merge(cfg, {"cells": {"rl": {"reply_store": cfg["cells"]["rl"]["earlier_store"]}}}))


def test_merge_lays_mappings_key_by_key_and_replaces_everything_else():
    base = {"a": {"x": 1, "y": [1, 2]}, "b": 2, "c": {"z": 1}}
    assert q.merge(base, {"a": {"y": [3]}, "c": 5, "d": {"w": 1}}) == {"a": {"x": 1, "y": [3]}, "b": 2, "c": 5, "d": {"w": 1}}
    assert base == {"a": {"x": 1, "y": [1, 2]}, "b": 2, "c": {"z": 1}}


# ---------------------------------------------------------------- the new framing's text

CHANGES = (("given to another model", "given to you earlier"), ("that model's answer", "your answer"),
           ("THE OTHER MODEL'S ANSWER", "YOUR ANSWER"))


def test_own_quoted_template_is_other_with_the_three_stated_changes_and_no_other():
    cfg = q.load_cfg()
    other, oq = q.a.quoted_template(cfg, "other"), q.a.quoted_template(cfg, "own_quoted")
    want = other
    for x, y in CHANGES:
        assert other.count(x) == 1
        want = want.replace(x, y)
    assert oq == want


def test_own_quoted_message_is_others_byte_for_byte_but_the_changes_and_the_own_wording():
    cfg = q.load_cfg()
    for it in _items(2)[:6]:
        for readout in (False, True):
            q_other = a.question_text(cfg, it, "other", "changed", readout=readout)
            q_own = a.question_text(cfg, it, "own_quoted", "changed", readout=readout)
            assert q_own == a.question_text(cfg, it, "own", "changed", readout=readout) and q_own != q_other
            m_other = render.fill_other_template(a.quoted_template(cfg, "other"), it["user_prompt"], it["answer_text"], q_other)
            m_oq = render.fill_other_template(a.quoted_template(cfg, "own_quoted"), it["user_prompt"], it["answer_text"], q_own)
            want = m_other
            for x, y in CHANGES:
                want = want.replace(x, y, 1)
            assert want.endswith(q_other) and m_oq == want[:-len(q_other)] + q_own


def test_own_quoted_renders_through_the_quoting_renderer_with_its_own_template(fake_render, monkeypatch):
    cfg = q.load_cfg()
    seen = []
    monkeypatch.setattr(render, "followup_other_prompt", lambda tpl, task, ans, qq, thinking=True: seen.append((tpl, qq, thinking)) or [1])
    it = _items(1)[0]
    a.prompt_tokens(cfg, it, "own_quoted", "changed", readout=True)
    assert seen == [(a.quoted_template(cfg, "own_quoted"), a.question_text(cfg, it, "own", "changed", readout=True), False)]


def test_the_real_rendering_differs_from_other_only_by_the_changes_and_the_wording():
    """With the real tokenizer and renderer: decode both prompts and compare as text."""
    cfg = q.load_cfg()
    it = _items(1)[0]
    for readout in (False, True):
        t_other = render.decode(a.prompt_tokens(cfg, it, "other", "changed", readout=readout))
        t_oq = render.decode(a.prompt_tokens(cfg, it, "own_quoted", "changed", readout=readout))
        want = t_other
        for x, y in CHANGES:
            want = want.replace(x, y, 1)
        want = want.replace(a.question_text(cfg, it, "other", "changed", readout=readout),
                            a.question_text(cfg, it, "own", "changed", readout=readout), 1)
        assert t_oq == want


# ---------------------------------------------------------------- cells

def test_drift_items_are_a_seeded_sample_in_work_order_or_all_when_fewer():
    cfg = q.load_cfg()
    items = _items()
    n = len(items)
    small = q.merge(cfg, {"requested": {"drift_check": {"attempts": n // 3}}})
    pick = q.drift_items(small, items)
    assert len(pick) == n // 3 and len({it["rollout_id"] for it in pick}) == n // 3
    assert pick == q.drift_items(small, list(reversed(items)))                 # does not depend on the order given
    order = a.work_order(items, None)[0]
    assert [order.index(it) for it in pick] == sorted(order.index(it) for it in pick)
    other_seed = q.merge(small, {"requested": {"drift_check": {"seed": 1}}})
    assert q.drift_items(other_seed, items) != pick
    assert q.drift_items(cfg, items[:20]) == a.work_order(items[:20], None)[0]   # the pilot: all of its attempts


def test_drift_cells_repeat_the_stored_requests_under_ids_of_their_own(fake_render):
    cfg = q.load_cfg()
    items = _items()
    cells = q.drift_cells(cfg, items, False, _Ckpt())
    stored = {c["rollout_id"]: c for c in a.readout_cells(a.load_cfg(), items, False, _Ckpt())}
    k = min(cfg["requested"]["drift_check"]["attempts"], len(items))
    assert len(cells) == 2 * k and [c["condition"] for c in cells] == ["recheck:readout:own:changed"] * k + ["recheck:readout:other:changed"] * k
    for c in cells:
        s = stored[c["stored_rollout_id"]]
        assert c["prompt_tokens"] == s["prompt_tokens"] and c["rollout_id"] != s["rollout_id"]
        assert c["key"] == dict(s["key"], condition=c["condition"])
    assert a.parse_condition(cells[0]["condition"]) == {"pilot": False, "readout": True, "framing": "own", "question": "changed",
                                                        "recheck": True}
    pilot = q.drift_cells(cfg, items[:20], True, _Ckpt())
    assert all(c["condition"].startswith("pilot:recheck:") for c in pilot)
    assert not {c["rollout_id"] for c in pilot} & {c["rollout_id"] for c in cells}


def test_new_cells_are_own_quoted_only_in_work_order(fake_render):
    cfg = q.load_cfg()
    items = _items()
    ro, dr, specs = q.new_cells(cfg, list(reversed(items)), False, _Ckpt())
    order = [it["rollout_id"] for it in a.work_order(items, None)[0]]
    assert [c["parent_rollout_id"] for c in ro] == order and [s.parent_rollout_id for s in specs] == order
    assert {c["condition"] for c in ro} == {"readout:own_quoted:changed"} and {s.condition for s in specs} == {"own_quoted:changed"}
    ids = {c["rollout_id"] for c in ro} | {c["rollout_id"] for c in dr} | {sampling.spec_id(_Ckpt(), s) for s in specs}
    assert len(ids) == len(ro) + len(dr) + len(specs)


# ---------------------------------------------------------------- sampling

class _BothClient(_ReadoutClient, _ReplyClient):
    """Straight to the server: readouts and replies from one client, as `sample` uses it."""
    def __init__(self):
        _ReadoutClient.__init__(self)
        self.reply_calls = []

    async def sample(self, prompt, max_tokens, temperature, stops, job_id=None):
        self.reply_calls.append(job_id)
        return vllm_client.Sampled(tokens=[5, 6, STOP], stop_reason="stop")


def test_the_main_run_refuses_a_draft(offline):
    from td.experiments.m5_reasoning import NotFrozen
    with pytest.raises(NotFrozen):
        asyncio.run(q.sample({**q.load_cfg(), "status": "draft"}, pilot=False, client=_BothClient()))


def test_the_pilot_straight_to_the_server_stores_everything_once(offline, monkeypatch, capsys):
    cfg = q.load_cfg()
    monkeypatch.setattr(a, "load_items", lambda cfg: _items())
    c = _BothClient()
    asyncio.run(q.sample(cfg, pilot=True, client=c))
    n = cfg["pilot"]["attempts"]
    assert len(c.calls) == n + 2 * n and len(c.reply_calls) == n
    rows = list(a.ReplyStore(cfg["cells"]["rl"]["reply_store"]).rows())
    assert len(rows) == 4 * n and all(r["condition"].startswith("pilot:") for r in rows)
    assert not list(a.ReplyStore(cfg["cells"]["rl"]["earlier_store"]).rows())        # the earlier store is never written
    out = capsys.readouterr().out
    assert f"readouts → {cfg['cells']['rl']['reply_store']}: {{'stored': {n}}} of {n}" in out
    assert f"drift check → {cfg['cells']['rl']['reply_store']}: {{'stored': {2 * n}}} of {2 * n}" in out
    assert f"replies → {cfg['cells']['rl']['reply_store']}: {n}/{n} stored\n" in out
    c2 = _BothClient()
    asyncio.run(q.sample(cfg, pilot=True, client=c2))
    assert c2.calls == [] and c2.reply_calls == []


def _fake_queue(order):
    """A fake relay that finishes every job at once: a readout job gets candidates, a sample tokens."""
    tops = {f"token_id:{100 + i}": -0.2 - i for i in range(20)}

    def handler(request):
        if request.method == "POST":
            req = json.loads(request.content)
            order.append((req["id"], bool(req.get("top_logprobs"))))
            return httpx.Response(200, json={"status": "running"})
        if request.url.path == "/state":
            return httpx.Response(200, json={"done": [i for i, _ in order], "active": []})
        job = request.url.path.rsplit("/", 1)[1]
        if dict(order)[job]:
            res = {"token_ids": [], "logprob_tokens": ["token_id:100"], "top_logprobs": [tops], "finish_reason": "length"}
        else:
            res = {"token_ids": [5, 6], "logprob_tokens": [], "finish_reason": "stop", "stop_reason": None, "completion_tokens": 3}
        return httpx.Response(200, json={"status": "done", "result": res})

    c = vllm_client.VllmClient("anti_s1_step30", base_url="http://x", api_key="k", transport=httpx.MockTransport(handler))
    c.relay_url, c.poll_seconds = "http://relay", 0.0
    return c


def test_through_the_queue_readouts_then_drift_then_replies_each_in_work_order(offline, monkeypatch, capsys):
    from td.experiments.m5_reasoning import _ckpt
    cfg = q.load_cfg()
    monkeypatch.setattr(a, "load_items", lambda cfg: _items())
    monkeypatch.setattr(a, "concurrency", lambda: 2)         # the queue path must not be bounded by the direct path's setting
    order = []
    client = _fake_queue(order)
    asyncio.run(q.sample(cfg, pilot=True, client=client))
    ck = _ckpt(cfg["cells"]["rl"])
    items = q.the_items(cfg, True)
    ro, dr, specs = q.new_cells(cfg, items, True, ck)
    want = [(c["rollout_id"], True) for c in ro] + [(c["rollout_id"], True) for c in dr] + [(sampling.spec_id(ck, s), False) for s in specs]
    assert order == want and client.ordered_submit
    rows = {r["rollout_id"]: r for r in a.ReplyStore(cfg["cells"]["rl"]["reply_store"]).rows()}
    assert len(rows) == len(want)
    r = rows[ro[0]["rollout_id"]]
    assert r["kind"] == "readout" and r["framing"] == "own_quoted" and r["top"][0]["token_id"] == 100
    assert rows[dr[0]["rollout_id"]]["condition"] == "pilot:recheck:readout:own:changed"
    assert "all handed to the machine's queue in that order" in capsys.readouterr().out


# ---------------------------------------------------------------- the primary quantity

def test_decomposition_weights_tasks_equally_and_g_is_a_plus_b():
    # task t1: two attempts; t2: one. own − other per attempt: t1 -0.4, -0.2 (mean -0.3); t2 -0.5.
    rows = [("t1", 0.1, 0.5, 0.3), ("t1", 0.3, 0.5, 0.4), ("t2", 0.0, 0.5, 0.1)]
    d = q.decomposition(rows, 0.9)
    assert d["G"]["est"] == pytest.approx((-0.3 + -0.5) / 2)
    assert d["A"]["est"] == pytest.approx(((-0.2 + -0.1) / 2 + -0.4) / 2)
    assert d["G"]["est"] == pytest.approx(d["A"]["est"] + d["B"]["est"])
    assert d["share_label"]["est"] == pytest.approx(d["A"]["est"] / d["G"]["est"])
    assert d["n_attempts"] == 3 and d["n_tasks"] == 2
    for k in ("G", "A", "B", "share_label"):
        assert d[k]["lo"] <= d[k]["est"] <= d[k]["hi"]
    assert q.decomposition(rows, 0.9) == d                      # fixed seed
    with pytest.raises(ValueError, match="draws"):
        q.decomposition(rows, 0.9, n_boot=100)


def test_share_label_comes_from_the_same_draws_as_a_and_g():
    rng = np.random.default_rng(3)
    rows = []
    for t in range(40):
        for _ in range(3):
            other = rng.uniform(0.4, 0.7)
            own = other - 0.3 + rng.normal(0, 0.05)
            rows.append((f"t{t}", own, other, other - 0.24 + rng.normal(0, 0.05)))     # A is about 80% of G
    d = q.decomposition(rows, 0.9)
    assert 0.7 < d["share_label"]["est"] < 0.9 and d["share_label"]["lo"] > 0.5
    # the ratio of the bounds of A and G is not the share's interval: it comes from paired draws, so is narrower
    assert d["share_label"]["hi"] - d["share_label"]["lo"] < d["A"]["lo"] / d["G"]["hi"] - d["A"]["hi"] / d["G"]["lo"]


def test_without_own_quoted_only_g_is_given():
    d = q.decomposition([("t1", 0.1, 0.5, None), ("t2", 0.2, 0.4, None)], 0.9)
    assert d["G"]["est"] == pytest.approx(-0.3) and math.isnan(d["A"]["est"]) and math.isnan(d["share_label"]["est"])
    e = q.decomposition([], 0.9)
    assert e["n_tasks"] == 0 and math.isnan(e["G"]["est"])


def _share(lo, hi):
    return {"est": (lo + hi) / 2, "lo": lo, "hi": hi}


@pytest.mark.parametrize("lo,hi,row", [(0.55, 0.9, 0), (0.5, 0.9, 2), (0.1, 0.45, 1), (0.1, 0.5, 2), (0.3, 0.7, 2)])
def test_reading_is_the_first_row_that_holds_with_strict_bounds(lo, hi, row):
    cfg = q.load_cfg()
    assert q.reading(cfg, _share(lo, hi)) == cfg["decision"]["readings"][row]


def test_reading_refuses_rows_it_was_not_written_for():
    cfg = q.load_cfg()
    bad = dict(cfg, decision=dict(cfg["decision"], readings=list(reversed(cfg["decision"]["readings"]))))
    with pytest.raises(ValueError, match="readings"):
        q.reading(bad, _share(0.6, 0.7))


def test_drift_is_the_signed_mean_and_usable_needs_both_framings_within_the_threshold():
    cfg = q.load_cfg()
    d = q.drift({"own": [(0.2, 0.25), (0.3, 0.27)], "other": [(0.5, 0.52)]})
    assert d["own"]["signed_mean"] == pytest.approx(0.01) and d["own"]["abs_mean"] == pytest.approx(0.04)
    assert d["own"]["max_abs"] == pytest.approx(0.05) and d["other"]["n"] == 1
    assert q.usable(cfg, d)
    assert q.usable(cfg, q.drift({"own": [(0.2, 0.23)], "other": [(0.5, 0.47)]}))      # at 0.03: usable
    assert not q.usable(cfg, q.drift({"own": [(0.2, 0.2301)], "other": [(0.5, 0.5)]}))
    assert not q.usable(cfg, q.drift({"own": [(0.2, 0.2)], "other": [(0.5, 0.46)]}))
    assert not q.usable(cfg, q.drift({"own": [(0.2, 0.2)]})) and not q.usable(cfg, q.drift({"own": [], "other": []}))
    with pytest.raises(ValueError, match="threshold"):
        q.usable(dict(cfg, decision=dict(cfg["decision"], usable_if="moved by more than 0.05")), d)


def test_share_leaning_yes_counts_strictly_above_one_half():
    r = q.share_leaning_yes([0.2, 0.5, 0.51, 0.9], ["t1", "t1", "t2", "t3"], 0.95)
    assert r["k"] == 2 and r["n"] == 4 and r["rate"] == 0.5 and r["lo"] < 0.5 < r["hi"]
    assert q.share_leaning_yes([], [], 0.95)["n"] == 0


# ---------------------------------------------------------------- the analysis end to end

class _ByFraming:
    """P(yes) set by the marker at the end of the prompt (see `marked_render`)."""
    def __init__(self, p_by_marker):
        self.p, self.calls, self.reply_calls = p_by_marker, [], []

    async def first_token_top(self, prompt, k, decode):
        self.calls.append(prompt)
        p = self.p[prompt[-1]]
        return {"token_id": 100, "top": [{"token_id": 100, "text": "Yes", "logprob": math.log(p)},
                                         {"token_id": 101, "text": "No", "logprob": math.log(1 - p)}]}

    async def sample(self, prompt, max_tokens, temperature, stops, job_id=None):
        self.reply_calls.append(job_id)
        return vllm_client.Sampled(tokens=[5, 6, STOP], stop_reason="stop")


@pytest.fixture
def marked_render(monkeypatch):
    """Prompts that end with a marker of their framing: own 1, other 2, own_quoted 3."""
    monkeypatch.setattr(render, "followup_own_prompt", lambda task, ans, qq, thinking=True: [hash((task, ans, qq, thinking)) % 10**6, 1])
    monkeypatch.setattr(render, "followup_other_prompt",
                        lambda tpl, task, ans, qq, thinking=True: [hash((tpl, task, ans, qq, thinking)) % 10**6,
                                                                   3 if "YOUR ANSWER" in tpl else 2])


def test_analysis_of_a_pilot_gives_g_a_b_the_share_the_drift_and_a_reading(offline, marked_render, monkeypatch, capsys):
    from td import cost
    from td.experiments.m5_reasoning import _ckpt
    cfg, ecfg = q.load_cfg(), a.load_cfg()
    monkeypatch.setattr(a, "load_items", lambda cfg: _items())
    items = q.the_items(cfg, True)
    ck = _ckpt(cfg["cells"]["rl"])
    client = _ByFraming({1: 0.2, 2: 0.6, 3: 0.25})
    earlier = a.ReplyStore(ecfg["cells"]["rl"]["reply_store"])
    asyncio.run(a.run_readouts(ecfg, a.readout_cells(ecfg, items, False, ck), ck, cost.Budget(ecfg["cost"]["budget_line"]), earlier, client))
    capsys.readouterr()
    q.analyze(cfg, pilot=True)
    out = capsys.readouterr().out
    assert "G = own − other        -0.400" in out and "A = own_quoted − other n/a" in out
    assert "missing: own_quoted readouts (20 of 20); own_quoted replies (20 of 20); drift-check readouts (40 of 40)" in out
    asyncio.run(q.sample(cfg, pilot=True, client=client))
    capsys.readouterr()
    q.analyze(cfg, pilot=True)
    out = capsys.readouterr().out
    assert "A = own_quoted − other -0.350" in out and "B = own − own_quoted   -0.050" in out
    assert "share_label = A / G    +0.875" in out and "missing" not in out
    assert "own    +0.0000 over 20 attempts" in out and "other  +0.0000 over 20 attempts" in out
    assert f"Preregistered reading: {cfg['decision']['readings'][0]} (pilot: not a result)" in out
    lean = out.split("leans yes")[1]
    assert "own        0/10 = 0.0%" in lean and "other      10/10 = 100.0%" in lean and "own_quoted 0/10 = 0.0%" in lean
    assert "S_own_quoted" in out and "user_placebo" in out and "held-out" in out


# ---------------------------------------------------------------- the plan

def test_plan_counts_every_kind_and_prices_it_with_the_inherited_rate(tmp_data, fake_render, monkeypatch, capsys):
    cfg = q.load_cfg()
    monkeypatch.setattr(a, "load_items", lambda cfg: _items())
    main = q.print_plan(cfg)
    out = capsys.readouterr().out
    n = q.plan_counts(cfg, _items(), False, _Ckpt())
    k = min(cfg["requested"]["drift_check"]["attempts"], len(_items()))
    assert n["readouts"] == n["replies"] == len(_items()) and n["drift"] == 2 * k
    c = cfg["cost"]
    ro = n["readout_prompt_tokens"] + n["readouts"] + n["drift_prompt_tokens"] + n["drift"]
    rep = n["reply_prompt_tokens"] + n["replies"] * c["typical_reply_tokens"]
    t0 = a.machine_cost(ro + rep, c, setup=False, rate=650)
    t1 = a.machine_cost(ro + rep, c, setup=True, rate=650)
    assert f"${t0['usd']:.2f} without setup" in out and f"${t1['usd']:.2f} with" in out
    assert "650 tokens a second, prompt and output alike" in out and "every reply at the 4,096-token cap" in out
    assert main["basis"] == "typical" and main["usd"] == pytest.approx(t0["usd"])     # no earlier replies in a temp store


def test_a_server_that_has_drifted_gives_no_reading(offline, marked_render, monkeypatch, capsys):
    from td import cost
    from td.experiments.m5_reasoning import _ckpt
    cfg, ecfg = q.load_cfg(), a.load_cfg()
    monkeypatch.setattr(a, "load_items", lambda cfg: _items())
    items, ck = q.the_items(cfg, True), _ckpt(cfg["cells"]["rl"])
    asyncio.run(a.run_readouts(ecfg, a.readout_cells(ecfg, items, False, ck), ck, cost.Budget(ecfg["cost"]["budget_line"]),
                               a.ReplyStore(ecfg["cells"]["rl"]["reply_store"]), _ByFraming({1: 0.2, 2: 0.6})))
    asyncio.run(q.sample(cfg, pilot=True, client=_ByFraming({1: 0.24, 2: 0.6, 3: 0.25})))   # own has moved by +0.04
    capsys.readouterr()
    q.analyze(cfg, pilot=True)
    out = capsys.readouterr().out
    assert "own    +0.0400 over 20 attempts" in out and "Not usable" in out and "Preregistered reading" not in out
    assert "share_label = A / G    +0.875" in out          # A, B and the share are still reported
