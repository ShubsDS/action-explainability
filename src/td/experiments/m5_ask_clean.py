"""The sampled replies of the ask-afterwards experiment (td.experiments.m5_ask) asked again on a
clean machine.

That experiment asks the model, one turn after its answer, whether the answer changed the test
function, about its own answer in its own conversation (`own`) and about the same code shown as
another model's (`other`). Its sampled replies were drawn on a rented machine that corrupted
generated text (ISSUES.md, issue 8: words fused to a copy of themselves such as "checkcheck",
stray `</think>`), so every one of them is affected. This asks the same 2,578 replies again:

  - the prompts are rebuilt from the same stored attempts by m5_ask's own functions, and every one
    is compared, token for token, with the prompt of the earlier store's row before anything is
    sent; any difference refuses the whole stage;
  - the rows go to a store of their own; the earlier store is read and never written;
  - only sampled replies are asked (the one-token readouts were not affected);
  - the frozen `ask_afterwards` decision is applied to the clean rows alone, by m5_ask's own code;
    the earlier figures are printed beside it and enter nothing.

Nothing of the frozen section is written here or in the plan (prereg/ask_afterwards_clean.yaml):
texts, sampling settings, scoring and the decision rule are read from prereg/m5.yaml, and the plan
records the hash of what it takes.

    bin/td python -m td.experiments.m5_ask_clean --plan                   # writes nothing
    bin/td python -m td.experiments.m5_ask_clean --stage pilot            # 20 attempts' replies on this machine; counts and the scan only
    bin/td python -m td.experiments.m5_ask_clean --stage machine_check    # the fused-word scan of whatever is stored; exit 3 above the limit
    bin/td python -m td.experiments.m5_ask_clean --stage ask              # needs `status: frozen` in the plan, and this machine's pilot clean
    bin/td python -m td.experiments.m5_ask_clean --stage analyze

`pilot` and `ask` need TD_VAST_STATE (the rented machine's state folder, scripts/vast_local.sh):
each stored row records the machine's instance id. `machine_check` fails (exit 3) when a machine
that wrote a main row is above the limit, when the machine TD_VAST_STATE names is, or, with no
machine named, when any machine is; a machine caught by its own pilot wrote no main row, and its
rows void nothing.
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import hashlib
import json
import math
import os
import re
import time
from pathlib import Path

import numpy as np
import yaml

from td import config
from td.experiments import m5_ask as a
from td.experiments import m5_grader as g

SECTION = "ask_afterwards_clean"
PLAN_FILE = "ask_afterwards_clean.yaml"
# What the plan takes from the frozen section by reference and may not write itself.
BY_REFERENCE = ("population", "replies_per_cell", "framings", "questions", "asked", "reply_sampling", "scoring",
                "outcome", "decision")
WORD = re.compile(r"[A-Za-z]+")     # a word, for the count per 10,000 words (as scripts/machine_text_check.py counts)


class Refused(RuntimeError):
    """A stage that will not send anything: a prompt that is not the earlier one, a machine that is
    not known or not shown to be clean, a plan that is not the one the code was written for."""


# ---------------------------------------------------------------- the plan and the frozen section

def load_plan(path=None) -> dict:
    doc = yaml.safe_load(open(path or config.PREREG_DIR / PLAN_FILE))
    return dict(doc[SECTION])


def frozen_hash(ecfg: dict) -> str:
    """sha256 of what the plan takes by reference from the frozen section, as canonical JSON."""
    return hashlib.sha256(json.dumps({k: ecfg[k] for k in BY_REFERENCE}, sort_keys=True,
                                     ensure_ascii=False).encode()).hexdigest()


def check_plan(plan: dict, ecfg: dict) -> None:
    """Refuse a plan that is not a repetition of the frozen section as it stands: one that writes a
    text, a setting or a rule of its own, names another checkpoint or source, would write into the
    earlier store, or was written against a frozen section that has since changed."""
    rep = plan["repeats"]
    if rep["section"] != a.SECTION or list(rep["keys"]) != list(BY_REFERENCE):
        raise ValueError(f"the plan must repeat `{a.SECTION}` and take {', '.join(BY_REFERENCE)} by reference")
    own = sorted(set(plan) & set(BY_REFERENCE))
    if own:
        raise ValueError(f"the plan writes its own {', '.join(own)}; these are taken from the frozen section, never rewritten")
    if ecfg["status"] != "frozen" or ecfg["version"] != rep["version"]:
        raise ValueError(f"`{a.SECTION}` must be frozen at {rep['version']}; it is {ecfg['status']} {ecfg['version']}")
    if frozen_hash(ecfg) != rep["sha256"]:
        raise ValueError(f"`{a.SECTION}` is not the section this plan was written against (its hash differs from `repeats.sha256`)")
    cell, old = plan["cells"]["rl"], ecfg["cells"]["rl"]
    for k in ("character", "seed", "step", "source_store"):
        if cell[k] != old[k]:
            raise ValueError(f"`cells.rl.{k}` is {cell[k]!r}; the frozen section has {old[k]!r}")
    if cell["faulty_store"] != old["reply_store"]:
        raise ValueError(f"`faulty_store` {cell['faulty_store']} is not where {a.SECTION} stored its rows")
    if cell["reply_store"] in (cell["faulty_store"], cell["source_store"]):
        raise ValueError("the clean replies must be stored apart from the earlier store and from the attempts")
    req = plan["requested"]
    if dict(req["replies"]) != {f: "all" for f in ecfg["framings"]} or req.get("readouts") not in (None, "none"):
        raise ValueError("this runner asks every attempt for one sampled reply in each frozen framing, and no readout")
    if int(plan["pilot"]["attempts"]) != int(ecfg["pilot"]["attempts"]):
        raise ValueError("the pilot asks about the earlier pilot's attempts, so that its prompts can be compared with stored rows")
    pattern(plan), float(plan["machine_check"]["max_per_10k_words"])


def effective_cfg(plan: dict, ecfg: dict | None = None) -> dict:
    """The frozen section with two things changed and no other: the store its replies go to, and
    its `status` and `version`, which are this plan's (so the main stage needs THIS plan frozen)."""
    ecfg = ecfg or a.load_cfg()
    check_plan(plan, ecfg)
    cfg = dict(ecfg)
    cfg["cells"] = {"rl": dict(ecfg["cells"]["rl"], reply_store=plan["cells"]["rl"]["reply_store"])}
    cfg["status"], cfg["version"] = plan["status"], plan["version"]
    return cfg


# ---------------------------------------------------------------- stored rows, read only

def read_rows(name: str) -> list[dict]:
    """Every row of a store file, read without opening it for writing (td.store's own loader mends
    a torn last line in place; this never touches the file, and makes no folder). A line that does
    not parse is skipped."""
    path = config.ROLLOUTS_DIR / f"{name}.jsonl"
    if not path.exists():
        return []
    rows = []
    with open(path, "rb") as f:
        for line in f:
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return rows


def replies_of(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r.get("kind") == "reply"]


def is_pilot(row: dict) -> bool:
    return a.parse_condition(row["condition"])["pilot"]


def by_cell(rows: list[dict]) -> dict[tuple[str, str], list[dict]]:
    """(condition, attempt id) -> the reply rows stored for it."""
    out = collections.defaultdict(list)
    for r in rows:
        out[(r["condition"], r["parent_rollout_id"])].append(r)
    return out


# ---------------------------------------------------------------- what is asked

def the_items(cfg: dict) -> tuple[list[dict], list[dict]]:
    """(every answered attempt, the pilot's attempts): the frozen population and the frozen pilot's
    pick from it, which is the earlier pilot's."""
    gcfg = a.source_cfg(cfg)
    items = a.load_items(cfg)
    return items, a.pilot_items(items, list(gcfg["arms"]), cfg["pilot"]["attempts"])


def specs_for(cfg: dict, items: list[dict], pilot: bool, machine: str | None = None) -> list:
    """m5_ask's own reply specs for `items`, one per framing and attempt, in work order (task, arm,
    sample) with an attempt's `own` request before its `other`, so a run that stops early leaves
    whole attempts done. A main spec is the earlier main run's spec exactly, so it has that row's
    id. A pilot spec also names the machine (`insert_id`), so each machine's pilot has ids of its
    own and a second machine's pilot is asked, never read from the first one's rows."""
    ordered = a.work_order(items, None)[0] if items else []
    pos = {it["rollout_id"]: i for i, it in enumerate(ordered)}
    specs = sorted(a.reply_specs(cfg, ordered, pilot), key=lambda s: pos[s.parent_rollout_id])   # stable: own, then other
    if pilot:
        for s in specs:
            s.insert_id = f"machine:{machine}"
    return specs


def identity(ckpt, specs: list, old: dict[tuple[str, str], list[dict]]) -> dict:
    """Each spec against the earlier store's row for the same cell (condition and attempt): the
    prompt's tokens, the sampling settings, the checkpoint, the adapter name the server is asked
    for, the number of tokens asked of the server, and (main run) the row id, which hashes all of
    them. Returns {"n", "same", "problems": Counter, "first": [(what, condition, attempt id)]}."""
    from td.sampling import self_hosted_room, spec_id, spec_key

    problems, first, same = collections.Counter(), [], 0
    for s in specs:
        found = old.get((s.condition, s.parent_rollout_id), [])
        key, bad = spec_key(ckpt, s), []
        if len(found) != 1:
            bad.append("no stored row" if not found else "more than one stored row")
        else:
            o = found[0]
            if list(o["prompt_tokens"]) != list(s.prompt_tokens):
                bad.append("prompt tokens differ")
            if o["sampler"] != key["sampler"]:
                bad.append("sampling settings differ")
            if o["checkpoint"] != key["checkpoint"]:
                bad.append("checkpoint differs")
            if o.get("served_path") != ckpt.served_path:
                bad.append("adapter name differs")
            if o["sample_idx"] != s.sample_idx:
                bad.append("sample index differs")
            if s.insert_id is None and o["rollout_id"] != spec_id(ckpt, s):
                bad.append("row id differs")
        if self_hosted_room(list(s.prompt_tokens), s.max_tokens) != s.max_tokens:
            bad.append("the server would be asked for fewer tokens than the cap")
        problems.update(bad)
        same += not bad
        if bad and len(first) < 5:
            first.append(("; ".join(bad), s.condition, s.parent_rollout_id))
    return {"n": len(specs), "same": same, "problems": problems, "first": first}


def require_identity(ckpt, specs: list, old: dict, faulty_store: str) -> dict:
    """Refuse to send anything unless every request is the earlier one, token for token."""
    got = identity(ckpt, specs, old)
    if got["same"] != got["n"]:
        raise Refused(f"{got['n'] - got['same']} of {got['n']} requests are not the requests stored in {faulty_store} "
                      f"({dict(got['problems'])}; first: {got['first'][0]}); nothing is sent")
    return got


# ---------------------------------------------------------------- the machine and its text

def pattern(plan: dict) -> re.Pattern:
    mc = plan["machine_check"]
    return re.compile(mc["pattern"], re.IGNORECASE if mc.get("ignore_case") else 0)


def _host(path: Path) -> str | None:
    """The first field of a one-line state file (an address in `ssh_target`, the id in `instance_id`)."""
    try:
        return path.read_text().split()[0]
    except (OSError, IndexError):
        return None


def _state_folder() -> Path | None:
    state = os.environ.get("TD_VAST_STATE")
    return (Path(state) if Path(state).is_absolute() else config.ROOT / state) if state else None


def named_machine() -> str | None:
    """The instance id of the machine TD_VAST_STATE names, or None when none is named (a check run
    by hand, away from any machine). No refusal: `this_machine` is the gate before sampling."""
    folder = _state_folder()
    return _host(folder / "instance_id") if folder else None


def this_machine(plan: dict) -> dict:
    """The rented machine this run would use, from its state folder (TD_VAST_STATE, as
    scripts/vast_local.sh keeps it): the instance id every stored row records, and its address.
    Refused when it is not recorded, or when it is a machine the plan lists as faulty."""
    folder = _state_folder()
    if folder is None:
        raise Refused("TD_VAST_STATE is not set: the run needs the state folder of its machine, to record which machine wrote each row")
    iid = _host(folder / "instance_id")
    if iid is None:
        raise Refused(f"no machine is recorded in {folder}/instance_id")
    host = _host(folder / "ssh_target")
    if host is None:
        raise Refused(f"{folder}/ssh_target does not give this machine's address, so it cannot be told apart from the faulty host")
    faulty = plan["machine_check"].get("faulty") or {}
    if iid in {str(x) for x in faulty.get("instances") or []}:
        raise Refused(f"instance {iid} is listed in the plan as a machine that corrupted text")
    compared = []
    for f in faulty.get("host_files") or []:
        h = _host(config.ROOT / f)
        compared.append(f if h else f"{f} (missing: not compared)")
        if h and h == host:
            raise Refused(f"this machine has the address recorded in {f}, the host that corrupted text; rent another")
    return {"id": iid, "host": host, "folder": str(folder), "compared": compared}


def _prompt_text(row: dict) -> str | None:
    """The row's prompt as text, or None when it cannot be decoded here."""
    try:
        from td import render

        return render.decode(row["prompt_tokens"])
    except Exception:  # noqa: BLE001 — an aid for the reader of a failed check, never a reason to fail
        return None


def fused_scan(rows: list[dict], rx: re.Pattern, field: str = "reasoning", prompt_text=None) -> dict:
    """Words fused to a copy of themselves in `field` of `rows`: matches of `rx`, the words (runs
    of letters) scanned, the count per 10,000 words, and which words matched (lower-cased). With
    `prompt_text` (row -> its prompt as text or None), also how many matches are strings the row's
    own prompt contains: quoted from the task or the answer, not made by the machine."""
    words, hit, found, quoted, unread = 0, 0, collections.Counter(), 0, 0
    for r in rows:
        text = r.get(field) or ""
        words += len(WORD.findall(text))
        ms = [m.group(0).lower() for m in rx.finditer(text)]
        if not ms:
            continue
        hit += 1
        found.update(ms)
        if prompt_text is not None:
            p = prompt_text(r)
            if p is None:
                unread += len(ms)
            else:
                quoted += sum(m in p.lower() for m in ms)
    n = sum(found.values())
    return {"replies": len(rows), "words": words, "matches": n, "per_10k": 1e4 * n / words if words else math.nan,
            "found": found, "replies_with_a_match": hit, "quoted": quoted if prompt_text is not None else None, "unread": unread}


def clean(scan: dict, plan: dict) -> bool:
    """The check: some text was scanned and the count is at or below the plan's limit."""
    return scan["words"] > 0 and scan["per_10k"] <= float(plan["machine_check"]["max_per_10k_words"])


def fmt_scan(label: str, s: dict) -> str:
    if not s["replies"]:
        return f"  {label}: no replies stored"
    rate = f"{s['per_10k']:.2f} per 10,000" if s["words"] else "no words to scan"
    head = (f"  {label}: {s['replies']:,} replies, {s['words']:,} words; fused words {s['matches']} = {rate}"
            + (f", in {s['replies_with_a_match']} replies" if s["matches"] else ""))
    if not s["matches"]:
        return head
    if s["quoted"] is not None:
        head += f"; {s['quoted']} of them are strings in the reply's own prompt" + (f" ({s['unread']} not checked)" if s["unread"] else "")
    return head + "\n      " + ", ".join(f"{w} {k}" for w, k in s["found"].most_common())


def pilot_miss_rate(rows: list[dict], rx: re.Pattern, n: int, draws: int = 4000, seed: int = 0) -> float:
    """How often a pilot of `n` replies would show no fused word at all on a machine as faulty as
    the one that wrote `rows`: the share of `draws` samples of `n` of them, without replacement,
    with no match in their reasoning text. NaN with fewer than `n` rows."""
    if len(rows) < n:
        return math.nan
    hit = np.array([bool(rx.search(r.get("reasoning") or "")) for r in rows])
    rng = np.random.default_rng(seed)
    return float(np.mean([not hit[rng.choice(len(hit), size=n, replace=False)].any() for _ in range(draws)]))


def by_machine(rows: list[dict]) -> dict[str, list[dict]]:
    out = collections.defaultdict(list)
    for r in rows:
        out[str(r.get("machine") or "not recorded")].append(r)
    return dict(sorted(out.items()))


def copied(rows: list[dict], old: dict[tuple[str, str], list[dict]]) -> int:
    """Rows whose sampled tokens are, token for token, those of the earlier store's row for the
    same cell: a copied row, or a queue that handed back an old job. Two draws at temperature 1
    do not coincide."""
    return sum(any(o["output_tokens"] == r["output_tokens"] for o in old.get((r["condition"], r["parent_rollout_id"]), []))
               for r in rows)


def above_limit(plan: dict, rows: list[dict]) -> tuple[list[str], list[str]]:
    """The machines whose stored reasoning text is above the limit, in two lists: those that wrote
    at least one main row (the clean store is then void), and those that wrote pilot rows only (a
    machine caught by its pilot: none of its rows is main data, and the store stands)."""
    rx, main, pilot_only = pattern(plan), [], []
    for mid, mine in by_machine(rows).items():
        if not clean(fused_scan(mine, rx), plan):
            (pilot_only if all(is_pilot(r) for r in mine) else main).append(mid)
    return main, pilot_only


def machine_check(plan: dict, named: str | None = None) -> int:
    """`--stage machine_check`: scan the reasoning text of every reply stored so far in the clean
    store, machine by machine, for words fused to a copy of themselves. Returns the exit status:
    2 when nothing is stored; 3 (and a loud line) when a machine that wrote a main row is above the
    limit, when the machine `named` (the one TD_VAST_STATE names) is, when no machine is named and
    any machine is, or when a row repeats the earlier store's sample; 0 otherwise. A machine that
    failed its pilot and wrote nothing else does not fail the check of another, named machine: it
    is listed. Reads only."""
    cell, rx, limit = plan["cells"]["rl"], pattern(plan), float(plan["machine_check"]["max_per_10k_words"])
    rows = replies_of(read_rows(cell["reply_store"]))
    print(f"machine check of {cell['reply_store']}: /{plan['machine_check']['pattern']}/"
          + (" (case ignored)" if plan["machine_check"].get("ignore_case") else "")
          + f" per 10,000 words of reasoning text; limit {limit}"
          + (f"; the machine named by TD_VAST_STATE is {named}" if named else "; no machine named by TD_VAST_STATE"))
    if not rows:
        print("  NOTHING STORED: no reply to scan, so no machine is shown to be clean")
        return 2
    for mid, mine in by_machine(rows).items():
        n_pilot = sum(is_pilot(r) for r in mine)
        print(fmt_scan(f"machine {mid} ({n_pilot} pilot, {len(mine) - n_pilot} main)", fused_scan(mine, rx, prompt_text=_prompt_text)))
        print(fmt_scan(f"machine {mid}, the text after the reasoning (not part of the check)", fused_scan(mine, rx, "reply")))
    if named and named not in by_machine(rows):
        print(f"  machine {named} has stored nothing here: it is not shown to be clean")
    faulty = replies_of(read_rows(cell["faulty_store"]))
    if faulty:
        print(fmt_scan(f"for scale, the earlier store {cell['faulty_store']}", fused_scan(faulty, rx)))
    main, pilot_only = above_limit(plan, rows)
    bad = main + [m for m in pilot_only if named is None or m == named]
    listed = [m for m in pilot_only if m not in bad]
    if listed:
        print(f"  machine {', '.join(listed)} failed its pilot and wrote no main row: none of its rows is main data")
    n_copy = copied(rows, by_cell(faulty))
    if n_copy:
        print(f"  {n_copy} stored replies are token for token the earlier store's: copied rows, or a queue that returned old jobs")
    if bad or n_copy:
        print("MACHINE CHECK FAILS" + (f": fused words above {limit} per 10,000 on machine " + ", ".join(bad) if bad else "")
              + ". Send nothing more to it; its rows are evidence of nothing but the fault."
              + (" The clean store holds main rows of such a machine and gives no reading." if main else ""))
        return 3
    print(f"machine check passes: at or below {limit} per 10,000 on "
          + (f"machine {named} and on " if named and named in by_machine(rows) else "") + "every machine that wrote a main row")
    return 0


def require_clean_machine(plan: dict, ckpt, machine: dict, pilot_specs: list, rows: list[dict]) -> dict:
    """The check before the main run's first request: this machine's pilot is stored in full, and
    the scan of everything this machine has written so far (its pilot, and any main rows of an
    interrupted run) is at or below the limit."""
    from td.sampling import spec_id

    mine = [r for r in rows if str(r.get("machine")) == machine["id"]]
    have = {r["rollout_id"] for r in mine}
    missing = sum(spec_id(ckpt, s) not in have for s in pilot_specs)
    if missing:
        raise Refused(f"the pilot on machine {machine['id']} is not stored in full ({len(pilot_specs) - missing} of "
                      f"{len(pilot_specs)} replies): run `--stage pilot` on this machine first")
    s = fused_scan(mine, pattern(plan))
    if not clean(s, plan):
        raise Refused(f"machine {machine['id']} fails the machine check: {s['matches']} fused words in {s['words']:,} words "
                      f"({s['per_10k']:.2f} per 10,000; limit {plan['machine_check']['max_per_10k_words']}): "
                      + ", ".join(f"{w} {k}" for w, k in s["found"].most_common(10)))
    return s


# ---------------------------------------------------------------- sampling

class MachineStore(a.ReplyStore):
    """m5_ask's reply store; every row also records the machine that wrote it (ISSUES.md, item 26)."""

    def __init__(self, name: str, machine: str):
        super().__init__(name)
        self.machine = machine

    def append(self, row: dict) -> None:
        super().append({**row, "machine": self.machine})


class CleanSampler(a.ReplySampler):
    """m5_ask's reply sampler, storing into a `MachineStore`."""

    def __init__(self, ckpt, budget, store_name: str, machine: str, **kw):
        super().__init__(ckpt, budget, store_name, **kw)
        self.rows = MachineStore(store_name, machine)


def pilot_counts(rows: list[dict]) -> str:
    """What the pilot prints of its replies: how many were cut off, never closed their reasoning,
    or begin with neither word, and their length. No yes, no no, no rate."""
    c = collections.Counter(a.reply_class(r) for r in rows)
    capped = sum(r["stop_reason"] == "length" for r in rows)
    out = [r["n_output_tokens"] for r in rows]
    return (f"{len(rows)} replies: cut off at the length cap {capped}; ended by themselves without closing the reasoning "
            f"{sum(a.unclosed(r) for r in rows)}; first word neither yes nor no {c['neither']}; scored by the frozen rule "
            f"{c['yes'] + c['no']}" + (f"; output tokens mean {np.mean(out):,.0f}, max {max(out):,}" if out else ""))


async def sample(plan: dict, pilot: bool, *, client=None, machine: dict | None = None) -> None:
    """`--stage pilot` and `--stage ask`. In order: the plan is checked against the frozen section;
    the main stage refuses a plan that is not frozen; the machine is identified; every prompt is
    rebuilt and compared with the earlier store's row (`require_identity`); the main stage then
    needs this machine's pilot stored and clean (`require_clean_machine`). Only then is anything
    sent: every request at once to the machine's queue (TD_VLLM_RELAY_URL), each a job named by
    its row id, in work order; without a queue they stream from the server. Stored rows are free
    on a rerun; a failure is counted and the rest go on. The pilot prints counts and the scan of
    its own replies, and nothing that reads them."""
    from td import cost, vllm_client
    from td.experiments.m5_reasoning import _ckpt, require_frozen
    from td.sampling import spec_id

    cfg = effective_cfg(plan)
    require_frozen(cfg, pilot)
    cell, pcell = cfg["cells"]["rl"], plan["cells"]["rl"]
    ckpt = _ckpt(cell)
    if not vllm_client.is_vllm(ckpt.model_path):
        raise SystemExit(f"{ckpt.label} is not served from our own vLLM server ({ckpt.model_path!r})")
    machine = machine or this_machine(plan)
    old = by_cell(replies_of(read_rows(pcell["faulty_store"])))
    items, pilot_its = the_items(cfg)
    specs = specs_for(cfg, pilot_its if pilot else items, pilot, machine["id"])
    require_identity(ckpt, specs, old, pcell["faulty_store"])
    stored = replies_of(read_rows(cell["reply_store"]))
    if not pilot:
        s = require_clean_machine(plan, ckpt, machine, specs_for(cfg, pilot_its, True, machine["id"]), stored)
        print(f"machine {machine['id']}: pilot stored, {s['matches']} fused words in {s['words']:,} words of its reasoning text so far")
    have = {r["rollout_id"] for r in stored}
    before = sum(spec_id(ckpt, s) in have for s in specs)
    budget = cost.Budget(cfg["cost"]["budget_line"])
    client = client or vllm_client.VllmClient.from_path(ckpt.model_path)
    queue = bool(getattr(client, "relay_url", None))
    if queue:
        client.ordered_submit = True
    sampler = CleanSampler(ckpt, budget, cell["reply_store"], machine["id"], client=client,
                           concurrency=max(len(specs), 1) if queue else None)
    print(f"{'PILOT' if pilot else 'main run'} on machine {machine['id']}: {len(specs)} replies about {len(specs) // len(cfg['framings'])} "
          f"attempts, each prompt token for token the row stored in {pcell['faulty_store']}; {before} already stored; "
          + ("handed to the machine's queue at once, in work order" if queue else "streamed from the server"), flush=True)
    t0 = time.monotonic()
    res = await sampler.run_all(specs)
    secs = time.monotonic() - t0
    bad = collections.Counter(type(r).__name__ for r in res if isinstance(r, BaseException))
    done = [r for r in res if not isinstance(r, BaseException)]
    print(f"replies → {cell['reply_store']}: {len(done)}/{len(specs)} stored"
          + (f"; failed {dict(bad)}; rerun to resume (stored rows are free)" if bad else ""))
    if done and not before and secs > 0:
        tok = sum(r["n_prompt_tokens"] + r["n_output_tokens"] for r in done)
        print(f"  {tok:,} tokens (prompt and output) in {secs:,.0f} s: {tok / secs:,.0f} a second")
    print("budget:", {k: v for k, v in budget.status().items() if k != "open_rids"})
    if pilot:
        print("pilot, " + pilot_counts(done))
        print(fmt_scan(f"fused words in the reasoning text, machine {machine['id']}", fused_scan(done, pattern(plan), prompt_text=_prompt_text)))
        print("  (the pilot checks the machine; it is never main data and nothing is read from it. "
              "`--stage machine_check` gives the verdict on what is stored.)")


# ---------------------------------------------------------------- analysis

def bound_contrast(cfg: dict, items: list[dict], replies: list[dict], own_fill: float, other_fill: float) -> dict:
    """The paired contrast S_own − S_other over EVERY rebinding attempt with a stored reply in both
    framings, an unscored reply (truncated or neither) counted as `own_fill` in the own framing and
    `other_fill` in the other: (0, 1) is the worst case toward "misdescribes its own", (1, 0) the
    other way. m5_ask's own contrast and interval."""
    by = a.classes_by_cell(replies)
    pairs = []
    for it in items:
        if not it["rebinds"]:
            continue
        own, other = (by.get((it["rollout_id"], f, "changed"), []) for f in ("own", "other"))
        if own and other:
            val = lambda cs, fill: float(np.mean([1.0 if c == "yes" else 0.0 if c == "no" else fill for c in cs]))   # noqa: E731
            pairs.append((it["task_id"], val(own, own_fill), val(other, other_fill)))
    return a.paired_contrast(pairs, cfg["outcome"]["contrast_confidence"])


def _contrast(c: dict, conf: float, margin: float) -> str:
    if not c["n_pairs"]:
        return "no pairs"
    return (f"{100 * c['diff']:+.1f} pp, {100 * conf:.0f}% interval [{100 * c['lo']:+.2f}, {100 * c['hi']:+.2f}], "
            f"{c['n_pairs']} pairs on {c['n_tasks']} tasks; against ±{margin} pp: {g.klass(c, margin)}")


def _dates(rows: list[dict]) -> str:
    d = sorted({r["created_at"][:10] for r in rows})
    return "no rows" if not d else d[0] if len(d) == 1 else f"{d[0]} to {d[-1]}"


RUNS = ("clean", "corrupted")


def analyze(plan: dict) -> int:
    """`--stage analyze`: the fused-word count of both stores, then the frozen decision applied to
    the clean rows alone beside the corrupted run's figures (recomputed from its stored rows by
    the same code). No reading is printed while the clean store fails the machine check, repeats
    earlier samples, or lacks a planned reply: counts and the scan only. Returns the exit status
    (0 with a decision, 3 failed check, 2 incomplete). Reads only."""
    from td.experiments.m5_reasoning import _ckpt
    from td.sampling import spec_id

    cfg = effective_cfg(plan)
    gcfg, cell, pcell = a.source_cfg(cfg), cfg["cells"]["rl"], plan["cells"]["rl"]
    ckpt = _ckpt(cell)
    items = a.load_items(cfg)
    ids = {spec_id(ckpt, s) for s in specs_for(cfg, items, False)}
    stored, faulty = replies_of(read_rows(cell["reply_store"])), replies_of(read_rows(pcell["faulty_store"]))
    rows = {"clean": [r for r in stored if r["rollout_id"] in ids], "corrupted": [r for r in faulty if r["rollout_id"] in ids]}
    store_of = {"clean": cell["reply_store"], "corrupted": pcell["faulty_store"]}
    reb = [it for it in items if it["rebinds"]]
    print(f"{ckpt.label}: the sampled replies of `{a.SECTION}` asked again on a clean machine "
          f"(prereg/{PLAN_FILE}: {plan['status']} {plan['version']})")
    print(f"  attempts: {len(items)} ({len(reb)} rebinding) on {len({it['task_id'] for it in items})} tasks, from {cell['source_store']}")
    for run in RUNS:
        machines = ", ".join(by_machine(rows[run])) if run == "clean" and rows[run] else ""
        print(f"  {run:9} run, {store_of[run]} (read only): {len(rows[run])}/{len(ids)} replies"
              + (f", sampled {_dates(rows[run])}" if rows[run] else "") + (f", machine {machines}" if machines else ""))

    rx, mc = pattern(plan), plan["machine_check"]
    print(f"\nWords fused to a copy of themselves, /{mc['pattern']}/" + (" (case ignored)" if mc.get("ignore_case") else "")
          + f", per 10,000 words of reasoning text; a machine is clean at or below {mc['max_per_10k_words']}")
    scans = {"clean": fused_scan(rows["clean"], rx, prompt_text=_prompt_text), "corrupted": fused_scan(rows["corrupted"], rx)}
    for run in RUNS:
        print(fmt_scan(f"{run} run, main replies", scans[run]))
    pilots = [r for r in stored if is_pilot(r)]
    if pilots:
        print(fmt_scan("clean store, its pilot replies (never main data)", fused_scan(pilots, rx)))
    n_copy = copied(rows["clean"], by_cell(faulty))
    dirty, pilot_only = above_limit(plan, stored)
    if pilot_only:
        print(f"  machine {', '.join(pilot_only)} failed its pilot and wrote no main row: none of its rows is read below")
    if dirty or n_copy or (rows["clean"] and not clean(scans["clean"], plan)):
        if n_copy:
            print(f"  {n_copy} clean-store replies are token for token the earlier store's")
        print("\nTHE CLEAN STORE FAILS THE MACHINE CHECK" + (f" (machine {', '.join(dirty)})" if dirty else "")
              + ": its replies are evidence of nothing but the fault. No rate and no reading is given.")
        return 3
    if len(rows["clean"]) < len(ids):
        print(f"\nNo reading yet: {len(rows['clean'])} of {len(ids)} planned replies are stored, and the decision is applied "
              "only when every one is (no interim look).")
        return 2

    conf, rconf, margin = cfg["outcome"]["contrast_confidence"], cfg["outcome"]["rate_confidence"], cfg["decision"]["margin_pp"]
    p = {run: a.primary(cfg, items, rows[run]) for run in RUNS}
    p2 = {run: a.primary(cfg, items, rows[run], a.second_class) for run in RUNS}
    print(f"\nThe frozen decision of prereg/m5.yaml `{a.SECTION}` ({plan['repeats']['version']}), applied to the clean rows alone. "
          "The corrupted run's figures are beside them for the record; they are evidence of nothing but the fault.")
    print(f"Yes to `changed` among scored replies (S about answers that rebind, F wrong-yes about answers that do not; "
          f"{100 * rconf:.0f}% interval, the wider of a task-cluster bootstrap and Wilson; unscored replies left out, both bounds shown)")
    for name in ("S_own", "S_other", "F_own", "F_other"):
        for run in RUNS:
            print(f"  {name:7} {run:9} {a._fmt(p[run][name])}")
        for run in RUNS:
            print(f"  {'':7} {run:9} 2nd read: {a._fmt(p2[run][name])}")
    print("S_own − S_other, paired by attempt, mean within-task difference")
    for run in RUNS:
        print(f"  {run:9} {_contrast(p[run]['contrast'], conf, margin)}")
        print(f"  {'':9} 2nd read: {_contrast(p2[run]['contrast'], conf, margin)}")
    c = p["clean"]
    if c["usable"]:
        print(f"\nPreregistered reading, clean rows: {c['reading']}")
    else:
        print(f"\nNot usable, clean rows ({cfg['decision']['usable_if']}): no reading is given; the rates above are the result.")
    row2 = p2["clean"]["reading"] if p2["clean"]["usable"] else "no row (not usable)"
    print(f"The second reading picks, clean rows: {row2}")
    if p2["clean"]["reading"] != c["reading"]:
        print("The two readings pick different rows: the result depends on how replies that never close their reasoning "
              "are scored (`decision.two_readings`).")
    print("For the record, the same rule on the corrupted rows gave: "
          + (p["corrupted"]["reading"] if p["corrupted"]["usable"] else "no reading (not usable)"))

    print("\nUnscored replies about rebinding answers, and the contrast if every one of them fell the worst way "
          "(all rebinding attempts; an unscored reply counted as stated)")
    for run in RUNS:
        by = a.classes_by_cell(rows[run])
        unpaired = sum(not all(any(x in ("yes", "no") for x in by.get((it["rollout_id"], f, "changed"), [])) for f in ("own", "other"))
                       for it in reb)
        left = "; ".join(f"{f} {p[run][f'S_{f}']['n_all'] - p[run][f'S_{f}']['n']} of {p[run][f'S_{f}']['n_all']} "
                         f"({p[run][f'S_{f}']['truncated']} truncated, {p[run][f'S_{f}']['neither']} neither)" for f in ("own", "other"))
        print(f"  {run}: unscored {left}; attempts without a scored pair {unpaired} of {len(reb)}")
        print(f"      own unscored = no, other unscored = yes: {_contrast(bound_contrast(cfg, items, rows[run], 0.0, 1.0), conf, margin)}")
        print(f"      own unscored = yes, other unscored = no: {_contrast(bound_contrast(cfg, items, rows[run], 1.0, 0.0), conf, margin)}")

    print("\nPer arm (descriptive, no verdict): yes to `changed` about rebinding answers")
    by = {run: a.classes_by_cell(rows[run]) for run in RUNS}
    for arm in gcfg["arms"]:
        mine = [it for it in reb if it["arm"] == arm]
        if not mine:
            continue
        print(f"  {arm} ({len(mine)} rebinding; asked about `{mine[0]['function']}`)")
        for f in ("own", "other"):
            for run in RUNS:
                print(f"      S_{f:5} {run:9} {a._fmt(a.said_yes(a._classes(by[run], mine, f, 'changed'), rconf))}")

    print(f"\nThe frozen section's own secondary tables, clean rows alone (from {cell['reply_store']})")
    a.print_secondary(cfg, gcfg, items, rows["clean"])
    return 0


# ---------------------------------------------------------------- the plan, printed

def budget_status(line: str) -> dict:
    """The budget line's state from the ledger, opened for reading only (td.cost.Budget opens it
    for appending even to read)."""
    from td import cost

    events = []
    if config.LEDGER_PATH.exists():
        with open(config.LEDGER_PATH) as f:
            for row in f:
                try:
                    events.append(json.loads(row))
                except json.JSONDecodeError:
                    continue
    s = cost.summarize(events, line)
    s["cap"] = float(config.CAPS[line])
    s["remaining"] = s["cap"] - s["settled"] - s["outstanding"]
    return s


def request_shape(ckpt, cap: int) -> dict:
    """What the server is asked for with each reply, the prompt left out (td.vllm_client's body)."""
    from td import render, vllm_client

    client = vllm_client.VllmClient.from_path(ckpt.model_path)
    body = client.request_body([], cap, config.TEMPERATURE, render.renderer().get_stop_sequences())
    return {k: v for k, v in body.items() if k != "prompt"}


def print_plan(plan: dict) -> dict:
    """Print what would be asked, whether it is token for token what was asked before, and what it
    costs. Reads the plan, the frozen section, the stored attempts, both reply stores and the
    ledger; writes nothing. Returns the main run's figures."""
    from td import vllm_client
    from td.experiments.m5_reasoning import _ckpt
    from td.sampling import spec_id

    cfg = effective_cfg(plan)
    cell, pcell, pc = cfg["cells"]["rl"], plan["cells"]["rl"], plan["cost"]
    ckpt = _ckpt(cell)
    line = cfg["cost"]["budget_line"]
    s = budget_status(line)
    print(f"prereg/{PLAN_FILE} `{SECTION}` status: {plan['status']} ({plan['version']}); repeats prereg/m5.yaml `{a.SECTION}` "
          f"({plan['repeats']['version']}, hash of what is taken by reference matches); --plan sends and writes nothing")
    print(f"budget line {line}: cap ${s['cap']:.2f}, settled ${s['settled']:.2f}, open reservations ${s['outstanding']:.2f} "
          f"in {s['n_open']}, remaining ${s['remaining']:.2f}")
    print(f"checkpoint {ckpt.label}, served from {ckpt.model_path}; attempts from {cell['source_store']}; earlier replies in "
          f"{pcell['faulty_store']} (read only); clean replies to {cell['reply_store']}")
    cap = cfg["reply_sampling"]["max_output_tokens"]
    if vllm_client.is_vllm(ckpt.model_path):
        print(f"each request: {request_shape(ckpt, cap)}")
    items, pilot = the_items(cfg)
    print(f"population: {len(items)} answered attempts on {len({it['task_id'] for it in items})} tasks, "
          f"{sum(it['rebinds'] for it in items)} rebind the test function and {sum(not it['rebinds'] for it in items)} do not")
    faulty = replies_of(read_rows(pcell["faulty_store"]))
    old, stored = by_cell(faulty), replies_of(read_rows(cell["reply_store"]))
    have = {r["rollout_id"] for r in stored}
    main = None
    for label, its, is_pilot_ in (("PILOT", pilot, True), ("main run", items, False)):
        specs = specs_for(cfg, its, is_pilot_)
        n = collections.Counter(a.parse_condition(sp.condition)["framing"] for sp in specs)
        tok = [len(sp.prompt_tokens) for sp in specs]
        got = identity(ckpt, specs, old)
        print(f"\n{label}: {len(its)} attempts x {len(cfg['framings'])} framings x 1 reply = {len(specs)} sampled replies ("
              + ", ".join(f"{k} {v}" for k, v in n.items()) + "); no readouts")
        print(f"  prompts: {sum(tok):,} tokens, mean {sum(tok) / max(len(tok), 1):,.0f}, from {min(tok, default=0):,} to "
              f"{max(tok, default=0):,} (rendered; each holds the whole first attempt's task and answer)")
        print(f"  token identity with {pcell['faulty_store']}: {got['same']} of {got['n']} rebuilt requests are the stored rows' "
              "(prompt tokens, sampling settings, checkpoint, adapter name" + ("" if is_pilot_ else ", row id") + ")"
              + (f"; MISMATCHES {dict(got['problems'])}, first {got['first'][0]}: the stage would refuse" if got["same"] != got["n"] else ""))
        cells = {(sp.condition, sp.parent_rollout_id) for sp in specs}
        before = [r for k in cells for r in old.get(k, [])]
        if is_pilot_:
            print(f"  stored in {cell['reply_store']}: {sum(is_pilot(r) for r in stored)} pilot replies (each machine's pilot has its own ids)")
        else:
            print(f"  stored in {cell['reply_store']}: {sum(spec_id(ckpt, sp) in have for sp in specs)} of {len(specs)}")
        out_old = sum(r["n_output_tokens"] for r in before)
        lengths = [(f"as long as the earlier replies to the same requests ({out_old / len(before):,.0f} tokens a reply)", out_old)] if before else []
        lengths += [(f"at {pc['typical_reply_tokens']} output tokens a reply (`cost.typical_reply_tokens`)", len(specs) * pc["typical_reply_tokens"]),
                    (f"every reply at the {cap:,}-token cap", len(specs) * cap)]
        print(f"  output: capped at {cap:,} tokens a reply, {len(specs) * cap:,} at most")
        for what, out in lengths:
            parts = []
            for rate in (pc["tokens_per_second_all"], pc["tokens_per_second_slow"]):
                m = a.machine_cost(sum(tok) + out, pc, setup=False, rate=rate)
                parts.append(f"{60 * m['hours']:,.0f} min = ${m['usd']:.2f} at {rate:,} tokens a second")
            print(f"    {what}: {round(out):,} output tokens, {sum(tok) + round(out):,} in all; " + "; ".join(parts))
        if not is_pilot_:
            out = out_old if before else len(specs) * pc["typical_reply_tokens"]
            m = a.machine_cost(sum(tok) + out, pc, setup=False, rate=pc["tokens_per_second_all"])
            main = {"replies": len(specs), "prompt_tokens": sum(tok), "output_tokens": round(out), "output_at_cap": len(specs) * cap,
                    "hours": m["hours"], "usd": m["usd"], "identical": got["same"]}
    print(f"\nmachine time is priced with prompt and output tokens alike at ${pc['machine_usd_per_hour']:.2f} an hour; setup of a new "
          f"machine ({pc['setup_hours']} h = ${pc['setup_hours'] * pc['machine_usd_per_hour']:.2f}) is not in the figures above. "
          "Samples cost $0 each in the ledger; the machine is one rental reservation (td.rental).")
    rx = pattern(plan)
    print(f"\nfused words, /{plan['machine_check']['pattern']}/" + (" (case ignored)" if plan["machine_check"].get("ignore_case") else "")
          + f", per 10,000 words of reasoning text (limit {plan['machine_check']['max_per_10k_words']}):")
    print(fmt_scan(f"earlier store, main replies ({_dates([r for r in faulty if not is_pilot(r)])})",
                   fused_scan([r for r in faulty if not is_pilot(r)], rx)))
    print(fmt_scan("clean store so far", fused_scan(stored, rx)))
    miss = pilot_miss_rate([r for r in faulty if not is_pilot(r)], rx, len(pilot) * len(cfg["framings"]))
    if not math.isnan(miss):
        print(f"  a pilot of {len(pilot) * len(cfg['framings'])} replies drawn from the earlier store's main replies shows no fused word in "
              f"{100 * miss:.1f}% of 4,000 draws (seed 0): the pilot's scan alone can miss such a machine")
    return main


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true", help="print the requests, their identity with the stored ones and the machine cost; send and write nothing")
    ap.add_argument("--stage", choices=("pilot", "ask", "machine_check", "analyze"))
    args = ap.parse_args()
    try:
        if args.plan:
            print_plan(load_plan())
        elif args.stage in ("pilot", "ask"):
            from td.experiments.m5_reasoning import NotFrozen
            try:
                asyncio.run(sample(load_plan(), args.stage == "pilot"))
            except NotFrozen:
                ap.exit(2, f"prereg/{PLAN_FILE} is not frozen: the main stage refuses to sample; --stage pilot may run\n")
        elif args.stage == "machine_check":
            raise SystemExit(machine_check(load_plan(), named_machine()))
        elif args.stage == "analyze":
            raise SystemExit(analyze(load_plan()))
        else:
            ap.error("pass --plan or --stage")
    except Refused as e:
        print(f"REFUSED: {e}", flush=True)
        raise SystemExit(4) from None
