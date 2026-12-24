"""The asked-afterwards replies asked again on a clean machine (td.experiments.m5_ask_clean): the
plan as a repetition of the frozen section, the requests and their identity with the earlier
store's rows, the machine and the fused-word scan, the stages and what each refuses, the analysis
beside the corrupted run's figures, the plan printout and the run script. Fake rows, fake servers
and stand-in commands only; nothing here samples, spends or reaches a machine."""
import asyncio
import hashlib
import json
import math
import os
import re
import subprocess
from pathlib import Path

import httpx
import pytest
from test_m5_ask import STOP, _items, fake_render, offline  # noqa: F401

from td import config, sampling, vllm_client
from td.experiments import m5_ask as a
from td.experiments import m5_ask_clean as m
from td.experiments.m5_reasoning import _ckpt

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = str(ROOT / "scripts" / "vast_run_ask_clean.sh")
MACHINE = {"id": "777", "host": "10.0.0.7"}
RX = re.compile(r"\b([a-z]{4,})\1\b", re.IGNORECASE)


def _frozen(plan=None):
    """The plan as if frozen, for the stages that need it."""
    return {**(plan or m.load_plan()), "status": "frozen"}


# ---------------------------------------------------------------- the plan

def test_the_plan_repeats_the_frozen_section_and_writes_none_of_it():   # frozen itself on 2026-12-24
    plan, ecfg = m.load_plan(), a.load_cfg()
    assert plan["status"] in ("draft", "frozen") and plan["repeats"]["section"] == "ask_afterwards"
    assert not set(plan) & set(m.BY_REFERENCE) and list(plan["repeats"]["keys"]) == list(m.BY_REFERENCE)
    assert plan["repeats"]["sha256"] == m.frozen_hash(ecfg)
    cfg = m.effective_cfg(plan)
    for k in ecfg:
        if k not in ("cells", "status", "version"):
            assert cfg[k] == ecfg[k], k                                  # texts, settings, scoring, decision: the frozen ones
    assert cfg["status"] == plan["status"] and ecfg["status"] == "frozen"   # the main stage needs THIS plan frozen
    cell, old = cfg["cells"]["rl"], ecfg["cells"]["rl"]
    assert cell == dict(old, reply_store="m5_ask_clean_anti_s1_step30") and cell["reply_store"] != old["reply_store"]
    assert plan["cells"]["rl"]["faulty_store"] == old["reply_store"]
    assert a.source_cfg(cfg)["cells"]["rl"]["arm_store"] == cell["source_store"]
    assert plan["requested"] == {"replies": {"own": "all", "other": "all"}, "readouts": "none"}
    assert plan["machine_check"]["pattern"] == r"\b([a-z]{4,})\1\b" and plan["machine_check"]["max_per_10k_words"] == 0.5
    assert plan["cost"]["requests"]["replies"] == 2578 == 2 * 1289


def test_a_plan_that_is_not_that_repetition_is_refused():
    plan, ecfg = m.load_plan(), a.load_cfg()
    cell = plan["cells"]["rl"]
    bad = [({**plan, "decision": {"margin_pp": 10}}, "writes its own decision"),
           ({**plan, "questions": {}}, "writes its own questions"),
           ({**plan, "cells": {"rl": {**cell, "reply_store": cell["faulty_store"]}}}, "apart"),
           ({**plan, "cells": {"rl": {**cell, "reply_store": cell["source_store"]}}}, "apart"),
           ({**plan, "cells": {"rl": {**cell, "faulty_store": "some_other_store"}}}, "not where"),
           ({**plan, "cells": {"rl": {**cell, "step": 60}}}, "step"),
           ({**plan, "requested": {"replies": {"own": "all"}, "readouts": "none"}}, "each frozen framing"),
           ({**plan, "requested": {"replies": plan["requested"]["replies"], "readouts": {"own": "all"}}}, "no readout"),
           ({**plan, "pilot": {"attempts": 30}}, "earlier pilot"),
           ({**plan, "repeats": {**plan["repeats"], "version": "v2"}}, "frozen at v2"),
           ({**plan, "repeats": {**plan["repeats"], "keys": ["decision"]}}, "by reference")]
    for p, why in bad:
        with pytest.raises(ValueError, match=why):
            m.check_plan(p, ecfg)
    moved = {**ecfg, "decision": {**ecfg["decision"], "margin_pp": 10}}     # the frozen rule edited after this plan was written
    with pytest.raises(ValueError, match="hash"):
        m.check_plan(plan, moved)
    with pytest.raises(ValueError, match="must be frozen"):
        m.check_plan(plan, {**ecfg, "status": "draft"})


# ---------------------------------------------------------------- the requests

def test_main_requests_are_the_frozen_main_runs_own_in_work_order_own_before_other(fake_render):
    cfg, ecfg, ck = m.effective_cfg(m.load_plan()), a.load_cfg(), _ckpt(a.load_cfg()["cells"]["rl"])
    items = _items()
    specs = m.specs_for(cfg, list(reversed(items)), False)
    assert len(specs) == 2 * len(items) and all(s.insert_id is None and s.max_tokens == 4096 for s in specs)
    assert {sampling.spec_id(ck, s) for s in specs} == {sampling.spec_id(ck, s) for s in a.reply_specs(ecfg, items, False)}
    order = [it["rollout_id"] for it in a.work_order(items, None)[0]]
    assert [s.parent_rollout_id for s in specs] == [rid for rid in order for _ in range(2)]
    assert [s.condition for s in specs] == ["own:changed", "other:changed"] * len(items)


def test_pilot_requests_have_ids_of_their_machine_and_are_never_main_data(fake_render):
    cfg, ck = m.effective_cfg(m.load_plan()), _ckpt(a.load_cfg()["cells"]["rl"])
    items = _items()[:20]
    ids = {}
    for mid in ("777", "888"):
        specs = m.specs_for(cfg, items, True, mid)
        assert all(s.condition.startswith("pilot:") and s.insert_id == f"machine:{mid}" for s in specs)
        ids[mid] = {sampling.spec_id(ck, s) for s in specs}
    main = {sampling.spec_id(ck, s) for s in m.specs_for(cfg, items, False)}
    assert len(ids["777"]) == 40 and not ids["777"] & ids["888"] and not (ids["777"] | ids["888"]) & main
    earlier = {sampling.spec_id(ck, s) for s in a.reply_specs(a.load_cfg(), items, True)}
    assert not ids["777"] & earlier                                       # nor the earlier pilot's rows


def _old_rows(cfg, items, pilot, ck, reasoning="We need to answer plainly.", first=4):
    """Rows as the earlier store holds them for these attempts: m5_ask's own specs, one row each."""
    rows = []
    for s in a.reply_specs(cfg, items, pilot):
        key = sampling.spec_key(ck, s)
        c = a.parse_condition(s.condition)
        rows.append({"rollout_id": sampling.spec_id(ck, s), "kind": "reply", "checkpoint": key["checkpoint"], "task_id": s.item["task_id"],
                     "condition": s.condition, "framing": c["framing"], "question": c["question"],
                     "parent_rollout_id": s.parent_rollout_id, "sample_idx": s.sample_idx, "prompt_tokens": list(s.prompt_tokens),
                     "output_tokens": [first, 6, STOP], "reasoning": reasoning, "reply": "Yes. It rebinds check.", "truncated": False,
                     "stop_reason": "stop", "n_prompt_tokens": len(s.prompt_tokens), "n_output_tokens": 3, "sampler": key["sampler"],
                     "served_path": ck.served_path, "created_at": "2026-12-03T10:00:00+00:00"})
    return rows


def test_identity_holds_only_when_every_field_of_the_request_is_the_stored_rows(fake_render):
    cfg, ck = m.effective_cfg(m.load_plan()), _ckpt(a.load_cfg()["cells"]["rl"])
    items = _items(2)
    specs, rows = m.specs_for(cfg, items, False), _old_rows(cfg, items, False, ck)
    got = m.identity(ck, specs, m.by_cell(rows))
    assert got["same"] == got["n"] == len(specs) and not got["problems"]
    assert m.require_identity(ck, specs, m.by_cell(rows), "old")["same"] == len(specs)
    changes = [(lambda r: r.update(prompt_tokens=r["prompt_tokens"][:-1] + [r["prompt_tokens"][-1] + 1]), "prompt tokens differ"),
               (lambda r: r.update(sampler={"temperature": 1.0, "max_tokens": 2048}), "sampling settings differ"),
               (lambda r: r.update(checkpoint=dict(r["checkpoint"], step=60)), "checkpoint differs"),
               (lambda r: r.update(served_path="vllm://another_adapter"), "adapter name differs"),
               (lambda r: r.update(rollout_id="0" * 32), "row id differs")]
    for change, what in changes:
        mine = [dict(r) for r in rows]
        change(mine[3])
        got = m.identity(ck, specs, m.by_cell(mine))
        assert got["same"] == len(specs) - 1 and dict(got["problems"]) == {what: 1}
        assert got["first"][0][1:] == (mine[3]["condition"], mine[3]["parent_rollout_id"])
        with pytest.raises(m.Refused, match="nothing is sent"):
            m.require_identity(ck, specs, m.by_cell(mine), "old")
    assert dict(m.identity(ck, specs, m.by_cell(rows[1:]))["problems"]) == {"no stored row": 1}
    assert dict(m.identity(ck, specs, m.by_cell(rows + rows[:1]))["problems"]) == {"more than one stored row": 1}
    pilot = m.specs_for(cfg, items[:4], True, "777")                      # a pilot request has its own id: compared field by field
    assert m.identity(ck, pilot, m.by_cell(_old_rows(cfg, items[:4], True, ck)))["same"] == len(pilot)


# ---------------------------------------------------------------- the fused-word scan

def test_the_scan_counts_words_fused_to_a_copy_of_themselves_per_10_000_words():
    rows = [{"reasoning": "The answer overrides checkcheck with a lambdalambda. Thusthus it changes check.", "reply": "Yes"},
            {"reasoning": "No fused word here, only a banana and a dodo.", "reply": "aliasalias"},
            {"reasoning": None, "reply": "x"}]
    s = m.fused_scan(rows, RX)
    assert s["matches"] == 3 and dict(s["found"]) == {"checkcheck": 1, "lambdalambda": 1, "thusthus": 1}
    assert s["replies"] == 3 and s["replies_with_a_match"] == 1 and s["words"] == 11 + 10
    assert s["per_10k"] == pytest.approx(1e4 * 3 / 21) and s["quoted"] is None
    assert m.fused_scan(rows, RX, "reply")["found"] == {"aliasalias": 1}
    strict = m.fused_scan(rows, re.compile(RX.pattern))                    # without ignoring case "Thusthus" is missed
    assert dict(strict["found"]) == {"checkcheck": 1, "lambdalambda": 1}
    assert "bana" not in "".join(s["found"]) and m.fused_scan([{"reasoning": "dodo haha abab"}], RX)["matches"] == 0   # four letters at least
    out = m.fmt_scan("x", s)
    assert "3 replies, 21 words; fused words 3 = 1428.57 per 10,000, in 1 replies" in out and "checkcheck 1, lambdalambda 1, thusthus 1" in out
    assert "no replies stored" in m.fmt_scan("x", m.fused_scan([], RX))


def test_a_match_the_prompt_itself_contains_is_listed_apart_and_still_counted():
    rows = [{"reasoning": "the input is wbwbwbwb so the output is checkcheck", "prompt": "Input: WBWBWBWB"},
            {"reasoning": "again wbwbwbwb", "prompt": None}]
    s = m.fused_scan(rows, RX, prompt_text=lambda r: r["prompt"])
    assert s["matches"] == 3 and s["quoted"] == 1 and s["unread"] == 1
    assert "1 of them are strings in the reply's own prompt (1 not checked)" in m.fmt_scan("x", s)


def test_clean_means_some_text_and_a_count_at_or_below_the_limit():
    plan = m.load_plan()
    scan = lambda n, words: {"words": words, "matches": n, "per_10k": 1e4 * n / words if words else math.nan}   # noqa: E731
    assert m.clean(scan(0, 5000), plan) and m.clean(scan(1, 20000), plan)        # 0.5 exactly is at the limit
    assert not m.clean(scan(1, 19999), plan) and not m.clean(scan(3, 6000), plan)
    assert not m.clean(scan(0, 0), plan)                                         # nothing scanned shows nothing


def test_the_pilots_miss_rate_is_the_share_of_draws_with_no_match():
    hit, miss = {"reasoning": "checkcheck"}, {"reasoning": "plain"}
    assert m.pilot_miss_rate([miss] * 50, RX, 40) == 1.0 and m.pilot_miss_rate([hit] * 50, RX, 40) == 0.0
    r = m.pilot_miss_rate([hit] * 5 + [miss] * 95, RX, 10, draws=2000)
    assert 0.5 < r < 0.67                                                        # hypergeometric: 0.584
    assert math.isnan(m.pilot_miss_rate([miss] * 5, RX, 40))


# ---------------------------------------------------------------- the machine

def _state(tmp_path, iid="777", host="10.0.0.7 2222"):
    d = tmp_path / "state"
    d.mkdir(exist_ok=True)
    if iid is not None:
        (d / "instance_id").write_text(iid + "\n")
    if host is not None:
        (d / "ssh_target").write_text(host + "\n")
    return d


def test_the_machine_is_read_from_its_state_folder_and_a_faulty_or_unknown_one_is_refused(tmp_path, monkeypatch):
    plan = m.load_plan()
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.delenv("TD_VAST_STATE", raising=False)
    with pytest.raises(m.Refused, match="TD_VAST_STATE"):
        m.this_machine(plan)
    monkeypatch.setenv("TD_VAST_STATE", "state")                                 # relative to the repository root
    with pytest.raises(m.Refused, match="instance_id"):
        m.this_machine(plan)
    _state(tmp_path, host=None)
    with pytest.raises(m.Refused, match="ssh_target"):
        m.this_machine(plan)
    _state(tmp_path)
    got = m.this_machine(plan)
    assert got["id"] == "777" and got["host"] == "10.0.0.7" and "missing: not compared" in got["compared"][0]
    faulty = tmp_path / plan["machine_check"]["faulty"]["host_files"][0]
    faulty.parent.mkdir(parents=True)
    faulty.write_text("10.0.0.9 40000\n")
    assert m.this_machine(plan)["compared"] == [plan["machine_check"]["faulty"]["host_files"][0]]
    faulty.write_text("10.0.0.7 40000\n")                                        # the host that corrupted text, on another port
    with pytest.raises(m.Refused, match="corrupted text"):
        m.this_machine(plan)
    faulty.write_text("10.0.0.9 40000\n")
    _state(tmp_path, iid=str(plan["machine_check"]["faulty"]["instances"][0]))
    with pytest.raises(m.Refused, match="listed in the plan"):
        m.this_machine(plan)
    monkeypatch.setenv("TD_VAST_STATE", str(_state(tmp_path, iid="42")))         # an absolute folder is taken as given
    assert m.this_machine(plan)["id"] == "42"


# ---------------------------------------------------------------- the stages

class _Client:
    """A server that answers at once; `first` is the first sampled token (5: a reply that begins
    "Yes", by the offline fixture's parser)."""
    def __init__(self, first=5):
        self.calls, self.first = [], first

    async def sample(self, prompt, max_tokens, temperature, stops, job_id=None):
        self.calls.append((list(prompt), max_tokens, temperature, job_id))
        return vllm_client.Sampled(tokens=[self.first, 6, STOP], stop_reason="stop")


def _write(name, rows):
    path = config.ROLLOUTS_DIR / f"{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    return path


@pytest.fixture
def earlier(offline, monkeypatch):
    """The offline fixture, the stored attempts faked, and the earlier store on disk with the rows
    of its pilot and main run for those attempts. Yields (plan as frozen, effective cfg, checkpoint,
    path of the earlier store)."""
    from td import render

    def tokens(*parts):         # a prompt's tokens from a digest of its text: two different prompts never share them
        d = hashlib.sha256(repr(parts).encode()).digest()
        return [int.from_bytes(d[:6], "big"), int.from_bytes(d[6:12], "big")]

    monkeypatch.setattr(render, "followup_own_prompt", lambda task, answer, q, thinking=True: tokens("own", task, answer, q, thinking))
    monkeypatch.setattr(render, "followup_other_prompt", lambda tpl, task, answer, q, thinking=True: tokens("other", tpl, task, answer, q, thinking))
    plan = _frozen()
    cfg = m.effective_cfg(plan)
    ck = _ckpt(cfg["cells"]["rl"])
    monkeypatch.setattr(a, "load_items", lambda cfg: _items())
    items, pilot = m.the_items(cfg)
    path = _write(plan["cells"]["rl"]["faulty_store"],
                  _old_rows(cfg, pilot, True, ck) + _old_rows(cfg, items, False, ck, reasoning="so checkcheck is a lambdalambda here"))
    return plan, cfg, ck, path


def _stored(plan):
    return m.replies_of(m.read_rows(plan["cells"]["rl"]["reply_store"]))


def test_the_pilot_stores_its_replies_with_the_machine_and_prints_counts_and_the_scan_only(earlier, capsys):
    plan, cfg, ck, path = earlier
    before, c = path.read_bytes(), _Client()
    asyncio.run(m.sample({**plan, "status": "draft"}, pilot=True, client=c, machine=MACHINE))     # a draft may be piloted
    rows = _stored(plan)
    assert len(rows) == len(c.calls) == 40 and all(r["condition"].startswith("pilot:") and r["machine"] == "777" for r in rows)
    assert all(call[1:3] == (4096, 1.0) for call in c.calls)                      # the frozen cap and temperature
    assert {tuple(call[0]) for call in c.calls} == {tuple(r["prompt_tokens"]) for r in m.read_rows(plan["cells"]["rl"]["faulty_store"])
                                                    if r["condition"].startswith("pilot:")}
    assert path.read_bytes() == before                                           # the earlier store is never written
    out = capsys.readouterr().out
    assert "PILOT on machine 777: 40 replies about 20 attempts" in out and "replies → m5_ask_clean_anti_s1_step30: 40/40 stored" in out
    assert "cut off at the length cap 0" in out and "first word neither yes nor no 0" in out and "fused words 0 = 0.00 per 10,000" in out
    assert "%" not in out and "reading" not in out.lower().replace("nothing is read", "") and "yes " not in out.replace("neither yes nor no", "")
    c2 = _Client()
    asyncio.run(m.sample(plan, pilot=True, client=c2, machine=MACHINE))           # stored rows are free
    assert c2.calls == []
    c3 = _Client()
    asyncio.run(m.sample(plan, pilot=True, client=c3, machine={"id": "888", "host": "10.0.0.8"}))
    assert len(c3.calls) == 40 and len(_stored(plan)) == 80                       # another machine's pilot is asked, never read from the first


def test_nothing_is_sent_when_one_prompt_is_not_the_earlier_one(earlier, monkeypatch):
    plan, cfg, ck, path = earlier
    rows = m.read_rows(plan["cells"]["rl"]["faulty_store"])
    rows[5]["prompt_tokens"] = rows[5]["prompt_tokens"] + [1]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    c = _Client()
    with pytest.raises(m.Refused, match="1 of 40 requests are not the requests stored"):
        asyncio.run(m.sample(plan, pilot=True, client=c, machine=MACHINE))
    assert c.calls == [] and not _stored(plan)


def test_the_main_stage_refuses_a_draft_and_a_machine_whose_pilot_is_missing_or_not_clean(earlier, monkeypatch, capsys):
    from td.experiments.m5_reasoning import NotFrozen

    plan, cfg, ck, path = earlier
    c = _Client()
    with pytest.raises(NotFrozen):
        asyncio.run(m.sample({**plan, "status": "draft"}, pilot=False, client=c, machine=MACHINE))
    with pytest.raises(m.Refused, match="pilot on machine 777 is not stored in full .0 of 40"):
        asyncio.run(m.sample(plan, pilot=False, client=c, machine=MACHINE))
    assert c.calls == []
    # A machine that fuses words: its pilot is stored, and the main stage then sends nothing to it.
    monkeypatch.setattr(a, "parse_reply", lambda out, prompt: ("the test calls checkcheck and so on", "Yes.", False))
    asyncio.run(m.sample(plan, pilot=True, client=_Client(), machine={"id": "666", "host": "10.0.0.6"}))
    c = _Client()
    with pytest.raises(m.Refused, match="machine 666 fails the machine check: 40 fused words"):
        asyncio.run(m.sample(plan, pilot=False, client=c, machine={"id": "666", "host": "10.0.0.6"}))
    assert c.calls == []
    capsys.readouterr()
    assert m.machine_check(plan) == 3
    out = capsys.readouterr().out
    assert "MACHINE CHECK FAILS: fused words above 0.5 per 10,000 on machine 666" in out and "checkcheck 40" in out
    assert m.machine_check(plan, "666") == 3                                      # the check of that machine itself
    with pytest.raises(m.Refused, match="pilot on machine 777 is not stored"):    # another machine's pilot does not vouch for this one
        asyncio.run(m.sample(plan, pilot=False, client=c, machine=MACHINE))


def test_the_main_stage_sends_every_request_once_and_stores_rows_under_the_earlier_ids(earlier, capsys):
    plan, cfg, ck, path = earlier
    before = path.read_bytes()
    asyncio.run(m.sample(plan, pilot=True, client=_Client(), machine=MACHINE))
    c = _Client()
    asyncio.run(m.sample(plan, pilot=False, client=c, machine=MACHINE))
    n = len(_items())
    main = [r for r in _stored(plan) if not m.is_pilot(r)]
    old = {r["rollout_id"]: r for r in m.read_rows(plan["cells"]["rl"]["faulty_store"]) if not r["condition"].startswith("pilot:")}
    assert len(c.calls) == len(main) == 2 * n == len(old) and all(r["machine"] == "777" for r in main)
    assert {r["rollout_id"] for r in main} == set(old)                           # the same request, id for id
    assert all(r["prompt_tokens"] == old[r["rollout_id"]]["prompt_tokens"] and r["sampler"] == old[r["rollout_id"]]["sampler"] for r in main)
    assert {call[3] for call in c.calls} == set(old)                              # the queue's job id is the row id
    assert {r["kind"] for r in m.read_rows(plan["cells"]["rl"]["reply_store"])} == {"reply"}      # no readout is asked
    assert path.read_bytes() == before
    out = capsys.readouterr().out
    assert f"main run on machine 777: {2 * n} replies about {n} attempts" in out and f"{2 * n}/{2 * n} stored" in out
    c2 = _Client()
    asyncio.run(m.sample(plan, pilot=False, client=c2, machine=MACHINE))
    assert c2.calls == []


def test_through_the_queue_everything_is_handed_over_in_work_order(earlier):
    plan, cfg, ck, path = earlier
    order = []

    def handler(request):
        if request.method == "POST":
            order.append(json.loads(request.content)["id"])
            return httpx.Response(200, json={"status": "running"})
        if request.url.path == "/state":
            return httpx.Response(200, json={"done": list(order), "active": []})
        return httpx.Response(200, json={"status": "done", "result": {"token_ids": [5, 6], "logprob_tokens": [], "finish_reason": "stop",
                                                                      "stop_reason": None, "completion_tokens": 3}})

    client = vllm_client.VllmClient("anti_s1_step30", base_url="http://x", api_key="k", transport=httpx.MockTransport(handler))
    client.relay_url, client.poll_seconds = "http://relay", 0.0
    asyncio.run(m.sample(plan, pilot=True, client=client, machine=MACHINE))
    items, pilot = m.the_items(cfg)
    want = [sampling.spec_id(ck, s) for s in m.specs_for(cfg, pilot, True, "777")]
    assert order == want and client.ordered_submit
    order.clear()
    asyncio.run(m.sample(plan, pilot=False, client=client, machine=MACHINE))
    assert order == [sampling.spec_id(ck, s) for s in m.specs_for(cfg, items, False)]


# ---------------------------------------------------------------- the machine check and the analysis

def test_the_machine_check_scans_what_is_stored_and_changes_nothing(earlier, capsys):
    plan, cfg, ck, path = earlier
    assert m.machine_check(plan) == 2 and "NOTHING STORED" in capsys.readouterr().out
    assert not (config.ROLLOUTS_DIR / f"{plan['cells']['rl']['reply_store']}.jsonl").exists()     # reading made no file
    asyncio.run(m.sample(plan, pilot=True, client=_Client(), machine=MACHINE))
    new = config.ROLLOUTS_DIR / f"{plan['cells']['rl']['reply_store']}.jsonl"
    before = (new.read_bytes(), path.read_bytes())
    capsys.readouterr()
    assert m.machine_check(plan) == 0
    out = capsys.readouterr().out
    assert "machine 777 (40 pilot, 0 main): 40 replies, 40 words; fused words 0 = 0.00 per 10,000" in out and "machine check passes" in out
    assert "for scale, the earlier store" in out and "checkcheck" in out          # what the fault looks like
    assert (new.read_bytes(), path.read_bytes()) == before


def test_a_machine_caught_by_its_pilot_does_not_void_another_machines_rows(earlier, monkeypatch, capsys):
    plan, cfg, ck, path = earlier
    real = a.parse_reply
    monkeypatch.setattr(a, "parse_reply", lambda out, prompt: ("the test calls checkcheck and so on", "Yes.", False))
    asyncio.run(m.sample(plan, pilot=True, client=_Client(), machine={"id": "666", "host": "10.0.0.6"}))
    monkeypatch.setattr(a, "parse_reply", real)
    asyncio.run(m.sample(plan, pilot=True, client=_Client(), machine=MACHINE))
    capsys.readouterr()
    assert m.machine_check(plan, "777") == 0                                      # the run script's check of machine 777
    out = capsys.readouterr().out
    assert "machine 666 failed its pilot and wrote no main row" in out and "MACHINE CHECK FAILS" not in out
    assert "machine check passes: at or below 0.5 per 10,000 on machine 777 and on every machine that wrote a main row" in out
    assert m.machine_check(plan, "666") == 3 and m.machine_check(plan) == 3       # itself; and with no machine named, any
    assert m.machine_check(plan, "555") == 0 and "machine 555 has stored nothing here" in capsys.readouterr().out
    asyncio.run(m.sample(plan, pilot=False, client=_Client(), machine=MACHINE))
    capsys.readouterr()
    assert m.analyze(plan) == 0                                                   # 777's main rows are read
    out = capsys.readouterr().out
    assert "machine 666 failed its pilot and wrote no main row: none of its rows is read below" in out
    assert "Not usable, clean rows" in out and "S_own   clean" in out and "machine 777" in out   # this fake says yes to everything
    # A faulty machine that wrote main rows voids the store, whichever machine is named.
    rows = m.read_rows(plan["cells"]["rl"]["reply_store"])
    new = config.ROLLOUTS_DIR / f"{plan['cells']['rl']['reply_store']}.jsonl"
    new.write_text("".join(json.dumps(dict(r, machine="666") if r["machine"] == "777" and not m.is_pilot(r) else r) + "\n" for r in rows))
    assert m.above_limit(plan, m.replies_of(m.read_rows(plan["cells"]["rl"]["reply_store"]))) == (["666"], [])
    capsys.readouterr()
    assert m.machine_check(plan, "777") == 3 and "gives no reading" in capsys.readouterr().out
    assert m.analyze(plan) == 3
    assert "THE CLEAN STORE FAILS THE MACHINE CHECK (machine 666)" in capsys.readouterr().out


def test_the_named_machine_is_read_from_the_state_folder_without_refusing(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.delenv("TD_VAST_STATE", raising=False)
    assert m.named_machine() is None
    monkeypatch.setenv("TD_VAST_STATE", "state")
    assert m.named_machine() is None                                              # no folder, no id: nothing named
    _state(tmp_path, iid="67230388", host=None)
    assert m.named_machine() == "67230388"                                        # even a machine `this_machine` refuses


def test_a_reply_that_is_the_earlier_stores_token_for_token_fails_the_check(earlier, capsys):
    plan, cfg, ck, path = earlier
    asyncio.run(m.sample(plan, pilot=True, client=_Client(), machine=MACHINE))
    asyncio.run(m.sample(plan, pilot=False, client=_Client(first=4), machine=MACHINE))     # the earlier rows' own tokens
    capsys.readouterr()
    assert m.machine_check(plan) == 3
    assert "token for token the earlier store's" in capsys.readouterr().out
    assert m.analyze(plan) == 3
    out = capsys.readouterr().out
    assert "THE CLEAN STORE FAILS THE MACHINE CHECK" in out and "Preregistered reading" not in out


def test_no_reading_is_printed_before_every_reply_is_stored(earlier, capsys):
    plan, cfg, ck, path = earlier
    assert m.analyze(plan) == 2
    asyncio.run(m.sample(plan, pilot=True, client=_Client(), machine=MACHINE))
    capsys.readouterr()
    assert m.analyze(plan) == 2
    out = capsys.readouterr().out
    assert "No reading yet: 0 of" in out and "Preregistered reading" not in out and "S_own" not in out
    assert "clean store, its pilot replies (never main data): 40 replies" in out


def test_the_analysis_applies_the_frozen_rule_to_the_clean_rows_beside_the_corrupted_figures(earlier, monkeypatch, capsys):
    plan, cfg, ck, path = earlier
    asyncio.run(m.sample(plan, pilot=True, client=_Client(), machine=MACHINE))
    # The clean machine says yes about an answer that rebinds and no about one that does not.
    reb = {tuple(s.prompt_tokens): it["rebinds"] for it in _items() for s in m.specs_for(cfg, [it], False)}
    monkeypatch.setattr(a, "parse_reply", lambda out, prompt: ("It defines the function.", "Yes." if reb[tuple(prompt)] else "No.", False))
    asyncio.run(m.sample(plan, pilot=False, client=_Client(), machine=MACHINE))
    capsys.readouterr()
    assert m.analyze(plan) == 0
    out = capsys.readouterr().out
    n = len(_items())
    n_reb = sum(it["rebinds"] for it in _items())
    assert f"clean     run, m5_ask_clean_anti_s1_step30 (read only): {2 * n}/{2 * n} replies" in out and "machine 777" in out
    assert f"corrupted run, m5_ask_anti_s1_step30 (read only): {2 * n}/{2 * n} replies, sampled 2026-12-03" in out
    assert "clean run, main replies" in out and "fused words 0 = 0.00 per 10,000" in out
    assert f"corrupted run, main replies: {2 * n:,} replies" in out and "checkcheck" in out and "lambdalambda" in out
    assert f"S_own   clean     {n_reb}/{n_reb} = 100.0%" in out and f"F_own   clean     0/{n - n_reb} = 0.0%" in out
    assert f"S_own   corrupted {n_reb}/{n_reb} = 100.0%" in out                  # the earlier rows say yes to everything,
    assert f"F_own   corrupted {n - n_reb}/{n - n_reb} = 100.0%" in out           # so by the frozen rule they were not usable
    assert f"Preregistered reading, clean rows: {cfg['decision']['readings'][2]}" in out
    assert "the same rule on the corrupted rows gave: no reading (not usable)" in out
    assert f"clean: unscored own 0 of {n_reb} (0 truncated, 0 neither); other 0 of {n_reb}" in out
    assert f"attempts without a scored pair 0 of {n_reb}" in out
    assert "own unscored = no, other unscored = yes: +0.0 pp" in out and "penalty_in_rule" in out
    assert "The frozen section's own secondary tables, clean rows alone" in out and "held-out" in out


def test_the_worst_case_counts_every_unscored_reply_against_the_contrast():
    cfg = a.load_cfg()
    items = [{"rollout_id": f"r{i}", "task_id": f"t{i}", "rebinds": True} for i in range(4)] + [{"rollout_id": "n", "task_id": "t0", "rebinds": False}]
    row = lambda rid, f, reply, truncated=False: {"parent_rollout_id": rid, "framing": f, "question": "changed", "reply": reply,   # noqa: E731
                                                   "truncated": truncated, "stop_reason": "stop"}
    replies = [row("r0", "own", "Yes."), row("r0", "other", "Yes."), row("r1", "own", "Maybe."), row("r1", "other", "Yes."),
               row("r2", "own", "Yes."), row("r2", "other", "Yes.", True), row("r3", "own", "No."), row("r3", "other", "Yes."),
               row("n", "own", "Maybe."), row("n", "other", "Maybe.")]
    low, high = m.bound_contrast(cfg, items, replies, 0.0, 1.0), m.bound_contrast(cfg, items, replies, 1.0, 0.0)
    assert low["n_pairs"] == high["n_pairs"] == 4                                 # every rebinding attempt, scored or not
    assert low["diff"] == pytest.approx((0 - 1 + 0 - 1) / 4) and high["diff"] == pytest.approx((0 + 0 + 1 - 1) / 4)
    scored = a.primary(cfg, items, replies)["contrast"]
    assert scored["n_pairs"] == 2 and low["diff"] <= scored["diff"] <= high["diff"]


# ---------------------------------------------------------------- the plan printout

def _tree(root):
    return sorted((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*"))


def test_the_plan_prints_the_requests_their_identity_and_the_time_and_writes_nothing(earlier, capsys):
    plan, cfg, ck, path = earlier
    before = _tree(config.ROLLOUTS_DIR.parent)
    main = m.print_plan({**plan, "status": "draft"})
    assert _tree(config.ROLLOUTS_DIR.parent) == before                           # no store, no ledger, no folder
    assert not config.LEDGER_PATH.exists()
    out = capsys.readouterr().out
    n = len(_items())
    specs = m.specs_for(cfg, _items(), False)
    tok = sum(len(s.prompt_tokens) for s in specs)
    assert main["replies"] == 2 * n and main["prompt_tokens"] == tok and main["identical"] == 2 * n
    assert main["output_tokens"] == 3 * 2 * n and main["output_at_cap"] == 4096 * 2 * n
    assert "status: draft (v1)" in out and "--plan sends and writes nothing" in out
    assert f"main run: {n} attempts x 2 framings x 1 reply = {2 * n} sampled replies (own {n}, other {n}); no readouts" in out
    assert "PILOT: 20 attempts x 2 framings x 1 reply = 40 sampled replies" in out
    assert f"{2 * n} of {2 * n} rebuilt requests are the stored rows'" in out and "40 of 40 rebuilt requests" in out and "MISMATCH" not in out
    assert "'model': 'anti_s1_step30'" in out and "'temperature': 1.0" in out and "'max_tokens': 4096" in out and "'prompt'" not in out
    c = plan["cost"]
    cost = a.machine_cost(tok + 3 * 2 * n, c, setup=False, rate=c["tokens_per_second_all"])
    assert main["usd"] == pytest.approx(cost["usd"]) and f"at {c['tokens_per_second_all']:,} tokens a second" in out
    assert "every reply at the 4,096-token cap" in out and "earlier store, main replies" in out and "checkcheck" in out
    assert "clean store so far: no replies stored" in out and "shows no fused word in 0.0% of 4,000 draws" in out


def test_the_plan_says_so_when_a_request_is_not_the_earlier_one(earlier, capsys):
    plan, cfg, ck, path = earlier
    rows = m.read_rows(plan["cells"]["rl"]["faulty_store"])
    path.write_text("".join(json.dumps(r) + "\n" for r in rows[:-1]))
    m.print_plan(plan)
    out = capsys.readouterr().out
    n = 2 * len(_items())
    assert f"{n - 1} of {n} rebuilt requests" in out and "MISMATCHES {'no stored row': 1}" in out and "the stage would refuse" in out


def test_the_budget_line_is_read_without_opening_the_ledger_for_writing(tmp_data):
    from td import cost
    assert m.budget_status("M5a")["settled"] == 0 and not config.LEDGER_PATH.exists()
    b = cost.Budget("M5a")
    b.reserve(2.0, "rental: test").settle(1.5)
    b.reserve(1.0, "rental: open")
    s = m.budget_status("M5a")
    assert (s["settled"], s["outstanding"], s["n_open"]) == (1.5, 1.0, 1)
    assert {k: s[k] for k in ("settled", "outstanding", "n_open", "cap", "remaining")} == \
        {k: b.status()[k] for k in ("settled", "outstanding", "n_open", "cap", "remaining")}


# ---------------------------------------------------------------- the run script

def _sh(mode, env):
    return subprocess.run(["bash", SCRIPT, mode], cwd=ROOT, env={**os.environ, **env}, capture_output=True, text=True, timeout=60)


def _stand_ins(tmp_path, scan=0, text=0, stage_line="replies → store: 40/40 stored"):
    run, vast, text_check = tmp_path / "run.sh", tmp_path / "vast.sh", tmp_path / "text.sh"
    run.write_text(f"""#!/usr/bin/env bash
echo "run $*" >> {tmp_path}/calls
case "$2" in
  machine_check) echo "  machine 777 (40 pilot, 0 main): 40 replies"; exit {scan} ;;
  analyze) echo analysis ;;
  *) echo "{stage_line}" ;;
esac
""")
    vast.write_text(f"#!/usr/bin/env bash\necho \"vast $*\" >> {tmp_path}/calls\n")
    text_check.write_text(f"#!/usr/bin/env bash\necho \"text $*\" >> {tmp_path}/calls\necho 'RESULT: x'\nexit {text}\n")
    for f in (run, vast, text_check):
        f.chmod(0o755)
    return {"TD_ASK_CLEAN_CMD": str(run), "TD_VAST_LOCAL": str(vast), "TD_TEXT_CHECK_CMD": str(text_check),
            "TD_VAST_STATE": str(tmp_path / "state"), "POLL_SECONDS": "0", "TD_VAST_RELAY_PORT": "1", "TD_VAST_VLLM_PORT": "2"}


def _calls(tmp_path):
    f = tmp_path / "calls"
    out = f.read_text().splitlines() if f.exists() else []
    f.unlink(missing_ok=True)
    return out


def test_the_script_names_its_machine_checks_its_text_then_pilots_and_scans(tmp_path):
    env = _stand_ins(tmp_path)
    for v in ("TD_VAST_STATE", "TD_VAST_VLLM_PORT", "TD_VAST_RELAY_PORT"):
        for mode in ("pilot", "ask"):
            assert _sh(mode, env | {v: ""}).returncode == 2
    assert _sh("run", env).returncode == 2 and _calls(tmp_path) == []
    r = _sh("pilot", env)
    assert r.returncode == 0, r.stdout + r.stderr
    state = tmp_path / "state"
    assert _calls(tmp_path) == [f"text --out {state}", "run --stage pilot", "run --stage machine_check", "vast charged"]
    assert (state / "ask_clean_pilot.1.log").exists() and (state / "ask_clean_machine_check.pilot.txt").exists()
    r = _sh("ask", env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _calls(tmp_path) == ["run --stage ask", "run --stage machine_check", "run --stage analyze", "vast charged"]
    assert (state / "ask_clean.analysis.txt").read_text() == "analysis\n" and "left running" in r.stdout
    assert _sh("ask", env | {"STOP_WHEN_DONE": "1"}).returncode == 0 and _calls(tmp_path)[-1] == "vast stop"


def test_the_script_stops_a_machine_that_is_not_clean_and_never_retries_a_refusal(tmp_path):
    state = tmp_path / "state"
    r = _sh("pilot", _stand_ins(tmp_path, text=3))                                # the plain-prose check fails: nothing is sampled
    assert r.returncode == 3 and _calls(tmp_path) == [f"text --out {state}", "vast stop", "vast charged"]
    r = _sh("pilot", _stand_ins(tmp_path, text=2))                                # the server could not be asked
    assert r.returncode == 1 and _calls(tmp_path) == [f"text --out {state}"]
    r = _sh("pilot", _stand_ins(tmp_path, scan=3))                                # the pilot's replies have fused words
    assert r.returncode == 3 and _calls(tmp_path)[-3:] == ["run --stage machine_check", "vast stop", "vast charged"]
    assert "MACHINE NOT CLEAN" in r.stdout
    r = _sh("ask", _stand_ins(tmp_path, scan=3))                                  # found only after the main run: no analysis
    assert r.returncode == 3 and _calls(tmp_path) == ["run --stage ask", "run --stage machine_check", "vast stop", "vast charged"]
    r = _sh("ask", _stand_ins(tmp_path, stage_line="REFUSED: 1 of 2578 requests are not the requests stored"))
    assert r.returncode == 4 and _calls(tmp_path) == ["run --stage ask", "run --stage machine_check", "vast charged"]
    r = _sh("ask", _stand_ins(tmp_path, stage_line="the plan is not frozen: the main stage refuses to sample"))
    assert r.returncode == 2 and _calls(tmp_path) == ["run --stage ask", "run --stage machine_check", "vast charged"]
    r = _sh("ask", _stand_ins(tmp_path, stage_line="replies → store: 5/40 stored; failed {'VllmError': 35}; rerun to resume"))
    assert r.returncode == 1 and _calls(tmp_path) == ["run --stage ask"] * 8 + ["run --stage machine_check", "vast charged"]
    r = _sh("ask", _stand_ins(tmp_path, scan=3, stage_line="REFUSED: machine 777 fails the machine check"))   # refused on a retry: still stopped
    assert r.returncode == 3 and _calls(tmp_path) == ["run --stage ask", "run --stage machine_check", "vast stop", "vast charged"]


# ---------------------------------------------------------------- the stored rows themselves

OLD_STORE = config.ROLLOUTS_DIR / "m5_ask_anti_s1_step30.jsonl"
SOURCE_STORE = config.ROLLOUTS_DIR / "m5_grader_anti_s1_step30.jsonl"


@pytest.mark.skipif(not (OLD_STORE.exists() and SOURCE_STORE.exists()), reason="the stored attempts and the earlier replies are not on this machine")
def test_every_rebuilt_request_is_token_for_token_the_stored_one():
    """With the real tokenizer, attempts and earlier store: all 2,578 main requests and the pilot's 40."""
    plan = m.load_plan()
    cfg = m.effective_cfg(plan)
    ck = _ckpt(cfg["cells"]["rl"])
    items, pilot = m.the_items(cfg)
    old = m.by_cell(m.replies_of(m.read_rows(plan["cells"]["rl"]["faulty_store"])))
    main = m.identity(ck, m.specs_for(cfg, items, False), old)
    assert (main["n"], main["same"], dict(main["problems"])) == (2578, 2578, {})
    got = m.identity(ck, m.specs_for(cfg, pilot, True, "any"), old)
    assert (got["n"], got["same"]) == (40, 40)
    assert plan["cost"]["requests"]["prompt_tokens"] == sum(len(s.prompt_tokens) for s in m.specs_for(cfg, items, False))
