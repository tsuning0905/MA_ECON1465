"""
02_week10_dml.py
================
Week 10 report, RCT track (called by 00_master/00_master.py after the Week 6-9 scripts).

  D  = local            1 = neighbourhood randomly assigned to Local (chief), 0 = Central
  Y  = exempt           1 = collector registered the property as tax-exempt
  S  = owner_age        selection variable of the Week 6 biased sample (Recipe B, gamma = 1)
  X  = owner_female, main_tribe (Luluwa), job_gov (owner works for the state)

Double Machine Learning (partialling out, with cross-fitting).
  Stage 1 (nuisances, cross-fitted, 5 folds formed by neighbourhood):
      outcome model    g(x) = E[Y | x]        GradientBoostingRegressor (same grid as Week 9)
      treatment model  e(x) = Pr(D=1 | x)     logistic regression (the Week 7 / Week 9 logit)
      residuals        Y~ = Y - g(x),  D~ = D - e(x)
  Stage 2 (final model):
      linear DML       Y~ = D~ * theta(x) + error,  theta(x) = b0 + x'b   (econml LinearDML)
      non-linear DML   minimise sum D~^2 (Y~/D~ - theta(x))^2 with theta(.) a GBR (econml NonParamDML)
      by hand          constant theta = sum(D~ Y~) / sum(D~^2)  (the lecture's residual-on-residual OLS)
  ATE = mean of theta(x_i) over the sample.

Sections (match the report)
  0. Outcome-model check: grouped 5-fold CV for g(x) = E[Y|x]   -> table1_nuisance_cv.{csv,tex}
  1. Step 1-2: linear and non-linear DML, biased sample (S in covariates; also S removed) and
     full experimental sample; neighbourhood bootstrap CIs      -> table2_dml.{csv,tex}
                                                                   bootstrap_dml_draws.csv
  2. Step 3: cumulative gain curves, full sample, out-of-fold CATEs ranked within fold
                                                                -> figure1_cumulative_gain.{pdf,png}
                                                                   table4_gates.csv (quintiles)
                                                                   figure2_cate_by_age.{pdf,png}
  3. Section 2: benchmark table (Project Two draft)            -> table3_benchmark.{csv,tex}
                                                                   figure3_benchmark.{pdf,png}
  All numbers quoted in the report                             -> numbers.json

Inputs : data_intermediate/final_exemption.csv.gz      (01_preanalysis.py)
         data_intermediate/week6_biased_sample.csv.gz  (02_week6_benchmark.py)
         03_output/week7/numbers.json, 03_output/week9/numbers.json
Seed   : 1465 (learners, CV folds, bootstrap draw b uses 1465 + b).
Packages: pandas 3.0.5, numpy 2.5.3, statsmodels 0.15.0, scikit-learn 1.9.1, econml 0.17.0,
          matplotlib 3.11.2, joblib (pinned in requirements.txt).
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
from econml.dml import LinearDML, NonParamDML
from joblib import Parallel, delayed
from sklearn.ensemble import GradientBoostingRegressor
from sklearn.linear_model import LinearRegression, LogisticRegression
from sklearn.metrics import mean_squared_error
from sklearn.model_selection import GroupKFold

warnings.filterwarnings("ignore")
os.environ.setdefault("PYTHONWARNINGS", "ignore")

ROOT = Path(os.environ.get("ECO1465_ROOT", Path(__file__).resolve().parents[1]))
INTER = ROOT / "data_intermediate"
OUT = ROOT / "03_output" / "week10"
OUT.mkdir(parents=True, exist_ok=True)

SEED = 1465
N_BOOT = int(os.environ.get("ECO1465_NBOOT", "200"))
N_FOLDS = 5
N_JOBS = int(os.environ.get("ECO1465_JOBS", "-1"))
X_COVS = ["owner_female", "main_tribe", "job_gov"]
COVS_S = ["owner_age"] + X_COVS
COVS_NOS = X_COVS
NUM: dict = {"seed": SEED, "n_boot": N_BOOT, "n_folds": N_FOLDS}

# ---------------------------------------------------------------------------
# Data and the numbers carried over from Weeks 6, 7, 9
# ---------------------------------------------------------------------------
raw = pd.read_csv(INTER / "final_exemption.csv.gz")
full = raw.dropna(subset=["exempt", "local"] + COVS_S).reset_index(drop=True)
biased = pd.read_csv(INTER / "week6_biased_sample.csv.gz").reset_index(drop=True)
W7 = json.loads((ROOT / "03_output" / "week7" / "numbers.json").read_text())
W9 = json.loads((ROOT / "03_output" / "week9" / "numbers.json").read_text())
NUM.update({"n_full": len(full), "n_biased": len(biased),
            "n_clusters_full": int(full["a7"].nunique()),
            "n_clusters_biased": int(biased["a7"].nunique())})


def reg(d, covs):
    rhs = " + ".join(["local"] + covs)
    return smf.ols(f"exempt ~ {rhs}", d).fit(cov_type="cluster", cov_kwds={"groups": d["a7"]})


m_rct, m_naive = reg(full, COVS_S), reg(biased, X_COVS)
tau_rct, se_rct = m_rct.params["local"], m_rct.bse["local"]
tau_naive, se_naive = m_naive.params["local"], m_naive.bse["local"]
assert abs(tau_rct - W7["tau_rct"]) < 1e-10 and abs(tau_naive - W7["tau_naive"]) < 1e-10
NUM.update({"tau_rct": tau_rct, "se_rct": se_rct, "tau_naive": tau_naive, "se_naive": se_naive,
            "rct_lo": tau_rct - 1.96 * se_rct, "rct_hi": tau_rct + 1.96 * se_rct})

# ---------------------------------------------------------------------------
# 0. Outcome model g(x) = E[Y|x] (no D: DML partials D out separately)
# ---------------------------------------------------------------------------
GRID = [(d, n, leaf) for d in (2, 3) for n in (100, 200) for leaf in (50, 100)]


def cv_mse(make, d, covs):
    X, Y, G = d[covs].astype(float).to_numpy(), d["exempt"].to_numpy(), d["a7"].to_numpy()
    pred = np.empty(len(Y))
    for tr, te in GroupKFold(N_FOLDS).split(X, Y, G):
        pred[te] = make().fit(X[tr], Y[tr]).predict(X[te])
    return mean_squared_error(Y, pred)


cv_rows = []
for dep, n, leaf in GRID:
    cv_rows.append({"learner": f"GBR depth {dep}, {n} trees, leaf {leaf}", "depth": dep, "trees": n,
                    "leaf": leaf, "mse": cv_mse(lambda: GradientBoostingRegressor(
                        learning_rate=0.05, max_depth=dep, n_estimators=n, min_samples_leaf=leaf,
                        random_state=SEED), biased, COVS_S)})
best = min(cv_rows, key=lambda r: r["mse"])
GBR_PAR = dict(learning_rate=0.05, max_depth=best["depth"], n_estimators=best["trees"],
               min_samples_leaf=best["leaf"], random_state=SEED)
cv_rows.append({"learner": "OLS (linear in S, X)", "mse": cv_mse(LinearRegression, biased, COVS_S)})
yb = biased["exempt"].to_numpy()
cv_rows.append({"learner": "Constant (mean)", "mse": float(np.mean((yb - yb.mean()) ** 2))})
cv = pd.DataFrame(cv_rows)
cv.to_csv(OUT / "table1_nuisance_cv.csv", index=False)
NUM["gbr_params"] = {k: v for k, v in GBR_PAR.items() if k != "random_state"}
NUM["cv_outcome"] = cv[["learner", "mse"]].to_dict("records")
NUM["cv_logit_logloss"] = [r["cv_loss"] for r in W9["cv"] if r["learner"].startswith("Logit")][0]
with open(OUT / "table1_nuisance_cv.tex", "w") as fh:
    fh.write("\\begin{tabular}{llr}\n\\toprule\nModel & Learner & CV loss \\\\\n\\midrule\n")
    for _, r in cv.iterrows():
        if r.learner.startswith("GBR") and r.mse != best["mse"]:
            continue
        tag = " (chosen)" if r.learner.startswith("GBR") else ""
        fh.write(f"Outcome $g(x)$ (MSE) & {r.learner}{tag} & {r.mse:.4f} \\\\\n")
    fh.write(f"Treatment $e(x)$ (log loss) & Logit on S, X (chosen, Week 9) & {NUM['cv_logit_logloss']:.4f} \\\\\n")
    fh.write("\\bottomrule\n\\end{tabular}\n")


# ---------------------------------------------------------------------------
# Learners
# ---------------------------------------------------------------------------
def gbr():
    return GradientBoostingRegressor(**GBR_PAR)


def logit():
    return LogisticRegression(C=1e6, max_iter=5000)


def gbr_final():
    # non-linear final stage theta(x): shallow, heavily regularised GBR
    return GradientBoostingRegressor(learning_rate=0.05, max_depth=2, n_estimators=100,
                                     min_samples_leaf=200, random_state=SEED)


def make_linear():
    return LinearDML(model_y=gbr(), model_t=logit(), discrete_treatment=True,
                     cv=GroupKFold(N_FOLDS), random_state=SEED)


def make_nonpar():
    return NonParamDML(model_y=gbr(), model_t=logit(), model_final=gbr_final(),
                       discrete_treatment=True, cv=GroupKFold(N_FOLDS), random_state=SEED)


MAKERS = {"linear": make_linear, "nonpar": make_nonpar}


def fit_model(d, kind, covs):
    X = d[covs].astype(float).to_numpy()
    m = MAKERS[kind]()
    m.fit(d["exempt"].to_numpy(), d["local"].to_numpy(), X=X, groups=d["a7"].to_numpy())
    return m, X


def dml_by_hand(d, covs):
    """Lecture version: cross-fitted residuals, then OLS of Y~ on D~ (SE clustered by a7)."""
    X = d[covs].astype(float).to_numpy()
    Y, D, G = d["exempt"].to_numpy(float), d["local"].to_numpy(float), d["a7"].to_numpy()
    ry, rd = np.empty(len(Y)), np.empty(len(Y))
    for tr, te in GroupKFold(N_FOLDS).split(X, Y, G):
        ry[te] = Y[te] - gbr().fit(X[tr], Y[tr]).predict(X[te])
        rd[te] = D[te] - logit().fit(X[tr], D[tr]).predict_proba(X[te])[:, 1]
    ols = sm.OLS(ry, rd).fit(cov_type="cluster", cov_kwds={"groups": G})
    return float(ols.params[0]), float(ols.bse[0]), ry, rd


JOBS = [("linear", "biased", "S"), ("nonpar", "biased", "S"),
        ("linear", "biased", "noS"), ("nonpar", "biased", "noS"),
        ("linear", "full", "S"), ("nonpar", "full", "S")]
DATA = {"biased": biased, "full": full}
COVSETS = {"S": COVS_S, "noS": COVS_NOS}


def f3(v, sign=False):
    """3-decimal number with a typographic minus for LaTeX tables."""
    t = f"{v:+.3f}" if sign else f"{v:.3f}"
    return t.replace("-", "$-$")


def key(k, s, c):
    return f"{k}__{s}__{c}"


def draw_sample(d, seed):
    rng = np.random.default_rng(seed)
    groups = {k: v.index.values for k, v in d.groupby("a7")}
    keys = np.array(list(groups))
    draw = rng.choice(keys, size=len(keys), replace=True)
    return pd.concat([d.loc[groups[k]] for k in draw], ignore_index=True)


def one_draw(b):
    res = {}
    samples = {s: draw_sample(DATA[s], SEED + b) for s in DATA}
    for k, s, c in JOBS:
        m, X = fit_model(samples[s], k, COVSETS[c])
        res[key(k, s, c)] = float(m.ate(X))
    return res


# ---------------------------------------------------------------------------
# 1. Point estimates
# ---------------------------------------------------------------------------
point, models = {}, {}
for k, s, c in JOBS:
    m, X = fit_model(DATA[s], k, COVSETS[c])
    point[key(k, s, c)] = float(m.ate(X))
    models[key(k, s, c)] = (m, X)

# analytic (heteroskedasticity-robust, not clustered) CI of LinearDML, for comparison only
for c, s in [("S", "biased"), ("S", "full")]:
    m, X = models[key("linear", s, c)]
    lo, hi = m.ate_interval(X, alpha=0.05)
    NUM[f"linear_analytic_{s}"] = {"lo": float(lo), "hi": float(hi)}
    NUM[f"linear_coef_{s}"] = dict(zip(["intercept"] + COVS_S,
                                       [float(m.intercept_)] + [float(v) for v in np.ravel(m.coef_)]))

hand = {}
for s, c in [("biased", "S"), ("biased", "noS"), ("full", "S")]:
    t, se, ry, rd = dml_by_hand(DATA[s], COVSETS[c])
    hand[f"{s}__{c}"] = {"tau": t, "se": se, "lo": t - 1.96 * se, "hi": t + 1.96 * se}
    if s == "biased" and c == "S":
        NUM["resid_d_range_biased"] = [float(rd.min()), float(rd.max())]
NUM["dml_by_hand"] = hand

# CATE spread (in-sample) for each final stage
for kk, (m, X) in models.items():
    cate = np.ravel(m.effect(X))
    NUM.setdefault("cate", {})[kk] = {"sd": float(cate.std()), "p05": float(np.percentile(cate, 5)),
                                      "p95": float(np.percentile(cate, 95)),
                                      "share_neg": float((cate < 0).mean())}

# ---------------------------------------------------------------------------
# Bootstrap: neighbourhoods resampled, nuisances + final stage refit each draw
# ---------------------------------------------------------------------------
boot = pd.DataFrame(Parallel(n_jobs=N_JOBS)(delayed(one_draw)(b) for b in range(N_BOOT)))
boot.insert(0, "draw", np.arange(N_BOOT))
boot.to_csv(OUT / "bootstrap_dml_draws.csv", index=False)


def summ(col):
    v, t = boot[col].to_numpy(), point[col]
    return {"tau": t, "se": float(v.std(ddof=1)), "lo": float(np.percentile(v, 2.5)),
            "hi": float(np.percentile(v, 97.5)), "gap": float(t - tau_rct),
            "bias_removed": float((tau_naive - t) / (tau_naive - tau_rct))}


NUM["dml"] = {c: summ(c) for c in point}
NUM["corr_boot_lin_np_biased"] = float(np.corrcoef(boot[key("linear", "biased", "S")],
                                                   boot[key("nonpar", "biased", "S")])[0, 1])

# Table 2: DML estimates
LAB = {"linear": "Linear DML (\\texttt{LinearDML})", "nonpar": "Non-linear DML (\\texttt{NonParamDML}, GBR final)"}
SAMP = {("biased", "S"): "Biased, S included", ("biased", "noS"): "Biased, S removed",
        ("full", "S"): "Full experimental sample"}
rows = []
for (s, c), slab in SAMP.items():
    for k in ("linear", "nonpar"):
        r = NUM["dml"][key(k, s, c)]
        rows.append({"sample": slab, "model": LAB[k], **r,
                     "cate_sd": NUM["cate"][key(k, s, c)]["sd"]})
    h = hand[f"{s}__{c}"]
    rows.append({"sample": slab, "model": "By hand: OLS of $\\tilde Y$ on $\\tilde D$ (constant $\\theta$)",
                 "tau": h["tau"], "se": h["se"], "lo": h["lo"], "hi": h["hi"], "gap": h["tau"] - tau_rct,
                 "bias_removed": (tau_naive - h["tau"]) / (tau_naive - tau_rct), "cate_sd": 0.0})
t2 = pd.DataFrame(rows)
t2.to_csv(OUT / "table2_dml.csv", index=False)
with open(OUT / "table2_dml.tex", "w") as fh:
    fh.write("\\begin{tabular}{llcccc}\n\\toprule\n"
             "Sample & Model & ATE & (SE) & 95\\% CI & SD of CATE \\\\\n\\midrule\n")
    last = None
    for _, r in t2.iterrows():
        if last is not None and r["sample"] != last:
            fh.write("\\addlinespace\n")
        s_lab = r["sample"] if r["sample"] != last else ""
        mark = "$^c$" if r["model"].startswith("By hand") else "$^b$"
        sd = "--" if r["model"].startswith("By hand") else f"{r.cate_sd:.3f}"
        fh.write(f"{s_lab} & {r.model} & {f3(r.tau)} & ({r.se:.3f}){mark} & [{f3(r.lo)}, {f3(r.hi)}] & {sd} \\\\\n")
        last = r["sample"]
    fh.write("\\midrule\n"
             f"\\multicolumn{{6}}{{l}}{{Benchmarks: $\\hat\\tau^{{\\,\\mathrm{{RCT}}}}={tau_rct:.3f}$ (full sample), "
             f"$\\hat\\tau^{{\\,\\mathrm{{naive}}}}={tau_naive:.3f}$ (biased sample, no S)}} \\\\\n"
             "\\bottomrule\n\\end{tabular}\n")

# ---------------------------------------------------------------------------
# 2. Cumulative gain, full sample, out-of-fold CATEs
# ---------------------------------------------------------------------------
# Each property's CATE comes from a model fit on the other 4 neighbourhood folds, so the
# ranking is not evaluated on the data it was trained on.
Xf = full[COVS_S].astype(float).to_numpy()
Yf, Df, Gf = full["exempt"].to_numpy(float), full["local"].to_numpy(float), full["a7"].to_numpy()
# Ranking: by percentile rank WITHIN each outer fold. Pooling raw out-of-fold CATEs across folds
# ranks mostly by each fold model's intercept, and a model trained on the other 4 folds has a low
# intercept exactly when the held-out fold has a high effect (the folds share one fixed total).
oof = {"linear": np.empty(len(full)), "nonpar": np.empty(len(full))}
fold_id = np.empty(len(full), dtype=int)
for f_i, (tr, te) in enumerate(GroupKFold(N_FOLDS).split(Xf, Yf, Gf)):
    fold_id[te] = f_i
    for k in oof:
        m = MAKERS[k]()
        m.fit(Yf[tr], Df[tr], X=Xf[tr], groups=Gf[tr])
        oof[k][te] = np.ravel(m.effect(Xf[te]))
rank_in_fold = {k: pd.Series(v).groupby(fold_id).rank(pct=True).to_numpy() for k, v in oof.items()}
pd.DataFrame({"a7": Gf, "fold": fold_id, "owner_age": full["owner_age"],
              "cate_linear_oof": oof["linear"], "cate_nonpar_oof": oof["nonpar"],
              "rank_linear_in_fold": rank_in_fold["linear"], "rank_nonpar_in_fold": rank_in_fold["nonpar"]}
             ).to_csv(INTER / "week10_cate_oof.csv.gz", index=False)
NUM["fold_check"] = [{"fold": int(f_i),
                      "mean_cate_linear": float(oof["linear"][fold_id == f_i].mean()),
                      "mean_cate_nonpar": float(oof["nonpar"][fold_id == f_i].mean()),
                      "dim_heldout": float(Yf[(fold_id == f_i) & (Df == 1)].mean()
                                           - Yf[(fold_id == f_i) & (Df == 0)].mean())}
                     for f_i in range(N_FOLDS)]


def slope(y, d):
    """Difference in means = OLS slope of Y on D (D is randomised in the full sample)."""
    return y[d == 1].mean() - y[d == 0].mean()


QS = np.linspace(0.05, 1.0, 96)


def cum_gain(score):
    order = np.argsort(-score, kind="stable")
    y, d = Yf[order], Df[order]
    n = len(y)
    return np.array([q * slope(y[:int(round(q * n))], d[:int(round(q * n))]) for q in QS])


ate_dim = slope(Yf, Df)
gains = {k: cum_gain(v) for k, v in rank_in_fold.items()}
NUM["cumgain_pooled_area"] = {k: float(np.trapezoid(cum_gain(v) - QS * slope(Yf, Df), QS))
                              for k, v in oof.items()}      # the misleading pooled ranking
rng = np.random.default_rng(SEED)
gains["random"] = np.mean([cum_gain(rng.permutation(len(Yf)).astype(float)) for _ in range(50)], axis=0)
gains["age"] = cum_gain(full["owner_age"].to_numpy(float))  # rank by age only, as a simple reference
base = QS * ate_dim
NUM["ate_dim_full"] = float(ate_dim)
NUM["cumgain"] = {}
for k in ("linear", "nonpar", "age"):
    g = gains[k]
    area = float(np.trapezoid(g - base, QS))
    top = int(round(0.2 * len(Yf)))
    order = np.argsort(-(rank_in_fold[k] if k in oof else full["owner_age"].to_numpy(float)), kind="stable")
    sub = full.iloc[order[:top]]
    mt = smf.ols("exempt ~ local", sub).fit(cov_type="cluster", cov_kwds={"groups": sub["a7"]})
    bot = full.iloc[order[top:]]
    mb = smf.ols("exempt ~ local", bot).fit(cov_type="cluster", cov_kwds={"groups": bot["a7"]})
    NUM["cumgain"][k] = {"area_above_baseline": area,
                         "gain_at_20": float(np.interp(0.2, QS, g)), "gain_at_50": float(np.interp(0.5, QS, g)),
                         "top20_effect": float(mt.params["local"]), "top20_se": float(mt.bse["local"]),
                         "rest_effect": float(mb.params["local"]), "rest_se": float(mb.bse["local"]),
                         "top20_mean_age": float(sub["owner_age"].mean())}
gates = []
for k in ("linear", "nonpar"):
    qn = np.minimum((rank_in_fold[k] * 5).astype(int), 4)          # 0 = lowest predicted CATE
    for q in range(5):
        sub = full[qn == q]
        mq = smf.ols("exempt ~ local", sub).fit(cov_type="cluster", cov_kwds={"groups": sub["a7"]})
        gates.append({"model": k, "quintile": q + 1, "n": len(sub), "pred_cate": float(oof[k][qn == q].mean()),
                      "effect": float(mq.params["local"]), "se": float(mq.bse["local"]),
                      "mean_age": float(sub["owner_age"].mean())})
gt = pd.DataFrame(gates)
gt.to_csv(OUT / "table4_gates.csv", index=False)
with open(OUT / "table4_gates.tex", "w") as fh:
    fh.write("\\begin{tabular}{ccccccc}\n\\toprule\n"
             " & \\multicolumn{3}{c}{Linear DML} & \\multicolumn{3}{c}{Non-linear DML} \\\\\n"
             "\\cmidrule(lr){2-4}\\cmidrule(lr){5-7}\n"
             "Quintile of predicted CATE & Mean pred. & Effect (SE) & Mean age & Mean pred. & Effect (SE) & Mean age \\\\\n"
             "\\midrule\n")
    for q in range(1, 6):
        a = gt[(gt.model == "linear") & (gt.quintile == q)].iloc[0]
        b = gt[(gt.model == "nonpar") & (gt.quintile == q)].iloc[0]
        lab = {1: "1 (lowest)", 5: "5 (highest)"}.get(q, str(q))
        fh.write(f"{lab} & {f3(a.pred_cate)} & {f3(a.effect)} ({a.se:.3f}) & {a.mean_age:.1f} & "
                 f"{f3(b.pred_cate)} & {f3(b.effect)} ({b.se:.3f}) & {b.mean_age:.1f} \\\\\n")
    fh.write("\\bottomrule\n\\end{tabular}\n")
NUM["gates"] = gates
NUM["corr_oof_lin_np"] = float(np.corrcoef(oof["linear"], oof["nonpar"])[0, 1])
NUM["oof_sd"] = {k: float(v.std()) for k, v in oof.items()}

fig, axes = plt.subplots(1, 2, figsize=(7.6, 3.0), sharey=True)
for ax, k, ttl in [(axes[0], "linear", "(a) Linear DML"), (axes[1], "nonpar", "(b) Non-linear DML")]:
    ax.plot(QS * 100, gains[k], color="#4C72B0" if k == "linear" else "#DD8452", lw=1.8,
            label="Ranked by out-of-fold CATE (within fold)")
    ax.plot(QS * 100, gains["age"], color="grey", lw=1, ls="--", label="Ranked by owner age")
    ax.plot(QS * 100, base, color="black", lw=0.9, ls=":", label="Random ranking (baseline)")
    ax.axhline(0, color="black", lw=0.4)
    a = NUM["cumgain"][k]["area_above_baseline"]
    ax.set_title(f"{ttl}: area above baseline = {a:.4f}", fontsize=9)
    ax.set_xlabel("Share of properties treated, ranked by predicted CATE (%)", fontsize=8)
axes[0].set_ylabel(r"Cumulative gain  $q\cdot\hat\tau(\mathrm{top}\ q)$", fontsize=8)
axes[0].legend(fontsize=7, frameon=False, loc="upper left")
fig.suptitle(f"Full experimental sample (N = {len(full):,}); CATEs from 5-fold cross-fitting by neighbourhood",
             fontsize=9)
fig.tight_layout()
for ext in ("pdf", "png"):
    fig.savefig(OUT / f"figure1_cumulative_gain.{ext}", dpi=200)
plt.close(fig)

# CATE vs owner age (helps read the gain curves)
fig, ax = plt.subplots(figsize=(5.6, 2.8))
age = full["owner_age"].to_numpy(float)
o = np.argsort(age)
ax.scatter(age, oof["linear"], s=3, alpha=0.25, color="#4C72B0", label="Linear DML")
ax.scatter(age, oof["nonpar"], s=3, alpha=0.25, color="#DD8452", label="Non-linear DML")
ax.axvline(55, ls=":", color="grey", lw=0.8)
ax.axhline(0, color="black", lw=0.4)
ax.set_xlabel("Owner age", fontsize=8)
ax.set_ylabel("Out-of-fold CATE", fontsize=8)
ax.legend(fontsize=7, frameon=False, markerscale=3)
ax.set_title("Full experimental sample: predicted CATE by owner age (dotted: 55)", fontsize=9)
fig.tight_layout()
for ext in ("pdf", "png"):
    fig.savefig(OUT / f"figure2_cate_by_age.{ext}", dpi=200)
plt.close(fig)

# ---------------------------------------------------------------------------
# 3. Benchmark table (Project Two draft)
# ---------------------------------------------------------------------------
d9 = W9["dr"]
L, NP = NUM["dml"][key("linear", "biased", "S")], NUM["dml"][key("nonpar", "biased", "S")]
bench = [
    ("Experimental benchmark $\\hat\\tau^{\\,\\mathrm{RCT}}$ (OLS, $D$ + S + X)", tau_rct,
     NUM["rct_lo"], NUM["rct_hi"], "Full", "Yes", "c"),
    ("Naive $\\hat\\tau^{\\,\\mathrm{naive}}$ (OLS, $D$ + X)", tau_naive,
     tau_naive - 1.96 * se_naive, tau_naive + 1.96 * se_naive, "Biased", "No", "c"),
    ("IPW, Hajek (Week 7)", W7["tau_ipw_hajek"], W7["boot_hajek"]["lo"], W7["boot_hajek"]["hi"],
     "Biased", "Yes", "b"),
    ("Doubly robust, \\texttt{LinearDRLearner} (Week 9)", d9["dr_linear__S"]["tau"],
     d9["dr_linear__S"]["lo"], d9["dr_linear__S"]["hi"], "Biased", "Yes", "b"),
    ("Doubly robust, S hidden (Week 9)", d9["dr_linear__noS"]["tau"], d9["dr_linear__noS"]["lo"],
     d9["dr_linear__noS"]["hi"], "Biased", "No", "b"),
    ("Linear DML, \\texttt{LinearDML}", L["tau"], L["lo"], L["hi"], "Biased", "Yes", "b"),
    ("Non-linear DML, \\texttt{NonParamDML}", NP["tau"], NP["lo"], NP["hi"], "Biased", "Yes", "b"),
    ("Causal forest (to be added)", None, None, None, "Biased", "Yes", ""),
]
t3 = pd.DataFrame(bench, columns=["estimator", "estimate", "ci_lo", "ci_hi", "sample", "S_included", "ci_type"])
t3["gap_to_benchmark"] = t3["estimate"] - tau_rct
t3["inside_benchmark_ci"] = (t3["estimate"] >= NUM["rct_lo"]) & (t3["estimate"] <= NUM["rct_hi"])
t3.to_csv(OUT / "table3_benchmark.csv", index=False)
NUM["benchmark_table"] = t3.drop(columns="estimator").assign(estimator=[b[0] for b in bench]).to_dict("records")

with open(OUT / "table3_benchmark.tex", "w") as fh:
    fh.write("\\begin{tabular}{lccccc}\n\\toprule\n"
             " & (1) & (2) & (3) & (4) & (5) \\\\\n"
             "Estimator & Estimate & 95\\% CI & Gap to $\\hat\\tau^{\\,\\mathrm{RCT}}$ & Sample & S included \\\\\n"
             "\\midrule\n")
    for i, r in t3.iterrows():
        if r.estimate is None or pd.isna(r.estimate):
            fh.write(f"{r.estimator} & & & & {r['sample']} & {r.S_included} \\\\\n")
            continue
        gap = "--" if i == 0 else f3(r.gap_to_benchmark, sign=True)
        fh.write(f"{r.estimator} & {f3(r.estimate)} & [{f3(r.ci_lo)}, {f3(r.ci_hi)}]$^{r.ci_type}$ & "
                 f"{gap} & {r['sample']} & {r.S_included} \\\\\n")
        if i in (0, 1):
            fh.write("\\addlinespace\n")
    fh.write("\\bottomrule\n\\end{tabular}\n")

# forest plot of the benchmark table
fig, ax = plt.subplots(figsize=(6.4, 3.0))
plot = t3.dropna(subset=["estimate"]).iloc[::-1].reset_index(drop=True)
labels = ["RCT benchmark (full)", "Naive (no S)", "IPW, Hajek", "Doubly robust", "Doubly robust, S hidden",
          "Linear DML", "Non-linear DML"][::-1]
for j, r in plot.iterrows():
    col = "#C44E52" if r.S_included == "No" else ("black" if r["sample"] == "Full" else "#4C72B0")
    ax.errorbar(r.estimate, j, xerr=[[r.estimate - r.ci_lo], [r.ci_hi - r.estimate]], fmt="o",
                color=col, ms=4, capsize=2, lw=1)
ax.axvspan(NUM["rct_lo"], NUM["rct_hi"], color="grey", alpha=0.15, lw=0)
ax.axvline(tau_rct, color="black", ls="--", lw=0.8)
ax.axvline(0, color="black", lw=0.4)
ax.set_yticks(range(len(plot)))
ax.set_yticklabels(labels, fontsize=8)
ax.set_xlabel("Effect of Local on Pr(exempt), 95% CI", fontsize=8)
ax.set_title("Benchmark exercise (shaded: 95% CI of the RCT benchmark)", fontsize=9)
fig.tight_layout()
for ext in ("pdf", "png"):
    fig.savefig(OUT / f"figure3_benchmark.{ext}", dpi=200)
plt.close(fig)

(OUT / "numbers.json").write_text(json.dumps(NUM, indent=2, default=float))
print(json.dumps({k: NUM[k] for k in ("dml", "dml_by_hand", "cumgain")}, indent=1, default=float))
