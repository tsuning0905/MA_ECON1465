# MA_ECON1465 — Final Project (Project Two)

**Do Local Chiefs Grant More Discretionary Tax Exemptions? Evidence from a Randomized Tax Collection Experiment in Kananga, D.R. Congo**
Tsu Ning Tsao (ECO1465 Applied Causal Machine Learning, University of Toronto, Fall 2026)

Extension of Balán, Bergeron, Tourek & Weigel (2022), *AER* 112(3). Replication package: <https://doi.org/10.3886/E147561V1>.

## Run everything (one command)

```bash
git clone https://github.com/tsuning0905/MA_ECON1465.git
cd MA_ECON1465            # this folder must contain 0_RawData/ (raw data, never modified)
pip install -r requirements.txt
python 00_master/00_master.py        # ~15 minutes on 2 cores: raw data -> all tables/figures -> paper PDF + memo
python 00_master/00_master.py --fast # quick check (fewer bootstrap draws/trees; numbers differ slightly)
```

Other options: `--rebuild` re-runs the port of the authors' data construction; `--no-paper` skips LaTeX.
No path needs editing: every script finds the project root from its own location. Seed **1465** everywhere.

## Folder layout

| Folder / file | Content | Edited by hand? |
|---|---|---|
| `0_RawData/` | raw de-identified data from the replication package + codebook | **never** (read-only) |
| `00_master/00_master.py` | sets paths and runs steps 1–4 in order | – |
| `01_preanalysis/01a_data_construction.py` | Python port of the authors' `2_Data_Construction.do` | – |
| `01_preanalysis/01_preanalysis.py` | sample, outcomes, covariates, missing values, dates → `final_property.csv.gz` | – |
| `02_analysis/02_analysis.py` | OLS, design checks, Lasso/Ridge, trees (sections S1–S12) | – |
| `02_analysis/02_causal_ml.py` | Benchmark Exercise, DoWhy, meta learners, DML, causal forest (sections C0–C4) | – |
| `data_intermediate/` | every generated dataset (rebuilt by the code; biased sample, CATEs, Monte Carlo draws) | no |
| `03_output/tables/` | `tableN_*.tex/.csv/.xlsx`; `key_numbers*.csv` = every number quoted in the text | no |
| `03_output/figures/` | `figN_*.pdf/.png` | no |
| `03_output/paper/` | `main.tex` (paper; `dags.tex` = Figure 2 in TikZ), `feedback_memo.tex`, `wordcount.py` | text only |

## Output ↔ paper

| Paper | File | Script, section |
|---|---|---|
| Table 1 Data sources and timing | `table1_data_sources` | 02_analysis S1 |
| Table 2 Summary statistics by arm | `table2_sumstats` | S1 |
| Figure 1 Owner age and exemptions | `fig1_exempt_by_age` | S2 |
| Table 3 Balance and attrition | `table3_balance` | S3 |
| Figure 2 Causal graphs + path table | `03_output/paper/dags.tex` (TikZ) | – |
| Table 4 Main OLS estimates ($\hat\tau_{RCT}$ = Panel B, col. 2) | `table4_ate` | S7 |
| Figure 3 Effect by age band | `fig3_effect_by_age` | S8 |
| Table 5 Ridge, Lasso, post-double-selection | `table5_regularization` | S10 |
| Figure 4 Pruned tree | `fig4_tree` | S12 |
| Table 6 Test errors of tree models | `table6_ml_errors` | S12 |
| Figure 5 Random-forest importance | `fig5_rf_importance` | S12 |
| Table 7 Benchmark Exercise | `table7_benchmark` | 02_causal_ml C1 |
| Figure 6 Overlap (biased sample) | `fig6_overlap` | C1 |
| Table 8 / Figure 7 Meta learners | `table8_metalearners`, `fig7_cate_meta` | C2 |
| Table 9 / Figure 8 DML and cumulative gain | `table9_dml_cate`, `fig8_gain` | C3 |
| Table 10 / Figure 9 Causal forest | `table10_forest_groups`, `fig9_forest` | C4 |
| Tables A1–A5 | `tableA1_age_checks`, `tableA2_replication`, `tableA3_robustness`, `tableA4_spillover`, `tableA5_heterogeneity` | 02_analysis S2, S6, S11, S4, S9 |
| Tables A6–A8 | `tableA6_nuisance_cv`, `tableA7_recipeB`, `tableA8_montecarlo` | 02_causal_ml C0, C1 |
| Figures A1–A5 | `figA1_ri`, `figA2_balance`, `figA3_network`, `figA4a_ridge`/`figA4b_lasso`, `figA5_pdp` | 02_analysis S11, S3, S4, S10, S12 |

## Samples

* **Full experimental sample** (everything except the benchmark rows): owner-linked properties with campaign-period
  fixed effects defined, 6,162 properties in 197 neighbourhoods.
* **Biased sample** (Benchmark Exercise only): Recipe B, symmetric logistic keep-rule on standardized owner age,
  γ = 1, α = 0, seed 1465 → 3,057 properties, 191 neighbourhoods (`data_intermediate/biased_sample_recipeB.csv.gz`).
  Table A8 repeats it with seeds 1465–1514.

## Randomness and inference

Seed 1465 for the train/test split, CV folds, forests, boosting, permutations, the 2,000 randomization-inference draws,
the biased sample and the learners; bootstrap draw *b* uses 1465 + *b*. Cross-fitting uses 5 folds formed by neighbourhood.
Bootstrap CIs resample neighbourhoods (500 draws for OLS/IPW, 200 for non-linear DML and the meta learners, all models
refit). DR, linear DML and causal-forest CIs use the efficient score with SEs clustered by neighbourhood.
Environment variables `ECO1465_NBOOT`, `ECO1465_NTREES`, `ECO1465_NMC`, `ECO1465_JOBS` change the defaults.

## Notes

* `0_RawData/0.8geography/neighborhood_transport_cost.csv` records campaign costs, which depend on treatment, so it is not used.
* The weekly-report pipelines (Weeks 6–11) used a 5,645-property complete-case file and Y = any exemption; the final paper
  uses one sample and Y = old-age exemption for the benchmark, so its numbers differ from the weekly reports.
