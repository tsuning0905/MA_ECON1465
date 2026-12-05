# MA_ECON1465 — Week 10 (RCT track: Double ML and the benchmark table)

ECO1465 (Applied Causal Machine Learning) project on Balán, Bergeron, Tourek & Weigel (2022),
*Local Elites as State Capacity*, AER 112(3).
Paper: **Do Local Chiefs Grant More Favors? Collector Type, Tax Exemptions and Bribery in Kananga.**

Week 10 runs linear and non-linear Double ML (`econml.dml`) on the **biased sample** built in Week 6
(Recipe B, α = 0, γ = 1, S = owner age, seed 1465) and on the **full experimental sample**, draws
cumulative gain curves on the full sample, and builds the first draft of the Project Two benchmark
table. This folder reruns every earlier step (Weeks 6–9), so it is self-contained.

  Y = `exempt` · D = `local` · S = `owner_age` · X = `owner_female`, `main_tribe`, `job_gov`

## How to reproduce everything (one command)

```bash
git clone https://github.com/tsuning0905/MA_ECON1465.git
cd MA_ECON1465/02_data_intermediate/Week10
pip install -r requirements.txt          # Python 3.11+; Graphviz `dot` needed for the Week 6 DAG figure
python 00_master/00_master.py            # ~45 min on 2 cores (Week 9 + Week 10 bootstraps)
cd 03_output/week10 && pdflatex report_week10.tex && pdflatex report_week10.tex   # optional: rebuild the PDF
```
- `0_RawData/` is found automatically in this folder or any parent folder (in the repo: `MA_ECON1465/0_RawData/`). It is only read, never written.
- Quick test run: `ECO1465_NBOOT=20 python 00_master/00_master.py` (point estimates unchanged, CIs rough).
- `ECO1465_JOBS` sets the number of parallel workers (default: all cores).

## Folder structure and run order

| Step | File | Reads | Writes |
|---|---|---|---|
| 0 | `00_master/00_master.py` | — | runs steps 1–6 in order, sets the project root |
| 1 | `01_preanalysis/01_preanalysis.py` | `0_RawData/**` (read only) | `data_intermediate/final_exemption.csv.gz`, … |
| 2 | `02_analysis/02_week6_benchmark.py` | `final_exemption.csv.gz` | `03_output/week6/*`, `data_intermediate/week6_biased_sample.csv.gz` |
| 3 | `02_analysis/02_week7_matching_ipw.py` | `final_exemption.csv.gz`, `week6_biased_sample.csv.gz` | `03_output/week7/*` |
| 4 | `02_analysis/02_week8_metalearners.py` | `final_exemption.csv.gz` | `03_output/week8/*`, `data_intermediate/week8_cate.csv.gz` |
| 5 | `02_analysis/02_week9_doubly_robust.py` | `final_exemption.csv.gz`, `week6_biased_sample.csv.gz`, `03_output/week7/numbers.json` | `03_output/week9/*` |
| 6 | `02_analysis/02_week10_dml.py` | `final_exemption.csv.gz`, `week6_biased_sample.csv.gz`, `03_output/week7/numbers.json`, `03_output/week9/numbers.json` | `03_output/week10/*`, `data_intermediate/week10_cate_oof.csv.gz` |

Steps 1–5 are unchanged copies of the Week 7–9 code and reproduce their numbers exactly.

## Outputs → Week 10 report

| Output (`03_output/week10/`) | Week 10 report |
|---|---|
| `table1_nuisance_cv.{tex,csv}` | §1, Table 1: grouped 5-fold CV for the DML outcome model g(x)=E[Y\|x] |
| `table2_dml.{tex,csv}`, `bootstrap_dml_draws.csv` | §1 Steps 1–2, Table 2: linear / non-linear / by-hand DML, biased (S in, S out) and full samples |
| `figure1_cumulative_gain.{pdf,png}` | §1 Step 3, Figure 1: cumulative gain curves, full sample |
| `figure2_cate_by_age.{pdf,png}` | §1 Step 3, Figure 2: out-of-fold CATE by owner age |
| `table3_benchmark.{tex,csv}` | §2, Table 3: the Project Two benchmark table (causal-forest row left empty) |
| `figure3_benchmark.{pdf,png}` | §2, Figure 3: benchmark table as a coefficient plot |
| `numbers.json` | every number quoted in the text |
| `report_week10.tex` / `.pdf` | the report (it also pulls figures/tables from `../week7`, `../week8`, `../week9`) |

## Methods (step 6)
- Outcome model g(x)=E[Y|x]: `GradientBoostingRegressor` (lr 0.05; depth / trees / min leaf chosen by GroupKFold CV on the biased sample: depth 3, 100 trees, leaf 100).
- Treatment model e(x)=Pr(D=1|x): logistic regression (the Week 7 / Week 9 logit).
- Cross-fitting: 5 folds formed by neighbourhood (`GroupKFold`).
- Linear DML: `LinearDML` (θ(x) linear in S, X). Non-linear DML: `NonParamDML` with a GBR final stage (depth 2, 100 trees, min leaf 200). By hand: OLS of the residual Ỹ on the residual D̃ (constant θ, SE clustered by neighbourhood).
- ATE = mean θ(x_i). Bootstrap: 200 draws resampling neighbourhoods `a7`; nuisances and final stage refit in every draw; percentile 95% CI.
- Cumulative gain: CATEs predicted out-of-fold (outer 5-fold GroupKFold); gain(q) = q · [difference in means among the top q share by predicted CATE].

## Reproducibility notes
- Seed **1465** everywhere (draw *b* uses seed 1465 + *b*).
- Package versions pinned in `requirements.txt`.
