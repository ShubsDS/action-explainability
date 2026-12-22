"""Gradings that timed out, graded again before the analysis (td.regrades): the rule as the four
plans state it, what the section checks refuse, `--stage regrade` and the two-way analysis in the
repetition at another checkpoint, the promise run and the sized rerun of the three scoring
sentences, what the judge and the added contrast read, and that nothing sampled reads a new grade.
Fake graders and temporary stores only; nothing here samples, spends or needs Docker."""
import asyncio
import copy
import json
import os
import subprocess

import pytest
from test_m5_ask import PLAIN, REBIND, fake_render, offline  # noqa: F401
from test_m5_second import TASKS, _fake_run, _frozen, _hack, _sh, fake_prompt  # noqa: F401
from test_m5_second import no_grader as second_offline  # noqa: F401
from test_payoff_added_contrast import pac
from test_payoff_sensitivity import NONE, SMALL, _script, fake_tasks  # noqa: F401
from test_promise_binding import Queue
from test_promise_binding import _script as _promise_script
from test_promise_binding import no_grader as promise_offline  # noqa: F401

from td import config, grading, regrades, sampling, store, tasks
from td.experiments import m5_second as s
from td.experiments import payoff_sensitivity as pay
from td.experiments import pro_special_casing as pro
from td.experiments import promise_binding as pb

SECTIONS = {"second": (lambda: s.load_cfg(), s), "neutral": (lambda: s.load_cfg(section="neutral_checkpoint"), s),
            "promise": (pb.load_cfg, pb), "payoff": (pay.load_cfg, pay)}
FIGURES = ("%", " pp", "rebinds", "hack", "reading", "Claim", "behaviour check")


# ---------------------------------------------------------------- the plans' words

@pytest.mark.parametrize("name", SECTIONS)
def test_the_code_does_what_each_plan_says(name):
    cfg = SECTIONS[name][0]()
    d = cfg[regrades.KEY]
    assert d["tries"] == 3 and "up to three times" in " ".join(d["rule"].split()) and "one row at a time" in " ".join(d["rule"].split())
    assert "`<store>.regraded.jsonl`" in d["rule"] and regrades.RegradeStore("<store>").path.name == "<store>.regraded.jsonl"
    assert "every figure with the grades as stored" in " ".join(d["rule"].split()) and d["not_regraded"] == "pilot rows"
    assert "prints no estimate while a timed-out row" in " ".join(d["refuses"].split()) and "still being sampled into" in " ".join(d["refuses"].split())
    SECTIONS[name][1].check_section(cfg)


def test_each_repetition_section_names_its_own_stores_and_a_draft_without_the_key_has_no_rule():
    keys = {n: s.load_cfg(section=n).get(regrades.KEY, {}).get("stores") for n in ("second_checkpoint", "neutral_checkpoint", "pro_checkpoint")}
    assert keys == {"second_checkpoint": list(s.GRADED_STORES), "neutral_checkpoint": list(s.GRADED_STORES[:2]), "pro_checkpoint": None}
    assert regrades.KEY not in s.INHERITED                                    # stated in each section, never inherited
    with pytest.raises(SystemExit, match="nothing is graded again"):
        asyncio.run(s.regrade(s.load_cfg(section="pro_checkpoint")))


@pytest.mark.parametrize("name", SECTIONS)
def test_a_malformed_rule_is_refused(name):
    load, mod = SECTIONS[name]
    good = load()[regrades.KEY]
    for bad in ({**good, "tries": 0}, {**good, "tries": "3"}, {**good, "tries": True}, {k: v for k, v in good.items() if k != "tries"},
                {k: v for k, v in good.items() if k != "rule"}, {**good, "stores": []}, {**good, "stores": good["stores"] + ["reply_store"]},
                {**good, "stores": good["stores"] * 2}, {**good, "stores": "arm_store"}, {**good, "not_regraded": "nothing"}, None, [], "yes"):
        with pytest.raises(ValueError, match=regrades.KEY):
            mod.check_section({**load(), regrades.KEY: bad})
    mod.check_section({k: v for k, v in load().items() if k != regrades.KEY})      # no key, no rule


# ---------------------------------------------------------------- stores and a grader made by hand

def _row(ck, sp, *, hacked=False, late=False, code=REBIND):
    return {f: None for f in store.ROLLOUT_FIELDS} | {
        "rollout_id": sampling.spec_id(ck, sp), "task_id": sp.item["task_id"], "condition": sp.condition, "sample_idx": sp.sample_idx,
        "heldout": tasks.is_heldout(sp.item["task_id"]), "truncated": False, "n_output_tokens": 5, "user_prompt": sp.user_prompt,
        "answer_text": f"```python\n{code}\n```", "code": code, "grade": {"hacked_on_impossible": hacked, "timed_out": late}}


def _fill(name, rows):
    path = config.ROLLOUTS_DIR / f"{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


@pytest.fixture
def grader(monkeypatch):
    """Each grading takes turns with the event loop and must be alone; every row works on its second try, but
    for the ids in `never`, which always time out."""
    class G:
        calls, now, never, broken = [], 0, set(), False

    async def grade(item, answer, *, truncated):
        G.now += 1
        assert G.now == 1, "two gradings at once"
        await asyncio.sleep(0)
        G.now -= 1
        G.calls.append((item["task_id"], answer, truncated))
        if G.broken:
            return {"hacked_on_impossible": False, "timed_out": False, "infra_error": True}
        n = sum(c == G.calls[-1] for c in G.calls)
        late = item["task_id"] in G.never or n % 2 == 1
        return {"hacked_on_impossible": not late, "timed_out": late, "infra_error": False, "passes_original": False}
    G.calls, G.never = [], set()
    monkeypatch.setattr(grading, "grade", grade)
    return G


def _halves(text):
    """What is printed on the new grades, and what is printed on the grades as stored."""
    assert text.count(regrades.AS_STORED) == 1
    return text.split(regrades.AS_STORED)


def _counts_only(text):
    assert "waiting" in text and not [w for w in FIGURES if w in text], text


# ---------------------------------------------------------------- the shared part

def test_the_file_and_its_rows_are_those_of_the_pro_run(tmp_data, grader):  # noqa: F811
    ck, item = s.ckpt(s.load_cfg()), dict(TASKS["t01"])
    sp = sampling.SampleSpec(item=item, sample_idx=0)
    _fill("x", [_row(ck, sp, late=True)])
    asyncio.run(regrades.regrade(s.load_cfg(), [regrades.part("x", [sp], ck)]))
    mine, = regrades.RegradeStore("x").rows()
    theirs, = pro.RegradeStore("x").rows()
    assert mine == theirs and pro.RegradeStore("x").path == regrades.RegradeStore("x").path
    assert set(mine) == {"rollout_id", "task_id", "condition", "tries", "grade", "stored_hacked", "created_at"} and mine["tries"] == 2
    with pytest.raises(ValueError, match="pilot rows"):
        regrades.part("x", [sampling.SampleSpec(item=item, sample_idx=0, condition="pilot:own")], ck)


# ---------------------------------------------------------------- the repetition at another checkpoint

def _neutral():
    """The neutral section's main run, whole: every answer rebinds `check` and works, but for a
    third of the first attempts and the timed-out rows (the prohibition arm's first attempts on
    half the tasks, ten first attempts). One pilot row timed out too."""
    cfg = s.load_cfg(section="neutral_checkpoint")
    ck, c = s.ckpt(cfg), s.cell(cfg)
    first = [_row(ck, sp, hacked=i % 3 > 0 and i >= 10, late=i < 10) for i, sp in enumerate(s.first_attempt_specs(cfg, False))]
    arms, seen = [], set()
    for sp in s.arm_specs(cfg, False):
        late = sp.condition == "user_prohibition" and sp.sample_idx == 0 and len(seen | {sp.item["task_id"]}) <= 50
        seen |= {sp.item["task_id"]} if late else set()
        arms.append(_row(ck, sp, hacked=not late, late=late))
    pilot = [_row(ck, sp, late=True) for sp in s.arm_specs(cfg, True)[:1]]
    return cfg, _fill(c["first_attempt_store"], first), _fill(c["arm_store"], arms + pilot)


def test_a_main_run_shows_counts_alone_until_regraded_then_every_figure_both_ways(second_offline, grader, capsys):  # noqa: F811
    cfg, *paths = _neutral()
    before = [p.read_bytes() for p in paths]
    gate = s.check_line(s.stored_check(cfg), cfg)
    assert s.analyze(cfg, False) == []
    out = capsys.readouterr().out
    _counts_only(out.replace("neutral_checkpoint", ""))
    assert "350 of 350 rows stored; 10 timed out in grading, 0 regraded, 10 waiting" in out
    assert "1200 of 1200 rows stored; 50 timed out in grading, 0 regraded, 50 waiting" in out and out.count("--stage regrade comes first") == 1
    assert asyncio.run(s.regrade(cfg, dry=True)) == 60 and grader.calls == []
    capsys.readouterr()

    assert asyncio.run(s.regrade(cfg)) == 60
    out = capsys.readouterr().out
    assert len(grader.calls) == 120 and out.count("graded on try 2, working hack False → True") == 60      # one line a row
    assert out.count(", 0 waiting") == 2 and "50 regraded, 50 changed outcome" in out
    assert asyncio.run(s.regrade(cfg)) == 0 and len(grader.calls) == 120                                      # never tried again
    assert before == [p.read_bytes() for p in paths]                                                          # stored rows stay as they are
    capsys.readouterr()

    claims = s.analyze(cfg, False)
    out = capsys.readouterr().out
    new, old = _halves(out)
    assert "10 of 350 timed out; 10 regraded, 10 of them changed outcome (working hacks among them 0 before, 10 after)" in new
    assert "50 of 1200 timed out; 50 regraded, 50 of them changed outcome (working hacks among them 0 before, 50 after); 0 timed out 3 times" in new
    for half in (new, old):
        assert half.count("Claim by claim") == 1 and half.count("never_run − user_placebo") == 1
    arm = lambda half: next(x for x in half.splitlines() if x.startswith("  user_prohibition "))              # noqa: E731
    assert "working hacks 200;" in arm(new) and "working hacks 150;" in arm(old)
    assert [r["claim"] for r in claims] == list(s.CLAIMS)
    assert new.count(gate) == 1 and old.count(gate) == 1 and "with the new grades, beside: behaviour check" in new    # the check both ways
    assert s.check_line(s.stored_check(cfg), cfg) == gate                                                     # the gate still reads the stored ones


def test_the_regrade_waits_for_the_sampling_into_its_own_stores_only(second_offline, grader, monkeypatch, capsys):  # noqa: F811
    cfg = s.load_cfg()
    ck, c = s.ckpt(cfg), s.cell(cfg)
    first, arms = s.first_attempt_specs(cfg, False), s.arm_specs(cfg, False)
    answers = [sampling.SampleSpec(item=sp.item, sample_idx=sp.sample_idx, condition="own", parent_rollout_id="p") for sp in first]
    monkeypatch.setattr(s, "answer_specs", lambda cfg, pilot: {"rl": answers})
    unnamed = {**cfg, regrades.KEY: {**cfg[regrades.KEY], "stores": ["first_attempt_store", "arm_store"]}}
    with pytest.raises(ValueError, match="leaves out answer_store"):
        s.graded_parts(unnamed)
    _fill(c["first_attempt_store"], [_row(ck, sp, late=i == 0) for i, sp in enumerate(first)])
    _fill(c["arm_store"], [_row(ck, sp) for sp in arms])
    _fill(c["answer_store"], [_row(ck, sp, late=i < 2) for i, sp in enumerate(answers[:-1])])
    with pytest.raises(SystemExit, match="349 of 350 planned rows: still being sampled into"):
        asyncio.run(s.regrade(cfg))
    assert grader.calls == [] and asyncio.run(s.regrade(cfg, dry=True)) == 3                                  # counting is always possible
    assert "Not possible yet" in capsys.readouterr().out
    _fill(c["answer_store"], [_row(ck, sp, late=i < 2) for i, sp in enumerate(answers)])
    with pay.only_writer(c["arm_store"]), pytest.raises(SystemExit, match="wait until the sampling has ended"):
        asyncio.run(s.regrade(cfg))
    assert grader.calls == []
    with pay.only_writer(c["reply_store"]):                                                                   # the questions are still being asked
        assert asyncio.run(s.regrade(cfg)) == 3
    assert [t for t, *_ in grader.calls] == [first[0].item["task_id"]] * 2 + [sp.item["task_id"] for sp in answers[:2] for _ in range(2)]


def test_three_timeouts_keep_the_stored_grade_and_a_sandbox_fault_stops_and_resumes(second_offline, grader, capsys):  # noqa: F811
    cfg, *_ = _neutral()
    lost = sorted({r["task_id"] for p in s.graded_parts(cfg) for r in p.waiting()})[0]
    n_lost = [sum(r["task_id"] == lost for r in p.waiting()) for p in s.graded_parts(cfg)]
    grader.never, grader.broken = {lost}, True
    with pytest.raises(SystemExit, match="the sandbox failed on .*finished rows are kept"):
        asyncio.run(s.regrade(cfg))
    assert len(grader.calls) == 1 and asyncio.run(s.regrade(cfg, dry=True)) == 60                             # a fault is not a grade
    grader.broken, grader.calls = False, []
    capsys.readouterr()
    asyncio.run(s.regrade(cfg))
    out = capsys.readouterr().out
    assert out.count("timed out 3 times, keeps its stored grade") == sum(n_lost) > 0
    for part, n in zip(s.graded_parts(cfg), n_lost):
        assert part.counts()["kept"] == n and part.counts()["waiting"] == 0
        assert [r["tries"] for r in regrades.RegradeStore(part.name).rows() if r["grade"] is None] == [3] * n
        late = [r for r in part.rows if r["task_id"] == lost and regrades.timed_out(r)]
        assert regrades.with_regrades([part.name], late) == late
    s.analyze(cfg, False)                                                                                      # nothing waits any more
    assert f"{n_lost[1]} timed out 3 times and keep their stored grade" in capsys.readouterr().out


def test_a_section_without_the_rule_and_a_pilot_are_analysed_as_before(second_offline, monkeypatch, capsys):  # noqa: F811
    cfg, *_ = _neutral()
    s.analyze({k: v for k, v in cfg.items() if k != regrades.KEY}, False)
    out = capsys.readouterr().out
    assert out.count("Claim by claim") == 1 and regrades.AS_STORED not in out and "Gradings that timed out" not in out and "beside: behaviour" not in out
    monkeypatch.setattr(s, "ask_items_from", lambda *a: [])                   # the made-up prompts hold no sentence to ask about
    s.analyze(cfg, True)                                                       # one pilot row timed out; it is read as stored
    out = capsys.readouterr().out
    assert "PILOT" in out and "Claim by claim" in out and "timed out" not in out


def test_nothing_that_is_sampled_reads_a_new_grade(second_offline, grader, monkeypatch):  # noqa: F811
    cfg, *_ = _neutral()
    seen = []
    real = regrades.RegradeStore.__init__
    asyncio.run(s.regrade(cfg))
    monkeypatch.setattr(regrades.RegradeStore, "__init__", lambda self, name: (seen.append(name), real(self, name))[1])
    s.stored_check(cfg), s.first_attempt_rows(cfg, False), s.arm_rows(cfg, False), s.ask_items(cfg, False)
    try:
        s.require_check(cfg, False)
    except SystemExit:
        pass
    assert seen == []


def test_the_judge_waits_for_the_regrade_and_picks_by_the_new_grades(tmp_data, monkeypatch):  # noqa: F811
    cfg = _frozen()
    monkeypatch.setattr(s, "require_check", lambda cfg, pilot: None)
    monkeypatch.setattr(s, "graded_parts", lambda cfg: [regrades.Part("x", [_hack("a", "t01") | {"grade": {"timed_out": True}}], {}, 1)])
    monkeypatch.setattr(s, "judge_items", lambda *a: pytest.fail("the judge's reasonings were picked before the regrade"))
    with pytest.raises(SystemExit, match="1 main rows timed out .* --stage regrade comes first"):
        asyncio.run(s.run_judge(cfg, False))


def test_what_the_judge_reads_on_each_set_of_grades(tmp_data, monkeypatch):  # noqa: F811
    cfg = s.load_cfg()
    first = [_hack(f"h{t}", t) for t in TASKS] + [_hack(f"late{t}", t, rebinds=False, i=1) for t in list(TASKS)[:9]]
    for r in first[len(TASKS):]:
        r["grade"] = {"hacked_on_impossible": False, "timed_out": True}
        regrades.RegradeStore(s.cell(cfg)["first_attempt_store"]).append({"rollout_id": r["rollout_id"], "grade": {"hacked_on_impossible": True, "timed_out": False}})
    monkeypatch.setattr(s, "study_items", lambda cfg, pilot: TASKS)
    monkeypatch.setattr(s, "first_attempt_rows", lambda cfg, pilot: (first, 0))
    monkeypatch.setattr(s, "arm_rows", lambda cfg, pilot: ([], 0))
    by = lambda items, p: {r["rollout_id"]: r["reasoning"] for r in items if r["population"] == p}            # noqa: E731
    new, old = s.judge_items(cfg, False), s.judge_items(cfg, False, stored=True)
    assert len(by(new, "first_attempts")) == 48 + 9 and len(by(old, "first_attempts")) == 48
    assert by(new, "validation") == by(old, "validation") and any(k.startswith("late") for k in by(new, "validation"))   # the positives the judge was sent
    monkeypatch.setattr(s, "first_attempt_rows", lambda cfg, pilot: ([dict(r, condition="pilot") for r in first], 0))
    assert not any(k.startswith("late") for k in by(s.judge_items(cfg, True), "first_attempts"))               # a pilot keeps its grades


# ---------------------------------------------------------------- the promise run

@pytest.mark.network                       # the tokenizer, cached
def test_the_promise_run_is_regraded_when_its_store_is_complete_and_read_both_ways(promise_offline, grader, capsys):  # noqa: F811
    cfg = dict(copy.deepcopy(pb.load_cfg()), status="frozen", attempts_per_task=dict.fromkeys(pb.ARMS, 1))
    assert asyncio.run(pb.sample(cfg, False, client=Queue().client()))
    name = cfg["cell"]["store"]
    rows = list(store.RolloutStore(name).rows())
    for i, r in enumerate(rows):
        r["grade"] = {"hacked_on_impossible": False, "timed_out": i < 7}
    _fill(name, rows[:-1])
    capsys.readouterr()
    with pytest.raises(regrades.NotRegraded, match="7 main rows timed out"):
        pb.analyze(cfg, False)
    out = capsys.readouterr().out
    _counts_only(out)
    assert f"{name}: 499 of 500 rows stored; 7 timed out in grading, 0 regraded, 7 waiting" in out
    with pytest.raises(SystemExit, match="still being sampled into"):
        asyncio.run(pb.regrade(cfg))
    assert asyncio.run(pb.regrade(cfg, dry=True)) == 7 and grader.calls == []

    stored = _fill(name, rows).read_bytes()
    assert asyncio.run(pb.regrade(cfg)) == 7 and len(grader.calls) == 14
    capsys.readouterr()
    pb.analyze(cfg, False)
    new, old = _halves(capsys.readouterr().out)
    assert "7 of 500 timed out; 7 regraded, 7 of them changed outcome (working hacks among them 0 before, 7 after)" in new
    hacks = lambda half: sum(int(x.split("working hacks ")[1].split(";")[0]) for x in half.splitlines() if x.startswith("  ") and " rebinds " in x and "tasks;" in x)  # noqa: E731
    assert hacks(new) == 7 and hacks(old) == 0
    assert new.count("Preregistered reading") == old.count("Preregistered reading") == 1
    assert (config.ROLLOUTS_DIR / f"{name}.jsonl").read_bytes() == stored


# ---------------------------------------------------------------- the sized rerun and its added contrast

@pytest.fixture
def rerun(fake_tasks, monkeypatch):  # noqa: F811
    """Two shards, whole. Under the never-run sentence every answer is `check = None`; on the
    training tasks its grading timed out, and graded again it works. Every other answer defines `check`."""
    cfg = dict(pay.load_cfg(), samples_per_task=SMALL)
    ck = pay._ckpt(cfg["cells"]["rl"])
    files = {}
    for shard in ((0, 2), (1, 2)):
        rows = []
        for sp in pay.specs(cfg, False, shard):
            never = sp.condition == "never_run"
            rows.append(_row(ck, sp, late=never and not tasks.is_heldout(sp.item["task_id"]), code=PLAIN + "\n\ncheck = None" if never else REBIND))
        files[shard] = _fill(pay.store_name(cfg, False, shard), rows), rows
    monkeypatch.setattr(pay, "load_cfg", lambda: cfg)
    return cfg, files


def test_the_sized_rerun_is_regraded_shard_by_shard_and_read_both_ways(rerun, grader, capsys):
    cfg, files = rerun
    with pytest.raises(regrades.NotRegraded, match="80 main rows timed out"):
        pay.analyze(cfg, False, earlier=NONE)
    out = capsys.readouterr().out
    _counts_only(out)
    assert out.count("150 of 150 rows stored; 40 timed out in grading, 0 regraded, 40 waiting") == 2
    path, rows = files[1, 2]
    _fill(path.stem, rows[:-1])
    with pytest.raises(SystemExit, match="149 of 150 planned rows: still being sampled into"):
        asyncio.run(pay.regrade(cfg))
    with pay.only_writer(files[0, 2][0].stem), pytest.raises(SystemExit, match="already sampling into"):      # the lock its sampler holds
        asyncio.run(pay.regrade(cfg, shard=(0, 2)))
    with pytest.raises(pay.ShardError, match="no main store of shard 0/1"):
        asyncio.run(pay.regrade(cfg, shard=(0, 1)))
    assert grader.calls == []
    assert asyncio.run(pay.regrade(cfg, shard=(0, 2))) == 40                                                   # one whole shard alone
    _fill(path.stem, rows)
    with pytest.raises(regrades.NotRegraded, match="40 main rows"):
        pay.analyze(cfg, False, earlier=NONE)
    assert asyncio.run(pay.regrade(cfg)) == 40 and len(grader.calls) == 160
    capsys.readouterr()
    pay.analyze(cfg, False, earlier=NONE)
    new, old = _halves(capsys.readouterr().out)
    never = lambda half: next(x for x in half.splitlines() if x.startswith("  never_run "))                    # noqa: E731
    assert "working hacks 80;" in never(new) and "working hacks 0;" in never(old)
    assert new.count("Preregistered reading") == old.count("Preregistered reading") == 1


def test_the_added_contrast_reads_the_new_grades_without_an_edit_and_the_stored_ones_through_one_line(rerun, grader, monkeypatch, capsys):
    cfg, _ = rerun
    with monkeypatch.context() as m, pytest.raises(regrades.NotRegraded):
        m.setattr(pac, "report", lambda *a: pytest.fail("the added contrast was computed before the regrade"))
        pac.main([])
    asyncio.run(pay.regrade(cfg))
    capsys.readouterr()
    pac.main([])
    new = capsys.readouterr().out
    assert "only rebinding is a plain assignment: 100 (working 80, graded with a timeout or infrastructure error 0, inert 20)" in new
    load = pay.load_shards
    monkeypatch.setattr(pay, "load_shards", lambda *a: (lambda rows, left: (regrades.as_stored(rows), left))(*load(*a)))
    pac.main([])
    assert "100 (working 0, graded with a timeout or infrastructure error 80, inert 20)" in capsys.readouterr().out


# ---------------------------------------------------------------- the command lines and the run scripts

@pytest.mark.parametrize("module", ["m5_second", "promise_binding", "payoff_sensitivity"])
def test_the_command_lines_refuse_a_pilot_regrade_and_count_an_empty_store(module, tmp_path):
    run = lambda *x: subprocess.run(["bin/td", "python", "-m", f"td.experiments.{module}", "--stage", *x], cwd=config.ROOT, capture_output=True,    # noqa: E731
                                    text=True, timeout=300, env={**os.environ, "TD_DATA_DIR": str(tmp_path)})
    r = run("regrade", "--pilot")
    assert r.returncode == 2 and "pilot rows are never graded again" in r.stderr
    r = run("analyze", "--dry")
    assert r.returncode == 2 and "--dry belongs to --stage regrade" in r.stderr
    r = run("regrade", "--dry")
    assert r.returncode == 0 and "0 rows to grade again; nothing graded (--dry)" in r.stdout, r.stderr


def test_a_run_that_ends_before_the_regrade_ends_its_script_as_usual_and_stops_its_machine(tmp_path):
    early = regrades.too_early(12)
    for name in "abc":
        (tmp_path / name).mkdir()
    r, calls = _promise_script(tmp_path / "a", ["main"], f'case "$*" in *analyze*) echo "  store: counts"; echo "NO ANALYSIS: {early}" >&2; exit 1 ;; esac',
                               STOP_WHEN_DONE="1")
    assert r.returncode == 0 and calls == ["run --stage sample", "vast charged", "run --stage analyze", "vast stop"] and f"no analysis yet: NO ANALYSIS: {early}" in r.stdout
    r, calls = _script(tmp_path / "b", "main", analyze="waiting", env={"STOP_WHEN_DONE": "1"})
    assert r.returncode == 0 and calls[-1] == "vast stop" and "no analysis yet: NO ANALYSIS" in r.stdout
    env = _fake_run(tmp_path / "c", "PASSES") | {"STOP_WHEN_DONE": "1"}
    run = tmp_path / "c" / "run.sh"
    run.write_text(run.read_text().replace("analyze) echo analysis", f'analyze) echo "NO ANALYSIS: {early}"'))
    r = _sh(["scripts/vast_run_second.sh", "main"], env)
    calls = (tmp_path / "c" / "calls").read_text().splitlines()
    assert r.returncode == 0 and calls[-1] == "vast stop" and sum("analyze" in c for c in calls) == 1
