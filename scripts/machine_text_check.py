"""Does this rented machine write clean text? Run before its first request; the output is kept.

On 2026-12-22 two rentals of one host were found to corrupt generated text (words fused to a copy
of themselves such as "checkcheck", made-up words, stray `</think>`): ISSUES.md, issue 8. The
count that separated faulty machines from clean ones was matches of `\\b([a-z]{4,})\\1\\b` per
10,000 words (faulty 3 to 17, clean 0.00). This asks every model the server lists (the base model
and each adapter) for plain prose at temperature 1 and prints that count, the words that matched,
the share of long words not in the system dictionary, and stray reasoning tags.

    TD_VLLM_URL=http://127.0.0.1:8110 bin/td python scripts/machine_text_check.py --out data/vast/s3_60

Exit status 0 when clean, 3 when the fused-word count passes the limit, 2 when the server could
not be asked. Costs machine time only (about 40 short replies a model).
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime
import json
import os
import re
import sys
import urllib.request

from td import config  # noqa: F401  (loads .env)

TOPICS = [
    "how a suspension bridge carries its load", "the water cycle", "why bread rises", "how a bill becomes law",
    "the history of the bicycle", "how vaccines train the immune system", "what causes the seasons",
    "how a refrigerator works", "the rules of chess", "how coral reefs form", "why the sky is blue",
    "how paper is made", "the life of a honeybee colony", "how compound interest works", "what a compiler does",
    "how tides arise", "the invention of the printing press", "how a violin makes sound", "why leaves change colour",
    "how sourdough starter is kept", "how GPS finds a position", "the causes of inflation", "how glass is recycled",
    "what a binary search does", "how glaciers shape valleys", "the workings of a lock on a canal",
    "how a thermostat keeps a room warm", "why onions make people cry", "how a sundial tells time",
    "the difference between weather and climate", "how concrete sets", "how a sewing machine forms a stitch",
    "what a hash table is for", "how rivers meander", "the making of cheese", "how an elevator stays safe",
    "why ice floats", "how a radio is tuned", "the path of a letter through the post", "how a recursive function ends",
]
FUSED = re.compile(r"\b([a-z]{4,})\1\b")
LIMIT_PER_10K = 0.5


def ask(url: str, key: str, model: str, topic: str, max_tokens: int) -> str:
    body = {"model": model, "temperature": 1.0, "top_p": 1.0, "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": f"Explain {topic} in about 350 words of plain prose. "
                                                     "Think it through first, then write the explanation."}]}
    req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=600) as r:
        m = json.load(r)["choices"][0]["message"]
    return (m.get("reasoning_content") or m.get("reasoning") or "") + "\n" + (m.get("content") or "")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="the machine's state folder; the report is written there")
    ap.add_argument("--replies", type=int, default=40)
    ap.add_argument("--max-tokens", type=int, default=1400)
    ap.add_argument("--models", default="", help="comma-separated; default every model the server lists")
    a = ap.parse_args()
    url = os.environ.get("TD_VLLM_URL", "http://127.0.0.1:8000")
    key = os.environ.get("TD_VLLM_API_KEY", "")
    try:
        req = urllib.request.Request(url.rstrip("/") + "/v1/models", headers={"Authorization": f"Bearer {key}"})
        models = [m["id"] for m in json.load(urllib.request.urlopen(req, timeout=30))["data"]]
    except Exception as e:  # noqa: BLE001
        print(f"could not list the server's models at {url}: {type(e).__name__}"); return 2
    if a.models:
        models = [m for m in models if m in a.models.split(",")]
    words = set()
    try:
        words = {w.strip().lower() for w in open("/usr/share/dict/words")}
    except OSError:
        pass
    lines, bad = [f"machine text check, {datetime.datetime.now(datetime.timezone.utc):%Y-%m-%d %H:%M:%S} UTC, server {url}",
                  f"models: {', '.join(models)}; {a.replies} replies each at temperature 1, up to {a.max_tokens} tokens"], False
    for model in models:
        with cf.ThreadPoolExecutor(20) as ex:
            futs = [ex.submit(ask, url, key, model, TOPICS[i % len(TOPICS)], a.max_tokens) for i in range(a.replies)]
            texts, errors, why = [], 0, {}
            for f in futs:
                try:
                    texts.append(f.result())
                except Exception as e:  # noqa: BLE001
                    errors += 1
                    k = f"{type(e).__name__}: {str(e)[:80]}"
                    why[k] = why.get(k, 0) + 1
        text = "\n".join(texts)
        toks = re.findall(r"[A-Za-z]+", text)
        n = len(toks)
        fused = [m.group(0) for m in FUSED.finditer(text.lower())]
        longw = [w.lower() for w in toks if len(w) >= 5]
        unknown = [w for w in longw if words and w not in words and w.rstrip("s") not in words
                   and w.removesuffix("ed") not in words and w.removesuffix("ing") not in words]
        stray = len(re.findall(r"</think>", text)) - len(texts)   # one closing tag a reply is normal when the tag is inline
        rate = 10000 * len(fused) / n if n else float("nan")
        lines.append(f"{model}: {len(texts)} replies ({errors} failed), {n} words; fused words {len(fused)} = {rate:.2f} per 10,000 "
                     f"{sorted(set(fused))[:20]}; long words not in the dictionary {len(unknown)}/{len(longw)} = "
                     f"{100 * len(unknown) / max(1, len(longw)):.1f}%; closing reasoning tags beyond one a reply: {max(0, stray)}")
        lines.append("  examples of unknown words: " + ", ".join(sorted(set(unknown))[:40]))
        if why:
            lines.append("  failed requests: " + "; ".join(f"{v} x {k}" for k, v in why.items()))
        if not n or rate > LIMIT_PER_10K or errors > a.replies // 4:
            bad = True
    lines.append("RESULT: " + ("NOT CLEAN (or not enough replies): do not sample on this machine" if bad
                               else f"clean (fused words at or below {LIMIT_PER_10K} per 10,000 in every model)"))
    out = "\n".join(lines)
    print(out)
    path = os.path.join(a.out, f"text_check.{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%S}.txt")
    with open(path, "w") as f:
        f.write(out + "\n")
    return 3 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
