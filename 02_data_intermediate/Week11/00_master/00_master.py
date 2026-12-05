"""
00_master.py — run the whole ECO1465 Week 11 pipeline from raw data to outputs.

Usage (from anywhere):
    python 00_master/00_master.py
The project root is found from this file's location; no path needs editing.
Raw data (0_RawData/) is looked up in this folder or any parent folder (in the repo
it is MA_ECON1465/0_RawData) and is only read, never written.

Order
  01_preanalysis/01_preanalysis.py          raw data -> data_intermediate/ (final datasets)
  02_analysis/02_week6_benchmark.py         Week 6: benchmark, biased sample (Recipe B, seed 1465)
  02_analysis/02_week7_matching_ipw.py      Week 7: PS matching and IPW
  02_analysis/02_week8_metalearners.py      Week 8: S-, T-, X-learners (full sample)
  02_analysis/02_week9_doubly_robust.py     Week 9: DR learners (biased sample, S in / S out; full sample)
  02_analysis/02_week10_dml.py              Week 10: linear / non-linear DML, cumulative gain
  02_analysis/02_week11_causal_forest.py    Week 11: causal forest (full + biased), group effects,
                                            final benchmark table, propensity recovery

Optional environment variables: ECO1465_JOBS (parallel workers, default all cores),
ECO1465_NBOOT (bootstrap draws, default 200; e.g. 20 for a quick test run),
ECO1465_NTREES (causal-forest trees, default 4000; e.g. 400 for a quick test run).
"""
import os
import runpy
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["ECO1465_ROOT"] = str(ROOT)

STEPS = [
    "01_preanalysis/01_preanalysis.py",
    "02_analysis/02_week6_benchmark.py",
    "02_analysis/02_week7_matching_ipw.py",
    "02_analysis/02_week8_metalearners.py",
    "02_analysis/02_week9_doubly_robust.py",
    "02_analysis/02_week10_dml.py",
    "02_analysis/02_week11_causal_forest.py",
]
# optional: run only from a given step, e.g. `python 00_master/00_master.py 02_week11`
start = sys.argv[1] if len(sys.argv) > 1 else None
if start:
    STEPS = STEPS[[i for i, s in enumerate(STEPS) if start in s][0]:]

for step in STEPS:
    t0 = time.time()
    print(f"\n===== {step} =====", flush=True)
    runpy.run_path(str(ROOT / step), run_name="__main__")
    print(f"----- done in {time.time() - t0:.0f}s", flush=True)
