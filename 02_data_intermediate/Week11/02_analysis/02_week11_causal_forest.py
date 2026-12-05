"""
02_week11_causal_forest.py
==========================
Week 11 report, RCT track (called by 00_master/00_master.py after the Week 6-10 scripts).

  D  = local            1 = neighbourhood randomly assigned to Local (chief), 0 = Central
  Y  = exempt           1 = collector registered the property as tax-exempt
  S  = owner_age        selection variable of the Week 6 biased sample (Recipe B, gamma = 1)

Causal forest (generalized random forest) with EconML CausalForestDML.
  X (effect modifiers, fixed before looking at any forest output):
      owner_age   - the legal exemption rule (55+) and the Week 8 / Week 10 age pattern
      main_tribe  - Luluwa owner: coethnic-favouritism hypothesis (chiefs are mostly Luluwa)
      job_gov     - owner works for the state: connections / reciprocity hypothesis
  W (controls only): owner_female
  Stage 1 (cross-fitted, 5 folds formed by neighbourhood a7):
      g(x,w) = E[Y|x,w]   GradientBoostingRegressor (the Week 9/10 tuned GBR)
      e(x,w) = Pr(D=1|x,w) logistic regression (the Week 7/9/10 logit)
  Stage 2: honest causal forest on the residuals,
      tau(x) = argmin_t sum_i alpha_i(x) (Y~_i - t D~_i)^2 = sum a_i D~_i Y~_i / sum a_i D~_i^2

Sections (match the report)
  1. Step 1-2: forest on the FULL sample, ATE (ate_interval), CATE histogram
                                     -> figure1_cate_hist.{pdf,png}, table1_forest_ate.{csv,tex}
  1. Step 3: group effects from doubly robust scores Gamma_i regressed on group dummies
             (cluster-robust SE by neighbourhood; HC1 reported too)
                                     -> table2_group_effects.{csv,tex}, figure2_group_effects.{pdf,png}
  1. Step 4: tau(x) vs owner age with CI band, variable importance, comparison with Week 8 meta
             learners and Week 10 DML           -> figure3_cate_age.{pdf,png}, table3_compare_groups.{csv,tex}
  2. Forest on the BIASED sample (S in X), last row of the benchmark table
                                     -> table4_benchmark_final.{csv,tex}, figure4_benchmark.{pdf,png}
  3. Recovering the Week 6 propensity: logit vs random forest classifier vs the true rule
                                     -> table5_propensity.{csv,tex}, figure5_propensity.{pdf,png}
  All numbers quoted in the report   -> numbers.json

Inputs : data_intermediate/final_exemption.csv.gz, week6_biased_sample.csv.gz, week8_cate.csv.gz,
         week10_cate_oof.csv.gz; 03_output/week7, week9, week10 numbers.json and
         03_output/week10/table3_benchmark.csv
Seed   : 1465 everywhere (forests, folds, random forest classifier).
Trees  : ECO1465_NTREES (default 4000) for the reported run.
Packages: pandas 3.0.5, numpy 2.5.3, statsmodels 0.15.0, scikit-learn 1.9.1, econml 0.17.0,
          matplotlib 3.11.2 (pinned in requirements.txt).
"""
from __future__ import annotations

import json
import os
import warnings
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import statsmodels.api as sm
import statsmodels.formula.api as smf
from econml.dml import CausalForestDML
from sklearn.ensemble import GradientBoostingRegressor, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss
from sklearn.model_selection import GroupKFold

warnings.filterwarnings("ignore")

ROOT = Path(os.environ.get("ECO1465_ROOT", Path(__file__).resolve().parents[1]))
INTER = ROOT / "data_intermediate"
OUT = ROOT / "03_output" / "week11"
OUT.mkdir(parents=True, exist_ok=True)

SEED = 1465
N_TREES = int(os.environ.get("ECO1465_NTREES", "4000"))   # must be a multiple of subforest_size = 4
N_FOLDS = 5
N_JOBS = int(os.environ.get("ECO1465_JOBS", "-1"))
MIN_LEAF = 50                     # binary outcome: at least 50 properties per leaf (chosen a priori)
XV = ["owner_age", "main_tribe", "job_gov"]        # effect modifiers
WV = ["owner_female"]                              # controls
COVS = ["owner_age", "owner_female", "main_tribe", "job_gov"]
NUM: dict = {"seed": SEED, "n_trees": N_TREES, "n_folds": N_FOLDS, "min_leaf": MIN_LEAF,
             "X": XV, "W": WV}

# ---------------------------------------------------------------------------
# Data and numbers carried over
# ---------------------------------------------------------------------------
raw = pd.read_csv(INTER / "final_exemption.csv.gz")
full = raw.dropna(subset=["exempt", "local"] + COVS).reset_index(drop=True)
biased = pd.read_csv(INTER / "week6_biased_sample.csv.gz").reset_index(drop=True)
W7 = json.loads((ROOT / "03_output" / "week7" / "numbers.json").read_text())
W10 = json.loads((ROOT / "03_output" / "week10" / "numbers.json").read_text())
B10 = pd.read_csv(ROOT / "03_output" / "week10" / "table3_benchmark.csv")
W6 = json.loads((ROOT / "03_output" / "week6" / "numbers.json").read_text())
tau_rct, rct_lo, rct_hi = W10["tau_rct"], W10["rct_lo"], W10["rct_hi"]
tau_naive = W10["tau_naive"]
GBR_PAR = dict(W10["gbr_params"], random_state=SEED)
NUM.update({"n_full": len(full), "n_biased": len(biased), "tau_rct": tau_rct, "tau_naive": tau_naive,
            "n_clusters_full": int(full.a7.nunique()), "n_clusters_biased": int(biased.a7.nunique()),
            "gbr_params": W10["gbr_params"]})


def make_forest():
    return CausalForestDML(
        model_y=GradientBoostingRegressor(**GBR_PAR),
        model_t=LogisticRegression(C=1e6, max_iter=5000),
        discrete_treatment=True, cv=GroupKFold(N_FOLDS),
        n_estimators=N_TREES, min_samples_leaf=MIN_LEAF, max_samples=0.45,
        honest=True, inference=True, random_state=SEED, n_jobs=N_JOBS)


def fit_forest(d):
    X, W = d[XV].astype(float).to_numpy(), d[WV].astype(float).to_numpy()
    cf = make_forest()
    cf.fit(d["exempt"].to_numpy(float), d["local"].to_numpy(), X=X, W=W,
           groups=d["a7"].to_numpy(), cache_values=True)
    return cf, X


def dr_scores(cf, d, X):
    """Doubly robust scores Gamma_i = tau_oob(x_i) + D~_i/(e(1-e)) (Y~_i - tau_oob(x_i) D~_i)."""
    y_res, t_res = cf.residuals_[0].ravel(), cf.residuals_[1].ravel()
    e_hat = d["local"].to_numpy(float) - t_res
    tau_oob = cf.model_final_.oob_predict(X).ravel()   # out-of-bag CATE (no own-observation leakage)
    gamma = tau_oob + t_res / (e_hat * (1 - e_hat)) * (y_res - tau_oob * t_res)
    return gamma, tau_oob, e_hat


def mean_ci(g, groups):
    """Mean of Gamma with cluster-robust (a7) and HC1 SEs."""
    ones = np.ones(len(g))
    mc = sm.OLS(g, ones).fit(cov_type="cluster", cov_kwds={"groups": groups})
    mh = sm.OLS(g, ones).fit(cov_type="HC1")
    t, se = float(mc.params[0]), float(mc.bse[0])
    return {"tau": t, "se_cluster": se, "lo": t - 1.96 * se, "hi": t + 1.96 * se, "se_hc1": float(mh.bse[0])}


def f3(v, sign=False):
    t = f"{v:+.3f}" if sign else f"{v:.3f}"
    return t.replace("-", "$-$")


# ===========================================================================
# 1. Full experimental sample
# ===========================================================================
cf_full, X_full = fit_forest(full)
lo, hi = cf_full.ate_interval(X_full, alpha=0.05)
cate_full = cf_full.effect(X_full).ravel()
g_full, oob_full, e_full = dr_scores(cf_full, full, X_full)
NUM["full"] = {"ate": float(cf_full.ate(X_full)), "ate_lo": float(lo), "ate_hi": float(hi),
               "ate_dr_econml": float(np.ravel(cf_full.ate_)[0]),
               "ate_dr_econml_se": float(np.ravel(cf_full.ate_stderr_)[0]),
               "gamma": mean_ci(g_full, full.a7.to_numpy()),
               "cate_sd": float(cate_full.std()), "cate_p05": float(np.percentile(cate_full, 5)),
               "cate_p95": float(np.percentile(cate_full, 95)),
               "cate_min": float(cate_full.min()), "cate_max": float(cate_full.max()),
               "share_neg": float((cate_full < 0).mean()),
               "e_range": [float(e_full.min()), float(e_full.max())],
               "importance": dict(zip(XV, map(float, cf_full.feature_importances_)))}
# pointwise CI widths: how much of the spread is noise
pt_lo, pt_hi = cf_full.effect_interval(X_full, alpha=0.05)
NUM["full"]["share_pointwise_ci_excl_zero"] = float(((pt_lo.ravel() > 0) | (pt_hi.ravel() < 0)).mean())
NUM["full"]["median_pointwise_ci_width"] = float(np.median(pt_hi.ravel() - pt_lo.ravel()))
for s in ("biased__S", "full__S"):
    for k in ("linear", "nonpar"):
        NUM.setdefault("dml", {})[f"{k}__{s}"] = W10["dml"][f"{k}__{s}"]

# Table 1: forest ATE vs last week's DML ATEs (full sample)
t1 = [("Causal forest, \\texttt{ate\\_interval} (mean of $\\hat\\tau(x_i)$)", NUM["full"]["ate"],
       NUM["full"]["ate_lo"], NUM["full"]["ate_hi"], "a"),
      ("Causal forest, mean of DR scores $\\Gamma_i$ (cluster SE)", NUM["full"]["gamma"]["tau"],
       NUM["full"]["gamma"]["lo"], NUM["full"]["gamma"]["hi"], "c"),
      ("Linear DML (Week 10)", W10["dml"]["linear__full__S"]["tau"], W10["dml"]["linear__full__S"]["lo"],
       W10["dml"]["linear__full__S"]["hi"], "b"),
      ("Non-linear DML (Week 10)", W10["dml"]["nonpar__full__S"]["tau"], W10["dml"]["nonpar__full__S"]["lo"],
       W10["dml"]["nonpar__full__S"]["hi"], "b"),
      ("Experimental benchmark $\\hat\\tau^{\\,\\mathrm{RCT}}$ (OLS)", tau_rct, rct_lo, rct_hi, "c")]
pd.DataFrame(t1, columns=["estimator", "ate", "lo", "hi", "ci_type"]).to_csv(OUT / "table1_forest_ate.csv", index=False)
with open(OUT / "table1_forest_ate.tex", "w") as fh:
    fh.write("\\begin{tabular}{lccc}\n\\toprule\nEstimator (full sample) & ATE & 95\\% CI & CI width \\\\\n\\midrule\n")
    for e, a, l, h, c in t1:
        fh.write(f"{e} & {f3(a)} & [{f3(l)}, {f3(h)}]$^{c}$ & {h - l:.3f} \\\\\n")
    fh.write("\\bottomrule\n\\end{tabular}\n")

# Figure 1: histogram of CATEs (full sample)
fig, ax = plt.subplots(figsize=(5.6, 2.8))
ax.hist(cate_full, bins=50, color="#4C72B0", alpha=0.8)
ax.axvline(NUM["full"]["ate"], color="#DD8452", lw=1.4, label=f"Forest ATE = {NUM['full']['ate']:.3f}")
ax.axvline(0, color="black", lw=0.6)
ax.set_xlabel(r"$\hat\tau(x)$: effect of Local on Pr(exempt)", fontsize=8)
ax.set_ylabel("Properties", fontsize=8)
ax.legend(fontsize=7, frameon=False)
ax.set_title(f"Full experimental sample (N = {len(full):,}): causal-forest CATEs", fontsize=9)
fig.tight_layout()
for ext in ("pdf", "png"):
    fig.savefig(OUT / f"figure1_cate_hist.{ext}", dpi=200)
plt.close(fig)

# ---------------------------------------------------------------------------
# Step 3: group effects from Gamma_i (best linear projection on group dummies)
# ---------------------------------------------------------------------------
full["age55"] = (full["owner_age"] >= 55).astype(int)
full["gamma"] = g_full
GROUPS = [("age55", "Owner 55 or older", "Owner under 55"),
          ("main_tribe", "Luluwa owner", "Not Luluwa"),
          ("job_gov", "Works for the state", "Does not")]
rows = []
for var, lab1, lab0 in GROUPS:
    # Gamma on two group dummies (no constant): coefficients = group ATEs
    dm = pd.DataFrame({"g1": full[var], "g0": 1 - full[var]})
    mc = sm.OLS(full["gamma"], dm).fit(cov_type="cluster", cov_kwds={"groups": full["a7"]})
    mh = sm.OLS(full["gamma"], dm).fit(cov_type="HC1")
    # difference test: Gamma on constant + dummy
    md = smf.ols(f"gamma ~ {var}", full).fit(cov_type="cluster", cov_kwds={"groups": full["a7"]})
    mdh = smf.ols(f"gamma ~ {var}", full).fit(cov_type="HC1")
    for g, lab in (("g1", lab1), ("g0", lab0)):
        rows.append({"split": var, "group": lab, "n": int(dm[g].sum()), "tau": float(mc.params[g]),
                     "se": float(mc.bse[g]), "se_hc1": float(mh.bse[g]),
                     "lo": float(mc.params[g] - 1.96 * mc.bse[g]), "hi": float(mc.params[g] + 1.96 * mc.bse[g]),
                     "mean_cate": float(cate_full[dm[g].to_numpy() == 1].mean()),
                     "diff": float(md.params[var]), "diff_se": float(md.bse[var]),
                     "diff_p": float(md.pvalues[var]), "diff_p_hc1": float(mdh.pvalues[var])})
t2 = pd.DataFrame(rows)
t2.to_csv(OUT / "table2_group_effects.csv", index=False)
NUM["groups"] = t2.to_dict("records")
with open(OUT / "table2_group_effects.tex", "w") as fh:
    fh.write("\\begin{tabular}{llrcccc}\n\\toprule\n"
             "Split & Group & $N$ & ATE (SE) & 95\\% CI & Difference (SE) & $p$ (cluster / HC1) \\\\\n\\midrule\n")
    for i, (var, lab1, lab0) in enumerate(GROUPS):
        a, b = t2[(t2.split == var)].iloc[0], t2[(t2.split == var)].iloc[1]
        name = {"age55": "Age", "main_tribe": "Tribe", "job_gov": "State job"}[var]
        fh.write(f"{name} & {a.group} & {a.n:,} & {f3(a.tau)} ({a.se:.3f}) & [{f3(a.lo)}, {f3(a.hi)}] & "
                 f"\\multirow{{2}}{{*}}{{{f3(a['diff'])} ({a.diff_se:.3f})}} & "
                 f"\\multirow{{2}}{{*}}{{{a.diff_p:.2f} / {a.diff_p_hc1:.2f}}} \\\\\n")
        fh.write(f" & {b.group} & {b.n:,} & {f3(b.tau)} ({b.se:.3f}) & [{f3(b.lo)}, {f3(b.hi)}] & & \\\\\n")
        if i < len(GROUPS) - 1:
            fh.write("\\addlinespace\n")
    fh.write("\\bottomrule\n\\end{tabular}\n")

fig, ax = plt.subplots(figsize=(6.0, 2.9))
ypos = np.arange(len(t2))[::-1]
for j, (_, r) in zip(ypos, t2.iterrows()):
    col = "#DD8452" if r.group in (g[1] for g in GROUPS) else "#4C72B0"
    ax.errorbar(r.tau, j, xerr=[[r.tau - r.lo], [r.hi - r.tau]], fmt="o", color=col, ms=4, capsize=2, lw=1)
ax.axvline(NUM["full"]["gamma"]["tau"], color="grey", ls="--", lw=0.8, label="Overall ATE (forest)")
ax.axvline(0, color="black", lw=0.5)
ax.set_yticks(ypos)
ax.set_yticklabels(t2["group"], fontsize=8)
ax.set_xlabel("Effect of Local on Pr(exempt), 95% CI (cluster-robust)", fontsize=8)
ax.set_title("Full experimental sample: group effects from DR scores", fontsize=9)
ax.legend(fontsize=7, frameon=False, loc="lower right")
fig.tight_layout()
for ext in ("pdf", "png"):
    fig.savefig(OUT / f"figure2_group_effects.{ext}", dpi=200)
plt.close(fig)

# ---------------------------------------------------------------------------
# Step 4: tau(x) vs owner age, variable importance, comparison with Weeks 8 and 10
# ---------------------------------------------------------------------------
ages = np.arange(20, 91)
fig, axes = plt.subplots(1, 2, figsize=(7.6, 3.0), sharey=True)
curves = {}
for ax, trib, ttl in [(axes[0], 1, "(a) Luluwa owner"), (axes[1], 0, "(b) Not Luluwa")]:
    for job, col, lab in [(0, "#4C72B0", "Not state job"), (1, "#DD8452", "State job")]:
        Xg = np.column_stack([ages, np.full(len(ages), trib), np.full(len(ages), job)]).astype(float)
        eff = cf_full.effect(Xg).ravel()
        l, h = cf_full.effect_interval(Xg, alpha=0.05)
        ax.plot(ages, eff, color=col, lw=1.6, label=lab)
        ax.fill_between(ages, l.ravel(), h.ravel(), color=col, alpha=0.15, lw=0)
        curves[f"tribe{trib}_job{job}"] = eff
    # binned means of OOB CATEs in this tribe group
    sub = full[full.main_tribe == trib]
    bins = pd.cut(sub["owner_age"], [17, 35, 45, 55, 65, 75, 101])
    bm = pd.Series(oob_full[sub.index]).groupby(bins.to_numpy(), observed=True).mean()
    mids = [iv.mid for iv in bm.index]
    ax.scatter(mids, bm.to_numpy(), color="black", s=14, zorder=3, label="Binned OOB CATE (all jobs)")
    ax.axvline(55, ls=":", color="grey", lw=0.8)
    ax.axhline(0, color="black", lw=0.4)
    ax.set_title(ttl, fontsize=9)
    ax.set_xlabel("Owner age", fontsize=8)
axes[0].set_ylabel(r"$\hat\tau(x)$ with 95% CI", fontsize=8)
axes[0].legend(fontsize=6.5, frameon=False, loc="upper left")
fig.suptitle("Full experimental sample: causal-forest CATE by owner age (dotted: legal threshold 55)", fontsize=9)
fig.tight_layout()
for ext in ("pdf", "png"):
    fig.savefig(OUT / f"figure3_cate_age.{ext}", dpi=200)
plt.close(fig)
c = curves["tribe1_job0"]
NUM["age_curve_luluwa_nojob"] = {"at30": float(c[ages == 30][0]), "at50": float(c[ages == 50][0]),
                                 "at60": float(c[ages == 60][0]), "at70": float(c[ages == 70][0]),
                                 "at85": float(c[ages == 85][0]), "argmax_age": int(ages[np.argmax(c)])}

# comparison by group: experiment, S/T/X learners (Week 8), DML out-of-fold (Week 10), forest
w8 = pd.read_csv(INTER / "week8_cate.csv.gz")
w10 = pd.read_csv(INTER / "week10_cate_oof.csv.gz")
assert len(w8) == len(full) and np.allclose(w8["owner_age"], full["owner_age"])
assert len(w10) == len(full) and np.allclose(w10["owner_age"], full["owner_age"])
cmp_rows = []
for var, lab1, lab0 in GROUPS:
    for val, lab in ((1, lab1), (0, lab0)):
        m = (full[var] == val).to_numpy()
        sub = full[m]
        e = smf.ols("exempt ~ local", sub).fit(cov_type="cluster", cov_kwds={"groups": sub["a7"]})
        cmp_rows.append({"group": lab, "experiment": float(e.params["local"]), "experiment_se": float(e.bse["local"]),
                         "S": float(w8.loc[m, "cate_S"].mean()), "T": float(w8.loc[m, "cate_T"].mean()),
                         "X": float(w8.loc[m, "cate_X"].mean()),
                         "dml_linear": float(w10.loc[m, "cate_linear_oof"].mean()),
                         "dml_nonpar": float(w10.loc[m, "cate_nonpar_oof"].mean()),
                         "forest": float(cate_full[m].mean()), "forest_gamma": float(g_full[m].mean())})
t3 = pd.DataFrame(cmp_rows)
t3.to_csv(OUT / "table3_compare_groups.csv", index=False)
NUM["compare_groups"] = t3.to_dict("records")
with open(OUT / "table3_compare_groups.tex", "w") as fh:
    fh.write("\\begin{tabular}{lcccccccc}\n\\toprule\n"
             " & Experiment & \\multicolumn{3}{c}{Meta learners (Week 8)} & \\multicolumn{2}{c}{DML (Week 10)} & "
             "\\multicolumn{2}{c}{Causal forest} \\\\\n"
             "\\cmidrule(lr){3-5}\\cmidrule(lr){6-7}\\cmidrule(lr){8-9}\n"
             "Group & DIM (SE) & S & T & X & Linear & Non-linear & mean $\\hat\\tau$ & mean $\\Gamma$ \\\\\n\\midrule\n")
    for i, r in t3.iterrows():
        fh.write(f"{r.group} & {f3(r.experiment)} ({r.experiment_se:.3f}) & {f3(r.S)} & {f3(r['T'])} & {f3(r.X)} & "
                 f"{f3(r.dml_linear)} & {f3(r.dml_nonpar)} & {f3(r.forest)} & {f3(r.forest_gamma)} \\\\\n")
        if i % 2 == 1 and i < len(t3) - 1:
            fh.write("\\addlinespace\n")
    fh.write("\\bottomrule\n\\end{tabular}\n")

# ===========================================================================
# 2. Biased sample, S in the covariates: last row of the benchmark table
# ===========================================================================
cf_b, X_b = fit_forest(biased)
lo_b, hi_b = cf_b.ate_interval(X_b, alpha=0.05)
g_b, _, _ = dr_scores(cf_b, biased, X_b)
ate_b = float(cf_b.ate(X_b))
NUM["biased"] = {"ate": ate_b, "ate_lo": float(lo_b), "ate_hi": float(hi_b), "width": float(hi_b - lo_b),
                 "gap": ate_b - tau_rct, "covers_rct": bool(lo_b <= tau_rct <= hi_b),
                 "covers_naive": bool(lo_b <= tau_naive <= hi_b),
                 "bias_removed": float((tau_naive - ate_b) / (tau_naive - tau_rct)),
                 "gamma": mean_ci(g_b, biased.a7.to_numpy()),
                 "ate_dr_econml": float(np.ravel(cf_b.ate_)[0]),
                 "importance": dict(zip(XV, map(float, cf_b.feature_importances_)))}
NUM["rct_width"] = rct_hi - rct_lo

bench = B10.copy()
bench = bench[~bench["estimator"].str.startswith("Causal forest")].reset_index(drop=True)
bench = pd.concat([bench, pd.DataFrame([{
    "estimator": "Causal forest, \\texttt{CausalForestDML}", "estimate": ate_b, "ci_lo": lo_b, "ci_hi": hi_b,
    "sample": "Biased", "S_included": "Yes", "ci_type": "a"}])], ignore_index=True)
bench["gap_to_benchmark"] = bench["estimate"] - tau_rct
bench["ci_width"] = bench["ci_hi"] - bench["ci_lo"]
bench["covers_benchmark"] = (bench["ci_lo"] <= tau_rct) & (bench["ci_hi"] >= tau_rct)
bench.to_csv(OUT / "table4_benchmark_final.csv", index=False)
NUM["benchmark_table"] = bench.to_dict("records")
with open(OUT / "table4_benchmark_final.tex", "w") as fh:
    fh.write("\\begin{tabular}{lcccccc}\n\\toprule\n"
             " & (1) & (2) & (3) & (4) & (5) & (6) \\\\\n"
             "Estimator & Estimate & 95\\% CI & CI width & Gap to $\\hat\\tau^{\\,\\mathrm{RCT}}$ & "
             "Covers $\\hat\\tau^{\\,\\mathrm{RCT}}$ & Sample, S \\\\\n\\midrule\n")
    for i, r in bench.iterrows():
        gap = "--" if i == 0 else f3(r.gap_to_benchmark, sign=True)
        cov = "--" if i == 0 else ("Yes" if r.covers_benchmark else "No")
        s_lab = f"{r['sample']}, {'with' if r.S_included == 'Yes' else 'without'} S"
        fh.write(f"{r.estimator} & {f3(r.estimate)} & [{f3(r.ci_lo)}, {f3(r.ci_hi)}]$^{r.ci_type}$ & "
                 f"{r.ci_width:.3f} & {gap} & {cov} & {s_lab} \\\\\n")
        if i in (0, 1):
            fh.write("\\addlinespace\n")
    fh.write("\\bottomrule\n\\end{tabular}\n")

fig, ax = plt.subplots(figsize=(6.4, 3.2))
plot = bench.iloc[::-1].reset_index(drop=True)
labels = ["RCT benchmark (full)", "Naive (no S)", "IPW, Hajek", "Doubly robust", "Doubly robust, S hidden",
          "Linear DML", "Non-linear DML", "Causal forest"][::-1]
for j, r in plot.iterrows():
    col = "#C44E52" if r.S_included == "No" else ("black" if r["sample"] == "Full" else "#4C72B0")
    if r.estimator.startswith("Causal forest"):
        col = "#55A868"
    ax.errorbar(r.estimate, j, xerr=[[r.estimate - r.ci_lo], [r.ci_hi - r.estimate]], fmt="o",
                color=col, ms=4, capsize=2, lw=1)
ax.axvspan(rct_lo, rct_hi, color="grey", alpha=0.15, lw=0)
ax.axvline(tau_rct, color="black", ls="--", lw=0.8)
ax.axvline(0, color="black", lw=0.4)
ax.set_yticks(range(len(plot)))
ax.set_yticklabels(labels, fontsize=8)
ax.set_xlabel("Effect of Local on Pr(exempt), 95% CI", fontsize=8)
ax.set_title("Benchmark exercise, biased sample unless marked (shaded: RCT 95% CI)", fontsize=9)
fig.tight_layout()
for ext in ("pdf", "png"):
    fig.savefig(OUT / f"figure4_benchmark.{ext}", dpi=200)
plt.close(fig)

# ===========================================================================
# 3. Recovering the Week 6 propensity on the biased sample
# ===========================================================================
# S standardised with the FULL-sample mean and SD, exactly as in Week 6, so the logit slope is
# directly comparable with gamma. Under Recipe B with alpha = 0 the implied propensity in the
# biased sample is exactly Pr(D=1|S) = Lambda(logit(pi) + gamma * S_std), pi = share Local (full).
mu_s, sd_s = full["owner_age"].mean(), full["owner_age"].std()
biased["S_std"] = (biased["owner_age"] - mu_s) / sd_s
alpha, gamma_true = W6.get("alpha", 0.0), W6.get("gamma", 1.0)
pi = full["local"].mean()
NUM["prop"] = {"alpha": alpha, "gamma": gamma_true, "pi_full": float(pi), "logit_pi": float(np.log(pi / (1 - pi)))}

lg = smf.logit("local ~ S_std + owner_female + main_tribe + job_gov", biased).fit(
    disp=0, cov_type="cluster", cov_kwds={"groups": biased["a7"]})
lg0 = smf.logit("local ~ S_std", biased).fit(disp=0, cov_type="cluster", cov_kwds={"groups": biased["a7"]})
NUM["prop"].update({"logit_gamma": float(lg.params["S_std"]), "logit_gamma_se": float(lg.bse["S_std"]),
                    "logit_const": float(lg.params["Intercept"]), "logit_const_se": float(lg.bse["Intercept"]),
                    "logitS_gamma": float(lg0.params["S_std"]), "logitS_const": float(lg0.params["Intercept"]),
                    "logit_x_p": {v: float(lg.pvalues[v]) for v in ["owner_female", "main_tribe", "job_gov"]}})

# ML propensity: random forest classifier on S and X, cross-fitted by neighbourhood (out-of-fold)
Xp = biased[["S_std", "owner_female", "main_tribe", "job_gov"]].to_numpy(float)
Dp, Gp = biased["local"].to_numpy(), biased["a7"].to_numpy()
p_rf, p_lg = np.empty(len(Dp)), np.empty(len(Dp))
for tr, te in GroupKFold(N_FOLDS).split(Xp, Dp, Gp):
    rf = RandomForestClassifier(n_estimators=500, min_samples_leaf=50, random_state=SEED, n_jobs=N_JOBS)
    p_rf[te] = rf.fit(Xp[tr], Dp[tr]).predict_proba(Xp[te])[:, 1]
    p_lg[te] = LogisticRegression(C=1e6, max_iter=5000).fit(Xp[tr], Dp[tr]).predict_proba(Xp[te])[:, 1]
p_true = 1 / (1 + np.exp(-(NUM["prop"]["logit_pi"] + gamma_true * biased["S_std"].to_numpy())))
biased["p_logit"], biased["p_rf"], biased["p_true"] = p_lg, p_rf, p_true
NUM["prop"].update({
    "logloss": {"logit": float(log_loss(Dp, p_lg)), "rf": float(log_loss(Dp, p_rf)),
                "true": float(log_loss(Dp, p_true)), "constant": float(log_loss(Dp, np.full(len(Dp), Dp.mean())))},
    "rmse_vs_true": {"logit": float(np.sqrt(np.mean((p_lg - p_true) ** 2))),
                     "rf": float(np.sqrt(np.mean((p_rf - p_true) ** 2)))},
    "range": {"logit": [float(p_lg.min()), float(p_lg.max())], "rf": [float(p_rf.min()), float(p_rf.max())],
              "true": [float(p_true.min()), float(p_true.max())]}})
# slope the RF implies: logit of RF propensity on S_std
z = np.log(np.clip(p_rf, 1e-3, 1 - 1e-3) / (1 - np.clip(p_rf, 1e-3, 1 - 1e-3)))
NUM["prop"]["rf_implied_slope"] = float(sm.OLS(z, sm.add_constant(biased["S_std"])).fit().params.iloc[1])
# binned share of Local by age (raw data)
biased["S_bin"] = pd.cut(biased["S_std"], np.arange(-2.75, 3.01, 0.5))
bb = biased.groupby("S_bin", observed=True).agg(S=("S_std", "mean"), share=("local", "mean"), n=("local", "size"))
bb = bb[bb.n >= 20]

t5 = pd.DataFrame([
    {"model": "Logit, D on S_std + X (cluster SE)", "const": NUM["prop"]["logit_const"],
     "slope_S": NUM["prop"]["logit_gamma"], "slope_se": NUM["prop"]["logit_gamma_se"],
     "logloss": NUM["prop"]["logloss"]["logit"], "rmse_vs_true": NUM["prop"]["rmse_vs_true"]["logit"]},
    {"model": "Random forest classifier (500 trees, leaf 50)", "const": np.nan,
     "slope_S": NUM["prop"]["rf_implied_slope"], "slope_se": np.nan,
     "logloss": NUM["prop"]["logloss"]["rf"], "rmse_vs_true": NUM["prop"]["rmse_vs_true"]["rf"]},
    {"model": "True rule (Week 6): logit(pi) + gamma S_std", "const": NUM["prop"]["logit_pi"],
     "slope_S": gamma_true, "slope_se": np.nan, "logloss": NUM["prop"]["logloss"]["true"], "rmse_vs_true": 0.0}])
t5.to_csv(OUT / "table5_propensity.csv", index=False)
with open(OUT / "table5_propensity.tex", "w") as fh:
    fh.write("\\begin{tabular}{lcccc}\n\\toprule\nPropensity model (biased sample) & Intercept & Slope on $S_{std}$ & "
             "Out-of-fold log loss & RMSE vs true $e(S)$ \\\\\n\\midrule\n")
    fh.write(f"Logit: $D$ on $S_{{std}}$ + X & {f3(NUM['prop']['logit_const'])} ({NUM['prop']['logit_const_se']:.3f}) & "
             f"{f3(NUM['prop']['logit_gamma'])} ({NUM['prop']['logit_gamma_se']:.3f}) & "
             f"{NUM['prop']['logloss']['logit']:.4f} & {NUM['prop']['rmse_vs_true']['logit']:.3f} \\\\\n")
    fh.write(f"Random forest classifier & -- & {f3(NUM['prop']['rf_implied_slope'])}$^\\dagger$ & "
             f"{NUM['prop']['logloss']['rf']:.4f} & {NUM['prop']['rmse_vs_true']['rf']:.3f} \\\\\n")
    fh.write(f"True rule: $\\Lambda(\\mathrm{{logit}}(\\pi)+\\gamma S_{{std}})$ & {f3(NUM['prop']['logit_pi'])} & "
             f"{f3(gamma_true)} & {NUM['prop']['logloss']['true']:.4f} & 0 \\\\\n")
    fh.write(f"Constant (share Local) & -- & -- & {NUM['prop']['logloss']['constant']:.4f} & -- \\\\\n")
    fh.write("\\bottomrule\n\\end{tabular}\n")

fig, ax = plt.subplots(figsize=(5.8, 3.1))
o = np.argsort(biased["S_std"].to_numpy())
ax.scatter(biased["S_std"], p_rf, s=3, alpha=0.25, color="#55A868", label="Random forest (out-of-fold)")
ax.scatter(biased["S_std"], p_lg, s=3, alpha=0.25, color="#4C72B0", label="Logit on S + X (out-of-fold)")
sg = np.linspace(biased["S_std"].min(), biased["S_std"].max(), 200)
ax.plot(sg, 1 / (1 + np.exp(-(NUM["prop"]["logit_pi"] + gamma_true * sg))), color="black", lw=1.6,
        label=r"True rule $\Lambda(\mathrm{logit}(\pi)+\gamma S)$, $\gamma=1$")
ax.scatter(bb["S"], bb["share"], marker="s", s=16, color="#C44E52", zorder=3, label="Share Local, binned S")
ax.set_xlabel(r"$S$ = owner age, standardised with full-sample mean and SD", fontsize=8)
ax.set_ylabel(r"$\Pr(D=1\mid S, X)$", fontsize=8)
ax.legend(fontsize=6.5, frameon=False, loc="upper left", markerscale=3)
ax.set_title(f"Biased sample (N = {len(biased):,}): estimated vs true propensity", fontsize=9)
fig.tight_layout()
for ext in ("pdf", "png"):
    fig.savefig(OUT / f"figure5_propensity.{ext}", dpi=200)
plt.close(fig)

(OUT / "numbers.json").write_text(json.dumps(NUM, indent=2, default=float))
print(json.dumps({k: NUM[k] for k in ("full", "biased", "prop")}, indent=1, default=float))
print(t2[["group", "tau", "se", "diff", "diff_p"]].round(3).to_string())
print(t3.round(3).to_string())
