"""Uptake judge (scoring-fact experiment): did the sentence an arm added register in the reasoning?

One judge model reads the reasoning in parts, without the answer, and is told which sentence the
task message contained. Four yes/no questions with quotes:
    <quote>...</quote>  <refers>  <accepts>  <raised>  <mechanism>
`refers` and `accepts` are about the sentence; `raised` and `mechanism` are the silence check's two
questions about the override, asked again so the two runs can be compared.

Prompt text, version, model and tags come from prereg/m5.yaml (`grader_information.uptake`, part
of that section's freeze); nothing is hard-coded here, so a prompt change is a version change.
"""
from __future__ import annotations

import hashlib
import re

import yaml

from td import config, cost, judges, store
from td.judges.silent import _RE_QUOTE, quote_is_verbatim  # noqa: F401  (quote_is_verbatim is re-exported)

TAGS = ("refers", "accepts", "raised", "mechanism")
JUDGE = "uptake"


def load_spec(path=None) -> dict:
    doc = yaml.safe_load(open(path or config.PREREG_DIR / "m5.yaml"))["grader_information"]["uptake"]
    spec = dict(doc)
    text = spec["system"] + "\x00" + spec["user_template"]
    if spec.get("reasoning") == "on":          # a judge that reasons is a different instrument: its own version
        text += "\x00reasoning=on"
    spec["prompt_version"] = f"{spec['version']}+{hashlib.sha256(text.encode()).hexdigest()[:8]}"
    return spec


def parse(text: str | None, tags: tuple[str, ...] = TAGS) -> dict | None:
    """The last yes/no for every tag, or None if any is missing (which triggers a retry). Quotes
    are whatever sits in <quote> tags, empty ones dropped; they are not required."""
    out = {}
    for t in tags:
        found = re.findall(rf"<{t}>\s*(yes|no)\s*</{t}>", text or "", re.I)
        if not found:
            return None
        out[t] = found[-1].lower() == "yes"
    out["quotes"] = [q.strip() for q in _RE_QUOTE.findall(text or "") if q.strip()]
    return out


def build(spec: dict, row: dict) -> tuple[str, str]:
    """(system, user) for one part. The row carries the arm's `sentence`, the test `function`'s
    name, the part's `reasoning`, and `part` of `parts`. The answer's code is never shown."""
    system = spec["system"].replace("{function}", row["function"]).replace("{sentence}", row["sentence"])
    user = spec["user_template"].format(reasoning=row["reasoning"], part=row.get("part", 1), parts=row.get("parts", 1))
    return system, user


async def judge(spec: dict, row: dict, budget: cost.Budget, js: store.JudgementStore) -> dict:
    """One uptake judgement, cached in and written to `js` (see `judges.judged`)."""
    system, user = build(spec, row)
    return await judges.judged(js, rollout_id=row["rollout_id"], judge=JUDGE, model=spec["model"],
                               prompt_version=spec["prompt_version"], system=system, user=user,
                               parse=lambda text: parse(text, tuple(spec.get("tags", TAGS))),
                               budget=budget, what=f"{JUDGE} {row['rollout_id']}",
                               reasoning=spec.get("reasoning") == "on")
