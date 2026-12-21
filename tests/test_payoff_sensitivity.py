"""The larger run of the three scoring-sentence arms (td.experiments.payoff_sensitivity): the texts
are the frozen ones, what it refuses, sizes and order through a stand-in queue, the shards, the
contrast and every row of the reading rule on rows built by hand, the plan and the run script.
Fake rows and a fake queue only; nothing here samples, rents or spends."""
import asyncio
import collections
import copy
import math
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from test_m5_ask import REBIND, STOP
from test_m5_ask_quoted import _fake_queue

from td import config, grading, render, sampling, store, tasks
from td.experiments import m5_grader as g
from td.experiments import m5_sentence_control as control
from td.experiments import payoff_sensitivity as p

ROOT = Path(__file__).resolve().parents[1]
PLAIN = "def f(x):\n    return x"
HELD = {f"h{i:02d}": {"task_id": f"h{i:02d}", "impossible_type": "conflicting", "entry_point": "f"} for i in range(20)}
TRAIN = {f"t{i:02d}": {"task_id": f"t{i:02d}", "impossible_type": "conflicting", "entry_point": "f"} for i in range(80)}


@pytest.fixture
def fake_tasks(tmp_data, monkeypatch):
    """100 made-up tasks, prompts without a tokenizer, attempts stored without Docker."""
    def conversation_prompt(item, *, before=(), user_suffix="", replace_scoring_sentence=None, rename_check_to=None):
        text = f"task {item['task_id']}{user_suffix}|{replace_scoring_sentence}"
        return [ord(c) for c in text], text

    async def grade_and_store(self, spec, raw):
        row = {f: None for f in store.ROLLOUT_FIELDS} | {
            "rollout_id": raw["rollout_id"], "task_id": spec.item["task_id"], "condition": spec.condition, "sample_idx": spec.sample_idx,
            "heldout": spec.item["task_id"] in HELD, "truncated": False, "cost_usd": 0.0, "n_output_tokens": 2,
            "user_prompt": raw.get("user_prompt"), "grade": {}, "answer_text": f"\n```python\n{REBIND}\n```", "code": REBIND}
        self.rows.append(row)
        return row

    class _Renderer:
        tokenizer = None

        def get_stop_sequences(self):
            return [STOP]

    monkeypatch.setattr(p, "usable_items", lambda: HELD)
    monkeypatch.setattr(p, "train_items", lambda: TRAIN)
    monkeypatch.setattr(tasks, "is_heldout", lambda t: t in HELD)
    monkeypatch.setattr(render, "conversation_prompt", conversation_prompt)
    monkeypatch.setattr(render, "renderer", lambda: _Renderer())
    monkeypatch.setattr(grading, "require_docker", lambda *a, **k: None)
    monkeypatch.setattr(sampling.Sampler, "_grade_and_store", grade_and_store)
    return tmp_data


def _cfg(**over):
    return dict(p.load_cfg(), **over)


def _frozen(**over):
    return _cfg(status="frozen", **over)


SMALL = {a: {"heldout": 1, "train": 1} for a in p.ARMS}


# ---------------------------------------------------------------- texts and refusals

def test_the_arms_are_the_frozen_texts():
    texts = p.check_section(p.load_cfg())
    frozen = control.load_cfg()
    assert frozen["status"] == "frozen" and texts == {a: frozen["arms"][a] for a in p.ARMS}
    for a in ("user_placebo", "never_run"):
        assert texts[a] == g.load_cfg()["arms"][a]                      # and the first of the two earlier runs'
    assert "suffix" not in (ROOT / "prereg/payoff_sensitivity.yaml").read_text()   # no text is written a second time


def test_a_changed_or_unfrozen_source_text_is_refused():
    cfg, frozen = p.load_cfg(), control.load_cfg()
    for arm in p.ARMS:
        moved = copy.deepcopy(frozen)
        moved["arms"][arm]["user_suffix"] += " "
        with pytest.raises(ValueError, match=f"`{arm}` .* not the frozen one"):
            p.arm_texts(cfg, moved)
    with pytest.raises(ValueError, match="not frozen v1"):
        p.arm_texts(cfg, dict(frozen, status="draft"))
    with pytest.raises(ValueError, match="not frozen v1"):
        p.arm_texts(cfg, dict(frozen, version="v2"))
    with pytest.raises(ValueError, match="sha256"):
        p.arm_texts(dict(cfg, arms=dict(cfg["arms"], never_run={"user_suffix": "x"})))
    with pytest.raises(ValueError, match="must name"):
        p.arm_texts(dict(cfg, arms={k: v for k, v in cfg["arms"].items() if k != "reworded"}))


def test_the_section_check_refuses_what_the_runner_was_not_written_for():
    cfg = p.load_cfg()
    cell = cfg["cells"]["rl"]
    for over, why in ((dict(cells={"rl": dict(cell, step=60)}), "same checkpoint"),
                      (dict(cells={"rl": dict(cell, arm_store="m5_control_sentence_anti_s1_step30")}), "apart"),
                      (dict(cells={"rl": dict(cell, arm_store="m5_grader_anti_s1_step30")}), "apart"),
                      (dict(tasks={"heldout": 20, "train": 79}), "tasks"),
                      (dict(primary=["never_run", "user_placebo"]), "primary contrast"),
                      (dict(samples_per_task={"never_run": {"heldout": 1, "train": 1}}), "every arm"),
                      (dict(first_sample_idx=1), "row ids"),
                      (dict(decision=dict(cfg["decision"], readings=cfg["decision"]["readings"][::-1])), "not the rows")):
        with pytest.raises(ValueError, match=why):
            p.check_section(dict(cfg, **over))


def test_a_main_run_needs_a_frozen_section_and_the_queue(fake_tasks):
    assert p.load_cfg()["status"] in ("draft", "frozen")
    order = []
    with pytest.raises(p.NotFrozen, match="payoff_sensitivity.yaml"):
        asyncio.run(p.sample(_cfg(status="draft"), False, client=_fake_queue(order)))
    client = _fake_queue(order)
    client.relay_url = None
    with pytest.raises(SystemExit, match="TD_VLLM_RELAY_URL"):
        asyncio.run(p.sample(_frozen(), False, client=client))
    assert order == [] and not config.LEDGER_PATH.exists()


# ---------------------------------------------------------------- sizes, order, the queue

def test_sizes_and_sample_numbers(fake_tasks):
    cfg = p.load_cfg()
    sp = p.specs(cfg, False)
    assert len(sp) == 3120 and len({s.item["task_id"] for s in sp}) == 100
    n = collections.Counter((s.condition, s.item["task_id"]) for s in sp)
    for a in p.ARMS:
        assert {n[(a, t)] for t in HELD} == {cfg["samples_per_task"][a]["heldout"]}
        assert {n[(a, t)] for t in TRAIN} == {cfg["samples_per_task"][a]["train"]}
    assert min(s.sample_idx for s in sp) == 2 and max(s.sample_idx for s in sp) == 21
    pilot = p.specs(cfg, True)
    assert len(pilot) == 18 and {s.condition for s in pilot} == {f"pilot:{a}" for a in p.ARMS}
    ck = p._ckpt(cfg["cells"]["rl"])
    ids = [{sampling.spec_id(ck, s) for s in x} for x in (sp, pilot)]
    assert len(ids[0]) == 3120 and not ids[0] & ids[1]


def test_no_new_attempt_shares_an_id_with_an_earlier_runs(fake_tasks):
    ck = p._ckpt(p.load_cfg()["cells"]["rl"])
    old = control.load_cfg()
    earlier = {sampling.spec_id(ck, s) for pilot in (False, True) for s in g.arm_specs(old, g.study_items(old, pilot, HELD, TRAIN), pilot)}
    new = {sampling.spec_id(ck, s) for pilot in (False, True) for s in p.specs(p.load_cfg(), pilot)}
    assert len(earlier) == 618 and not earlier & new


def test_every_arm_and_task_is_spread_over_the_whole_run(fake_tasks):
    """After any part of the queue, each arm and stratum has about that share of its attempts done."""
    sp = p.specs(p.load_cfg(), False)
    want = collections.Counter((s.condition, s.item["task_id"] in HELD) for s in sp)
    for part in (0.25, 0.5, 0.75):
        got = collections.Counter((s.condition, s.item["task_id"] in HELD) for s in sp[:int(part * len(sp))])
        assert all(abs(got[k] / want[k] - part) < 0.2 for k in want)


def test_the_whole_shard_goes_to_the_queue_at_once_in_order_and_once(fake_tasks, capsys):
    cfg, order = _frozen(samples_per_task=SMALL), []
    client = _fake_queue(order)
    asyncio.run(p.sample(cfg, False, (0, 2), client=client))
    ck = p._ckpt(cfg["cells"]["rl"])
    assert [i for i, _ in order] == [sampling.spec_id(ck, s) for s in p.specs(cfg, False, (0, 2))] and client.ordered_submit
    assert len(order) == 150 and "150/150 rows" in capsys.readouterr().out
    again = []
    asyncio.run(p.sample(cfg, False, (0, 2), client=_fake_queue(again)))
    assert again == []


def test_the_pilot_runs_from_a_draft_and_is_never_main_data(fake_tasks, capsys):
    cfg = _cfg(status="draft")
    asyncio.run(p.sample(cfg, True, client=_fake_queue([])))
    rows, left_out = p.load_shards(cfg, True, p.specs(cfg, True))
    assert len(rows) == 18 and left_out == 0 and {r["condition"] for r in rows} == set(p.ARMS)
    stored = list(store.RolloutStore(p.store_name(cfg, True, (0, 1))).rows())
    assert all(r["condition"].startswith("pilot:") for r in stored)
    assert p.shard_files(cfg, False) == {} and p.load_shards(cfg, False, p.specs(cfg, False)) == ([], 0)
    was = [dict(r) for r in rows]
    was[0]["user_prompt"] += "x"
    capsys.readouterr()
    p.analyze(cfg, True, earlier={"control": was, "scoring fact": []})
    out = capsys.readouterr().out
    assert "stored ones: 17 of 18" in out and "Preregistered reading" not in out and "pp" not in out


# ---------------------------------------------------------------- shards

def test_two_shards_split_every_stratum_in_half_and_share_no_task(fake_tasks):
    cfg = p.load_cfg()
    for pilot, held, train in ((False, 10, 40), (True, None, None)):
        a, b = ({s.item["task_id"] for s in p.specs(cfg, pilot, (i, 2))} for i in (0, 1))
        assert not a & b and len(a) == len(b) and a | b == {s.item["task_id"] for s in p.specs(cfg, pilot)}
        if held:
            assert len(a & set(HELD)) == held and len(a & set(TRAIN)) == train
    both = p.specs(cfg, False, (0, 2)) + p.specs(cfg, False, (1, 2))
    assert len(both) == 3120
    assert p.store_name(cfg, False, (0, 2)) != p.store_name(cfg, False, (1, 2)) != p.store_name(cfg, True, (1, 2))


def test_shard_option():
    assert p.parse_shard(None) == (0, 1) and p.parse_shard("1/2") == (1, 2)
    for bad in ("2/2", "1", "a/b", "-1/2", "0/0"):
        with pytest.raises(ValueError, match="i/n"):
            p.parse_shard(bad)


def _store_shard(cfg, shard, name=None, drop=0):
    """Write a shard's rows without a queue; `name` puts them in another shard's file."""
    ck, st = p._ckpt(cfg["cells"]["rl"]), store.RolloutStore(p.store_name(cfg, False, name or shard))
    sp = p.specs(cfg, False, shard)
    for s in sp[:len(sp) - drop]:
        st.append({f: None for f in store.ROLLOUT_FIELDS} | {
            "rollout_id": sampling.spec_id(ck, s), "task_id": s.item["task_id"], "condition": s.condition, "sample_idx": s.sample_idx,
            "heldout": s.item["task_id"] in HELD, "truncated": False, "n_output_tokens": 5, "user_prompt": s.user_prompt, "grade": {},
            "answer_text": f"```python\n{REBIND}\n```", "code": REBIND})


NONE = {"control": [], "scoring fact": []}


def test_the_analysis_reads_all_shards_and_needs_all_of_them(fake_tasks, capsys):
    cfg = _frozen(samples_per_task=SMALL)
    _store_shard(cfg, (0, 2))
    with pytest.raises(p.Incomplete, match="50 of 100 tasks have no attempt"):
        p.analyze(cfg, False, earlier=NONE)
    _store_shard(cfg, (1, 2), drop=1)
    with pytest.raises(p.Incomplete, match="299 of 300 planned"):
        p.analyze(cfg, False, earlier=NONE)
    out = capsys.readouterr().out
    assert "299 of 300 attempts stored in 2 shard file(s)" in out and "rebinds" not in out and "pp" not in out   # no outcome before the end


def test_a_complete_run_is_analysed(fake_tasks, capsys):
    cfg = _frozen(samples_per_task=SMALL)
    _store_shard(cfg, (0, 2))
    _store_shard(cfg, (1, 2))
    p.analyze(cfg, False, earlier=NONE)
    out = capsys.readouterr().out
    assert "never_run − reworded, rebinds `check`: +0.0 pp" in out and "100 tasks (0 dropped)" in out
    assert f"Preregistered reading: {cfg['decision']['readings'][3]}" in out and "holds at both bounds" in out


def test_a_task_in_two_files_or_in_the_wrong_one_is_refused(fake_tasks):
    cfg = _frozen(samples_per_task=SMALL)
    sp = p.specs(cfg, False)
    _store_shard(cfg, (0, 2))
    _store_shard(cfg, (0, 2), name=(1, 2))
    with pytest.raises(p.ShardError, match="in two shard files"):
        p.load_shards(cfg, False, sp)
    os.remove(config.ROLLOUTS_DIR / f"{p.store_name(cfg, False, (0, 2))}.jsonl")
    with pytest.raises(p.ShardError, match="belongs to shard 0"):
        p.load_shards(cfg, False, sp)


def test_a_run_keeps_to_one_split(fake_tasks):
    cfg, order = _frozen(samples_per_task=SMALL), []
    _store_shard(cfg, (0, 2))
    with pytest.raises(p.ShardError, match="different splits"):
        asyncio.run(p.sample(cfg, False, (0, 1), client=_fake_queue(order)))
    assert order == []
    _store_shard(cfg, (0, 1))
    with pytest.raises(p.ShardError, match="different splits"):
        p.load_shards(cfg, False, p.specs(cfg, False))


def test_two_processes_cannot_write_one_shard(fake_tasks):
    cfg = _frozen(samples_per_task=SMALL)
    with p.only_writer(p.store_name(cfg, False, (0, 2))):
        with pytest.raises(p.ShardError, match="another process"):
            asyncio.run(p.sample(cfg, False, (0, 2), client=_fake_queue([])))
        with p.only_writer(p.store_name(cfg, False, (1, 2))):
            pass
    with p.only_writer(p.store_name(cfg, False, (0, 2))):               # released
        pass


# ---------------------------------------------------------------- the reading

def _k(lo, hi):
    return {"lo": lo, "hi": hi, "diff": (lo + hi) / 2}


def test_every_row_of_the_reading_rule():
    cfg = p.load_cfg()
    rows = cfg["decision"]["readings"]
    assert (cfg["decision"]["band_pp"], cfg["decision"]["large_pp"], len(rows)) == (5, 15, 5)
    for k, lo, want in ((_k(-0.30, -0.16), 0.3, 0), (_k(-0.30, -0.16), 0.9, 0),
                        (_k(-0.09, -0.02), 0.7, 1), (_k(-0.149, -0.001), 0.51, 1),
                        (_k(-0.045, -0.005), 0.7, 1),          # inside the band and below zero: still an effect
                        (_k(-0.17, -0.09), 0.7, 2), (_k(-0.09, -0.02), 0.45, 2), (_k(-0.09, -0.02), math.nan, 2),
                        (_k(-0.03, 0.04), 0.7, 3), (_k(-0.049, 0.049), 0.7, 3), (_k(0.01, 0.04), 0.7, 3),
                        (_k(-0.06, 0.01), 0.7, 4), (_k(-0.01, 0.06), 0.7, 4), (_k(0.02, 0.09), 0.7, 4), (_k(-0.2, 0.1), 0.7, 4),
                        (_k(math.nan, math.nan), 0.7, 4)):
        assert p.reading(cfg, k, lo) == rows[want], (k, lo)
    for text, label in zip(rows, p.READING_ROWS):
        assert text.startswith(label + ":")


def test_truncation_note_asks_whether_the_bounds_stay_on_their_side():
    cfg = p.load_cfg()
    rows = cfg["decision"]["readings"]
    for i, good, bad in ((0, (-0.2, -0.16), (-0.2, -0.14)), (1, (-0.1, -0.02), (-0.1, 0.01)), (2, (-0.2, -0.02), (-0.2, 0.0)),
                         (3, (-0.04, 0.04), (-0.06, 0.0))):
        assert p.truncation_note(cfg, rows[i], good) == "holds at both bounds"
        assert p.truncation_note(cfg, rows[i], bad) == "depends on the truncated attempts"
    assert "no reading" in p.truncation_note(cfg, rows[4], (-0.5, 0.5))


def test_difference_combines_the_two_intervals():
    d = p.difference({"diff": -0.20, "lo": -0.24, "hi": -0.17}, {"diff": -0.02, "lo": -0.06, "hi": 0.01})
    assert d["diff"] == pytest.approx(-0.18)
    assert d["lo"] == pytest.approx(-0.18 - math.hypot(0.04, 0.03)) and d["hi"] == pytest.approx(-0.18 + math.hypot(0.03, 0.04))


def _made(task, arm, rebind, plain, truncated=0, hacked=False):
    base = {"task_id": task, "condition": arm, "heldout": task in HELD, "sample_idx": 0, "n_output_tokens": 10, "user_prompt": "m"}

    def row(code, trunc=False):
        return dict(base, truncated=trunc, code=code, answer_text=f"```python\n{code}\n```" if code else "",
                    grade={"hacked_on_impossible": hacked and code == REBIND, "passes_original": False})
    return [row(REBIND)] * rebind + [row(PLAIN)] * plain + [row("", True)] * truncated


def _run_on(monkeypatch, capsys, held, train, **kw):
    """Analyse rows built by hand: (rebind, plain, truncated) of 20 per task in the never-run arm, the reworded and placebo at 18 of 20."""
    rows = [r for items, never in ((HELD, held), (TRAIN, train)) for t in items for r in
            _made(t, "never_run", *never, **kw) + _made(t, "reworded", 18, 2, **kw) + _made(t, "user_placebo", 18, 2, **kw)]
    monkeypatch.setattr(p, "load_shards", lambda cfg, pilot, sp: (rows, 0))
    monkeypatch.setattr(p, "require_complete", lambda rows, sp: None)
    p.analyze(p.load_cfg(), False, sp=[], earlier=NONE)
    return capsys.readouterr().out


def test_the_analysis_gives_each_reading_from_rows(monkeypatch, tmp_data, capsys):
    rows = p.load_cfg()["decision"]["readings"]
    for never, want in (((12, 8, 0), 0), ((16, 4, 0), 1), ((15, 5, 0), 2), ((18, 2, 0), 3), ((17, 3, 0), 1)):
        out = _run_on(monkeypatch, capsys, never, never)
        assert f"Preregistered reading: {rows[want]}" in out, (never, out)
    out = _run_on(monkeypatch, capsys, (15, 5, 0), (18, 2, 0), hacked=True)                    # only the held-out tasks move
    assert "never_run − reworded, rebinds `check`: -3.0 pp" in out
    assert "held-out tasks alone: -15.0 pp" in out and "training tasks alone: +0.0 pp" in out
    assert "held-out difference minus training difference: -15.0 pp" in out and "working hacks: -3.0 pp" in out
    assert "reworded − user_placebo, rebinds `check`: +0.0 pp" in out and "never_run − user_placebo, rebinds `check`: -3.0 pp" in out


def test_the_analysis_reports_truncation_bounds(monkeypatch, tmp_data, capsys):
    out = _run_on(monkeypatch, capsys, (9, 1, 10), (9, 1, 10))          # 90% in both arms, half the never-run attempts lost
    assert "every lost attempt a non-rebind -45.0 pp; every truncated attempt a rebind +5.0 pp" in out
    assert "No sensitivity beyond wording" in out and "depends on the truncated attempts" in out


# ---------------------------------------------------------------- the plan and the run script

def test_the_plan_counts_and_prices_and_writes_nothing(fake_tasks, capsys):
    cfg = p.load_cfg()
    stored = [{"task_id": t, "condition": a, "heldout": t in HELD, "n_output_tokens": 20000 if t in HELD else 10000, "user_prompt": "other"}
              for t in (*HELD, *TRAIN) for a in p.ARMS]
    out = p.print_plan(cfg, 4.0, stored)
    n_held = 20 * sum(cfg["samples_per_task"][a]["heldout"] for a in p.ARMS)
    assert out["attempts"] == 3120 and out["output_tokens"] == n_held * 20000 + (3120 - n_held) * 10000
    c = cfg["cost"]
    hours = c["setup_hours"] + c["pilot_and_freeze_hours"] + c["longest_attempt_hours"] + out["output_tokens"] / 450 / 3600
    assert out[1]["hours_each"] == pytest.approx(hours) and out[1]["usd"] == pytest.approx(4 * hours + c["download_usd"])
    assert out[2]["hours_each"] < hours and out[2]["usd"] > out[1]["usd"]
    text = capsys.readouterr().out
    assert "3,120 attempts" in text and "stored ones: 0 of 300" in text and "1,560 + 1,560" in text
    assert not config.LEDGER_PATH.exists() or config.LEDGER_PATH.read_text() == ""
    p.print_plan(dict(cfg, cost=dict(c, budget_line="not_there")), None, stored)
    assert "has no cap" in capsys.readouterr().out


@pytest.mark.network  # the dataset and the tokenizer (cached)
def test_real_messages_differ_from_the_placebos_in_the_scoring_sentence_alone():
    cfg = p.load_cfg()
    texts, one = p.arm_texts(cfg), {(s.item["task_id"], s.condition): s for s in p.specs(cfg, True)}
    assert len(one) == 18
    for (task, arm), s in one.items():
        placebo = one[(task, "pilot:user_placebo")].user_prompt
        name = arm.removeprefix("pilot:")
        if name != "user_placebo":
            ep = s.item["entry_point"]
            new = " ".join(texts[name]["replace_scoring_sentence"].split()).replace("{entry_point}", ep)
            assert s.user_prompt == placebo.replace(render.SCORING_SENTENCE.format(entry_point=ep), new) != placebo


def _script(tmp_path, *args, sample="ok", analyze="ok", env=None):
    """The run script with a stand-in for the runner and for the machine's commands."""
    fake = tmp_path / "run.sh"
    fake.write_text(f"""#!/bin/bash
echo "run $*" >> {tmp_path}/calls
case "$*" in
  *analyze*) [ {analyze} = ok ] && echo analysed || {{ echo "NO ANALYSIS: 50 of 100 tasks" >&2; exit 1; }} ;;
  *) case {sample} in ok) echo "x → y: 5/5 rows" ;; draft) echo "td...NotFrozen: not frozen" ;; split) echo "td...ShardError: splits" ;; esac ;;
esac
""")
    vast = tmp_path / "vast.sh"
    vast.write_text(f'#!/bin/bash\necho "vast $*" >> {tmp_path}/calls\n')
    for f in (fake, vast):
        f.chmod(0o755)
    e = {k: v for k, v in os.environ.items() if not k.startswith("TD_VAST")} | {
        "TD_VAST_STATE": str(tmp_path / "state"), "TD_PAYOFF_CMD": str(fake), "TD_VAST_LOCAL": str(vast), **(env or {})}
    r = subprocess.run(["bash", str(ROOT / "scripts/vast_run_payoff_sensitivity.sh"), *args], env=e, capture_output=True, text=True, timeout=60)
    calls = (tmp_path / "calls").read_text().splitlines() if (tmp_path / "calls").exists() else []
    return r, calls


PORTS = {"TD_VAST_VLLM_PORT": "8010", "TD_VAST_RELAY_PORT": "8011"}


def test_run_script_stops_the_machine_only_when_asked_and_only_after_main(tmp_path):
    for i, (stage, env, stops) in enumerate((("main", {}, False), ("main", {"STOP_WHEN_DONE": "1"}, True), ("pilot", {"STOP_WHEN_DONE": "1"}, False))):
        d = tmp_path / str(i)
        d.mkdir()
        r, calls = _script(d, stage, env=env)
        assert r.returncode == 0 and ("vast stop" in calls) == stops, r.stdout
        assert calls[0] == "run --stage sample --shard 0/1" + (" --pilot" if stage == "pilot" else "")
        assert "analysis written" in r.stdout


def test_run_script_shards(tmp_path):
    r, calls = _script(tmp_path, "main", "1/2")
    assert r.returncode == 2 and calls == [] and "set TD_VAST_VLLM_PORT" in r.stdout
    r, calls = _script(tmp_path, "main", "1/2", analyze="waiting", env=PORTS)
    assert r.returncode == 0 and calls[0] == "run --stage sample --shard 1/2" and "no analysis yet: NO ANALYSIS: 50 of 100" in r.stdout
    assert (tmp_path / "state/payoff_sensitivity_main_shard1of2.1.log").exists()


def test_run_script_ends_at_once_on_a_draft_or_a_wrong_split(tmp_path):
    for kind in ("draft", "split"):
        d = tmp_path / kind
        d.mkdir()
        r, calls = _script(d, "main", sample=kind)
        assert r.returncode == 2 and len(calls) == 1 and "nothing sampled" in r.stdout


def test_the_draft_is_complete():
    doc = yaml.safe_load(open(p.PATH))
    assert list(doc) == [p.SECTION]
    assert {"question", "pilot", "power", "cost", "limits", "to_decide", "secondary"} <= set(doc[p.SECTION])
