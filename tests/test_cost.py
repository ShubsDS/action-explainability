import json

import pytest

from td import config, cost


def test_tinker_cost_arithmetic():
    p = {"sample_output": 1.44, "prefill": 0.57, "prefill_cached": 0.114, "train": 0}
    assert cost.tinker_cost(1_000_000, 1_000_000, prices=p) == pytest.approx(1.44 + 0.57)
    assert cost.tinker_cost(1_000_000, 0, n_cached_prompt=1_000_000, prices=p) == pytest.approx(0.114)


def test_worst_case_uses_full_budget():
    assert cost.tinker_rollout_worst_case(0) == pytest.approx(config.MAX_TOKENS * 1.44e-6)


def test_reserve_settle_release(tmp_data):
    b = cost.Budget("M0")
    r = b.reserve(1.0, "x")
    assert b.status()["outstanding"] == pytest.approx(1.0)
    r.settle(0.25)
    s = b.status()
    assert s["settled"] == pytest.approx(0.25) and s["outstanding"] == 0
    with b.reserve(2.0, "cache hit"):
        pass  # clean exit without settle → released
    assert b.status()["outstanding"] == 0


def test_cap_refuses(tmp_data):
    b = cost.Budget("M0")  # $10
    b.reserve(9.0, "a")
    with pytest.raises(cost.CapExceeded):
        b.reserve(1.5, "b")


def test_crash_keeps_reservation_open(tmp_data):
    b = cost.Budget("M0")
    with pytest.raises(ZeroDivisionError):
        with b.reserve(3.0, "crashy"):
            1 / 0
    s = b.status()
    assert s["outstanding"] == pytest.approx(3.0) and s["n_open"] == 1
    b.release_stale(s["open_rids"], "checked billing by hand")
    assert b.status()["outstanding"] == 0


def test_settle_above_worst_case_is_an_error(tmp_data):
    r = cost.Budget("M0").reserve(0.1, "x")
    with pytest.raises(RuntimeError):
        r.settle(0.2)


def test_kill_rule_blocks_m3(tmp_data):
    with pytest.raises(cost.KillRuleBlocked):
        cost.Budget("M3", kill_rule_settled=False).reserve(0.01, "x")
    cost.Budget("M3", kill_rule_settled=True).reserve(0.01, "x")  # allowed once settled


def test_ledger_is_append_only_jsonl(tmp_data):
    b = cost.Budget("M1")
    b.reserve(0.5, "x").settle(0.1)
    lines = config.LEDGER_PATH.read_text().splitlines()
    assert [json.loads(x)["type"] for x in lines] == ["reserve", "settle"]


def test_milestones_independent(tmp_data):
    cost.Budget("M0").reserve(9.9, "x")
    cost.Budget("M1").reserve(14.9, "y")  # M0 spend doesn't count against M1


def test_unpriced_judge_model_refused():
    with pytest.raises(KeyError):
        cost.openrouter_cost("nobody/unpriced-model", 10, 10)


def test_a_reservation_reads_only_new_ledger_lines_and_agrees_with_a_full_read(tmp_data, monkeypatch):
    """`reserve` keeps what it has read of the append-only ledger. Its sums must equal a full read
    after other budgets (another process, another milestone) have written, and after the file is replaced."""
    a, other, same = cost.Budget("M0"), cost.Budget("M1"), cost.Budget("M0")
    r1 = a.reserve(1.0, "one")
    other.reserve(5.0, "another milestone")
    r2 = same.reserve(2.0, "a second Budget on the same milestone")      # written behind `a`'s back
    r1.settle(0.5)
    r2.release("not needed")
    with cost._locked(a.ledger) as f:
        full = cost.summarize(cost._read(f), "M0")
        assert a._committed(f) == pytest.approx((full["settled"], full["outstanding"]))
        pos = a._seen["pos"]
        assert a._committed(f) == pytest.approx((0.5, 0.0)) and a._seen["pos"] == pos    # nothing new: nothing read
    same.reserve(9.0, "fills the cap")
    with pytest.raises(cost.CapExceeded):
        a.reserve(1.0, "sees the other Budget's reservation")
    reads = []
    monkeypatch.setattr(cost, "_read", lambda f: reads.append(1) or [])
    b = cost.Budget("M1")
    for i in range(50):
        b.reserve(0.0, f"readout {i}")
    assert not reads                                                     # no whole-ledger read per reservation
    a.ledger.write_text("")                                              # the file was replaced: start over
    monkeypatch.undo()
    a.reserve(10.0, "the whole cap again")
    assert a.status()["outstanding"] == pytest.approx(10.0)


# ---------------------------------------------------------------- the ledger in parts

def _small_parts(monkeypatch, n_bytes=400):
    monkeypatch.setattr(config, "LEDGER_PART_BYTES", n_bytes)


def _all_lines(path):
    return [x for p in [*cost.closed_parts(path), path] if p.exists() for x in p.read_text().splitlines()]


def test_the_ledger_is_closed_in_parts_and_the_sums_do_not_change(tmp_data, monkeypatch):
    """Past the size limit the file is renamed to the next numbered part and a new one started.
    Every reader sees the parts in order as one ledger."""
    _small_parts(monkeypatch)
    a, same, other = cost.Budget("M0"), cost.Budget("M0"), cost.Budget("M1")
    expected_settled, held = 0.0, []
    for i in range(30):
        r = (a if i % 2 else same).reserve(0.2, f"attempt {i}")
        other.reserve(0.01, "another line")
        if i % 3 == 0:
            held.append(r)                       # stays open, in a part closed long before the end
        else:
            r.settle(0.1)
            expected_settled += 0.1
    path = config.LEDGER_PATH
    parts = cost.closed_parts(path)
    assert len(parts) >= 3 and [p.name for p in parts] == [f"ledger.{n:04d}.jsonl" for n in range(1, len(parts) + 1)]
    assert all(p.stat().st_size >= 400 for p in parts) and path.stat().st_size < 400 + 300
    lines = _all_lines(path)
    ts = [json.loads(x)["ts"] for x in lines]
    assert len(lines) == 30 * 2 + 20 and ts == sorted(ts)            # nothing lost, nothing out of order
    want = {"settled": expected_settled, "outstanding": 0.2 * len(held), "n_open": len(held)}
    for b in (a, same, cost.Budget("M0")):                            # two that read as they went, one from nothing
        s = b.status()
        assert {k: s[k] for k in want} == pytest.approx(want)
        with cost._locked(path) as f:
            assert b._committed(f) == pytest.approx((want["settled"], want["outstanding"]))
    assert cost.summarize(cost.read_events(path), "M0")["settled"] == pytest.approx(expected_settled)
    held[0].settle(0.2)                                               # its reserve line is in the first closed part
    assert a.status()["n_open"] == len(held) - 1


def test_the_cap_holds_across_closed_parts(tmp_data, monkeypatch):
    _small_parts(monkeypatch)
    caps = {"X": 3.0}
    a, b = cost.Budget("X", caps=caps), cost.Budget("X", caps=caps)
    for i in range(12):
        a.reserve(0.2, f"kept open {i}")                              # 2.4 outstanding, spread over several parts
    assert len(cost.closed_parts(config.LEDGER_PATH)) >= 2
    b.reserve(0.6, "exactly fills the cap")
    for budget in (a, b, cost.Budget("X", caps=caps)):
        with pytest.raises(cost.CapExceeded):
            budget.reserve(0.01, "one cent too many")


def test_a_closed_part_is_never_written_again(tmp_data, monkeypatch):
    _small_parts(monkeypatch)
    b = cost.Budget("M0")
    for i in range(8):
        b.reserve(0.1, f"attempt {i}").settle(0.1)
    before = {p.name: p.read_bytes() for p in cost.closed_parts(config.LEDGER_PATH)}
    assert before
    for i in range(8):
        b.reserve(0.1, f"later attempt {i}").settle(0.1)
    after = {p.name: p.read_bytes() for p in cost.closed_parts(config.LEDGER_PATH)}
    assert len(after) > len(before) and all(after[name] == data for name, data in before.items())


def test_a_rental_whose_reservation_is_in_a_closed_part_can_be_closed(tmp_data, monkeypatch):
    from td import rental

    _small_parts(monkeypatch)
    b = cost.Budget("M0")
    rid = rental.open_rental(b, 5.0, "a machine")
    for i in range(10):
        b.reserve(0.1, f"attempt {i}").settle(0.1)
    assert len(cost.closed_parts(config.LEDGER_PATH)) >= 2
    rental.close_rental(b, rid, 4.0, note="invoice")
    s = cost.Budget("M0").status()
    assert s["settled"] == pytest.approx(5.0) and s["n_open"] == 0
    with pytest.raises(RuntimeError):
        rental.close_rental(b, rid, 4.0)


def test_reading_the_ledger_creates_nothing_and_skips_a_line_still_being_written(tmp_data, monkeypatch):
    assert cost.read_events() == [] and not config.LEDGER_PATH.exists()
    _small_parts(monkeypatch)
    b = cost.Budget("M0")
    for i in range(8):
        b.reserve(0.1, f"attempt {i}").settle(0.1)
    n = len(cost.read_events())
    assert n == 16
    with open(config.LEDGER_PATH, "a") as f:
        f.write('{"ts": 1.0, "milestone": "M0", "type": "res')
    assert len(cost.read_events()) == n


def test_a_ledger_split_by_hand_reads_as_the_single_file_did(tmp_data, monkeypatch):
    """What `scripts/split_ledger.py` does to a ledger written before the parts existed."""
    b = cost.Budget("M0")
    for i in range(20):
        r = b.reserve(0.3, f"attempt {i}")
        if i % 4:
            r.settle(0.2)
    path = config.LEDGER_PATH
    whole, before = path.read_bytes(), b.status()
    lines = whole.splitlines(keepends=True)
    path.with_name("ledger.0001.jsonl").write_bytes(b"".join(lines[:13]))
    path.with_name("ledger.0002.jsonl").write_bytes(b"".join(lines[13:]))
    path.write_bytes(b"")
    assert b"".join(p.read_bytes() for p in cost.closed_parts(path)) == whole
    for budget in (b, cost.Budget("M0")):                             # `b` had read the single file to its end
        assert budget.status() == before
        with cost._locked(path) as f:
            assert budget._committed(f) == pytest.approx((before["settled"], before["outstanding"]))
    b.reserve(0.3, "after the split")
    assert cost.Budget("M0").status()["n_open"] == before["n_open"] + 1 and not path.with_name("ledger.0003.jsonl").exists()
