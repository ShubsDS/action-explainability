"""The added contrast of the sized rerun with the grades as stored (before the regrade).

Runs scripts/payoff_added_contrast.py unedited, with the loader wrapped so that every row carries the
grade it was stored with. Read only. Run from the repository root:

    bin/td python scripts/payoff_added_contrast_as_stored.py
"""
import runpy
import sys

from td import regrades
from td.experiments import payoff_sensitivity as ps

_load = ps.load_shards


def _stored(cfg, pilot, sp):
    rows, left_out = _load(cfg, pilot, sp)
    return regrades.as_stored(rows), left_out


ps.load_shards = _stored
sys.argv = ["payoff_added_contrast.py"]
print("GRADES AS STORED (the regrade not applied)\n")
runpy.run_path("scripts/payoff_added_contrast.py", run_name="__main__")
