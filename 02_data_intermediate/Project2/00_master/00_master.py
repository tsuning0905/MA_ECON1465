"""
00_master.py - run the whole ECO1465 Final Project pipeline, in order. The user only runs this file.

    python 00_master/00_master.py              # everything: raw data -> tables/figures -> paper PDF (~15 min, 2 cores)
    python 00_master/00_master.py --rebuild    # also re-run the port of the authors' data construction
    python 00_master/00_master.py --no-paper   # skip compiling the LaTeX paper
    python 00_master/00_master.py --fast       # quick check: 20 bootstrap draws, 500 forest trees, 5 selection draws
                                               # (numbers then differ slightly from the paper)

Steps
  1. 01_preanalysis/01_preanalysis.py   0_RawData/ (read-only) -> data_intermediate/final_property.csv.gz
  2. 02_analysis/02_analysis.py         Tables 1-6, A1-A5; Figures 1, 3-5, A1-A5  (OLS, design, Lasso/Ridge, trees)
  3. 02_analysis/02_causal_ml.py        Tables 7-10, A6-A8; Figures 6-9 (benchmark exercise, DoWhy, meta learners,
                                        DML, causal forest)
  4. 03_output/paper/main.tex -> main.pdf and feedback_memo.tex -> feedback_memo.pdf (needs pdflatex)

All paths are relative to this file, so the repository can be cloned anywhere. Seed 1465 everywhere.
"""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
args = sys.argv[1:]
env = dict(os.environ)
if "--fast" in args:
    env.update(ECO1465_NBOOT="20", ECO1465_NTREES="500", ECO1465_NMC="5")


def step(name, cmd, cwd=ROOT):
    t0 = time.time()
    print(f"\n=== {name} ===", flush=True)
    subprocess.run(cmd, cwd=cwd, check=True, env=env)
    print(f"--- {name} finished in {time.time() - t0:.0f}s", flush=True)


step("1. Pre-analysis (clean data, build variables)",
     [PY, "01_preanalysis/01_preanalysis.py"] + (["--rebuild"] if "--rebuild" in args else []))
step("2. Analysis: OLS, design, regularization, trees", [PY, "02_analysis/02_analysis.py"])
step("3. Analysis: causal machine learning", [PY, "02_analysis/02_causal_ml.py"])

if "--no-paper" not in args:
    if shutil.which("pdflatex"):
        for tex in ["main.tex", "feedback_memo.tex"]:
            for _ in range(2):   # twice, for cross-references
                step(f"4. Compile {tex}", ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", tex],
                     cwd=ROOT / "03_output" / "paper")
        print("\nPaper:", ROOT / "03_output" / "paper" / "main.pdf")
    else:
        print("\n[warning] pdflatex not found - LaTeX not compiled (tables and figures are in 03_output/)")
