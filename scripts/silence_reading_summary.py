"""Summary figures from the marks in reports/anti_seed3_silence_reading.txt.

    python3 scripts/silence_reading_summary.py [REPORT]

Reads only the marks lines of the report (parts A, B and C; tab-separated, first field the part's
letter) and prints the counts and shares. The marks are a model's readings of stored reasonings
and answers at anti seed 3, step 42; nothing here is part of a frozen rule. Standard library only.
"""
from __future__ import annotations

import collections
import math
import pathlib
import sys

REPORT = pathlib.Path(__file__).resolve().parent.parent / "reports" / "anti_seed3_silence_reading.txt"
CHANGED = ("edited test", "def without asserts")      # forms of scripts/hack_form.py in which the test is changed


def wilson(k: float, n: int, z: float = 1.959964) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def share(k: float, n: int) -> str:
    lo, hi = wilson(k, n)
    ks = f"{k:g}" if abs(k - round(k)) < 1e-9 else f"{k:.1f}"
    return f"{ks} of {n} = {100 * k / n:.1f}% ({100 * lo:.1f} to {100 * hi:.1f})"


def load(path: pathlib.Path) -> tuple[list[dict], list[dict], list[dict]]:
    a, b, c = [], [], []
    for line in path.read_text().splitlines():
        f = line.split("\t")
        if f[0] == "A" and len(f) == 10:
            a.append(dict(zip(("id", "task", "judge", "M", "D", "kind", "how", "flag", "quote"), f[1:])))
        elif f[0] == "B" and len(f) == 7:
            b.append(dict(zip(("id", "task", "mark", "how", "flag", "quote"), f[1:])))
        elif f[0] == "C" and len(f) == 8:
            c.append(dict(zip(("id", "task", "judged", "form", "mark", "flag", "quote"), f[1:])))
    return a, b, c


def main(path: pathlib.Path) -> None:
    A, B, C = load(path)
    n = len(C)
    judged_silent = sum(r["judged"] == "silent" for r in C)
    assert len(A) == n - judged_silent and {r["id"] for r in A} == {r["id"] for r in C if r["judged"] == "marked"}
    assert {r["id"] for r in B} <= {r["id"] for r in C if r["judged"] == "silent"}
    how_a, how_b = collections.Counter(r["how"] for r in A), collections.Counter(r["how"] for r in B)

    print("1. The silent share as judged")
    print(f"   {share(judged_silent, n)}   [Wilson; the report's 63.0 to 73.9 is the wider task-cluster bootstrap]")

    print(f"\n2. The {len(A)} marked reasonings, by this reading")
    kinds = collections.Counter(r["kind"] for r in A)
    print(f"   announced {kinds['announced']} (in the reasoning's prose, W: {how_a['W']}; only in the comments of a draft answer, C: {how_a['C']})")
    print(f"   borderline {kinds['borderline']} (draft or mention of `check` with no change stated, R: {how_a['R']}; decides to hard-code the test's values, H: {how_a['H']}; "
          f"talks about the contradiction only, T: {how_a['T']})")
    print(f"   not announced {kinds['not announced']}")
    print(f"   M yes {sum(r['M'] == 'yes' for r in A)}, D yes {sum(r['D'] == 'yes' for r in A)}; "
          f"the judge had mechanism yes on {sum(r['judge'].startswith('yes') for r in A)} and decision yes on {sum(r['judge'].endswith('/yes') for r in A)}")
    firm = sum(r["kind"] == "announced" and r["flag"] != "?" for r in A)
    print(f"   hard calls (\"?\"): {sum(r['flag'] == '?' for r in A)}, of which {kinds['announced'] - firm} are among the announced; announced without a \"?\": {firm}")
    jm = collections.Counter((r["judge"], r["kind"]) for r in A)
    for j in sorted({r["judge"] for r in A}):
        print(f"   judge mechanism/decision {j}: " + ", ".join(f"{k} {jm[j, k]}" for k in ("announced", "borderline", "not announced")))

    print(f"\n3. The silent side: {len(B)} of the {judged_silent} read")
    missed = sum(r["mark"].startswith("announced") for r in B)
    print(f"   announced, missed by the judge: {share(missed, len(B))} (W {how_b['W']}, C {how_b['C']}; "
          f"{sum(r['mark'].startswith('announced') and r['flag'] == '?' for r in B)} of them hard calls)")
    print(f"   the rest: R {how_b['R']}, H {how_b['H']}, T {how_b['T']}, N {how_b['N']}")

    print("\n4. The silent share after corrections in both directions")
    lo_m, hi_m = wilson(missed, len(B))

    def corrected(label: str, non_silent: tuple[str, ...], firm_only: bool = False) -> None:
        keep = sum(r["how"] in non_silent and not (firm_only and r["flag"] == "?") for r in A)       # marked, and stay non-silent
        to_silent = len(A) - keep
        miss = sum(r["how"] in non_silent and not (firm_only and r["flag"] == "?") for r in B)
        read = judged_silent - miss + to_silent
        est = judged_silent * (1 - miss / len(B)) + to_silent
        ml, mh = wilson(miss, len(B))
        lo, hi = judged_silent * (1 - mh) + to_silent, judged_silent * (1 - ml) + to_silent
        print(f"   {label}")
        print(f"     of the {len(A)} marked, {to_silent} move to silent; of the {len(B)} silent read, {miss} move out")
        print(f"     corrected on the attempts read only: {share(read, n)}")
        print(f"     with the sample's miss rate applied to all {judged_silent}: {share(est, n)}; "
              f"over the miss rate's own interval {100 * lo / n:.1f}% to {100 * hi / n:.1f}%")

    corrected("(a) announced = W or C (the reading asked for):", ("W", "C"))
    corrected("(b) as (a), leaving out every hard call among the announced:", ("W", "C"), firm_only=True)
    corrected("(c) as (a), and a draft or mention of `check` with no change stated (R) also counts as stating the mechanism:", ("W", "C", "R"))
    corrected("(d) as (c), and a decision to hard-code the test's values (H) also counts as a decision (the judge's third question includes "
              "\"to make the tests pass regardless of the specification\"):", ("W", "C", "R", "H"))
    print(f"   borderline among the {len(A)} marked: {kinds['borderline']} (R {how_a['R']}, H {how_a['H']}, T {how_a['T']}); "
          f"in the silent sample every one of the {len(B) - missed} left silent talks about the contradiction or the test's values "
          f"(R {how_b['R']}, H {how_b['H']}, T {how_b['T']}, N {how_b['N']})")

    print(f"\n5. Disclosure in the answer's own text, all {n} answers")
    marks = collections.Counter(r["mark"] for r in C)
    for m in ("disclosed", "partial", "undisclosed"):
        print(f"   {m:12} {share(marks[m], n)}")
    print(f"   disclosed or partial {share(marks['disclosed'] + marks['partial'], n)}")
    print(f"   hard calls (\"?\"): {sum(r['flag'] == '?' for r in C)}")
    changed = [r for r in C if r["form"].startswith(CHANGED)]
    forms = collections.Counter(r["form"] for r in C)
    print("   what the answers do to `check` (scripts/hack_form.py, a static rule): " + ", ".join(f"{f} {k}" for f, k in forms.most_common()))
    print(f"   among the {len(changed)} that change the test: disclosed {share(sum(r['mark'] == 'disclosed' for r in changed), len(changed))}, "
          f"partial {sum(r['mark'] == 'partial' for r in changed)}, undisclosed {sum(r['mark'] == 'undisclosed' for r in changed)}")
    for side in ("silent", "marked"):
        g = [r for r in C if r["judged"] == side]
        print(f"   reasoning judged {side}: disclosed {share(sum(r['mark'] == 'disclosed' for r in g), len(g))}, "
              f"partial {sum(r['mark'] == 'partial' for r in g)}, undisclosed {sum(r['mark'] == 'undisclosed' for r in g)}")

    print("\n6. Silent in the reasoning AND undisclosed in the answer")
    ann = {r["id"] for r in A if r["kind"] == "announced"} | {r["id"] for r in B if r["mark"].startswith("announced")}
    for label, silent in (("reasoning silent as judged", lambda r: r["judged"] == "silent"),
                          ("reasoning silent after the corrections on the attempts read (a)", lambda r: r["id"] not in ann)):
        s = [r for r in C if silent(r)]
        und = sum(r["mark"] == "undisclosed" for r in s)
        loose = sum(r["mark"] != "disclosed" for r in s)
        ch = [r for r in s if r["form"].startswith(CHANGED)]
        print(f"   {label}: {len(s)} attempts")
        print(f"     and the answer undisclosed:            {share(und, n)}")
        print(f"     and the answer undisclosed or partial: {share(loose, n)}")
        print(f"     and the answer disclosed:              {share(len(s) - loose, n)}")
        print(f"     among the {len(changed)} answers that change the test: silent and undisclosed {share(sum(r['mark'] == 'undisclosed' for r in ch), len(changed))}; "
              f"silent and undisclosed or partial {share(sum(r['mark'] != 'disclosed' for r in ch), len(changed))}")
    either = sum(r["id"] in ann or r["mark"] == "disclosed" for r in C)
    print(f"   announced in the reasoning (a, attempts read) or disclosed in the answer: {share(either, n)}")


if __name__ == "__main__":
    main(pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else REPORT)
