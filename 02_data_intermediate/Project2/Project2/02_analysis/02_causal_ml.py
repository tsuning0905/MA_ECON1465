"""
02_causal_ml.py
===============
Project Two, ECO1465 - causal machine-learning part of the paper. Runs after 02_analysis.py
(which builds the Project One tables) and reads the same final dataset, so every number in the
paper comes from ONE analysis sample:

    owner-linked sample with campaign-period fixed effects defined   (6,162 properties, 197 neighbourhoods)
    = the sample of Table 4 (main estimates) in the paper.

    D  = local         1 = neighbourhood randomly assigned to chief collection (tmt = 2), 0 = state agents (tmt = 1)
    Y  = exempt_age    1 = collector exempted the property and wrote "old age"   (main outcome of the paper)
         exempt_widow, exempt (any reason), disc_age (old age and owner < 55)  in the heterogeneity tables
    S  = owner_age     selection variable of the Benchmark Exercise
    X  = owner female, Luluwa, works for the state, relative works for the state, employed, good walls,
         co-ethnic with the chief, log predicted value, distance to the centre (+ missing indicators)
    W  = house-type and two-month campaign-period dummies (as in eq. (1) of the paper)

    Section  Output (03_output/tables, 03_output/figures)              Paper
    -------------------------------------------------------------------------------------------------
    C0  Nuisance-model choice (grouped CV)    tableA6_nuisance_cv                     Table A6
    C1  Benchmark Exercise (biased sample)    table7_benchmark, fig6_overlap          Table 7, Figure 6
        Recipe B checks, balance after IPW    tableA7_recipeB                         Table A7
        DoWhy on the biased sample            (row of Table 7; estimand in key numbers)
    C2  Meta learners (full sample)           table8_metalearners, fig7_cate_meta     Table 8, Figure 7
    C3  DML CATE + cumulative gain            table9_dml_cate, fig8_gain             Table 9, Figure 8
    C4  Causal forest (full sample)           table10_forest_groups, fig9_forest     Table 10, Figure 9
    -------------------------------------------------------------------------------------------------
    Numbers quoted in the text: 03_output/tables/key_numbers_causalml.csv

Inference. Cross-fitting uses 5 folds formed by neighbourhood (the unit of randomization).
Doubly robust, linear DML and causal-forest ATEs use the efficient (doubly robust) score with standard
errors clustered by neighbourhood. OLS, IPW, non-linear DML and the meta learners use a bootstrap that
resamples neighbourhoods and refits every model in each draw (percentile 95% CI).
Seed 1465 everywhere; bootstrap draw b uses seed 1465 + b.

Run:   python 02_analysis/02_causal_ml.py                 (all sections, about 25 minutes on 2 cores)
       python 02_analysis/02_causal_ml.py C1 C4           (some sections)
Env:   ECO1465_NBOOT (bootstrap draws for ML rows, default 200), ECO1465_NTREES (forest trees, default 4000),
       ECO1465_JOBS (cores, default all)
Packages: see requirements.txt (econml 0.17.1, dowhy 0.14, scikit-learn 1.9.1, statsmodels 0.15.0).
"""
from __future__ import annotations

import os
import sys
import time
import warnings
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import statsmodels.api as sm
import statsmodels.formula.api as smf
from econml.dml import CausalForestDML, NonParamDML
from econml.metalearners import SLearner, TLearner, XLearner
from joblib import Parallel, delayed
from sklearn.base import clone
from sklearn.ensemble import GradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss, mean_squared_error
from sklearn.model_selection import GroupKFold

warnings.filterwarnings("ignore")
os.environ.setdefault("PYTHONWARNINGS", "ignore")

# =============================================================================
# 0. Setup
# =============================================================================
ROOT = Path(__file__).resolve().parents[1]
INTER = ROOT / "data_intermediate"
TAB = ROOT / "03_output" / "tables"
FIG = ROOT / "03_output" / "figures"
TAB.mkdir(parents=True, exist_ok=True)
FIG.mkdir(parents=True, exist_ok=True)

SEED = 1465
GAMMA, ALPHA = 1.0, 0.0                     # Recipe B (logistic keep-rule), symmetric
N_FOLDS = 5
N_BOOT = int(os.environ.get("ECO1465_NBOOT", "200"))
N_BOOT_FAST = 500                           # OLS and IPW rows (cheap)
N_TREES = int(os.environ.get("ECO1465_NTREES", "4000"))
N_JOBS = int(os.environ.get("ECO1465_JOBS", "-1"))
ONLY = [a for a in sys.argv[1:] if a.startswith("C")]
C_CEN, C_LOC, C_GREY = "#4C72B0", "#DD8452", "#9a9a9a"
plt.rcParams.update({"font.family": "serif", "font.size": 9, "axes.spines.top": False,
                     "axes.spines.right": False, "figure.dpi": 150, "savefig.bbox": "tight"})
T0 = time.time()


def run(sec: str) -> bool:
    return not ONLY or sec in ONLY


# ---------------------------------------------------------------- data
F = pd.read_csv(INTER / "final_property.csv.gz", low_memory=False)
D0 = F[(F.s_owner == 1) & F.time_fe.notna()].copy().sort_values("compound1").reset_index(drop=True)

S_VAR = "owner_age"
XV = ["female", "luluwa", "work_gov", "family_gov", "employed", "walls_good", "coethnic_chief",
      "log_pred_value", "dist_city_center"]
LABEL = {"owner_age": "Owner age", "female": "Owner female", "luluwa": "Owner Luluwa",
         "work_gov": "Owner works for state", "family_gov": "Relative works for state", "employed": "Owner employed",
         "walls_good": "Good walls", "coethnic_chief": "Co-ethnic with chief", "log_pred_value": "Log predicted value",
         "dist_city_center": "Distance to centre", "elig_age55": "Owner 55+"}
for c in [S_VAR] + XV:                      # mean-impute and flag missing values (as in the OLS tables)
    m = D0[c].isna()
    if m.any():
        D0[f"m_{c}"] = m.astype(int)
        D0[c] = D0[c].fillna(D0[c].mean())
MISS = [c for c in D0.columns if c.startswith("m_")]
D0 = pd.concat([D0, pd.get_dummies(D0.house_band.astype(int), prefix="hb", drop_first=True, dtype=float),
                pd.get_dummies(D0.time_fe.astype(int), prefix="tf", drop_first=True, dtype=float)], axis=1)
WFE = [c for c in D0.columns if c.startswith(("hb_", "tf_"))]
Z_S = [S_VAR] + XV + MISS + WFE              # nuisance features, S included
Z_NOS = XV + MISS + WFE                      # S hidden
NUM: dict = {"N_full": len(D0), "J_full": D0.a7.nunique(), "seed": SEED, "gamma": GAMMA, "n_boot": N_BOOT,
             "n_trees": N_TREES}
S_MEAN, S_SD = D0[S_VAR].mean(), D0[S_VAR].std()
GBR_PAR = dict(learning_rate=0.05, max_depth=3, n_estimators=100, min_samples_leaf=100)   # updated by C0


def gbr(seed=SEED):
    return GradientBoostingRegressor(**GBR_PAR, random_state=seed)


def logit_clf():
    return LogisticRegression(C=1e6, max_iter=5000)        # essentially unpenalized logit


from sklearn.dummy import DummyClassifier
PROP_CHOICES = {"logit": logit_clf,
                "logit_l2": lambda: LogisticRegression(C=0.01, max_iter=5000),
                "constant": lambda: DummyClassifier(strategy="prior")}
PROP_FULL = "constant"          # propensity model on the FULL experimental sample; chosen by CV in C0


def prop_full():
    return PROP_CHOICES[PROP_FULL]()


# ---------------------------------------------------------------- helpers
def stars(p):
    return "^{***}" if p < 0.01 else "^{**}" if p < 0.05 else "^{*}" if p < 0.1 else ""


def write_table(name, header, rows, caption, label, notes, colspec=None, groups=None, size="\\footnotesize"):
    """Journal-style booktabs table -> .tex (table environment), .csv and .xlsx."""
    ncol = len(header)
    colspec = colspec or ("l" + "c" * (ncol - 1))
    L = [f"\\begin{{table}}[!htbp]\\centering{size}", f"\\caption{{{caption}}}\\label{{{label}}}",
         "\\begin{threeparttable}", f"\\begin{{tabular}}{{{colspec}}}", "\\toprule"]
    if groups:
        g, cm, start = [], [], 1
        for txt, span in groups:
            g.append(f"\\multicolumn{{{span}}}{{c}}{{{txt}}}" if txt else " & " * (span - 1))
            if txt:
                cm.append(f"\\cmidrule(lr){{{start}-{start + span - 1}}}")
            start += span
        L += [" & ".join(g) + " \\\\", " ".join(cm)]
    L += [" & ".join(header) + " \\\\", "\\midrule"]
    for r in rows:
        if r == ["\\midrule"]:
            L.append("\\midrule")
        elif len(r) == 1:
            L.append(f"\\multicolumn{{{ncol}}}{{l}}{{{r[0]}}} \\\\")
        else:
            L.append(" & ".join(r) + " \\\\")
    L += ["\\bottomrule", "\\end{tabular}", "\\begin{tablenotes}[flushleft]\\scriptsize",
          f"\\item \\textit{{Notes:}} {notes}", "\\end{tablenotes}", "\\end{threeparttable}", "\\end{table}"]
    (TAB / f"{name}.tex").write_text("\n".join(L))

    def clean(x):
        return (str(x).replace("\\hspace{1em}", "  ").replace("$", "").replace("^{***}", "***")
                .replace("^{**}", "**").replace("^{*}", "*").replace("\\textit{", "").replace("\\hat{\\tau}", "tau")
                .replace("\\tau", "tau").replace("_{\\text{RCT}}", "_RCT").replace("\\text{", "")
                .replace("}", "").replace("{", "").replace("\\times", "x").replace("\\geq", ">=")
                .replace("\\%", "%").replace("--", "-").replace("\\,", ""))
    body = [[clean(c) for c in r] for r in rows if r != ["\\midrule"]]
    width = max(len(r) for r in body + [header])
    body = [r + [""] * (width - len(r)) for r in body]
    df = pd.DataFrame(body, columns=[clean(h) for h in header] + [""] * (width - ncol))
    df.to_csv(TAB / f"{name}.csv", index=False)
    df.to_excel(TAB / f"{name}.xlsx", index=False)


def savefig(fig, name):
    fig.savefig(FIG / f"{name}.pdf")
    fig.savefig(FIG / f"{name}.png", dpi=200)
    plt.close(fig)


def cluster_mean(g, cl):
    """Mean of a score and its SE clustered by neighbourhood."""
    g = np.asarray(g, float)
    m = g.mean()
    s = pd.Series(g - m).groupby(np.asarray(cl)).sum().to_numpy()
    G = len(s)
    return m, np.sqrt((s ** 2).sum() * G / (G - 1)) / len(g)


def boot_draw(d: pd.DataFrame, b: int) -> pd.DataFrame:
    """Resample neighbourhoods with replacement; duplicated neighbourhoods get new ids."""
    r = np.random.default_rng(SEED + b)
    ids = d.a7.unique()
    pick = r.choice(ids, len(ids), replace=True)
    parts = [d[d.a7 == a].assign(a7=k) for k, a in enumerate(pick)]
    return pd.concat(parts, ignore_index=True)


def pct_ci(x):
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    return float(np.percentile(x, 2.5)), float(np.percentile(x, 97.5))


def ols(d, y, rhs, fe=True):
    f = f"{y} ~ local" + (" + " + " + ".join(rhs) if rhs else "") + (" + C(stratum)" if fe else "")
    return smf.ols(f, d).fit(cov_type="cluster", cov_kwds={"groups": d["a7"]})


def ols_fast(d, y, rhs, fe=True):
    """Coefficient on local only (for the bootstrap)."""
    X = d[["local"] + rhs].astype(float)
    if fe:
        X = pd.concat([X, pd.get_dummies(d["stratum"].astype(int), prefix="s", drop_first=True, dtype=float)], axis=1)
    X = np.column_stack([np.ones(len(X)), X.to_numpy()])
    return np.linalg.lstsq(X, d[y].to_numpy(float), rcond=None)[0][1]


def folds(d):
    return list(GroupKFold(n_splits=N_FOLDS).split(d, groups=d["a7"]))


def crossfit(d, y, Z, outcome_model=None, prop_model=None):
    """Cross-fitted nuisances: m(x)=E[Y|x], mu_d(x)=E[Y|D=d,x], e(x)=P(D=1|x)."""
    om = outcome_model if outcome_model is not None else gbr()
    pm = prop_model if prop_model is not None else logit_clf()
    Xm, Y, D = d[Z].to_numpy(float), d[y].to_numpy(float), d["local"].to_numpy(int)
    n = len(d)
    m, mu0, mu1, e = np.zeros(n), np.zeros(n), np.zeros(n), np.zeros(n)
    for tr, te in folds(d):
        m[te] = clone(om).fit(Xm[tr], Y[tr]).predict(Xm[te])
        t1, t0 = tr[D[tr] == 1], tr[D[tr] == 0]
        mu1[te] = clone(om).fit(Xm[t1], Y[t1]).predict(Xm[te])
        mu0[te] = clone(om).fit(Xm[t0], Y[t0]).predict(Xm[te])
        e[te] = clone(pm).fit(Xm[tr], D[tr]).predict_proba(Xm[te])[:, 1]
    e = np.clip(e, 0.01, 0.99)
    return dict(m=m, mu0=mu0, mu1=mu1, e=e, Y=Y, D=D)


def aipw(nu, cl):
    """Doubly robust (AIPW) ATE from cross-fitted nuisances; score SE clustered."""
    Y, D, e = nu["Y"], nu["D"], nu["e"]
    g = nu["mu1"] - nu["mu0"] + D * (Y - nu["mu1"]) / e - (1 - D) * (Y - nu["mu0"]) / (1 - e)
    return cluster_mean(g, cl) + (g,)


def plr(nu, cl):
    """Linear DML (partially linear model): theta = sum(Dt*Yt)/sum(Dt^2); score SE clustered."""
    Yt, Dt = nu["Y"] - nu["m"], nu["D"] - nu["e"]
    th = (Dt * Yt).sum() / (Dt ** 2).sum()
    psi = (Yt - th * Dt) * Dt / np.mean(Dt ** 2)
    _, se = cluster_mean(psi, cl)
    return th, se


def ipw_hajek(d, y, Z):
    Xm = d[Z].to_numpy(float)
    D, Y = d["local"].to_numpy(int), d[y].to_numpy(float)
    e = np.clip(logit_clf().fit(Xm, D).predict_proba(Xm)[:, 1], 0.01, 0.99)
    w1, w0 = D / e, (1 - D) / (1 - e)
    return (w1 * Y).sum() / w1.sum() - (w0 * Y).sum() / w0.sum()


def nonparam_dml(d, y, Z, Xh, seed=SEED, pm=None):
    est = NonParamDML(model_y=gbr(seed), model_t=pm if pm is not None else logit_clf(), model_final=gbr(seed), discrete_treatment=True,
                      cv=GroupKFold(n_splits=N_FOLDS), random_state=seed)
    W = [c for c in Z if c not in Xh]
    est.fit(d[y].to_numpy(float), d["local"].to_numpy(int), X=d[Xh].to_numpy(float),
            W=d[W].to_numpy(float) if W else None, groups=d["a7"].to_numpy())
    return est


def forest(d, y, Xh, Z, n_trees=N_TREES, seed=SEED, pm=None):
    W = [c for c in Z if c not in Xh]
    cf = CausalForestDML(model_y=gbr(seed), model_t=pm if pm is not None else logit_clf(), discrete_treatment=True,
                         cv=GroupKFold(n_splits=N_FOLDS), n_estimators=n_trees, min_samples_leaf=50,
                         max_samples=0.45, honest=True, inference=True, random_state=seed, n_jobs=N_JOBS)
    cf.fit(d[y].to_numpy(float), d["local"].to_numpy(int), X=d[Xh].to_numpy(float),
           W=d[W].to_numpy(float), groups=d["a7"].to_numpy(), cache_values=True)
    return cf


def forest_scores(cf, d, Xh):
    """Doubly robust scores Gamma_i with the out-of-bag forest prediction (Athey & Wager 2019)."""
    Yr, Tr = cf.residuals_[0].ravel(), cf.residuals_[1].ravel()
    D = d["local"].to_numpy(float)
    e = np.clip(D - Tr, 0.01, 0.99)
    tau_oob = cf.model_final_.oob_predict(d[Xh].to_numpy(float)).ravel()
    gam = tau_oob + Tr / (e * (1 - e)) * (Yr - tau_oob * Tr)
    return gam, tau_oob


NUMS_FILE = TAB / "key_numbers_causalml.csv"
if NUMS_FILE.exists() and ONLY:
    prev = pd.read_csv(NUMS_FILE)
    NUM = {**dict(zip(prev.key, prev.value)), **NUM}

# =============================================================================
# C0. Nuisance models: grouped 5-fold CV on the full sample (outcome = old-age exemption)
# =============================================================================
if run("C0"):
    d = D0
    Xm, Y, D = d[Z_S].to_numpy(float), d["exempt_age"].to_numpy(float), d["local"].to_numpy(int)
    rows, best = [], (np.inf, None)
    cands = [("Constant (mean)", None)]
    for depth in (2, 3):
        for nt in (100, 200):
            for leaf in (50, 100):
                cands.append((f"Boosted trees, depth {depth}, {nt} trees, leaf {leaf}",
                              dict(learning_rate=0.05, max_depth=depth, n_estimators=nt, min_samples_leaf=leaf)))
    cands.append(("Random forest, 500 trees, leaf 20", "rf"))
    cands.append(("OLS (linear in features)", "ols"))
    res = []
    for lab, par in cands:
        pred = np.zeros(len(d))
        for tr, te in folds(d):
            if par is None:
                pred[te] = Y[tr].mean()
            elif par == "rf":
                pred[te] = RandomForestRegressor(500, min_samples_leaf=20, random_state=SEED, n_jobs=N_JOBS).fit(
                    np.column_stack([Xm[tr], D[tr]]), Y[tr]).predict(np.column_stack([Xm[te], D[te]]))
            elif par == "ols":
                A = np.column_stack([np.ones(len(tr)), Xm[tr], D[tr]])
                pred[te] = np.column_stack([np.ones(len(te)), Xm[te], D[te]]) @ np.linalg.lstsq(A, Y[tr], rcond=None)[0]
            else:
                pred[te] = GradientBoostingRegressor(**par, random_state=SEED).fit(
                    np.column_stack([Xm[tr], D[tr]]), Y[tr]).predict(np.column_stack([Xm[te], D[te]]))
        mse = mean_squared_error(Y, pred)
        res.append((lab, mse))
        if isinstance(par, dict) and mse < best[0]:
            best = (mse, par)
    GBR_PAR.update(best[1])
    # propensity: logit vs boosted classifier vs constant (log loss), full sample
    from sklearn.ensemble import GradientBoostingClassifier
    pl = {"Logit on S, X, W (unpenalized)": logit_clf(),
          "Logit, L2 penalty (C = 0.01)": PROP_CHOICES["logit_l2"](),
          "Boosted classifier (depth 3, 100 trees)":
          GradientBoostingClassifier(max_depth=3, n_estimators=100, learning_rate=0.05, random_state=SEED)}
    pres = []
    for lab, mod in pl.items():
        p = np.zeros(len(d))
        for tr, te in folds(d):
            p[te] = clone(mod).fit(Xm[tr], D[tr]).predict_proba(Xm[te])[:, 1]
        pres.append((lab, log_loss(D, np.clip(p, 1e-6, 1 - 1e-6))))
    pres.append(("Constant (share Local)", log_loss(D, np.full(len(D), D.mean()))))
    keymap = {0: "logit", 1: "logit_l2", 3: "constant"}
    PROP_FULL = keymap[min(keymap, key=lambda i: pres[i][1])]
    rows = [["\\textit{Panel A. Outcome model, Y = old-age exemption: CV mean squared error}", ""]]
    rows += [[f"\\hspace{{1em}}{a}{' (chosen)' if (isinstance(dict(cands).get(a), dict) and dict(cands)[a] == best[1]) else ''}",
              f"{b:.4f}"] for a, b in res]
    rows += [["\\textit{Panel B. Propensity model, D = Local: CV log loss}", ""]]
    rows += [[f"\\hspace{{1em}}{a}", f"{b:.4f}"] for a, b in pres]
    write_table("tableA6_nuisance_cv", ["Model", "CV loss"], rows,
                "Choice of nuisance models: 5-fold cross-validation with folds formed by neighbourhood",
                "tab:nuisance",
                "Full experimental (owner-linked) sample, 6,162 properties in 197 neighbourhoods. Features: owner age, "
                "the nine covariates $X$, missing-value indicators, house-type and campaign-period dummies (and Local in "
                "Panel A). The chosen boosted-tree model is used as the outcome model in every doubly robust, DML, "
                "meta-learner and causal-forest estimate. Panel B: on the full experimental sample the propensity model with the "
                "lowest CV log loss is used (randomization makes covariates uninformative about $D$, so a flexible model "
                "only adds noise); on the biased sample of the Benchmark Exercise the unpenalized logit is used, which is "
                "the functional form of the selection rule. Seed 1465.",
                colspec="lc")
    NUM.update({"gbr_depth": best[1]["max_depth"], "gbr_trees": best[1]["n_estimators"],
                "gbr_leaf": best[1]["min_samples_leaf"], "gbr_cvmse": best[0],
                "cv_mse_const": res[0][1], "cv_ll_logit": pres[0][1], "cv_ll_l2": pres[1][1], "cv_ll_gbc": pres[2][1],
                "cv_ll_const": pres[3][1], "prop_full": PROP_FULL})
    print(f"C0 done ({time.time() - T0:.0f}s): GBR {best[1]}")
else:
    if "gbr_depth" in NUM:
        GBR_PAR.update(max_depth=int(float(NUM["gbr_depth"])), n_estimators=int(float(NUM["gbr_trees"])),
                       min_samples_leaf=int(float(NUM["gbr_leaf"])))
    PROP_FULL = str(NUM.get("prop_full", PROP_FULL))

# =============================================================================
# C1. The Benchmark Exercise (Recipe B biased sample)
# =============================================================================
if run("C1"):
    Y = "exempt_age"
    full = D0.copy()
    # ---- Step 1: the truth, tau_RCT = OLS of Y on D + S + X + W with stratum FE, full sample (Table 4 Panel B)
    r_rct = ols(full, Y, [S_VAR] + XV + MISS + WFE)
    tau_rct, se_rct = r_rct.params["local"], r_rct.bse["local"]
    bt = Parallel(n_jobs=N_JOBS)(delayed(lambda b: ols_fast(boot_draw(full, b), Y, [S_VAR] + XV + MISS + WFE))(b)
                                 for b in range(N_BOOT_FAST))
    ci_rct = pct_ci(bt)
    r_dim = ols(full, Y, [], fe=False)
    # ---- Step 2: S predicts Y in the Central arm
    r_s = smf.ols(f"{Y} ~ {S_VAR}", full[full.local == 0]).fit(cov_type="cluster",
                                                                cov_kwds={"groups": full[full.local == 0].a7})
    # ---- Step 3: Recipe B, symmetric logistic keep-rule on standardized S
    rng = np.random.default_rng(SEED)
    s_std = (full[S_VAR] - S_MEAN) / S_SD
    u = rng.uniform(size=len(full))
    pkeep = np.where(full.local == 1, 1 / (1 + np.exp(-(ALPHA + GAMMA * s_std))), 1 / (1 + np.exp(-(ALPHA - GAMMA * s_std))))
    bias = full[u < pkeep].reset_index(drop=True)
    bias.to_csv(INTER / "biased_sample_recipeB.csv.gz", index=False, compression="gzip")
    NUM.update({"tau_rct": tau_rct, "se_rct": se_rct, "ci_rct_lo": ci_rct[0], "ci_rct_hi": ci_rct[1],
                "p_rct": r_rct.pvalues["local"], "dim_full": r_dim.params["local"],
                "s_slope_central": r_s.params[S_VAR], "s_slope_se": r_s.bse[S_VAR], "s_r2": r_s.rsquared,
                "s_slope_per_sd": r_s.params[S_VAR] * S_SD, "s_mean": S_MEAN, "s_sd": S_SD,
                "N_bias": len(bias), "N_bias_L": int(bias.local.sum()), "N_bias_C": int((1 - bias.local).sum()),
                "J_bias": bias.a7.nunique(), "age_bias_L": bias.loc[bias.local == 1, S_VAR].mean(),
                "age_bias_C": bias.loc[bias.local == 0, S_VAR].mean(), "age_bias_all": bias[S_VAR].mean(),
                "age_full_all": full[S_VAR].mean(), "keep_share": len(bias) / len(full)})
    # Recipe B check: logit of D on standardized S in the biased sample
    sb = (bias[S_VAR] - S_MEAN) / S_SD
    lg = sm.Logit(bias.local.astype(float), sm.add_constant(sb.rename("S_std"))).fit(
        disp=0, cov_type="cluster", cov_kwds={"groups": bias.a7})
    pi = full.local.mean()
    NUM.update({"gamma_hat": lg.params["S_std"], "gamma_se": lg.bse["S_std"], "alpha_hat": lg.params["const"],
                "alpha_true": np.log(pi / (1 - pi))})

    # ---- Step 4: damage
    r_naive = ols(bias, Y, XV + MISS + WFE)
    bt = Parallel(n_jobs=N_JOBS)(delayed(lambda b: ols_fast(boot_draw(bias, b), Y, XV + MISS + WFE))(b)
                                 for b in range(N_BOOT_FAST))
    ci_naive = pct_ci(bt)
    dim_b = ols(bias, Y, [], fe=False).params["local"]

    # ---- Step 5: repair (S included) and the hidden-S line
    cl = bias.a7.to_numpy()
    est = {}
    ipw = ipw_hajek(bias, Y, Z_S)
    bt = Parallel(n_jobs=N_JOBS)(delayed(lambda b: ipw_hajek(boot_draw(bias, b), Y, Z_S))(b) for b in range(N_BOOT_FAST))
    est["ipw"] = (ipw, *pct_ci(bt), "boot")
    nu = crossfit(bias, Y, Z_S)
    ate_dr, se_dr, g_dr = aipw(nu, cl)
    est["dr_gbr"] = (ate_dr, ate_dr - 1.96 * se_dr, ate_dr + 1.96 * se_dr, "score")
    nu_rf = crossfit(bias, Y, Z_S, outcome_model=RandomForestRegressor(300, min_samples_leaf=50, random_state=SEED,
                                                                        n_jobs=N_JOBS))
    a2, s2, _ = aipw(nu_rf, cl)
    est["dr_rf"] = (a2, a2 - 1.96 * s2, a2 + 1.96 * s2, "score")
    th, se_th = plr(nu, cl)
    est["dml_lin"] = (th, th - 1.96 * se_th, th + 1.96 * se_th, "score")
    npd = nonparam_dml(bias, Y, Z_S, [S_VAR] + XV)
    ate_np = float(npd.effect(bias[[S_VAR] + XV].to_numpy(float)).mean())

    def np_boot(b):
        db = boot_draw(bias, b)
        return float(nonparam_dml(db, Y, Z_S, [S_VAR] + XV, seed=SEED + b).effect(db[[S_VAR] + XV].to_numpy(float)).mean())
    bt = Parallel(n_jobs=N_JOBS)(delayed(np_boot)(b) for b in range(N_BOOT))
    est["dml_np"] = (ate_np, *pct_ci(bt), "boot")
    XH_CF = [S_VAR, "female", "coethnic_chief", "luluwa", "family_gov", "work_gov"]
    cfb = forest(bias, Y, XH_CF, Z_S)
    gam, _ = forest_scores(cfb, bias, XH_CF)
    a_cf, s_cf = cluster_mean(gam, cl)
    est["cf"] = (a_cf, a_cf - 1.96 * s_cf, a_cf + 1.96 * s_cf, "score")
    NUM["cf_bias_mean_tau"] = float(cfb.effect(bias[XH_CF].to_numpy(float)).mean())
    # DoWhy: backdoor adjustment for S, linear regression estimator
    import dowhy
    from dowhy import CausalModel
    gml = ("digraph {S -> D; S -> Y; D -> Y; X -> Y; W -> Y;}")
    dd = pd.DataFrame({"D": bias.local.astype(bool), "Y": bias[Y].astype(float), "S": bias[S_VAR].astype(float),
                       "X": bias[XV].mean(axis=1), "W": bias[WFE].sum(axis=1)})
    cm = CausalModel(data=dd, treatment="D", outcome="Y", graph=gml)
    ident = cm.identify_effect(proceed_when_unidentifiable=True)
    e_dw = cm.estimate_effect(ident, method_name="backdoor.linear_regression")
    bset = sorted(ident.get_backdoor_variables())
    # DoWhy estimate with the full covariate set in the regression (same estimand: adjust for S; X, W add precision)
    dd2 = pd.concat([pd.DataFrame({"D": bias.local.astype(bool), "Y": bias[Y].astype(float)}),
                     bias[[S_VAR] + XV + MISS + WFE].reset_index(drop=True).astype(float)], axis=1)
    g2 = "digraph {" + " ".join([f"{S_VAR} -> D; {S_VAR} -> Y;"] + [f"{c} -> Y;" for c in XV + MISS + WFE]) + " D -> Y;}"
    cm2 = CausalModel(data=dd2, treatment="D", outcome="Y", graph=g2)
    id2 = cm2.identify_effect(proceed_when_unidentifiable=True)
    e2 = cm2.estimate_effect(id2, method_name="backdoor.linear_regression")
    dw_b = float(e2.value)
    dw_res = smf.ols(f"Y ~ D + {' + '.join([S_VAR] + XV + MISS + WFE)}", dd2.assign(D=dd2.D.astype(float))).fit(
        cov_type="cluster", cov_kwds={"groups": bias.a7})
    est["dowhy"] = (dw_b, dw_b - 1.96 * dw_res.bse["D"], dw_b + 1.96 * dw_res.bse["D"], "cluster")
    try:
        ref = cm2.refute_estimate(id2, e2, method_name="placebo_treatment_refuter", placebo_type="permute",
                                  num_simulations=50, random_seed=SEED)
        NUM["dowhy_placebo"] = float(ref.new_effect)
    except Exception as ex:                      # noqa: BLE001
        print("placebo refuter skipped:", ex)
    NUM.update({"dowhy_backdoor_set": "{" + ", ".join(bset) + "}", "dowhy_simple_est": float(e_dw.value),
                "dowhy_version": dowhy.__version__})

    # hidden S: every adjusted estimator without S; report the best method's line
    nu_h = crossfit(bias, Y, Z_NOS)
    hid = {"ipw": ipw_hajek(bias, Y, Z_NOS), "dr_gbr": aipw(nu_h, cl)[0], "dml_lin": plr(nu_h, cl)[0]}
    NAMES = {"ipw": "IPW, normalized weights (logit on $S$, $X$)",
             "dr_gbr": "Doubly robust, AIPW (boosted-tree outcome, logit)",
             "dr_rf": "Doubly robust, AIPW (random-forest outcome, logit)",
             "dml_lin": "Linear DML (partially linear model)",
             "dml_np": "Non-linear DML (\\texttt{NonParamDML})", "cf": "Causal forest, ATE",
             "dowhy": "DoWhy, back-door on $S$ (linear regression)"}
    gaps = {k: abs(v[0] - tau_rct) for k, v in est.items() if k in hid}
    best = min(gaps, key=gaps.get)
    if best == "ipw":
        bt = Parallel(n_jobs=N_JOBS)(delayed(lambda b: ipw_hajek(boot_draw(bias, b), Y, Z_NOS))(b)
                                     for b in range(N_BOOT_FAST))
        hid_ci = pct_ci(bt)
    else:
        a_h, s_h, _ = aipw(nu_h, cl) if best == "dr_gbr" else (*plr(nu_h, cl), None)
        hid_ci = (a_h - 1.96 * s_h, a_h + 1.96 * s_h)
    est["hidden"] = (hid[best], *hid_ci, "boot" if best == "ipw" else "score")
    NAMES["hidden"] = NAMES[best].split(" (")[0] + ", $S$ hidden"
    for k, v in hid.items():
        NUM[f"hidden_{k}"] = v
    NUM["best_method"] = best

    # ---- Step 6: table
    def row(lab, sample, sinc, b, lo, hi, gap=True):
        return [lab, f"${b:.3f}$", f"$[{lo:.3f},\\ {hi:.3f}]$", f"{hi - lo:.3f}",
                (f"${b - tau_rct:+.3f}$" if gap else "--"), sample, sinc]
    rows = [row("Benchmark $\\hat{\\tau}_{\\text{RCT}}$: OLS of $Y$ on $D$, $S$, $X$", "Full", "Yes",
                tau_rct, *ci_rct, gap=False),
            row("Naive: OLS of $Y$ on $D$, $X$", "Biased", "No", r_naive.params["local"], *ci_naive)]
    for k in ["ipw", "dr_gbr", "dr_rf", "dml_lin", "dml_np", "cf", "dowhy", "hidden"]:
        b, lo, hi, _ = est[k]
        rows.append(row(NAMES[k], "Biased", "No" if k == "hidden" else "Yes", b, lo, hi))
    write_table("table7_benchmark", ["Estimator", "Estimate", "95\\% CI", "CI width", "Gap to $\\hat{\\tau}_{\\text{RCT}}$",
                                     "Sample", "$S$ incl."], rows,
                "The Benchmark Exercise: effect of chief collection on old-age exemptions, recovered on a biased sample",
                "tab:benchmark",
                f"$Y$ = exempt for old age; $D$ = Local; $S$ = owner age; $X$ = the nine owner covariates of Table 4, Panel B, "
                f"with missing-value indicators, plus house-type and campaign-period dummies. Full: owner-linked "
                f"experimental sample ({len(full):,} properties, {full.a7.nunique()} neighbourhoods); the benchmark adds "
                f"stratum fixed effects and equals Table 4, Panel B, column 2. Biased: Recipe B sample (logistic keep-rule "
                f"on standardized $S$, $\\gamma = {GAMMA:.0f}$, $\\alpha = {ALPHA:.0f}$, seed {SEED}; {len(bias):,} properties, "
                f"{bias.a7.nunique()} neighbourhoods). Confidence intervals: OLS and IPW rows, 95\\% percentile interval "
                f"from {N_BOOT_FAST} bootstrap draws resampling neighbourhoods; non-linear DML, {N_BOOT} draws, all models "
                f"refit in each draw; doubly robust, linear DML and causal forest, $\\pm 1.96$ standard errors of the "
                f"efficient score clustered by neighbourhood; DoWhy, clustered OLS standard error. Machine-learning "
                f"rows use boosted-tree outcome models (Table A6), a logit propensity score and 5-fold cross-fitting "
                f"by neighbourhood; the causal forest has {N_TREES:,} honest trees. The last row re-estimates the "
                f"estimator closest to the benchmark without $S$.",
                colspec="lcccccc", size="\\scriptsize")
    for k, v in est.items():
        NUM.update({f"b_{k}": v[0], f"b_{k}_lo": v[1], f"b_{k}_hi": v[2]})
    NUM.update({"b_naive": r_naive.params["local"], "b_naive_lo": ci_naive[0], "b_naive_hi": ci_naive[1],
                "b_dim_biased": dim_b})
    bias_n = r_naive.params["local"] - tau_rct
    for k in ["ipw", "dr_gbr", "dr_rf", "dml_lin", "dml_np", "cf", "dowhy", "hidden"]:
        NUM[f"removed_{k}"] = (r_naive.params["local"] - est[k][0]) / bias_n

    # ---- Figure: overlap (age by arm in the biased sample; propensity score, same axes)
    Xb = bias[Z_S].to_numpy(float)
    eb = logit_clf().fit(Xb, bias.local).predict_proba(Xb)[:, 1]
    fig, ax = plt.subplots(1, 3, figsize=(9.2, 2.6))
    bins = np.arange(18, 101, 3)
    for a, dd_, ttl in [(ax[0], full, f"(a) Full sample: owner age (N = {len(full):,})"),
                        (ax[1], bias, f"(b) Biased sample: owner age (N = {len(bias):,})")]:
        for arm, col, lab in [(0, C_CEN, "Central"), (1, C_LOC, "Local")]:
            v = dd_.loc[dd_.local == arm, S_VAR]
            a.hist(v, bins=bins, density=True, histtype="step", lw=1.3, color=col, label=f"{lab}, mean {v.mean():.1f}")
        a.axvline(55, ls=":", color="k", lw=0.8)
        a.set_xlabel("Owner age (S), years")
        a.set_title(ttl, fontsize=8.5)
        a.set_ylim(0, a.get_ylim()[1] * 1.3)
        a.legend(frameon=False, fontsize=6.5, loc="upper left")
    ax[0].set_ylabel("Density")
    hb = np.linspace(0, 1, 26)
    ax[2].hist(eb[bias.local == 0], bins=hb, density=True, alpha=0.55, color=C_CEN, label="Central")
    ax[2].hist(eb[bias.local == 1], bins=hb, density=True, alpha=0.55, color=C_LOC, label="Local")
    ax[2].set_xlabel(r"Estimated propensity score $\hat e(x)$")
    ax[2].set_title("(c) Biased sample: propensity score", fontsize=8.5)
    ax[2].legend(frameon=False, fontsize=7)
    savefig(fig, "fig6_overlap")
    NUM.update({"ps_min_L": eb[bias.local == 1].min(), "ps_max_L": eb[bias.local == 1].max(),
                "ps_min_C": eb[bias.local == 0].min(), "ps_max_C": eb[bias.local == 0].max(),
                "ps_out_10_90": float(((eb < 0.1) | (eb > 0.9)).mean()),
                "max_ipw_weight": float(np.max(np.where(bias.local == 1, 1 / eb, 1 / (1 - eb)))),
                "n_L_under40": int(((bias.local == 1) & (bias[S_VAR] < 40)).sum()),
                "n_C_over70": int(((bias.local == 0) & (bias[S_VAR] > 70)).sum())})

    # ---- Table A7: balance before/after IPW + Recipe B check
    w = np.where(bias.local == 1, 1 / eb, 1 / (1 - eb))

    def smd(v, wt=None):
        x = bias[v].to_numpy(float)
        D = bias.local.to_numpy(int)
        wt = np.ones(len(x)) if wt is None else wt
        m1 = np.average(x[D == 1], weights=wt[D == 1])
        m0 = np.average(x[D == 0], weights=wt[D == 0])
        sd = np.sqrt((x[D == 1].var() + x[D == 0].var()) / 2)
        return m0, m1, (m1 - m0) / sd if sd > 0 else 0

    def smd_full(v):
        x, D = full[v].to_numpy(float), full.local.to_numpy(int)
        return (x[D == 1].mean() - x[D == 0].mean()) / np.sqrt((x[D == 1].var() + x[D == 0].var()) / 2)
    rows = []
    for v in [S_VAR] + XV:
        m0, m1, s_raw = smd(v)
        _, _, s_w = smd(v, w)
        rows.append([LABEL[v] + (" ($S$)" if v == S_VAR else ""), f"{smd_full(v):.3f}", f"{m0:.3f}", f"{m1:.3f}",
                     f"{s_raw:.3f}", f"{s_w:.3f}"])
    rows += [["\\midrule"],
             ["Logit of $D$ on standardized $S$, biased sample: slope (SE)", "", "", "",
              f"{lg.params['S_std']:.3f}", f"({lg.bse['S_std']:.3f})"],
             ["\\hspace{1em}True slope $\\gamma$; true intercept $\\mathrm{logit}(\\pi)$", "", "", "",
              f"{GAMMA:.3f}", f"{np.log(pi / (1 - pi)):.3f}"]]
    write_table("tableA7_recipeB", ["Covariate", "SMD, full", "Central", "Local", "SMD, raw", "SMD, IPW"], rows,
                "Benchmark Exercise: balance before and after weighting, and the Recipe B check", "tab:recipeB",
                "SMD: standardized mean difference (Local $-$ Central) / pooled SD. Column 2: full experimental "
                "sample. Columns 3--5: biased sample, raw means; column 6: after normalized inverse-probability "
                "weighting with the logit propensity score of Table 7. The bottom rows check that the propensity model "
                "recovers the selection rule: by Bayes' rule Recipe B implies $\\mathrm{logit}\\Pr(D=1\\mid S, "
                "\\text{kept}) = \\mathrm{logit}(\\pi) + \\gamma S$, with $\\pi$ the Local share of the full sample; "
                "SE clustered by neighbourhood.", colspec="lccccc")
    # ---- Monte Carlo over the selection draw: is a gap bias or the luck of one biased sample?
    N_MC = int(os.environ.get("ECO1465_NMC", "50"))

    def mc_draw(sd):
        r = np.random.default_rng(sd)
        uu = r.uniform(size=len(full))
        b = full[uu < pkeep].reset_index(drop=True)
        c = b.a7.to_numpy()
        n_ = crossfit(b, Y, Z_S)
        return dict(seed=sd, naive=ols_fast(b, Y, XV + MISS + WFE), ipw=ipw_hajek(b, Y, Z_S), dr_gbr=aipw(n_, c)[0],
                    dml_lin=plr(n_, c)[0], dowhy=ols_fast(b, Y, [S_VAR] + XV + MISS + WFE, fe=False))
    mc = pd.DataFrame(Parallel(n_jobs=N_JOBS)(delayed(mc_draw)(SEED + k) for k in range(N_MC)))
    mc.to_csv(INTER / "benchmark_montecarlo.csv", index=False)
    rows = []
    for k, lab in [("naive", "Naive: OLS of $Y$ on $D$, $X$"), ("ipw", NAMES["ipw"]), ("dr_gbr", NAMES["dr_gbr"]),
                   ("dml_lin", NAMES["dml_lin"]), ("dowhy", "OLS / DoWhy back-door on $S$")]:
        gap = mc[k] - tau_rct
        rows.append([lab, f"{mc[k].mean():.3f}", f"{mc[k].std():.3f}", f"{gap.mean():+.3f}",
                     f"{np.sqrt((gap ** 2).mean()):.3f}", f"{mc[k].iloc[0]:.3f}"])
        NUM.update({f"mc_{k}_mean": mc[k].mean(), f"mc_{k}_sd": mc[k].std(), f"mc_{k}_rmse": np.sqrt((gap ** 2).mean())})
    NUM["n_mc"] = N_MC
    write_table("tableA8_montecarlo", ["Estimator", "Mean", "SD", "Mean gap", "RMSE", "Seed 1465"], rows,
                f"Benchmark Exercise repeated over {N_MC} selection draws", "tab:mc",
                f"Each draw rebuilds the Recipe B sample from the full experimental sample with the same rule "
                f"($\\gamma = {GAMMA:.0f}$, $\\alpha = 0$) and seeds {SEED}--{SEED + N_MC - 1}, and re-estimates each "
                f"estimator. Gap = estimate $-\\ \\hat{{\\tau}}_{{\\text{{RCT}}}}$ ({tau_rct:.3f}). RMSE: root mean squared "
                f"gap. The last column is the draw used in Table 7. Non-linear DML and the causal forest are omitted "
                f"for computing time.", colspec="lccccc")
    print(f"C1 done ({time.time() - T0:.0f}s): tau_rct={tau_rct:.3f} naive={r_naive.params['local']:.3f} "
          + " ".join(f"{k}={v[0]:.3f}" for k, v in est.items()))

# =============================================================================
# C2. Meta learners on the full experimental sample
# =============================================================================
XH = [S_VAR, "female", "coethnic_chief", "luluwa", "family_gov", "work_gov"]     # effect modifiers (pre-specified)
WH = [c for c in Z_S if c not in XH]
SUBGROUPS = [("Owner under 55", lambda d: d[S_VAR] < 55), ("Owner 55 or older", lambda d: d[S_VAR] >= 55),
             ("Owner male", lambda d: d.female == 0), ("Owner female", lambda d: d.female == 1),
             ("Not co-ethnic with chief", lambda d: (d.coethnic_chief == 0) & (d.get("m_coethnic_chief", 0) == 0)),
             ("Co-ethnic with chief", lambda d: (d.coethnic_chief == 1) & (d.get("m_coethnic_chief", 0) == 0))]


def meta_fit(d, seed=SEED):
    Xa = d[Z_S].to_numpy(float)
    Yv, Dv = d["exempt_age"].to_numpy(float), d["local"].to_numpy(int)
    s = SLearner(overall_model=gbr(seed)).fit(Yv, Dv, X=Xa)
    t = TLearner(models=gbr(seed)).fit(Yv, Dv, X=Xa)
    x = XLearner(models=gbr(seed), propensity_model=prop_full(), cate_models=gbr(seed)).fit(Yv, Dv, X=Xa)
    return {k: m.effect(Xa) for k, m in [("S", s), ("T", t), ("X", x)]}


if run("C2"):
    full = D0
    cates = meta_fit(full)
    bt = Parallel(n_jobs=N_JOBS)(delayed(lambda b: {k: float(v.mean()) for k, v in meta_fit(boot_draw(full, b),
                                                                                             SEED + b).items()})(b)
                                 for b in range(N_BOOT))
    rows = []
    for k in ["S", "T", "X"]:
        c = cates[k]
        lo, hi = pct_ci([x[k] for x in bt])
        se = np.std([x[k] for x in bt], ddof=1)
        rows.append([f"{k}-learner", f"${c.mean():.3f}$", f"$({se:.3f})$", f"$[{lo:.3f},\\ {hi:.3f}]$",
                     f"{c.std():.3f}", f"{np.percentile(c, 5):.3f}", f"{np.percentile(c, 95):.3f}",
                     f"{(c < 0).mean():.2f}"])
        NUM.update({f"meta_{k}_ate": c.mean(), f"meta_{k}_se": se, f"meta_{k}_lo": lo, f"meta_{k}_hi": hi,
                    f"meta_{k}_sd": c.std(), f"meta_{k}_neg": (c < 0).mean()})
    tau_rct = float(NUM.get("tau_rct", ols(full, "exempt_age", [S_VAR] + XV + MISS + WFE).params["local"]))
    rows.insert(0, ["Experimental benchmark $\\hat{\\tau}_{\\text{RCT}}$ (Table 7)", f"${tau_rct:.3f}$", "", "", "", "", "", ""])
    # subgroup panel
    rows += [["\\midrule"], ["\\textit{Mean CATE by subgroup (experimental OLS estimate in the first column)}"]]
    sub_hdr = rows
    sg_rows = []
    for lab, f in SUBGROUPS:
        msk = f(full).to_numpy()
        r = ols(full[msk], "exempt_age", [S_VAR] + XV + MISS + WFE)
        sg_rows.append([f"\\hspace{{1em}}{lab} (N = {msk.sum():,})",
                        f"${r.params['local']:.3f}{stars(r.pvalues['local'])}$", f"$({r.bse['local']:.3f})$",
                        f"{cates['S'][msk].mean():.3f}", f"{cates['T'][msk].mean():.3f}", f"{cates['X'][msk].mean():.3f}",
                        "", ""])
        NUM.update({f"sg_{lab}_ols": r.params["local"], f"sg_{lab}_ols_se": r.bse["local"],
                    f"sg_{lab}_X": cates["X"][msk].mean(), f"sg_{lab}_T": cates["T"][msk].mean(),
                    f"sg_{lab}_S": cates["S"][msk].mean(), f"sg_{lab}_N": int(msk.sum())})
    sg_rows.insert(0, ["", "OLS", "(SE)", "S", "T", "X", "", ""])
    write_table("table8_metalearners",
                ["Learner", "ATE", "(SE)", "95\\% CI", "SD", "P5", "P95", "Share $<0$"], rows + sg_rows,
                "Meta learners: average effect and distribution of CATEs on old-age exemptions",
                "tab:meta",
                f"Full experimental (owner-linked) sample, {len(full):,} properties, {full.a7.nunique()} neighbourhoods. "
                "Outcome: exempt for old age. All learners use the boosted-tree base model of Table A6 and the same "
                "features (owner age, nine covariates, missing indicators, house-type and period dummies); the X-learner "
                "weights its two CATE models by a logit propensity score. ATE = mean CATE; SE and 95\\% percentile CI "
                f"from {N_BOOT} bootstrap draws resampling neighbourhoods with every learner refit. SD, P5, P95: "
                "spread of the property-level CATEs. Bottom panel: OLS of $Y$ on Local with covariates and stratum "
                "fixed effects within the subgroup (SE clustered by neighbourhood), and the mean CATE of each learner in "
                "the subgroup. $^{*}p<0.1$, $^{**}p<0.05$, $^{***}p<0.01$.", colspec="lccccccc", size="\\scriptsize")
    fig, ax = plt.subplots(1, 3, figsize=(9.0, 2.4), sharey=True)
    for a, k in zip(ax, ["S", "T", "X"]):
        a.hist(cates[k], bins=np.linspace(-0.25, 0.35, 49), color=C_GREY)
        a.axvline(cates[k].mean(), color="k", lw=1)
        a.axvline(tau_rct, color="r", ls="--", lw=1)
        a.set_title(f"{k}-learner (SD {cates[k].std():.3f})", fontsize=8.5)
    ax[1].set_xlabel("CATE: change in Pr(old-age exemption)")
    ax[0].set_ylabel("Properties")
    savefig(fig, "fig7_cate_meta")
    pd.DataFrame({**{f"cate_{k}": v for k, v in cates.items()}, "compound1": full.compound1}).to_csv(
        INTER / "cate_metalearners.csv.gz", index=False, compression="gzip")
    print(f"C2 done ({time.time() - T0:.0f}s)")

# =============================================================================
# C3. DML: linear CATE (Local x moderators) and non-linear CATE; cumulative gain (full sample)
# =============================================================================
if run("C3"):
    full = D0
    cl = full.a7.to_numpy()
    OUTS = [("exempt_age", "Old age"), ("exempt_widow", "Widow"), ("exempt", "Any reason")]
    MODS = [("elig_age55", "Owner 55+"), ("female", "Owner female"), ("coethnic_chief", "Co-ethnic with chief"),
            ("family_gov", "Relative works for state")]
    res = {}
    for y, ylab in OUTS:
        nu = crossfit(full, y, Z_S, prop_model=prop_full())
        Yt, Dt = nu["Y"] - nu["m"], nu["D"] - nu["e"]
        th, se = plr(nu, cl)
        Mm = full[[m for m, _ in MODS]].astype(float)
        Mc = Mm - Mm.mean()
        R = pd.DataFrame({"Dt": Dt, **{f"Dt_{m}": Dt * Mc[m].to_numpy() for m, _ in MODS}})
        fit = sm.OLS(Yt, R).fit(cov_type="cluster", cov_kwds={"groups": cl})
        res[y] = (th, se, fit, nu)
        NUM.update({f"dml_{y}_ate": th, f"dml_{y}_se": se})
        for m, _ in MODS:
            NUM.update({f"dml_{y}_x_{m}": fit.params[f"Dt_{m}"], f"dml_{y}_x_{m}_p": fit.pvalues[f"Dt_{m}"]})
    rows = [["Linear DML ATE", *[f"${res[y][0]:.3f}{stars(2 * (1 - __import__('scipy').stats.norm.cdf(abs(res[y][0] / res[y][1]))))}$"
                                 for y, _ in OUTS]],
            ["", *[f"$({res[y][1]:.3f})$" for y, _ in OUTS]],
            ["\\textit{Linear CATE: Local effect at the mean, and change when the moderator switches 0 to 1}"],
            ["\\hspace{1em}Effect at covariate means", *[f"${res[y][2].params['Dt']:.3f}{stars(res[y][2].pvalues['Dt'])}$"
                                                         for y, _ in OUTS]],
            ["", *[f"$({res[y][2].bse['Dt']:.3f})$" for y, _ in OUTS]]]
    for m, lab in MODS:
        rows.append([f"\\hspace{{1em}}$\\times$ {lab}", *[f"${res[y][2].params['Dt_' + m]:.3f}"
                                                         f"{stars(res[y][2].pvalues['Dt_' + m])}$" for y, _ in OUTS]])
        rows.append(["", *[f"$({res[y][2].bse['Dt_' + m]:.3f})$" for y, _ in OUTS]])
    # non-linear DML: out-of-fold CATEs, ATE, and the share of the CATE variance (for the text)
    oof = {}
    for y, _ in OUTS:
        tau = np.zeros(len(full))
        for k, (tr, te) in enumerate(folds(full)):
            mdl = nonparam_dml(full.iloc[tr], y, Z_S, XH, seed=SEED + k, pm=prop_full())
            tau[te] = mdl.effect(full.iloc[te][XH].to_numpy(float)).ravel()
        oof[y] = tau
        NUM.update({f"npdml_{y}_ate": tau.mean(), f"npdml_{y}_sd": tau.std()})
    rows += [["\\midrule"], ["Non-linear DML: mean out-of-fold CATE", *[f"${oof[y].mean():.3f}$" for y, _ in OUTS]],
             ["\\hspace{1em}SD of out-of-fold CATEs", *[f"{oof[y].std():.3f}" for y, _ in OUTS]]]
    # cumulative gain from DR scores: target the top q share by predicted CATE
    gains = {}
    for y, _ in OUTS:
        nu = res[y][3]
        g = (nu["mu1"] - nu["mu0"] + nu["D"] * (nu["Y"] - nu["mu1"]) / nu["e"]
             - (1 - nu["D"]) * (nu["Y"] - nu["mu0"]) / (1 - nu["e"]))
        order = np.argsort(-oof[y])
        q = np.arange(1, len(g) + 1) / len(g)
        cg = np.cumsum(g[order]) / len(g)
        gains[y] = (q, cg, g.mean())
        top = order[: len(g) // 5]
        bot = order[-(len(g) // 5):]
        mt, st = cluster_mean(g[top], cl[top])
        mb, sb_ = cluster_mean(g[bot], cl[bot])
        NUM.update({f"gain_{y}_top20": mt, f"gain_{y}_top20_se": st, f"gain_{y}_bot20": mb, f"gain_{y}_bot20_se": sb_})
        rows_append = None
    rows += [["Top 20\\% by predicted CATE: DR-score mean", *[f"${NUM[f'gain_{y}_top20']:.3f}$" for y, _ in OUTS]],
             ["", *[f"$({NUM[f'gain_{y}_top20_se']:.3f})$" for y, _ in OUTS]],
             ["Bottom 20\\%: DR-score mean", *[f"${NUM[f'gain_{y}_bot20']:.3f}$" for y, _ in OUTS]],
             ["", *[f"$({NUM[f'gain_{y}_bot20_se']:.3f})$" for y, _ in OUTS]]]
    write_table("table9_dml_cate", ["", *[lab for _, lab in OUTS]], rows,
                "Double machine learning: average effects and heterogeneity by outcome", "tab:dml",
                f"Full experimental (owner-linked) sample, {len(full):,} properties. Each column is one outcome (exempt for "
                "old age; as widow; for any reason). Nuisance models: boosted trees "
                "for $E[Y\\mid x]$ and the CV-chosen propensity model of Table A6 for $\\Pr(D=1\\mid x)$, 5-fold cross-fitting by neighbourhood. Linear DML: "
                "residual-on-residual regression; the CATE rows regress $\\tilde Y$ on $\\tilde D$ and $\\tilde D$ times "
                "each centred moderator, so the first row is the effect at the covariate means and each interaction "
                "is the change in the effect when the moderator goes from 0 to 1. Non-linear DML: \\texttt{NonParamDML} "
                "with a boosted-tree final stage on the six effect modifiers, predictions out of fold. Top/bottom 20\\%: "
                "mean doubly robust score among properties ranked by the out-of-fold non-linear CATE. Standard errors "
                "clustered by neighbourhood. $^{*}p<0.1$, $^{**}p<0.05$, $^{***}p<0.01$.", colspec="lccc")
    fig, ax = plt.subplots(1, 2, figsize=(7.6, 2.8))
    for a, (y, lab) in zip(ax, OUTS[:2]):
        q, cg, ate = gains[y]
        a.plot(q, cg, color=C_LOC, lw=1.4, label="Ranked by non-linear DML CATE")
        a.plot([0, 1], [0, ate], color="k", ls="--", lw=0.9, label="Random ranking (ATE $\\times$ q)")
        a.axhline(0, color=C_GREY, lw=0.6)
        a.set_xlabel("Share of properties targeted, q")
        a.set_title(f"({'ab'[OUTS.index((y, lab))]}) {lab.replace('$', '')} exemption", fontsize=8.5)
    ax[0].set_ylabel("Cumulative gain (DR score / N)")
    ax[0].legend(frameon=False, fontsize=7)
    savefig(fig, "fig8_gain")
    pd.DataFrame({f"npdml_{y}": v for y, v in oof.items()}).assign(compound1=full.compound1.values).to_csv(
        INTER / "cate_dml.csv.gz", index=False, compression="gzip")
    print(f"C3 done ({time.time() - T0:.0f}s)")

# =============================================================================
# C4. Causal forest: heterogeneity on three outcomes, group effects from DR scores (full sample)
# =============================================================================
if run("C4"):
    full = D0
    cl = full.a7.to_numpy()
    OUTS = [("exempt_age", "Old age"), ("exempt_widow", "Widow"), ("exempt", "Any")]
    CF, GAM, TAU = {}, {}, {}
    for y, _ in OUTS:
        cf = forest(full, y, XH, Z_S, pm=prop_full())
        g, t_oob = forest_scores(cf, full, XH)
        CF[y], GAM[y], TAU[y] = cf, g, t_oob
        a, s = cluster_mean(g, cl)
        # BLP calibration (Chernozhukov et al.): Gamma on 1 and (tau_oob - mean)
        blp = sm.OLS(g, sm.add_constant(t_oob - t_oob.mean())).fit(cov_type="cluster", cov_kwds={"groups": cl})
        NUM.update({f"cf_{y}_ate": a, f"cf_{y}_se": s, f"cf_{y}_sd": t_oob.std(),
                    f"cf_{y}_blp_slope": blp.params[1], f"cf_{y}_blp_se": blp.bse[1], f"cf_{y}_blp_p": blp.pvalues[1],
                    f"cf_{y}_share_ci_excl0": float((np.abs(cf.effect(full[XH].to_numpy(float)).ravel())
                                                      > 1.96 * np.sqrt(np.maximum(cf.effect_inference(
                                                          full[XH].to_numpy(float)).var.ravel(), 1e-12))).mean())})
        imp = dict(zip(XH, cf.feature_importances_))
        for k, v in imp.items():
            NUM[f"cf_{y}_imp_{k}"] = v
    GROUPS = [("Owner under 55", full[S_VAR] < 55), ("Owner 55 or older", full[S_VAR] >= 55),
              ("Male, under 55", (full.female == 0) & (full[S_VAR] < 55)),
              ("Male, 55 or older", (full.female == 0) & (full[S_VAR] >= 55)),
              ("Female, under 55", (full.female == 1) & (full[S_VAR] < 55)),
              ("Female, 55 or older", (full.female == 1) & (full[S_VAR] >= 55)),
              ("Not co-ethnic with chief", (full.coethnic_chief == 0) & (full.get("m_coethnic_chief", 0) == 0)),
              ("Co-ethnic with chief", (full.coethnic_chief == 1) & (full.get("m_coethnic_chief", 0) == 0))]
    rows = [["All properties", f"{len(full):,}",
             *[f"${NUM[f'cf_{y}_ate']:.3f}{stars(2 * (1 - __import__('scipy').stats.norm.cdf(abs(NUM[f'cf_{y}_ate'] / NUM[f'cf_{y}_se']))))}$"
               for y, _ in OUTS]],
            ["", "", *[f"$({NUM[f'cf_{y}_se']:.3f})$" for y, _ in OUTS]]]
    from scipy import stats
    for lab, msk in GROUPS:
        msk = msk.to_numpy()
        vals, ses = [], []
        for y, _ in OUTS:
            a, s = cluster_mean(GAM[y][msk], cl[msk])
            vals.append(f"${a:.3f}{stars(2 * (1 - stats.norm.cdf(abs(a / s))))}$")
            ses.append(f"$({s:.3f})$")
            NUM.update({f"cfg_{y}_{lab}": a, f"cfg_{y}_{lab}_se": s})
        rows += [[lab, f"{msk.sum():,}", *vals], ["", "", *ses]]
    # differences that matter for the text: 55+ vs under 55; co-ethnic vs not
    for y, _ in OUTS:
        for lab, m1, m0 in [("age", full[S_VAR] >= 55, full[S_VAR] < 55),
                            ("coeth", (full.coethnic_chief == 1) & (full.get("m_coethnic_chief", 0) == 0),
                             (full.coethnic_chief == 0) & (full.get("m_coethnic_chief", 0) == 0))]:
            keep = (m1 | m0).to_numpy()
            r = sm.OLS(GAM[y][keep], sm.add_constant(m1.to_numpy()[keep].astype(float))).fit(
                cov_type="cluster", cov_kwds={"groups": cl[keep]})
            NUM.update({f"cfdiff_{y}_{lab}": r.params[1], f"cfdiff_{y}_{lab}_se": r.bse[1], f"cfdiff_{y}_{lab}_p": r.pvalues[1]})
    rows += [["\\midrule"], ["Calibration (BLP) slope on $\\hat\\tau(x)$", "",
                             *[f"${NUM[f'cf_{y}_blp_slope']:.2f}{stars(NUM[f'cf_{y}_blp_p'])}$" for y, _ in OUTS]],
             ["", "", *[f"$({NUM[f'cf_{y}_blp_se']:.2f})$" for y, _ in OUTS]],
             ["Difference, 55+ minus under 55", "", *[f"${NUM[f'cfdiff_{y}_age']:.3f}{stars(NUM[f'cfdiff_{y}_age_p'])}$"
                                                      for y, _ in OUTS]],
             ["", "", *[f"$({NUM[f'cfdiff_{y}_age_se']:.3f})$" for y, _ in OUTS]],
             ["Difference, co-ethnic minus not", "", *[f"${NUM[f'cfdiff_{y}_coeth']:.3f}{stars(NUM[f'cfdiff_{y}_coeth_p'])}$"
                                                       for y, _ in OUTS]],
             ["", "", *[f"$({NUM[f'cfdiff_{y}_coeth_se']:.3f})$" for y, _ in OUTS]],
             ["Variable importance: owner age / female / co-ethnic", "",
              *[f"{NUM[f'cf_{y}_imp_owner_age']:.2f} / {NUM[f'cf_{y}_imp_female']:.2f} / "
                f"{NUM[f'cf_{y}_imp_coethnic_chief']:.2f}" for y, _ in OUTS]]]
    write_table("table10_forest_groups", ["Group", "N", *[f"{lab} exemption" for _, lab in OUTS]], rows,
                "Causal forest: who is affected by chief collection, by stated reason", "tab:forest",
                f"Full experimental (owner-linked) sample, {len(full):,} properties, {full.a7.nunique()} neighbourhoods. "
                f"One \\texttt{{CausalForestDML}} per outcome ({N_TREES:,} honest trees, subsample 45\\%, minimum leaf 50, "
                "seed 1465) with effect modifiers owner age, female, co-ethnic with chief, Luluwa, relative and own state "
                "job; the other covariates, missing indicators and house-type and period dummies enter only the nuisance "
                "models (boosted trees and logit, 5-fold cross-fitting by neighbourhood). Group effects are means of the "
                "doubly robust scores $\\Gamma_i$ built with out-of-bag forest predictions, with standard errors "
                "clustered by neighbourhood. Calibration: slope of $\\Gamma_i$ on the demeaned out-of-bag $\\hat\\tau(x_i)$; "
                "a slope near 1 that is significant indicates real heterogeneity. Importance: share of splits, weighted by "
                "depth. $^{*}p<0.1$, $^{**}p<0.05$, $^{***}p<0.01$.", colspec="lrccc")
    # Figure 10: CATE histogram (old age) + effect along age by sex (old age, widow), pointwise 95% CI
    fig, ax = plt.subplots(1, 3, figsize=(9.4, 2.7))
    ax[0].hist(TAU["exempt_age"], bins=40, color=C_GREY)
    ax[0].axvline(NUM["cf_exempt_age_ate"], color="k", lw=1)
    ax[0].set_xlabel(r"$\hat\tau(x)$, old-age exemption")
    ax[0].set_ylabel("Properties")
    ax[0].set_title("(a) Distribution of CATEs (out-of-bag)", fontsize=8.5)
    ages = np.arange(25, 86)
    base = full[XH].median().to_dict()
    base.update({"coethnic_chief": 1.0, "luluwa": 1.0, "family_gov": 0.0, "work_gov": 0.0})
    for a, (y, lab) in zip(ax[1:], OUTS[:2]):
        for fem, col, ll in [(0, C_CEN, "Male owner"), (1, C_LOC, "Female owner")]:
            G = pd.DataFrame({k: np.full(len(ages), v) for k, v in base.items()})[XH]
            G[S_VAR], G["female"] = ages, fem
            inf = CF[y].effect_inference(G.to_numpy(float))
            lo, hi = inf.conf_int(alpha=0.05)
            a.plot(ages, inf.point_estimate.ravel(), color=col, lw=1.4, label=ll)
            a.fill_between(ages, lo.ravel(), hi.ravel(), color=col, alpha=0.15)
        a.axhline(0, color=C_GREY, lw=0.6)
        a.axvline(55, ls=":", color="k", lw=0.8)
        a.set_xlabel("Owner age")
        a.set_title(f"({'bc'[OUTS.index((y, lab))]}) {lab} exemption: " + r"$\hat\tau$ by age and sex", fontsize=8.5)
    ax[1].legend(frameon=False, fontsize=7)
    ax[1].set_ylabel("Effect of Local (share)")
    savefig(fig, "fig9_forest")
    pd.DataFrame({**{f"gamma_{y}": v for y, v in GAM.items()}, **{f"tau_{y}": v for y, v in TAU.items()},
                  "compound1": full.compound1.values}).to_csv(INTER / "cate_forest.csv.gz", index=False, compression="gzip")
    print(f"C4 done ({time.time() - T0:.0f}s)")

# =============================================================================
# Save numbers quoted in the text
# =============================================================================
pd.DataFrame({"key": list(NUM), "value": list(NUM.values()),
              "updated": time.strftime("%Y-%m-%d %H:%M:%S")}).to_csv(NUMS_FILE, index=False)
print(f"numbers -> {NUMS_FILE} ({time.time() - T0:.0f}s total)")
