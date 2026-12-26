"""Spending caps, enforced in code (handoff rule 1).

Every paid job goes through a `Budget` for its milestone:

    budget = Budget("M1")
    est = tinker_rollout_worst_case(n_prompt_tokens)
    with budget.reserve(est, what="m1 anti_s1@30 task X sample 3") as r:
        result = sample(...)
        r.settle(tinker_cost(n_prompt, n_output))

`reserve` refuses (raises `CapExceeded`) if outstanding reservations + settled spend + the new
worst case would pass the milestone's cap. A reservation that is never settled (crash) stays
counted against the cap, which errs on the safe side; `release_stale` clears it after a manual check.

The ledger is append-only and committed. Events:
  reserve   {rid, milestone, usd, what}
  settle    {rid, milestone, usd (actual), usage}
  release   {rid, milestone, reason}         (reservation cancelled, nothing spent)
  reconcile {milestone, provider, billed_usd, ledger_usd, note}

It is kept in parts so that no file comes near GitHub's 100 MB limit (on 2026-12-26 the single
file was 92.65 MB). `costs/ledger.jsonl` is the part being appended to. When it reaches
`config.LEDGER_PART_BYTES` it is renamed to the next closed part, `costs/ledger.0001.jsonl`,
`costs/ledger.0002.jsonl`, ..., and a new `costs/ledger.jsonl` is started. A closed part is never
written again. The ledger is the closed parts in order, then `costs/ledger.jsonl`; `read_events`
reads it that way without locking or creating anything.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from td import config


class CapExceeded(RuntimeError):
    pass


class KillRuleBlocked(RuntimeError):
    pass


# ---------------------------------------------------------------- estimates (USD)

def tinker_cost(n_prompt: int, n_output: int, n_cached_prompt: int = 0, prices: dict | None = None) -> float:
    p = prices or config.PRICES["tinker"]
    uncached = max(0, n_prompt - n_cached_prompt)
    return (n_output * p["sample_output"] + uncached * p["prefill"]
            + n_cached_prompt * p["prefill_cached"]) / 1e6


def tinker_rollout_worst_case(n_prompt: int, max_tokens: int = config.MAX_TOKENS) -> float:
    """Every rollout at its full output budget, prompt prefilled uncached."""
    return tinker_cost(n_prompt, max_tokens)


def openrouter_cost(model: str, n_in: int, n_out: int) -> float:
    try:
        p = config.PRICES["openrouter"][model]
    except KeyError:
        raise KeyError(f"no OpenRouter price for {model!r} in td.config.PRICES['openrouter']; "
                       "look it up and record it (and in NOTES.md) before reserving") from None
    return (n_in * p["input"] + n_out * p["output"]) / 1e6


def judge_worst_case(model: str, n_in: int, max_out: int = 8000, attempts: int = 6) -> float:
    """Upstream monitor_judge retries up to 6 times with max_tokens 8000; reserve for all of them."""
    return attempts * openrouter_cost(model, n_in, max_out)


# ---------------------------------------------------------------- ledger

_THREAD_LOCK = threading.Lock()


def closed_parts(path: Path) -> list[Path]:
    """The closed parts of the ledger at `path`, oldest first: `ledger.0001.jsonl`, ... beside
    `ledger.jsonl`."""
    return sorted(path.parent.glob(f"{path.stem}.[0-9][0-9][0-9][0-9]{path.suffix}"))


def _next_part(path: Path) -> Path:
    parts = closed_parts(path)
    n = int(parts[-1].name[len(path.stem) + 1:len(path.stem) + 5]) + 1 if parts else 1
    if n > 9999:
        raise RuntimeError(f"the ledger at {path} has run out of part numbers")
    return path.with_name(f"{path.stem}.{n:04d}{path.suffix}")


@contextlib.contextmanager
def _locked(path: Path):
    """Process-safe (flock) and thread-safe exclusive access to the ledger. Yields the part being
    appended to, opened for reading and appending.

    The part is closed and a new one started here, by whoever holds the lock, once it has reached
    `config.LEDGER_PART_BYTES`. A process that was waiting for the lock on the part just closed
    finds that the path no longer names the file it opened, and opens the new one instead: nothing
    is ever appended to a closed part."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _THREAD_LOCK:
        while True:
            f = open(path, "a+")
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                st = os.fstat(f.fileno())
                try:
                    current = os.stat(path).st_ino == st.st_ino
                except FileNotFoundError:
                    current = False
                if current and st.st_size >= config.LEDGER_PART_BYTES:
                    os.rename(path, _next_part(path))
                    current = False
                if current:
                    break
            except BaseException:
                fcntl.flock(f, fcntl.LOCK_UN)
                f.close()
                raise
            fcntl.flock(f, fcntl.LOCK_UN)
            f.close()
        try:
            yield f
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
            f.close()


def _lines(path: Path) -> list[dict]:
    with open(path) as g:
        return [json.loads(line) for line in g if line.strip()]


def _read(f) -> list[dict]:
    """Every event of the ledger whose appended-to part is the open, locked file `f`."""
    events: list[dict] = []
    for part in closed_parts(Path(f.name)):
        events.extend(_lines(part))
    f.seek(0)
    events.extend(json.loads(line) for line in f if line.strip())
    return events


def read_events(path: Path | None = None) -> list[dict]:
    """Every event of the ledger, for reading only: takes no lock and creates no file (a `Budget`
    opens the ledger for appending even to read). A last line that another process is still
    writing is left out. If a part is closed while this reads, it reads again."""
    path = path or config.LEDGER_PATH
    while True:
        parts = closed_parts(path)
        events: list[dict] = []
        for part in parts:
            events.extend(_lines(part))
        try:
            with open(path) as g:
                for line in g:
                    if not line.strip():
                        continue
                    try:
                        events.append(json.loads(line))
                    except json.JSONDecodeError:      # a line another process is still writing
                        continue
        except FileNotFoundError:
            pass
        if closed_parts(path) == parts:
            return events


def _append(f, event: dict) -> None:
    f.seek(0, 2)
    f.write(json.dumps({"ts": time.time(), **event}) + "\n")
    f.flush()


def summarize(events: list[dict], milestone: str) -> dict:
    """{'settled': $, 'outstanding': $, 'n_open': int} for one milestone."""
    reserved: dict[str, float] = {}
    settled = 0.0
    for e in events:
        if e.get("milestone") != milestone:
            continue
        t = e["type"]
        if t == "reserve":
            reserved[e["rid"]] = e["usd"]
        elif t == "settle":
            reserved.pop(e["rid"], None)
            settled += e["usd"]
        elif t == "release":
            reserved.pop(e["rid"], None)
    return {"settled": settled, "outstanding": sum(reserved.values()), "n_open": len(reserved),
            "open_rids": sorted(reserved)}


@dataclass
class Reservation:
    budget: "Budget"
    rid: str
    usd: float
    what: str
    done: bool = field(default=False)

    def settle(self, actual_usd: float, usage: dict | None = None) -> None:
        if self.done:
            raise RuntimeError(f"reservation {self.rid} already closed")
        if actual_usd > self.usd + 1e-9:
            # Never silently exceed a worst case: it means the estimate was wrong.
            raise RuntimeError(f"actual cost ${actual_usd:.6f} > reserved worst case ${self.usd:.6f} "
                               f"for {self.what}; fix the estimate")
        self.budget._event({"type": "settle", "rid": self.rid, "usd": actual_usd, "usage": usage or {}})
        self.done = True

    def release(self, reason: str) -> None:
        if not self.done:
            self.budget._event({"type": "release", "rid": self.rid, "reason": reason})
            self.done = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        # Unsettled on a clean exit = nothing was billed (e.g. cache hit). On an exception we keep
        # the reservation open: the call may have been billed even though we never saw a result.
        if not self.done and exc_type is None:
            self.release("closed without settle")
        return False


class Budget:
    def __init__(self, milestone: str, ledger: Path | None = None, caps: dict | None = None,
                 kill_rule_settled: bool | None = None):
        caps = caps if caps is not None else config.CAPS
        if milestone not in caps:
            raise KeyError(f"unknown milestone {milestone!r}; caps: {sorted(caps)}")
        self.milestone = milestone
        self.cap = float(caps[milestone])
        self.ledger = ledger or config.LEDGER_PATH
        self._kill_ok = config.KILL_RULE_SETTLED if kill_rule_settled is None else kill_rule_settled
        self._seen: dict | None = None   # what `_committed` has read of the ledger so far

    def _committed(self, f) -> tuple[float, float]:
        """(settled, outstanding) for this milestone over the WHOLE ledger, as `summarize` gives
        them, reading only the lines appended since this Budget last looked. The ledger is
        append-only, so what was read before still stands. Parts closed since the last look are
        read to their end: the first of them is the file this Budget was part-way through. If the
        ledger does not continue what was read (fewer closed parts, or a file shorter than what
        was read of it), everything is read again. Call with the ledger locked.

        A run that hands thousands of requests to the machine's queue reserves each one first;
        reading the whole ledger for every reservation (117,000 lines on 2026-12-19) took minutes
        of rented time before the first request left."""
        parts = closed_parts(Path(f.name))
        st = self._seen
        f.seek(0, 2)
        size = f.tell()
        if st is not None:
            if len(parts) < st["parts"]:
                st = None
            elif len(parts) == st["parts"]:
                if size < st["pos"]:
                    st = None
            elif parts[st["parts"]].stat().st_size < st["pos"]:
                st = None
        if st is None:
            st = self._seen = {"parts": 0, "pos": 0, "reserved": {}, "settled": 0.0}
        for part in parts[st["parts"]:]:
            with open(part) as g:
                g.seek(st["pos"])
                self._take(g.read())
            st["parts"] += 1
            st["pos"] = 0
        f.seek(st["pos"])
        self._take(f.read())
        st["pos"] = f.tell()
        return st["settled"], sum(st["reserved"].values())

    def _take(self, data: str) -> None:
        st = self._seen
        for line in data.splitlines():
            if not line.strip():
                continue
            e = json.loads(line)
            if e.get("milestone") != self.milestone:
                continue
            if e["type"] == "reserve":
                st["reserved"][e["rid"]] = e["usd"]
            elif e["type"] == "settle":
                st["reserved"].pop(e["rid"], None)
                st["settled"] += e["usd"]
            elif e["type"] == "release":
                st["reserved"].pop(e["rid"], None)

    def _event(self, e: dict) -> None:
        with _locked(self.ledger) as f:
            _append(f, {"milestone": self.milestone, **e})

    def status(self) -> dict:
        with _locked(self.ledger) as f:
            s = summarize(_read(f), self.milestone)
        s["cap"] = self.cap
        s["remaining"] = self.cap - s["settled"] - s["outstanding"]
        return s

    def reserve(self, usd: float, what: str) -> Reservation:
        if usd < 0:
            raise ValueError("negative reservation")
        if self.milestone in config.MILESTONES_BLOCKED_BY_KILL_RULE and not self._kill_ok:
            raise KillRuleBlocked(f"{self.milestone} paid work is blocked until the user says the kill-rule "
                                  "question (handoff rule 2) is settled; see td.config.KILL_RULE_SETTLED")
        with _locked(self.ledger) as f:
            settled, outstanding = self._committed(f)
            committed = settled + outstanding
            if committed + usd > self.cap + 1e-9:
                raise CapExceeded(f"{self.milestone}: reserving ${usd:.4f} for {what!r} would bring committed "
                                  f"spend to ${committed + usd:.4f} > cap ${self.cap:.2f} "
                                  f"(settled ${settled:.4f}, outstanding ${outstanding:.4f}). "
                                  "Raising a cap needs the user's OK.")
            rid = uuid.uuid4().hex
            _append(f, {"milestone": self.milestone, "type": "reserve", "rid": rid, "usd": usd, "what": what})
        return Reservation(self, rid, usd, what)

    def release_stale(self, rids: list[str], reason: str) -> None:
        """Release reservations left open by a crash, after checking provider billing by hand."""
        for rid in rids:
            self._event({"type": "release", "rid": rid, "reason": f"stale: {reason}"})

    def reconcile(self, provider: str, billed_usd: float, note: str = "") -> dict:
        """Record a billing-vs-ledger check (end of every milestone)."""
        s = self.status()
        self._event({"type": "reconcile", "provider": provider, "billed_usd": billed_usd,
                     "ledger_usd": s["settled"], "note": note})
        return {**s, "billed_usd": billed_usd, "diff_usd": billed_usd - s["settled"]}
