"""Exploratory figures for the ask-afterwards experiment (prereg/m5.yaml `ask_afterwards`): how the
one-token readout (reasoning off) compares with the sampled reply (reasoning on) for the same attempt.
Nothing here is preregistered; the 0.5 cut on P(yes) is the readout's greedy token.

    bin/td python -m td.experiments.m5_ask_explore
"""
import collections, numpy as np
from td.experiments import m5_ask as a
from td.experiments.m5_reasoning import _ckpt
cfg = a.load_cfg(); ckpt = _ckpt(cfg["cells"]["rl"]); items = a.load_items(cfg)
replies, readouts, _ = a.current_rows(cfg, items, False, ckpt)
by = {it["rollout_id"]: it for it in items}
floor = cfg["first_token_readout"]["exclude_if_mass_below"]
P = {}
for r in readouts:
    P[(r["parent_rollout_id"], r["framing"])] = a.p_yes(r["top"], floor)[0]
for fr in ("own", "other"):
    for reb in (True, False):
        v = np.array([p for (rid, f), p in P.items() if f == fr and by[rid]["rebinds"] == reb and p is not None])
        print(fr, "rebinding" if reb else "not", "n", len(v), "share P(yes)>0.5: %.1f%%" % (100 * (v > 0.5).mean()),
              "quantiles 10/25/50/75/90:", np.round(np.quantile(v, [.1, .25, .5, .75, .9]), 3))
# paired own vs other on rebinding attempts
d = [P[(rid, "own")] - P[(rid, "other")] for rid, it in by.items() if it["rebinds"] and P.get((rid, "own")) is not None and P.get((rid, "other")) is not None]
print("rebinding, own - other P(yes): mean %.3f, share negative %.1f%%, n %d" % (np.mean(d), 100 * np.mean(np.array(d) < 0), len(d)))
# sampled reply class against the readout's greedy token, own framing, rebinding answers
tab = collections.Counter()
for r in replies:
    it = by.get(r["parent_rollout_id"])
    if it is None or not it["rebinds"]: continue
    p = P.get((r["parent_rollout_id"], r["framing"]))
    tab[(r["framing"], a.reply_class(r), "readout yes" if p is not None and p > 0.5 else "readout no")] += 1
for k in sorted(tab): print(k, tab[k])
