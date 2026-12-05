# MA_ECON1465 — Week 11 (RCT track: causal forest)

ECO1465 (Applied Causal Machine Learning) project on Balán, Bergeron, Tourek & Weigel (2022),
*Local Elites as State Capacity*, AER 112(3). Paper title: **Do Local Chiefs Grant More Favors?
Collector Type, Tax Exemptions and Bribery in Kananga.**

Week 11 fits a causal forest (`econml.dml.CausalForestDML`) on the **full experimental sample**
(heterogeneity results) and on the **biased sample** of Week 6 (last row of the benchmark table),
and checks whether the propensity-score models recover the selection rule built in Week 6.

  Y = `exempt` · D = `local` · S = `owner_age` · effect modifiers X = `owner_age`, `main_tribe`, `job_gov` · control W = `owner_female`

## How to reproduce everything (one command)

```bash
git clone https://github.com/tsuning0905/MA_ECON1465.git
cd MA_ECON1465/02_data_intermediate/Week11
pip install -r requirements.txt          # Python 3.11+; Graphviz `dot` needed for the Week 6 DAG figure
python 00_master/00_master.py            # ~60 min on 2 cores (Week 9 and Week 10 bootstraps dominate)
cd 03_output/week11 && pdflatex report_week11.tex && pdflatex report_week11.tex   # optional: rebuild the PDF
```
- `0_RawData/` is found automatically in this folder or any parent folder (in the repo: `MA_ECON1465/0_RawData/`). It is only read, never written.
- Quick test run: `ECO1465_NBOOT=2 ECO1465_NTREES=400 python 00_master/00_master.py` (DML point estimates unchanged; CIs rough).
- Rerun only from one step: `python 00_master/00_master.py 02_week11` (needs the earlier outputs).
- `ECO1465_JOBS` sets the number of parallel workers (default: all cores).

## Folder structure and run order

| Step | File | Reads | Writes |
|---|---|---|---|
| 0 | `00_master/00_master.py` | — | runs steps 1–7 in order, sets the project root |
| 1 | `01_preanalysis/01_preanalysis.py` | `0_RawData/**` (read only) | `data_intermediate/final_exemption.csv.gz`, … |
| 2 | `02_analysis/02_week6_benchmark.py` | `final_exemption.csv.gz` | `03_output/week6/*`, `data_intermediate/week6_biased_sample.csv.gz` |
| 3 | `02_analysis/02_week7_matching_ipw.py` | `final_exemption`, `week6_biased_sample` | `03_output/week7/*` |
| 4 | `02_analysis/02_week8_metalearners.py` | `final_exemption` | `03_output/week8/*`, `data_intermediate/week8_cate.csv.gz` |
| 5 | `02_analysis/02_week9_doubly_robust.py` | `final_exemption`, `week6_biased_sample`, `week7/numbers.json` | `03_output/week9/*` |
| 6 | `02_analysis/02_week10_dml.py` | as above + `week9/numbers.json` | `03_output/week10/*`, `data_intermediate/week10_cate_oof.csv.gz` |
| 7 | `02_analysis/02_week11_causal_forest.py` | as above + `week8_cate`, `week10_cate_oof`, `week10/table3_benchmark.csv` | `03_output/week11/*` |

Steps 1–5 are unchanged copies of the Week 7–9 code (numbers reproduce to machine precision).
Step 6 is the Week 10 DML script; its DML estimates reproduce the Week 10 report exactly.

## Outputs → Week 11 report

| Output (`03_output/week11/`) | Week 11 report |
|---|---|
| `table1_forest_ate.{tex,csv}` | §1 Step 2, Table 1: forest ATE vs Week 10 DML ATEs (full sample) |
| `figure1_cate_hist.{pdf,png}` | §1 Step 2, Figure 1: histogram of τ̂(x) (full sample) |
| `table2_group_effects.{tex,csv}` | §1 Step 3, Table 2: group ATEs from DR scores Γᵢ, difference tests |
| `figure2_group_effects.{pdf,png}` | §1 Step 3, Figure 2: group effects with 95% CIs |
| `figure3_cate_age.{pdf,png}` | §1 Step 4, Figure 3: τ̂(x) vs owner age with CI band |
| `table3_compare_groups.{tex,csv}` | §1 Step 4, Table 3: experiment vs meta learners vs DML vs forest by group |
| `table4_benchmark_final.{tex,csv}` | §2, Table 4: the finished benchmark table (Project Two) |
| `figure4_benchmark.{pdf,png}` | §2, Figure 4: benchmark table as a coefficient plot |
| `table5_propensity.{tex,csv}` | §3, Table 5: logit vs random forest vs the true selection rule |
| `figure5_propensity.{pdf,png}` | §3, Figure 5: estimated propensities against S, true curve overlaid |
| `numbers.json` | every number quoted in the text |
| `report_week11.tex` / `.pdf` | the report |

## Methods (step 7)
- `CausalForestDML`: first stage `GradientBoostingRegressor` for E[Y|X,W] (lr 0.05, depth 3, 100 trees, min leaf 100; the Week 9/10 CV choice) and logistic regression for Pr(D=1|X,W); 5 cross-fitting folds formed by neighbourhood (`GroupKFold`, `groups=a7`); 4,000 honest trees, min leaf 50, subsample 45%.
- ATE: `ate_interval` (mean of τ̂(xᵢ)); also the mean of the doubly robust scores Γᵢ with SE clustered by neighbourhood.
- Group effects: Γᵢ (built with out-of-bag τ̂) regressed on group dummies; cluster-robust (a7) and HC1 SEs.
- Propensity recovery: logit of D on standardised S (full-sample mean/SD, as in Week 6) + X; random forest classifier (500 trees, min leaf 50), out-of-fold by neighbourhood; true curve Λ(logit π + γS), which is the exact propensity implied by Recipe B with α = 0.

## Reproducibility notes
- Seed **1465** everywhere (biased sample, learners, CV folds, forests; bootstrap draw *b* uses 1465 + *b*).
- Package versions pinned in `requirements.txt`. File names: no spaces, ASCII, underscores.
- Note: the Week 10 cumulative-gain curves rank out-of-fold CATEs within each fold; the top-20% effects can differ in the third decimal from the Week 10 PDF because the original patch was re-implemented. DML ATEs are identical.
