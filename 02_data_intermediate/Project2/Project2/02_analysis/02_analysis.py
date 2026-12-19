"""
02_analysis.py
==============
Final Project (Project Two), ECO1465 - "Do Local Chiefs Grant More Discretionary Tax Exemptions?" - OLS, design and prediction-model part

Builds every table and figure of the paper from data_intermediate/final_property.csv.gz
(made by 01_preanalysis.py). Section numbers follow the order of the paper.

    Section                                   Output (03_output/tables, 03_output/figures) = paper numbering
    -----------------------------------------------------------------------------------------
    S1  Data sources and variable timing      Table 1   table1_data_sources
    S1  Summary statistics                    Table 2   table2_sumstats (Panel C: owners <55 vs 55+)
    S2  Owner age and exemptions; age checks  Figure 1  fig1_exempt_by_age;  Table A1 tableA1_age_checks
    S3  Balance and attrition                 Table 3   table3_balance;      Figure A2 figA2_balance
    S4  SUTVA: neighbourhood network          Table A4  tableA4_spillover;   Figure A3 figA3_network
    S5  DAG drafts (Graphviz, optional)       draft_dag1-3 (the paper draws Figure 2 in TikZ: 03_output/paper/dags.tex)
    S6  Replication of the paper              Table A2  tableA2_replication
    S7  Main causal estimates (OLS, eq. 1)    Table 4   table4_ate
    S8  Effect by owner age band              Figure 3  fig3_effect_by_age
    S9  Heterogeneity (OLS interactions)      Table A5  tableA5_heterogeneity
    S10 Ridge, Lasso, post-double-selection   Table 5   table5_regularization; Figure A4 figA4a_ridge, figA4b_lasso
    S11 Robustness + randomization inference  Table A3  tableA3_robustness;  Figure A1 figA1_ri
    S12 Tree, bagging, random forest, boosting Figure 4 fig4_tree; Table 6 table6_ml_errors;
                                              Figure 5 fig5_rf_importance; Figure A5 figA5_pdp
    Tables 7-10, A6-A8 and Figures 6-9 come from 02_causal_ml.py.
    -----------------------------------------------------------------------------------------
Section-specific variables (age bins, interaction terms, standardized features) are created
inside the section that uses them.

Revision (Dec 2026, after Project One feedback): new Table 1 lists each data source, who produced it and when each
variable is observed (2A, 2B), so every later table number moves up by one; Table 2 reports mean [SD] by arm and a
split at age 55 (2C, 2E);
Figure 1 adds the owner-age histogram and Table A1 the age-reporting checks (2C, 2D); DAG 3 no longer draws the
stated reason as a cause of the outcome (3M); Table 7 adds the Local effect at M = 1 (3E); Table 8 adds an OLS
column in percentage points per +1 SD of each covariate (3E); S6/S7 store the revenue numbers used in the
conclusion (4A); key_numbers.csv is rewritten from scratch on a full run and carries a timestamp.

Run:  python 02_analysis/02_analysis.py            (all sections)
      python 02_analysis/02_analysis.py S7 S9      (only some sections)
Seed: 1465 for every random step (train/test split, CV folds, forests, boosting, permutations).
"""
from __future__ import annotations

import subprocess
import sys
import warnings
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import networkx as nx
import numpy as np
import pandas as pd
import statsmodels.api as sm
import statsmodels.formula.api as smf
from sklearn.ensemble import GradientBoostingRegressor, RandomForestRegressor
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LassoCV, Lasso, Ridge, LinearRegression
from sklearn.model_selection import GroupKFold, GroupShuffleSplit
from sklearn.metrics import mean_squared_error
from sklearn.tree import DecisionTreeRegressor, plot_tree

warnings.filterwarnings("ignore")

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
rng = np.random.default_rng(SEED)
C_CEN, C_LOC, C_GREY = "#4C72B0", "#DD8452", "#9a9a9a"
plt.rcParams.update({"font.family": "serif", "font.size": 9, "axes.spines.top": False,
                     "axes.spines.right": False, "figure.dpi": 150, "savefig.bbox": "tight"})
FE = ["stratum", "house_band", "time_fe"]
CONTROLS = ["owner_age", "female", "luluwa", "work_gov", "family_gov", "employed", "walls_good",
            "coethnic_chief", "log_pred_value", "dist_city_center"]
LABEL = {"local": "Local", "owner_age": "Owner age", "female": "Owner female", "luluwa": "Owner Luluwa",
         "work_gov": "Owner works for state", "family_gov": "Relative works for state",
         "employed": "Owner employed", "walls_good": "Good walls", "coethnic_chief": "Co-ethnic with chief",
         "log_pred_value": "Log predicted value", "dist_city_center": "Distance to centre (km)",
         "chief_luluwa": "Chief Luluwa", "chief_age": "Chief age", "years_avenue": "Years on avenue",
         "log_transport_cost": "Log transport cost", "assigned_rate": "Assigned tax rate",
         "elig_age55": "Owner 55+", "tmt_2016": "2016 campaign arm"}
# owner traits: Table 3 (Panel A) uses all of them, Table 2 (Panel B) the five the text discusses
OWNER_VARS = [("owner_age", "Owner age (years)"), ("elig_age55", "Owner 55 or older"), ("female", "Owner female"),
              ("luluwa", "Owner Luluwa"), ("coethnic_chief", "Co-ethnic with neighbourhood chief"),
              ("work_gov", "Owner works for the state"), ("family_gov", "Relative works for the state"),
              ("employed", "Owner employed"), ("years_avenue", "Years on the avenue"),
              ("walls_good", "Good walls (brick/cement/good mud brick)"),
              ("log_pred_value", "Log predicted property value"), ("dist_city_center", "Distance to city centre (km)")]
USD = 1500.0   # Congolese francs per US dollar in 2018 (Balan et al. 2022, fn. 27)

ONLY = [a for a in sys.argv[1:] if a.startswith("S")]


def run(sec: str) -> bool:
    return not ONLY or sec in ONLY


# ---------------------------------------------------------------- data
F = pd.read_csv(INTER / "final_property.csv.gz", low_memory=False)
NB = pd.read_csv(INTER / "final_neighbourhood.csv")
REG = F[F.s_registered == 1].copy()          # 14,381 registered properties, 221 neighbourhoods
OWN = F[F.s_owner == 1].copy()               # owner-linked sample (age and sex observed)


# ---------------------------------------------------------------- helpers
def add_missing_dummies(df: pd.DataFrame, cols: list[str]) -> tuple[pd.DataFrame, list[str]]:
    """Fill missing controls with the sample mean and add a missing indicator (as in the paper)."""
    df = df.copy()
    out = []
    for c in cols:
        if df[c].isna().any():
            df[f"m_{c}"] = df[c].isna().astype(float)
            df[c] = df[c].fillna(df[c].mean())
            out.append(f"m_{c}")
    return df, cols + out


def ols(df: pd.DataFrame, y: str, rhs: list[str], fe=FE, cluster="a7", keep=("local",)):
    """OLS with fixed effects as dummies and SEs clustered by neighbourhood."""
    use = df.dropna(subset=[y] + [c for c in rhs if c in df] + list(fe)).copy()
    f = f"{y} ~ " + " + ".join(rhs + [f"C({c})" for c in fe]) if (rhs or fe) else f"{y} ~ 1"
    m = smf.ols(f, use).fit(cov_type="cluster", cov_kwds={"groups": use[cluster]})
    cmean = use.loc[use.local == 0, y].mean() if "local" in use else np.nan
    return {"m": m, "b": m.params, "se": m.bse, "p": m.pvalues, "N": int(m.nobs),
            "J": use[cluster].nunique(), "r2": m.rsquared, "cmean": cmean, "data": use}


def stars(p: float) -> str:
    return "^{***}" if p < 0.01 else "^{**}" if p < 0.05 else "^{*}" if p < 0.1 else ""


def fmt_b(b, p, d=3):
    return f"${b:.{d}f}{stars(p)}$"


def fmt_se(se, d=3):
    return f"$({se:.{d}f})$"


def write_table(name: str, header: list[str], rows: list[list[str]], caption: str, label: str,
                notes: str, colspec: str | None = None, groups: list[tuple[str, int]] | None = None,
                size: str = "\\footnotesize", csv_rows: list[list] | None = None, landscape=False):
    """Journal-style booktabs table -> .tex (full table environment), .csv and .xlsx."""
    ncol = len(header)
    colspec = colspec or ("l" + "c" * (ncol - 1))
    lines = [f"\\begin{{table}}[!htbp]\\centering{size}", f"\\caption{{{caption}}}\\label{{{label}}}",
             "\\begin{threeparttable}", f"\\begin{{tabular}}{{{colspec}}}", "\\toprule"]
    if groups:
        g, cm, start = [], [], 1
        for txt, span in groups:
            g.append(f"\\multicolumn{{{span}}}{{c}}{{{txt}}}" if txt else " & " * (span - 1))
            if txt:
                cm.append(f"\\cmidrule(lr){{{start}-{start + span - 1}}}")
            start += span
        lines.append(" & ".join(g) + " \\\\")
        lines.append(" ".join(cm))
    lines.append(" & ".join(header) + " \\\\")
    lines.append("\\midrule")
    for r in rows:
        if r == ["\\midrule"]:
            lines.append("\\midrule")
        elif len(r) == 1:
            lines.append(f"\\multicolumn{{{ncol}}}{{l}}{{{r[0]}}} \\\\")
        else:
            lines.append(" & ".join(r) + " \\\\")
    lines += ["\\bottomrule", "\\end{tabular}", "\\begin{tablenotes}[flushleft]\\scriptsize",
              f"\\item \\textit{{Notes:}} {notes}", "\\end{tablenotes}", "\\end{threeparttable}", "\\end{table}"]
    (TAB / f"{name}.tex").write_text("\n".join(lines))

    def clean(x):
        # layout commands first, then the closing braces they leave behind
        return (str(x).replace("\\hspace{1em}", "  ").replace("\\hspace{2em}", "    ").replace("$", "")
                .replace("^{***}", "***").replace("^{**}", "**").replace("^{*}", "*")
                .replace("\\textit{", "").replace("\\textbf{", "").replace("\\texttt{", "").replace("}", "")
                .replace("{", "").replace("\\,", "").replace("\\times", "x").replace("\\geq", ">=")
                .replace("\\pm", "+/-").replace("\\%", "%").replace("\\ ", " ").replace("--", "-"))
    body = csv_rows if csv_rows is not None else [[clean(c) for c in r] for r in rows if r != ["\\midrule"]]
    width = max(len(r) for r in body + [header])
    body = [r + [""] * (width - len(r)) for r in body]
    df = pd.DataFrame(body, columns=[clean(h) for h in header] + [""] * (width - ncol))
    df.to_csv(TAB / f"{name}.csv", index=False)
    df.to_excel(TAB / f"{name}.xlsx", index=False)


def savefig(fig, name: str):
    fig.savefig(FIG / f"{name}.pdf")
    fig.savefig(FIG / f"{name}.png", dpi=200)
    plt.close(fig)


def nfmt(x):
    return f"{int(x):,}"


RESULTS: dict = {}   # numbers quoted in the text, saved to 03_output/tables/key_numbers.csv


# =============================================================================
# S1. Table 1 - Data sources and timing; Table 2 - Summary statistics
# =============================================================================
if run("S1"):
    # ---- Table 1: who produced each data source, when, and when each variable is observed (2A, 2B) ----
    def day(x):
        return (pd.Timestamp("1960-01-01") + pd.to_timedelta(float(x), "D")).strftime("%b %Y")
    lagm = (OWN.today_midline - OWN.today_alt).median()
    t1 = [["\\textit{Panel A. Data sources}"],
          ["Randomization", "Research team; neighbourhoods assigned within strata (best of 100 draws)",
           "Before the 2018 campaign", f"{F.a7.nunique()} nbhds"],
          ["Chief survey", "Research enumerators interview each neighbourhood chief; used for randomization",
           "Dec 2017--May 2018", f"{NB.a7.nunique()} chiefs"],
          ["Household baseline", "Research enumerators; owners and renters",
           "Jul--Dec 2017", "used in Table A1"],
          ["Property register", "The collector (state agent or chief) on a tablet at the door; records exemption "
           "and its reason when assessing the liability", f"{day(REG.today_alt.min())}--{day(REG.today_alt.max())}",
           f"{nfmt(len(F))} props."],
          ["Tax receipts", "Collector's handheld printer issues an official receipt on payment; totals matched "
           "to the government account at the end of the campaign", "Jun 2018--Jan 2019", f"{nfmt(F.taxes_paid.sum())} paid"],
          ["Midline survey", "Independent research enumerators, not the collector; owner's age, sex, tribe, job, "
           "and the enumerator's own exemption call", f"{day(OWN.today_midline.quantile(.05))}--"
                                                      f"{day(OWN.today_midline.quantile(.95))}$^{{a}}$",
           f"{nfmt(F.s_midline.sum())} props."],
          ["\\midrule"], ["\\textit{Panel B. Variables}"],
          ["$D$: Local", "1 if the neighbourhood was assigned to chief collection (tmt = 2), 0 if to state agents "
           "(tmt = 1)", "Randomization", "Before campaign"],
          ["$Y$: exempt", "1 if the collector registered the property as exempt", "Register", "Registration visit"],
          ["$Y$: exempt by reason", "1 if exempt and the stated reason is old age / widow / other",
           "Register", "Registration visit"],
          ["$Y$: old age, $<55$", "1 if exempt for old age and owner age $<$ 55 (cut-offs 50, 60, 65 in robustness)",
           "Register $\\times$ midline", "Both"],
          ["$Y$: no basis", "1 if exempt, owner a man under 55, and reason not pension or disability",
           "Register $\\times$ midline", "Both"],
          ["Owner age", f"Self- or household-reported age; {100 * OWN.age_guessed.mean():.0f}\\% give a five-year band, "
           "coded at its mid-point", "Midline", f"After registration$^{{a}}$"],
          ["Owner sex, tribe, job", "Female; Luluwa; works for the state; relative works for the state; employed",
           "Midline", "After registration$^{a}$"],
          ["Co-ethnic", "1 if the owner's tribe equals the chief's tribe", "Midline + chief survey",
           "Chief: before rand."],
          ["House band, wealth", "Wall quality; log predicted property value; distance to the centre",
           "Register; authors' ML values", "Registration"]]
    write_table("table1_data_sources", ["Source / variable", "Produced by / definition", "When", "N or source"],
                t1, "Data sources and when each variable is observed", "tab:sources",
                f"$^{{a}}$Owner-linked sample: the 5th--95th percentile of midline interview dates. Every owner was "
                f"interviewed after the registration visit at which the exemption was recorded (median "
                f"{lagm:.0f} days later), so owner traits are measured after treatment and are pre-determined only "
                f"to the extent that age, sex and tribe cannot respond to it. Collectors were paid 30\\% of the "
                f"revenue they deposited (Bal\\'an et al.\\ 2022), so each exemption also cost the collector the "
                f"expected commission on that property.", colspec="p{2.5cm}p{6.4cm}p{2.9cm}p{2.3cm}",
                size="\\scriptsize")
    RESULTS.update({"reg_first": day(REG.today_alt.min()), "reg_last": day(REG.today_alt.max())})

    def srow(df, v, lab):
        """Two rows per variable: N, Central mean, Local mean, normalized difference; then [SD] by arm below."""
        c = df.loc[df.local == 0, v].dropna()
        l = df.loc[df.local == 1, v].dropna()
        sd_pool = np.sqrt((c.var() + l.var()) / 2)
        nd = (l.mean() - c.mean()) / sd_pool if sd_pool > 0 else np.nan
        return [[lab, nfmt(len(c) + len(l)), f"{c.mean():.3f}", f"{l.mean():.3f}",
                 "--" if np.isnan(nd) else f"{nd:.2f}"],
                ["", "", f"[{c.std():.3f}]", f"[{l.std():.3f}]", ""]]

    rows = [["\\textit{Panel A. Registered properties (collector records)}"]]
    for v, lab in [("exempt", "Exempted by collector"),
                   ("exempt_age", "\\hspace{1em}Reason: old age"), ("exempt_widow", "\\hspace{1em}Reason: widow"),
                   ("exempt_other_all", "\\hspace{1em}Reason: other"), ("enum_disagrees", "Enumerator disagrees with collector")]:
        rows += srow(REG, v, lab)
    rows += srow(F[F.s_midline == 1], "bribe_midline", "Paid a bribe (midline)")
    rows += [["\\midrule"], ["\\textit{Panel B. Owner-linked sample (owner age and sex observed)}"]]
    for v, lab in ([("exempt", "Exempted by collector"), ("exempt_age", "\\hspace{1em}Reason: old age"),
                    ("just_age", "\\hspace{2em}owner 55 or older"),
                    ("disc_age", "\\hspace{2em}owner under 55 (discretionary)"),
                    ("exempt_widow", "\\hspace{1em}Reason: widow"),
                    ("disc_widow", "\\hspace{2em}owner male (discretionary)"),
                    ("exempt_no_basis", "Exempt, man under 55, no pension/disability"),
                    ("age_guessed", "Age reported as a five-year band")]
                   + [(v, lab) for v, lab in OWNER_VARS
                      if v in ("owner_age", "elig_age55", "female", "luluwa", "coethnic_chief")]):
        rows += srow(OWN, v, lab)
    rows += [["\\midrule"], ["\\textit{Panel C. Owner-linked sample split at the legal age of 55}"]]
    for sub, ttl in [(OWN[OWN.owner_age < 55], "Owners under 55"), (OWN[OWN.owner_age >= 55], "Owners 55 or older")]:
        rows.append([f"\\textit{{{ttl}}} (N = {nfmt(len(sub))})"])
        for v, lab in [("exempt", "\\hspace{1em}Exempted by collector"), ("exempt_age", "\\hspace{1em}Reason: old age"),
                       ("exempt_widow", "\\hspace{1em}Reason: widow")]:
            rows += srow(sub, v, lab)
    write_table("table2_sumstats", ["Variable", "N", "Central", "Local", "Std.\\ diff."], rows,
                "Summary statistics by arm: mean and [standard deviation]", "tab:sumstats",
                f"Each variable has two rows: the mean in Central and Local neighbourhoods and, below it in brackets, the "
                f"standard deviation in that arm. Std.\\ diff.\\ is the normalized difference (Local $-$ Central) divided "
                f"by the square root of the average of the two variances; values above 0.1 in absolute value are usually "
                f"read as imbalanced. Panel A uses the {nfmt(len(REG))} properties in the {REG.a7.nunique()} Central and "
                f"Local neighbourhoods for which the collector recorded an exemption decision; the bribe row uses all "
                f"properties matched to the midline survey. Panel B uses the {nfmt(len(OWN))} registered properties whose "
                f"owner's age and sex are reported in the midline survey ({OWN.a7.nunique()} neighbourhoods); the other owner "
                f"traits are in Table 3. N falls below {nfmt(len(OWN))} for tribe (and so co-ethnicity) because that "
                f"midline question was skipped or answered ``don't know''; these values are left missing here. Discretionary exemptions "
                f"are those whose stated reason contradicts the owner's recorded traits. Panel C repeats the exemption "
                f"rows for owners below and above the legal age of 55. Raw means, no fixed effects.",
                colspec="lrccc", size="\\scriptsize")
    young, old = OWN[OWN.owner_age < 55], OWN[OWN.owner_age >= 55]
    RESULTS.update({"N_reg": len(REG), "J_reg": REG.a7.nunique(), "N_own": len(OWN), "J_own": OWN.a7.nunique(),
                    "N_all": len(F), "exempt_mean": REG.exempt.mean(), "age_share_exempt": REG.exempt_age.mean(),
                    "widow_share": REG.exempt_widow.mean(), "guess_share": OWN.age_guessed.mean(),
                    "N_young": len(young), "N_old": len(old),
                    "ndiff_female": (OWN.loc[OWN.local == 1, "female"].mean() - OWN.loc[OWN.local == 0, "female"].mean())
                    / np.sqrt((OWN.loc[OWN.local == 0, "female"].var() + OWN.loc[OWN.local == 1, "female"].var()) / 2),
                    "ndiff_coethnic": (OWN.loc[OWN.local == 1, "coethnic_chief"].mean() - OWN.loc[OWN.local == 0, "coethnic_chief"].mean())
                    / np.sqrt((OWN.loc[OWN.local == 0, "coethnic_chief"].var() + OWN.loc[OWN.local == 1, "coethnic_chief"].var()) / 2)})
    for nm, sub in [("young", young), ("old", old)]:
        for v in ["exempt", "exempt_age", "exempt_widow"]:
            RESULTS[f"p1c_{nm}_{v}_C"] = sub.loc[sub.local == 0, v].mean()
            RESULTS[f"p1c_{nm}_{v}_L"] = sub.loc[sub.local == 1, v].mean()
    print("S1 done")

# =============================================================================
# S2. Figure 1 - Exemption by owner age and arm
# =============================================================================
if run("S2"):
    df = OWN.copy()
    bins = [18, 30, 40, 45, 50, 55, 60, 65, 70, 80, 106]
    df["age_bin"] = pd.cut(df.owner_age, bins, right=False)
    mids = [24, 35, 42.5, 47.5, 52.5, 57.5, 62.5, 67.5, 75, 85]     # plotting position of each age bin
    fig, axes = plt.subplots(2, 2, figsize=(7.6, 5.4))
    axes = axes.ravel()
    # (a) how many owners are at each age: exact ages only (banded ages sit on band mid-points)
    ex = df[df.age_guessed == 0]
    for arm, col, lab in [(0, C_CEN, "Central"), (1, C_LOC, "Local")]:
        axes[0].hist(ex.loc[ex.local == arm, "owner_age"], bins=np.arange(18, 101, 1), density=True,
                     histtype="step", color=col, lw=1.1, label=lab)
    axes[0].axvline(55, ls="--", color="k", lw=0.8)
    axes[0].set_title("(a) Distribution of owner age (exact ages)", fontsize=9)
    axes[0].set_ylabel("Density")
    axes[0].set_xlabel("Owner age (years)")
    axes[0].legend(frameon=False, loc="upper left", fontsize=7)
    nmin = 10 ** 9
    for ax, (y, t) in zip(axes[1:], [("exempt", "(b) Any exemption"), ("exempt_age", "(c) Exempt for old age"),
                                     ("exempt_widow", "(d) Exempt as widow")]):
        for arm, col, lab, off in [(0, C_CEN, "Central", -0.6), (1, C_LOC, "Local", 0.6)]:
            g = df[df.local == arm].groupby("age_bin", observed=False)[y]
            m, s, n = g.mean(), g.std(), g.size()
            nmin = min(nmin, int(n.min()))
            ci = 1.96 * s / np.sqrt(n)
            ax.errorbar(np.array(mids) + off, m.values, yerr=ci.values, fmt="o-", ms=3, lw=1.2, capsize=2,
                        color=col, label=lab)
        ax.axvline(55, ls="--", color="k", lw=0.8)
        ax.set_title(t, fontsize=9)
        ax.set_xlabel("Owner age (years)")
        ax.set_ylim(0, None)
    axes[1].set_ylabel("Share of properties")
    axes[3].set_ylabel("Share of properties")
    axes[2].text(55.8, axes[2].get_ylim()[1] * 0.92, "legal age 55", fontsize=7)
    fig.tight_layout()
    savefig(fig, "fig1_exempt_by_age")
    bin_n = df.groupby(["local", "age_bin"], observed=False).size()
    RESULTS.update({"fig1_nmin": nmin, "fig1_n_80p": int(bin_n.xs(pd.Interval(80, 106, closed="left"), level=1).min()),
                    "N_exact_ages": int(len(ex))})

    # ---- Table A1: is owner age misreported or selected around 55? ------------------------------------
    # (i) heaping: count at age k relative to the mean count at k-2, k-1, k+1, k+2 (exact ages only)
    def heap(a, k):
        vc = a.round().value_counts()
        nb = np.mean([vc.get(j, 0) for j in (k - 2, k - 1, k + 1, k + 2)])
        return vc.get(k, 0) / nb if nb > 0 else np.nan
    arows = [["\\textit{Panel A. Age heaping (exact ages): count at age $k$ / mean count at $k\\pm1$, $k\\pm2$}"]]
    for k in [45, 50, 55, 60, 65]:
        hs = [heap(ex.owner_age, k)] + [heap(ex.loc[ex.local == a_, "owner_age"], k) for a_ in (0, 1)]
        arows.append([f"\\hspace{{1em}}Age {k}"] + [f"{h:.2f}" for h in hs] + [""])
        RESULTS[f"heap_{k}"] = hs[0]
    # (ii) bunching just above 55 among exact ages 52-57: share at 55-57, regressed on Local with stratum FE
    win = ex[(ex.owner_age >= 52) & (ex.owner_age < 58)].copy()
    win["above55"] = (win.owner_age >= 55).astype(float)
    rb = ols(win, "above55", ["local"], fe=["stratum"])
    arows += [["\\midrule"], ["\\textit{Panel B. Bunching just above 55 (exact ages 52--57)}"],
              ["\\hspace{1em}Share aged 55--57", f"{win.above55.mean():.3f}",
               f"{win.loc[win.local == 0, 'above55'].mean():.3f}", f"{win.loc[win.local == 1, 'above55'].mean():.3f}",
               fmt_b(rb['b']['local'], rb['p']['local']) + " " + fmt_se(rb['se']['local'])]]
    for a_ in (0, 1):
        a = ex.loc[ex.local == a_, "owner_age"]
        RESULTS[f"bunch_{a_}"] = ((a >= 55) & (a < 58)).mean() / ((a >= 52) & (a < 55)).mean()
    RESULTS.update({"bunch_diff_b": rb["b"]["local"], "bunch_diff_p": rb["p"]["local"], "bunch_N": rb["N"]})
    # banded answers: how many fall in the 50-54 band vs the 55-59 band (a band answer cannot be "just 55")
    bd = df[df.age_guessed == 1]
    b50, b55 = (bd.owner_age == 52.5), (bd.owner_age == 57.5)
    arows.append(["\\hspace{1em}Band answers: 55--59 band / 50--54 band", f"{b55.sum() / b50.sum():.2f}",
                  f"{b55[bd.local == 0].sum() / b50[bd.local == 0].sum():.2f}",
                  f"{b55[bd.local == 1].sum() / b50[bd.local == 1].sum():.2f}", ""])
    RESULTS["band_ratio"] = b55.sum() / b50.sum()
    # (iii) pre-treatment age: 2017 household baseline (owners vs renters, and owners linked to our sample)
    B = pd.read_csv(ROOT / "0_RawData/0.1Baseline/baseline_noPII.csv", low_memory=False,
                    usecols=["compound_code", "status", "age"])
    B = B[B.age.between(18, 105)]
    own_bl, rent_bl = B.loc[B.status == 1, "age"], B.loc[B.status.isin([2, 3]), "age"]
    arows += [["\\midrule"], ["\\textit{Panel C. 2017 household baseline (before randomization)}"],
              ["\\hspace{1em}Mean age, property owners", f"{own_bl.mean():.1f}", "", "", ""],
              ["\\hspace{1em}Mean age, renters and their family", f"{rent_bl.mean():.1f}", "", "", ""],
              ["\\hspace{1em}Share of owners aged 55 or older", f"{(own_bl >= 55).mean():.3f}", "", "", ""]]
    Bl = (B[(B.status == 1) & B.compound_code.notna() & (B.compound_code != 999999)]
          .drop_duplicates("compound_code").rename(columns={"compound_code": "compound1", "age": "age_bl"}))
    lk = OWN.merge(Bl[["compound1", "age_bl"]], on="compound1", how="inner")
    lk["gap"] = lk.owner_age - lk.age_bl
    lk["cross_up"] = ((lk.age_bl < 55) & (lk.owner_age >= 55)).astype(float)
    rg, rc = ols(lk, "gap", ["local"], fe=["stratum"]), ols(lk, "cross_up", ["local"], fe=["stratum"])
    arows += [[f"\\hspace{{1em}}Linked owners (N = {len(lk)}): midline $-$ baseline age (years)", f"{lk.gap.mean():.2f}",
               f"{lk.loc[lk.local == 0, 'gap'].mean():.2f}", f"{lk.loc[lk.local == 1, 'gap'].mean():.2f}",
               fmt_b(rg['b']['local'], rg['p']['local'], 2) + " " + fmt_se(rg['se']['local'], 2)],
              ["\\hspace{1em}Linked owners: under 55 at baseline, 55+ at midline", f"{lk.cross_up.mean():.3f}",
               f"{lk.loc[lk.local == 0, 'cross_up'].mean():.3f}", f"{lk.loc[lk.local == 1, 'cross_up'].mean():.3f}",
               fmt_b(rc['b']['local'], rc['p']['local']) + " " + fmt_se(rc['se']['local'])]]
    # (iv) timing: days from the registration visit (exemption recorded) to the midline interview (age recorded)
    lag = (OWN.today_midline - OWN.today_alt)
    arows += [["\\midrule"], ["\\textit{Panel D. Timing}"],
              ["\\hspace{1em}Days from registration to midline interview (median)", f"{lag.median():.0f}",
               f"{lag[OWN.local == 0].median():.0f}", f"{lag[OWN.local == 1].median():.0f}", ""],
              ["\\hspace{1em}Share interviewed after the registration visit", f"{(lag > 0).mean():.3f}", "", "", ""]]
    write_table("tableA1_age_checks", ["", "All", "Central", "Local", "Local $-$ Central"], arows,
                "Is owner age misreported or selected around the legal age of 55?", "tab:agecheck",
                "Owner-linked sample unless stated. Panel A: a value of 1 means no heaping at age $k$; values near 2 are "
                "usual at multiples of five. Panel B: the regression of an indicator for age 55--57 on Local, within "
                "exact ages 52--57, with stratum fixed effects and SEs clustered by neighbourhood; a positive coefficient "
                "would mean that owners in Local neighbourhoods report ages just above the cut-off more often. Band "
                "answers are coded at mid-points 52.5 and 57.5. Panel C uses the 2017 household baseline "
                "(\\texttt{baseline\\_noPII}, status = owner or renter), collected before randomization; linked owners "
                "are baseline owners whose compound code matches a property in the owner-linked sample. Panel D uses the "
                "dates of the registration visit and the midline interview. "
                "$^{*}p<0.1$, $^{**}p<0.05$, $^{***}p<0.01$.", colspec="lcccc", size="\\scriptsize")
    RESULTS.update({"bl_owner_age": own_bl.mean(), "bl_renter_age": rent_bl.mean(), "bl_owner_55": (own_bl >= 55).mean(),
                    "link_N": len(lk), "link_gap": lk.gap.mean(), "link_gap_b": rg["b"]["local"], "link_gap_p": rg["p"]["local"],
                    "link_cross": lk.cross_up.mean(), "link_cross_b": rc["b"]["local"], "link_cross_p": rc["p"]["local"],
                    "lag_median": lag.median(), "lag_share_after": (lag > 0).mean()})
    # numbers for the text
    young = df[df.owner_age < 55]
    RESULTS.update({"oldage_u55_C": young.loc[young.local == 0, "exempt_age"].mean(),
                    "oldage_u55_L": young.loc[young.local == 1, "exempt_age"].mean(),
                    "widow_u55_C": young.loc[young.local == 0, "exempt_widow"].mean(),
                    "widow_u55_L": young.loc[young.local == 1, "exempt_widow"].mean(),
                    "any_u55_C": young.loc[young.local == 0, "exempt"].mean(),
                    "any_u55_L": young.loc[young.local == 1, "exempt"].mean()})
    print("S2 done")

# =============================================================================
# S3. Table 3 / Figure 3 - Balance and attrition
# =============================================================================
if run("S3"):
    rows, plot = [], []
    MID = F[(F.s_midline == 1)].copy()          # every property matched to the midline survey
    owner_vars = OWNER_VARS                     # same list as Table 2, Panel B

    def bal_cells(df, v, fe=("stratum",), cluster="a7"):
        r = ols(df, v, ["local"], fe=list(fe), cluster=cluster)
        return r, [f"{r['cmean']:.3f}", fmt_b(r["b"]["local"], r["p"]["local"]) + " " + fmt_se(r["se"]["local"])]

    rows.append(["\\textit{Panel A. Owner traits (midline survey)}"])
    for v, lab in owner_vars:
        r1, c1 = bal_cells(MID, v)
        r2, c2 = bal_cells(OWN, v)
        sd = r1["data"][v].std()
        plot.append((lab, r1["b"]["local"] / sd, r1["se"]["local"] / sd, r2["b"]["local"] / sd, r2["se"]["local"] / sd))
        rows.append([lab] + c1 + [f"{r1['p']['local']:.2f}"] + c2 + [f"{r2['p']['local']:.2f}"])
        RESULTS[f"bal_mid_{v}_p"], RESULTS[f"bal_own_{v}_b"], RESULTS[f"bal_own_{v}_p"] = r1["p"]["local"], r2["b"]["local"], r2["p"]["local"]
    names = [v for v, _ in owner_vars if v != "elig_age55"]
    jt_cells = []
    for df in (MID, OWN):
        jt, jx = add_missing_dummies(df, names)
        r = ols(jt, "local", jx, fe=["stratum"])
        w = r["m"].wald_test(" , ".join(f"{n} = 0" for n in names), use_f=True, scalar=True)
        jt_cells.append((float(w.statistic), float(w.pvalue), r["N"]))
    rows.append([f"Joint $F$-test ($p$-value)", "", f"{jt_cells[0][0]:.2f}", f"{jt_cells[0][1]:.2f}", "",
                 f"{jt_cells[1][0]:.2f}", f"{jt_cells[1][1]:.2f}"])
    rows.append(["Properties", "", nfmt(jt_cells[0][2]), "", "", nfmt(jt_cells[1][2]), ""])
    RESULTS.update({"joint_F_mid": jt_cells[0][0], "joint_p_mid": jt_cells[0][1],
                    "joint_F_own": jt_cells[1][0], "joint_p_own": jt_cells[1][1]})
    rows += [["\\midrule"], ["\\textit{Panel B. Neighbourhood chief (pre-randomization chief survey), one row per neighbourhood}"]]
    NBc = NB.copy()
    NBc["a7c"] = NBc.a7
    for v, lab in [("chief_age", "Chief age"), ("chief_female", "Chief female"), ("chief_luluwa", "Chief Luluwa"),
                   ("chief_edu", "Chief education (0--4)"), ("appoint_yr", "Year chief appointed"),
                   ("salongo_freq", "Salongo frequency"), ("dist_city_center", "Distance to city centre")]:
        r, c = bal_cells(NBc, v, cluster="a7c")
        sd = r["data"][v].std()
        plot.append((lab.replace("--", "-") + (" (nbhd)" if v == "dist_city_center" else ""),
                     r["b"]["local"] / sd, r["se"]["local"] / sd, np.nan, np.nan))
        rows.append([lab] + c + [f"{r['p']['local']:.2f}", "", "", ""])
    rows += [["\\midrule"], ["\\textit{Panel C. Sample selection (attrition)}"]]
    attr = [(F, "s_registered", "Exemption decision recorded (all properties)"),
            (F, "s_midline", "Matched to midline survey (all properties)"),
            (REG, "s_owner", "In owner-linked sample (registered)"),
            (OWN, "age_guessed", "Owner age reported as a band")]
    for df, v, lab in attr:
        r, c = bal_cells(df, v)
        rows.append([lab] + c + [f"{r['p']['local']:.2f}", "", "", ""])
        RESULTS[f"attr_{v}_b"], RESULTS[f"attr_{v}_p"] = r["b"]["local"], r["p"]["local"]
    write_table("table3_balance", ["", "Central", "Local $-$ Central", "$p$", "Central", "Local $-$ Central", "$p$"],
                rows, "Balance of pre-determined traits and attrition", "tab:balance",
                "Each cell regresses the variable on the Local indicator with stratum fixed effects; standard errors "
                "clustered by neighbourhood in parentheses (robust in Panel B, one observation per neighbourhood). "
                f"The left block uses all {nfmt(len(MID))} properties matched to the midline survey; the right block "
                "uses the owner-linked analysis sample (exemption decision recorded, owner age and sex observed). "
                "Chief traits come from the chief survey used for randomization (December 2017--May 2018). The joint "
                "test regresses Local on all Panel A traits except the 55+ indicator, with missing-value indicators. "
                "$^{*}p<0.1$, $^{**}p<0.05$, $^{***}p<0.01$.",
                colspec="lcccccc", groups=[("", 1), ("All midline properties", 3), ("Owner-linked sample", 3)],
                size="\\scriptsize")
    # Figure 3: standardized differences, two samples
    pl = pd.DataFrame(plot, columns=["var", "d1", "s1", "d2", "s2"]).iloc[::-1].reset_index(drop=True)
    fig, ax = plt.subplots(figsize=(5.6, 4.6))
    y = np.arange(len(pl))
    ax.errorbar(pl.d1, y + 0.15, xerr=1.96 * pl.s1, fmt="o", color=C_CEN, ecolor=C_CEN, ms=4, capsize=2, lw=0.8,
                label="All midline properties / neighbourhoods")
    ax.errorbar(pl.d2, y - 0.15, xerr=1.96 * pl.s2, fmt="s", color=C_LOC, ecolor=C_LOC, ms=4, capsize=2, lw=0.8,
                label="Owner-linked analysis sample")
    ax.axvline(0, color="k", lw=0.8)
    for x in (-0.1, 0.1):
        ax.axvline(x, color=C_GREY, ls=":", lw=0.8)
    ax.set_yticks(y)
    ax.set_yticklabels(pl["var"])
    ax.set_xlabel("Local $-$ Central, in SD of the variable (95% CI)")
    ax.legend(frameon=False, fontsize=7, loc="lower center", bbox_to_anchor=(0.4, 1.0), ncol=2)
    fig.tight_layout()
    savefig(fig, "figA2_balance")
    print("S3 done")

# =============================================================================
# S4. SUTVA - neighbourhood adjacency network and spillover test
# =============================================================================
if run("S4"):
    adj = pd.read_csv(ROOT / "0_RawData/0.8geography/adjacent_neighborhoods.csv", thousands=",")
    asg = pd.read_csv(ROOT / "0_RawData/0.7randomization/randomization_assignment.csv", encoding="utf-8-sig")
    arm = dict(zip(asg.a7.astype(int), asg.treatment.astype(int)))
    G = nx.Graph()
    G.add_nodes_from([a for a, t in arm.items() if t > 0])
    for s_, n_ in zip(adj.src_poly_nm.astype(int), adj.nbr_poly_nm.astype(int)):
        if s_ in G and n_ in G:
            G.add_edge(s_, n_)
    pos = nx.kamada_kawai_layout(G)
    fig, ax = plt.subplots(figsize=(6.2, 5.0))
    nx.draw_networkx_edges(G, pos, ax=ax, edge_color="#cccccc", width=0.5)
    for t, col, lab, sz in [(3, C_GREY, "Other arms (CLI, CXL)", 10), (4, C_GREY, None, 10),
                            (1, C_CEN, "Central", 22), (2, C_LOC, "Local", 22)]:
        nodes = [n for n in G if arm[n] == t]
        nx.draw_networkx_nodes(G, pos, nodelist=nodes, node_color=col, node_size=sz, ax=ax, label=lab,
                               edgecolors="white", linewidths=0.3)
    ax.legend(frameon=False, loc="upper left", fontsize=8)
    ax.axis("off")
    savefig(fig, "figA3_network")
    # mixing: share of Central-Local edges vs expected under random labels
    cl = [(u, v) for u, v in G.edges if {arm[u], arm[v]} == {1, 2}]
    RESULTS.update({"n_edges": G.number_of_edges(), "n_cl_edges": len(cl),
                    "mean_adj_local_C": NB.loc[NB.local == 0, "share_adj_local"].mean(),
                    "mean_adj_local_L": NB.loc[NB.local == 1, "share_adj_local"].mean()})
    # spillover regressions
    rows, cols = [], []
    specs = [("exempt", REG), ("exempt_age", REG), ("exempt", OWN), ("exempt_age", OWN), ("disc_age", OWN)]
    res = [ols(df, y, ["local", "share_adj_local"]) for y, df in specs]
    res_c = [ols(df[df.local == 0], y, ["share_adj_local"]) for y, df in specs]
    rows.append(["Local"] + [fmt_b(r["b"]["local"], r["p"]["local"]) for r in res])
    rows.append([""] + [fmt_se(r["se"]["local"]) for r in res])
    rows.append(["Share of adjacent neighbourhoods Local"] + [fmt_b(r["b"]["share_adj_local"], r["p"]["share_adj_local"]) for r in res])
    rows.append([""] + [fmt_se(r["se"]["share_adj_local"]) for r in res])
    rows.append(["\\midrule"])
    rows.append(["Same, Central properties only"] + [fmt_b(r["b"]["share_adj_local"], r["p"]["share_adj_local"]) for r in res_c])
    rows.append([""] + [fmt_se(r["se"]["share_adj_local"]) for r in res_c])
    rows.append(["\\midrule"])
    rows.append(["Sample"] + ["Registered", "Registered", "Owner", "Owner", "Owner"])
    rows.append(["Observations"] + [nfmt(r["N"]) for r in res])
    rows.append(["Clusters"] + [str(r["J"]) for r in res])
    write_table("tableA4_spillover", ["", "Exempt", "Old age", "Exempt", "Old age", "Old age, $<55$"], rows,
                "SUTVA check: do neighbouring Local arms change exemptions?", "tab:spill",
                "OLS with stratum, house-type and two-month time fixed effects; standard errors clustered by "
                "neighbourhood. The share of adjacent neighbourhoods assigned to Local is computed from the city's "
                "polygon adjacency file over all adjacent experimental neighbourhoods. Because assignment of the "
                "neighbours is also random, its coefficient tests for spillovers. $^{*}p<0.1$, $^{**}p<0.05$, $^{***}p<0.01$.")
    RESULTS.update({"spill_exempt_b": res[0]["b"]["share_adj_local"], "spill_exempt_p": res[0]["p"]["share_adj_local"],
                    "spill_age_p": res[1]["p"]["share_adj_local"], "spill_disc_p": res[4]["p"]["share_adj_local"]})
    print("S4 done")

# =============================================================================
# S5. DAGs (graphviz 'dot' must be installed; see README)
# =============================================================================
if "S5" in ONLY:      # Graphviz drafts only; the paper draws the DAGs in TikZ (03_output/paper/main.tex)
    common = 'graph [rankdir=LR, fontname="Times", nodesep=0.35, ranksep=0.55, splines=true, bgcolor="white"];\n' \
             'node [shape=box, style="rounded", fontname="Times", fontsize=12, penwidth=1.0];\n' \
             'edge [color="#555555", arrowsize=0.7];\n'
    dags = {
        "draft_dag1": f"""digraph G {{ {common}
          coin [label="Coin flip\\n(best of 100 draws)"]; strat [label="Stratum\\n(location, 2016 arm,\\nchief experience)"];
          D [label="Local (D)", penwidth=2]; Y [label="Exempt (Y)", penwidth=2];
          X [label="Owner traits X\\nage, sex, tribe, job, wealth"]; W [label="Widowed\\n(unobserved)", style="rounded,dashed"];
          C [label="Co-ethnic\\nwith chief"]; H [label="House band\\n(FE)"];
          coin -> D; strat -> D; strat -> Y; strat -> C; X -> Y; X -> W; W -> Y; X -> C; C -> Y; H -> Y; X -> H;
          D -> Y [color="black", penwidth=2]; }}""",
        "draft_dag2": f"""digraph G {{ {common}
          S [label="Owner age (S)", color="#C0392B", fontcolor="#C0392B"]; D [label="Local (D)", penwidth=2];
          Y [label="Exempt (Y)", penwidth=2]; W [label="Widowed\\n(unobserved)", style="rounded,dashed"];
          E [label="Employment"]; X [label="Sex, tribe"];
          S -> D [color="#C0392B", penwidth=1.6]; S -> Y [color="#C0392B", penwidth=1.6];
          S -> W [color="#C0392B"]; W -> Y [color="#C0392B"]; S -> E [color="#C0392B"]; E -> Y [color="#C0392B"];
          X -> Y; X -> W; D -> Y [color="black", penwidth=2]; }}""",
        # DAG 3 (revised after 3M): the collector makes two decisions, E (exempt or not) and L (the reason written
        # down). The reason-specific outcome is a deterministic function E x 1[L = old age] (double box, dotted
        # lines): it is defined by E and L, not caused by them, so L is an outcome and never a control.
        "draft_dag3": f"""digraph G {{ {common}
          D [label="Local (D)", penwidth=2];
          M [label="Chief knowledge\\nand discretion (M)", style="rounded,dashed", color="#B9770E"];
          E [label="Exempt? (E)\\ncollector's decision", penwidth=2];
          L [label="Stated reason (L)\\nwritten on the form", penwidth=2];
          Y [label="Outcome\\nE x 1[L = old age]", peripheries=2];
          U [label="Personal tie\\nto chief (U)", style="rounded,dashed"];
          C [label="Endline co-ethnic\\nbias (C)"]; A [label="Owner age"];
          D -> M; M -> E; M -> L; A -> E; A -> L; U -> E; D -> C; U -> C;
          E -> Y [style=dotted, arrowhead=none]; L -> Y [style=dotted, arrowhead=none]; }}""",
    }
    for name, src in dags.items():
        for ext in ("pdf", "png"):
            subprocess.run(["dot", f"-T{ext}", "-Gdpi=220", "-o", str(FIG / f"{name}.{ext}")],
                           input=src.encode(), check=True)
    print("S5 done")

# =============================================================================
# S6. Table 5 - Replication of the paper (Table 4 col. 1 and Table A9)
# =============================================================================
if run("S6"):
    CL = F.copy()
    res = [ols(CL, "taxes_paid", ["local"], fe=["stratum"])]
    for y in ["exempt", "exempt_age", "exempt_widow", "exempt_pension", "exempt_handicap", "enum_disagrees"]:
        res.append(ols(REG, y, ["local"]))
    hdr = ["", "Paid tax", "Exempt", "Senior", "Widow", "Pension", "Disability", "Enum.\\ disagrees"]
    rows = [["Local"] + [fmt_b(r["b"]["local"], r["p"]["local"]) for r in res],
            [""] + [fmt_se(r["se"]["local"]) for r in res], ["\\midrule"],
            ["Stratum FE"] + ["Yes"] * 7, ["House and time FE"] + ["No"] + ["Yes"] * 6,
            ["Central mean"] + [f"{r['cmean']:.3f}" for r in res],
            ["Observations"] + [nfmt(r["N"]) for r in res], ["Clusters"] + [str(r["J"]) for r in res],
            ["$R^2$"] + [f"{r['r2']:.3f}" for r in res],
            ["Paper"] + ["Tab.\\ 4(1)"] + ["Tab.\\ A9"] * 5 + ["Tab.\\ 5(2)"]]
    write_table("tableA2_replication", hdr, rows, "Replication of the original estimates", "tab:replication",
                "Column 1 reproduces Table 4, column 1 of Bal\\'an et al.\\ (2022) on all properties in Central and "
                "Local neighbourhoods. Columns 2--7 use registered properties with a recorded exemption decision and "
                "follow the specification of their Table A9 (stratum, house-type and two-month time fixed effects). "
                "Standard errors clustered by neighbourhood. $^{*}p<0.1$, $^{**}p<0.05$, $^{***}p<0.01$.")
    RESULTS.update({"rep_tax_b": res[0]["b"]["local"], "rep_tax_se": res[0]["se"]["local"], "rep_tax_N": res[0]["N"],
                    "rep_ex_b": res[1]["b"]["local"], "rep_ex_se": res[1]["se"]["local"], "rep_ex_cm": res[1]["cmean"],
                    "rep_age_b": res[2]["b"]["local"], "rep_age_se": res[2]["se"]["local"], "rep_age_cm": res[2]["cmean"],
                    "rep_wid_b": res[3]["b"]["local"], "rep_wid_se": res[3]["se"]["local"],
                    "rep_enum_b": res[6]["b"]["local"], "rep_enum_p": res[6]["p"]["local"]})
    # revenue: Local effect on tax paid in CF per property (same sample and FE as column 1), and per 1,000 properties in $
    rv = ols(CL, "taxes_paid_amt", ["local"], fe=["stratum"])
    RESULTS.update({"rev_b_cf": rv["b"]["local"], "rev_se_cf": rv["se"]["local"], "rev_p": rv["p"]["local"],
                    "rev_cmean_cf": rv["cmean"], "rev_usd_per1000": 1000 * rv["b"]["local"] / USD})
    print("S6 done")

# =============================================================================
# S7. Table 6 - Main ATE on exemptions by reason and discretionary exemptions (owner sample)
# =============================================================================
OUTCOMES = [("exempt", "Any"), ("exempt_age", "Old age"), ("exempt_widow", "Widow"), ("exempt_other_all", "Other"),
            ("just_age", "Old age, 55+"), ("disc_age", "Old age, $<$55"), ("disc_widow", "Widow, male"),
            ("disc_any", "Any discr."), ("exempt_no_basis", "No basis")]
if run("S7"):
    own_c, xc = add_missing_dummies(OWN, CONTROLS)
    rA = [ols(OWN, y, ["local"]) for y, _ in OUTCOMES]
    rB = [ols(own_c, y, ["local"] + xc) for y, _ in OUTCOMES]
    hdr = [""] + [f"({i + 1})" for i in range(len(OUTCOMES))]
    sub = [""] + [l for _, l in OUTCOMES]
    rows = [sub, ["\\midrule"], ["\\textit{Panel A. Fixed effects only}"],
            ["Local"] + [fmt_b(r["b"]["local"], r["p"]["local"]) for r in rA],
            [""] + [fmt_se(r["se"]["local"]) for r in rA],
            ["$R^2$"] + [f"{r['r2']:.3f}" for r in rA], ["\\midrule"],
            ["\\textit{Panel B. Adding owner covariates}"],
            ["Local"] + [fmt_b(r["b"]["local"], r["p"]["local"]) for r in rB],
            [""] + [fmt_se(r["se"]["local"]) for r in rB],
            ["$R^2$"] + [f"{r['r2']:.3f}" for r in rB], ["\\midrule"],
            ["Central mean"] + [f"{r['cmean']:.3f}" for r in rA],
            ["Effect / Central mean"] + [f"{r['b']['local'] / r['cmean']:.2f}" for r in rA],
            ["Observations"] + [nfmt(r["N"]) for r in rA], ["Clusters"] + [str(r["J"]) for r in rA]]
    write_table("table4_ate", hdr, rows, "Effect of chief collection on exemptions, by stated reason and legal basis",
                "tab:ate",
                "Owner-linked sample. Each column is a 0/1 outcome: (1) any exemption; (2)--(4) exemption by the reason "
                "the collector recorded; (5) old-age exemption of an owner aged 55 or older (legal); (6) old-age "
                "exemption of an owner under 55; (7) widow exemption of a male owner; (8) column 6 or 7; (9) exemption "
                "of a man under 55 who is not exempted as a pensioner or disabled, whatever the stated reason. "
                "All regressions include stratum, house-type and two-month time fixed effects; Panel B adds owner age, "
                "sex, Luluwa, own and relative state job, employment, wall quality, co-ethnicity with the chief, log "
                "predicted value and distance to the centre (missing values set to the mean with indicators). Standard "
                "errors clustered by neighbourhood. $^{*}p<0.1$, $^{**}p<0.05$, $^{***}p<0.01$.",
                size="\\scriptsize")
    for (y, _), r, rb in zip(OUTCOMES, rA, rB):
        RESULTS.update({f"ate_{y}_b": r["b"]["local"], f"ate_{y}_se": r["se"]["local"], f"ate_{y}_p": r["p"]["local"],
                        f"ate_{y}_cm": r["cmean"], f"ateX_{y}_b": rb["b"]["local"], f"ateX_{y}_p": rb["p"]["local"],
                        f"ate_{y}_N": r["N"]})
    RESULTS["own_reg_N"], RESULTS["own_reg_J"] = rA[0]["N"], rA[0]["J"]
    # money at stake in discretionary old-age exemptions (conclusion, 4A):
    # extra exemptions per 1,000 owner-linked properties x mean assigned liability of owners under 55
    # x payment rate of non-exempt Central properties = expected revenue lost
    b_disc = RESULTS["ate_disc_age_b"]
    young = OWN[OWN.owner_age < 55]
    liab = young.assigned_rate.mean()
    pay = F.loc[(F.local == 0) & (F.exempt == 0), "taxes_paid"].mean()
    RESULTS.update({"money_extra_per1000": 1000 * b_disc, "money_liab_cf": liab,
                    "money_liab_usd_per1000": 1000 * b_disc * liab / USD, "money_payrate": pay,
                    "money_expected_usd_per1000": 1000 * b_disc * liab * pay / USD,
                    "money_extra_per100_young": 100 * b_disc * len(OWN) / len(young)})
    print("S7 done")

# =============================================================================
# S8. Figure 5 - Local effect by owner age band
# =============================================================================
if run("S8"):
    df = OWN.copy()
    edges = [18, 40, 50, 55, 60, 70, 106]
    labs = ["<40", "40-49", "50-54", "55-59", "60-69", "70+"]
    df["ab"] = pd.cut(df.owner_age, edges, right=False, labels=range(len(labs))).astype(int)
    for k in range(len(labs)):
        df[f"L_{k}"] = df.local * (df.ab == k)
    fig, axes = plt.subplots(1, 3, figsize=(9.2, 2.7), sharey=True)
    for ax, (y, t) in zip(axes, [("exempt", "(a) Any exemption"), ("exempt_age", "(b) Old-age exemption"),
                                 ("exempt_widow", "(c) Widow exemption")]):
        r = ols(df, y, [f"L_{k}" for k in range(len(labs))], fe=FE + ["ab"])
        b = np.array([r["b"][f"L_{k}"] for k in range(len(labs))])
        se = np.array([r["se"][f"L_{k}"] for k in range(len(labs))])
        x = np.arange(len(labs))
        cols = [C_GREY if k < 3 else C_LOC for k in x]
        ax.bar(x, b, color=cols, alpha=0.85, width=0.6)
        ax.errorbar(x, b, yerr=1.96 * se, fmt="none", ecolor="k", capsize=2, lw=0.8)
        ax.axhline(0, color="k", lw=0.7)
        ax.axvline(2.5, color="k", ls="--", lw=0.8)
        ax.set_xticks(x)
        ax.set_xticklabels(labs)
        ax.set_title(t, fontsize=9)
        ax.set_xlabel("Owner age")
        if y == "exempt_age":
            RESULTS.update({f"byage_age_{k}": b[k] for k in range(len(labs))})
            RESULTS.update({f"byage_age_se_{k}": se[k] for k in range(len(labs))})
        if y == "exempt_widow":
            RESULTS.update({f"byage_wid_{k}": b[k] for k in range(len(labs))})
        if y == "exempt":
            RESULTS.update({f"byage_any_{k}": b[k] for k in range(len(labs))})
    axes[0].set_ylabel("Local $-$ Central (share)")
    fig.tight_layout()
    savefig(fig, "fig3_effect_by_age")
    print("S8 done")

# =============================================================================
# S9. Table 7 - Heterogeneity with OLS interactions
# =============================================================================
if run("S9"):
    mods = [("elig_age55", "Owner 55+"), ("female", "Owner female"), ("coethnic_chief", "Co-ethnic with chief"),
            ("family_gov", "Relative works for state")]
    rows = []
    for y, ttl in [("exempt", "Any exemption"), ("exempt_age", "Old-age exemption"), ("exempt_widow", "Widow exemption")]:
        res = []
        for m_, _ in mods:
            df = OWN.dropna(subset=[m_]).copy()
            df["LxM"] = df.local * df[m_]
            res.append(ols(df, y, ["local", m_, "LxM"]))
        rows.append([f"\\textit{{Outcome: {ttl}}}"])
        rows.append(["Local"] + [fmt_b(r["b"]["local"], r["p"]["local"]) for r in res])
        rows.append([""] + [fmt_se(r["se"]["local"]) for r in res])
        rows.append(["Moderator $M$"] + [fmt_b(r["b"][m_], r["p"][m_]) for r, (m_, _) in zip(res, mods)])
        rows.append([""] + [fmt_se(r["se"][m_]) for r, (m_, _) in zip(res, mods)])
        rows.append(["Local $\\times M$"] + [fmt_b(r["b"]["LxM"], r["p"]["LxM"]) for r in res])
        rows.append([""] + [fmt_se(r["se"]["LxM"]) for r in res])
        # 3E: Local effect for owners with M = 1 (beta + delta) and at the sample mean of M (= share with M = 1)
        at1, atm = [], []
        for r, (m_, _) in zip(res, mods):
            t1 = r["m"].t_test("local + LxM = 0")
            mbar = r["data"][m_].mean()
            tm = r["m"].t_test(f"local + {mbar} * LxM = 0")
            at1.append((float(np.squeeze(t1.effect)), float(np.squeeze(t1.sd)), float(np.squeeze(t1.pvalue))))
            atm.append((float(np.squeeze(tm.effect)), float(np.squeeze(tm.sd)), float(np.squeeze(tm.pvalue)), mbar))
        rows.append(["Local effect when $M=1$ ($\\beta+\\delta$)"] + [fmt_b(e, p) for e, _, p in at1])
        rows.append([""] + [fmt_se(s) for _, s, _ in at1])
        rows.append(["Local effect at mean of $M$"] + [fmt_b(e, p) for e, _, p, _ in atm])
        rows.append([""] + [fmt_se(s) for _, s, _, _ in atm])
        rows.append(["Observations"] + [nfmt(r["N"]) for r in res])
        rows.append(["\\midrule"])
        for r, (m_, _), a1, am in zip(res, mods, at1, atm):
            RESULTS[f"het_{y}_{m_}_b"], RESULTS[f"het_{y}_{m_}_p"] = r["b"]["LxM"], r["p"]["LxM"]
            RESULTS[f"het_{y}_{m_}_L"], RESULTS[f"het_{y}_{m_}_Lp"] = r["b"]["local"], r["p"]["local"]
            RESULTS[f"het_{y}_{m_}_M"] = r["b"][m_]
            RESULTS[f"het_{y}_{m_}_atM1_b"], RESULTS[f"het_{y}_{m_}_atM1_se"], RESULTS[f"het_{y}_{m_}_atM1_p"] = a1
            RESULTS[f"het_{y}_{m_}_atmean_b"], RESULTS[f"het_{y}_{m_}_atmean_p"] = am[0], am[2]
            RESULTS[f"het_{m_}_mbar"] = am[3]
    rows = rows[:-1]
    write_table("tableA5_heterogeneity", ["Moderator $M$:"] + [l for _, l in mods], rows,
                "Heterogeneous effects: OLS with Local $\\times$ moderator interactions", "tab:het",
                "Owner-linked sample. Each column interacts Local with one pre-determined moderator, entered in a "
                "separate regression: $M_i \\in \\{\\mathbf{1}[\\text{age}_i\\geq 55]$, female$_i$, co-ethnic$_i$, "
                "relative in state job$_i\\}$. $M$ is not centred, so the Local row is the effect when $M=0$; the row "
                "``Local effect when $M=1$'' is $\\hat\\beta+\\hat\\delta$ and ``at mean of $M$'' is "
                "$\\hat\\beta+\\bar M\\hat\\delta$, the average effect in the column's sample, each with its "
                "clustered standard error. Co-ethnicity compares the owner's tribe with the tribe of the "
                "neighbourhood chief reported in the pre-randomization chief survey, so it is defined in both arms. "
                "Stratum, house-type and two-month time fixed effects; standard errors clustered by neighbourhood. "
                "$^{*}p<0.1$, $^{**}p<0.05$, $^{***}p<0.01$.", colspec="lcccc")
    print("S9 done")

# =============================================================================
# S10. Ridge and Lasso on exempt_age with Local x covariate interactions
# =============================================================================
if run("S10"):
    XV = ["owner_age", "female", "luluwa", "work_gov", "family_gov", "employed", "walls_good",
          "coethnic_chief", "log_pred_value", "dist_city_center", "years_avenue"]
    df, xall = add_missing_dummies(OWN.dropna(subset=["time_fe"]), XV)
    for v in XV:
        df[f"Lx_{v}"] = df.local * (df[v] - df[v].mean())
    feats = ["local"] + XV + [f"Lx_{v}" for v in XV]
    miss = [c for c in xall if c.startswith("m_")]
    # partial out fixed effects and missing dummies (FWL), then standardize
    Z = pd.get_dummies(df[FE].astype(int).astype(str), drop_first=True).astype(float)
    Z = pd.concat([Z, df[miss]], axis=1)
    Z.insert(0, "const", 1.0)
    Zm = Z.values

    def resid(v):
        beta, *_ = np.linalg.lstsq(Zm, v, rcond=None)
        return v - Zm @ beta
    y = resid(df["exempt_age"].values.astype(float))
    Xraw = np.column_stack([resid(df[c].values.astype(float)) for c in feats])
    sdX = Xraw.std(0)                     # kept to convert standardized coefficients back to raw units
    X = (Xraw - Xraw.mean(0)) / sdX
    y = y - y.mean()
    groups = df.a7.values
    folds = list(GroupKFold(n_splits=10).split(X, y, groups))
    HL = {"local": ("Local", C_CEN), "owner_age": ("Age", "#E67E22"), "Lx_owner_age": ("Local$\\times$Age", "#C0392B"),
          "Lx_female": ("Local$\\times$Female", "#8E44AD"), "Lx_coethnic_chief": ("Local$\\times$Co-ethnic", "#27AE60")}
    tabrows = {}

    def path_and_cv(kind):
        if kind == "ridge":
            lams = np.logspace(-1, 5, 60)
            mk = lambda l: Ridge(alpha=l)
        else:
            lams = np.logspace(-4.5, -0.8, 60)
            mk = lambda l: Lasso(alpha=l, max_iter=20000)
        coefs = np.array([mk(l).fit(X, y).coef_ for l in lams])
        cv = np.zeros((len(lams), len(folds)))
        for j, (tr, te) in enumerate(folds):
            for i, l in enumerate(lams):
                m = mk(l).fit(X[tr], y[tr])
                cv[i, j] = mean_squared_error(y[te], m.predict(X[te]))
        mse, se = cv.mean(1), cv.std(1) / np.sqrt(len(folds))
        imin = int(np.argmin(mse))
        i1se = int(np.max(np.where(mse <= mse[imin] + se[imin])[0]))
        return lams, coefs, mse, se, imin, i1se

    for kind, fname, title in [("ridge", "figA4a_ridge", "Ridge"), ("lasso", "figA4b_lasso", "Lasso")]:
        lams, coefs, mse, se, imin, i1se = path_and_cv(kind)
        fig, (a1, a2) = plt.subplots(1, 2, figsize=(9.2, 3.0))
        for j, c in enumerate(feats):
            if c in HL:
                continue
            a1.plot(np.log10(lams), coefs[:, j], color="#cfcfcf", lw=0.8)
        for j, c in enumerate(feats):
            if c in HL:
                a1.plot(np.log10(lams), coefs[:, j], color=HL[c][1], lw=1.6, label=HL[c][0])
        for a in (a1, a2):
            a.axvline(np.log10(lams[imin]), ls="--", color="k", lw=0.7)
            a.axvline(np.log10(lams[i1se]), ls=":", color="k", lw=0.9)
        a1.set_xlabel("$\\log_{10}(\\lambda)$")
        a1.set_ylabel("Standardized coefficient")
        a1.set_title(f"{title} coefficient path (grey = other features)", fontsize=9)
        a1.legend(frameon=False, fontsize=7)
        a2.errorbar(np.log10(lams), mse * 1e3, yerr=se * 1e3, fmt="o", ms=2.5, color="#C0392B", ecolor="#999999",
                    capsize=1.5, lw=0.6)
        a2.set_xlabel("$\\log_{10}(\\lambda)$")
        a2.set_ylabel("10-fold CV MSE ($\\times 10^3$)")
        a2.set_title(f"{title} CV, folds grouped by neighbourhood", fontsize=9)
        fig.tight_layout()
        savefig(fig, fname)
        tabrows[kind] = {"min": dict(zip(feats, coefs[imin])), "1se": dict(zip(feats, coefs[i1se])),
                         "lmin": lams[imin], "l1se": lams[i1se], "nz_min": int((np.abs(coefs[imin]) > 1e-10).sum()),
                         "nz_1se": int((np.abs(coefs[i1se]) > 1e-10).sum()), "mse_min": mse[imin], "mse_1se": mse[i1se]}
    # OLS on the same standardized design for comparison
    olsc = dict(zip(feats, LinearRegression().fit(X, y).coef_))
    show = ["local", "owner_age", "female", "coethnic_chief", "Lx_owner_age", "Lx_female", "Lx_coethnic_chief",
            "Lx_family_gov", "Lx_luluwa"]
    lab = {"local": "Local", "owner_age": "Age", "female": "Female", "coethnic_chief": "Co-ethnic with chief",
           "Lx_owner_age": "Local $\\times$ Age", "Lx_female": "Local $\\times$ Female",
           "Lx_coethnic_chief": "Local $\\times$ Co-ethnic", "Lx_family_gov": "Local $\\times$ Relative in state job",
           "Lx_luluwa": "Local $\\times$ Luluwa"}

    def f4(v):
        return "0" if abs(v) < 1e-10 else f"{v:.4f}"

    # 3E: the same 23-term model by OLS in raw units with clustered SEs. Because the interactions use centred
    # covariates, the coefficient on Local is the Local effect at the covariate means; the coefficient on
    # Lx_v times SD(v) is how much the Local effect changes when v rises by one SD. Reported in percentage points.
    rr = ols(df, "exempt_age", feats + miss)
    pp = {}
    for c in show:
        v = c[3:] if c.startswith("Lx_") else c
        scale = 1.0 if c == "local" else df[v].std()
        pp[c] = (100 * rr["b"][c] * scale, 100 * rr["se"][c] * scale, rr["p"][c])
    # penalized coefficients back in pp per +1 SD of the raw covariate (shrunk, so not unbiased effects)
    for k_ in ["ridge", "lasso"]:
        for j, c in enumerate(feats):
            if c.startswith("Lx_"):
                RESULTS[f"{k_}_min_{c}_per1sd_pp"] = 100 * tabrows[k_]["min"][c] / sdX[j] * df[c[3:]].std()
    rows = [[lab[c], f4(olsc[c]), f4(tabrows["ridge"]["min"][c]), f4(tabrows["ridge"]["1se"][c]),
             f4(tabrows["lasso"]["min"][c]), f4(tabrows["lasso"]["1se"][c]),
             f"${pp[c][0]:.2f}{stars(pp[c][2])}$ $({pp[c][1]:.2f})$"] for c in show]
    rows += [["\\midrule"],
             ["$\\lambda$", "--", f"{tabrows['ridge']['lmin']:.1f}", f"{tabrows['ridge']['l1se']:.1f}",
              f"{tabrows['lasso']['lmin']:.4f}", f"{tabrows['lasso']['l1se']:.4f}", "--"],
             ["Non-zero coefficients (of 23)", "23", str(tabrows["ridge"]["nz_min"]), str(tabrows["ridge"]["nz_1se"]),
              str(tabrows["lasso"]["nz_min"]), str(tabrows["lasso"]["nz_1se"]), "23"],
             ["CV MSE ($\\times 10^3$)", "--", f"{tabrows['ridge']['mse_min'] * 1e3:.3f}",
              f"{tabrows['ridge']['mse_1se'] * 1e3:.3f}", f"{tabrows['lasso']['mse_min'] * 1e3:.3f}",
              f"{tabrows['lasso']['mse_1se'] * 1e3:.3f}", "--"]]
    # co-ethnicity and Luluwa are highly collinear (co-ethnic owners are nearly all Luluwa): test them together,
    # and report the implied Local x (Luluwa and co-ethnic) shift for the typical owner, with SDs undone
    jt = rr["m"].f_test("Lx_coethnic_chief = 0, Lx_luluwa = 0")
    sm_ = rr["m"].t_test("Lx_coethnic_chief + Lx_luluwa = 0")
    RESULTS.update({"cl_joint_p": float(jt.pvalue), "cl_sum_pp": 100 * float(np.squeeze(sm_.effect)),
                    "cl_sum_se": 100 * float(np.squeeze(sm_.sd)), "cl_sum_p": float(np.squeeze(sm_.pvalue)),
                    "cl_corr": df[["luluwa", "coethnic_chief"]].corr().iloc[0, 1],
                    "cl_n_lul_noco": int(((OWN.luluwa == 1) & (OWN.coethnic_chief == 0)).sum()),
                    "cl_n_nolul_co": int(((OWN.luluwa == 0) & (OWN.coethnic_chief == 1)).sum()),
                    "cl_n_lul_co": int(((OWN.luluwa == 1) & (OWN.coethnic_chief == 1)).sum())})
    RESULTS.update({f"olspp_{c}": pp[c][0] for c in show})
    RESULTS.update({f"olspp_{c}_se": pp[c][1] for c in show})
    RESULTS.update({f"olspp_{c}_p": pp[c][2] for c in show})
    # post-double-selection lasso ATE (Belloni, Chernozhukov and Hansen 2014)
    pds = {}
    base = OWN.dropna(subset=["time_fe"]).copy()
    base, xall2 = add_missing_dummies(base, XV)
    cand = xall2 + [f"sq_{v}" for v in ["owner_age", "log_pred_value", "dist_city_center"]]
    for v in ["owner_age", "log_pred_value", "dist_city_center"]:
        base[f"sq_{v}"] = (base[v] - base[v].mean()) ** 2
    Zc = (base[cand] - base[cand].mean()) / base[cand].std()
    for yv in ["exempt_age", "disc_age", "exempt"]:
        sel = set()
        for target in [yv, "local"]:
            lcv = LassoCV(cv=GroupKFold(10).split(Zc, base[target], base.a7), random_state=SEED,
                          max_iter=20000).fit(Zc, base[target])
            sel |= {c for c, b in zip(cand, lcv.coef_) if abs(b) > 1e-10}
        r = ols(base, yv, ["local"] + sorted(sel))
        pds[yv] = (r["b"]["local"], r["se"]["local"], r["p"]["local"], len(sel))
    rows += [["\\midrule"], ["\\textit{Post-double-selection Lasso ATE of Local}"]]
    for yv, lb in [("exempt", "Any exemption"), ("exempt_age", "Old-age exemption"), ("disc_age", "Old age, owner $<55$")]:
        b, se, p, k = pds[yv]
        rows.append([f"\\hspace{{1em}}{lb}", fmt_b(b, p), fmt_se(se), f"{k} controls selected", "", "", ""])
        RESULTS.update({f"pds_{yv}_b": b, f"pds_{yv}_se": se, f"pds_{yv}_p": p, f"pds_{yv}_k": k})
    write_table("table5_regularization", ["", "OLS", "Ridge $\\lambda_{min}$", "Ridge $\\lambda_{1se}$",
                                          "Lasso $\\lambda_{min}$", "Lasso $\\lambda_{1se}$", "OLS, pp per +1 SD"], rows,
                "Ridge and Lasso: does any Local $\\times$ covariate interaction predict old-age exemptions?",
                "tab:reg",
                "Outcome: exempt for old age, owner-linked sample. Features: Local, 11 owner covariates and their 11 "
                "interactions with Local (covariates centred), all standardized after partialling out stratum, "
                "house-type and time fixed effects and missing-value indicators. $\\lambda$ chosen by 10-fold "
                "cross-validation with folds grouped by neighbourhood; $\\lambda_{1se}$ is the largest $\\lambda$ "
                "within one standard error of the minimum. Columns 1--5 are in standard-deviation units of the "
                "residualized feature. The last column re-estimates the same 23-term model by OLS in raw units with "
                "fixed effects and clustered standard errors and rescales it to percentage points: the Local row is "
                "the Local effect at the covariate means, an interaction row is the change in the Local effect when "
                "that covariate rises by one standard deviation, and a main-effect row is the change in the Central "
                "exemption rate for a one-SD rise. The bottom panel selects controls (covariates, missing "
                "indicators and squares) with a Lasso for the outcome and a Lasso for Local, then runs OLS with the "
                "union and the fixed effects; standard errors clustered by neighbourhood. "
                "$^{*}p<0.1$, $^{**}p<0.05$, $^{***}p<0.01$.", colspec="lcccccc", size="\\scriptsize")
    for k_ in ["ridge", "lasso"]:
        for c in show:
            RESULTS[f"{k_}_min_{c}"] = tabrows[k_]["min"][c]
            RESULTS[f"{k_}_1se_{c}"] = tabrows[k_]["1se"][c]
        RESULTS[f"{k_}_nz_min"], RESULTS[f"{k_}_nz_1se"] = tabrows[k_]["nz_min"], tabrows[k_]["nz_1se"]
    RESULTS.update({f"ols_std_{c}": olsc[c] for c in show})
    print("S10 done")

# =============================================================================
# S11. Robustness and randomization inference
# =============================================================================
if run("S11"):
    ys = [("exempt_age", "Old age"), ("disc_age", "Old age, below cut-off"), ("exempt", "Any exemption"),
          ("exempt_no_basis", "No basis")]
    rows = []

    def cell(r):
        return [fmt_b(r["b"]["local"], r["p"]["local"]), fmt_se(r["se"]["local"])]

    def add(label, res, note=""):
        rows.append([label] + [fmt_b(r["b"]["local"], r["p"]["local"]) if r else "--" for r in res])
        rows.append([""] + [fmt_se(r["se"]["local"]) if r else "" for r in res])

    add("(1) Baseline (Table 4, Panel A)", [ols(OWN, y, ["local"]) for y, _ in ys])
    for c in [50, 60, 65]:
        add(f"({[50, 60, 65].index(c) + 2}) Cut-off age {c}", [None, ols(OWN, f"disc_age{c}", ["local"]), None, None])
    exact = OWN[OWN.age_guessed == 0]
    add("(5) Exact ages only (drop age bands)", [ols(exact, y, ["local"]) for y, _ in ys])
    add("(6) Stratum FE only", [ols(OWN, y, ["local"], fe=["stratum"]) for y, _ in ys])
    add("(7) No fixed effects", [ols(OWN, y, ["local"], fe=[]) for y, _ in ys])
    nbm = OWN.groupby("a7").agg({**{y: "mean" for y, _ in ys}, "local": "first", "stratum": "first"}).reset_index()
    nbm["a7c"] = nbm.a7
    add("(8) Neighbourhood means", [ols(nbm, y, ["local"], fe=["stratum"], cluster="a7c") for y, _ in ys])
    # logit average marginal effect
    lg = []
    for y, _ in ys:
        use = OWN.dropna(subset=[y, "time_fe"])
        try:
            m = smf.logit(f"{y} ~ local + C(stratum) + C(house_band) + C(time_fe)", use).fit(
                disp=0, cov_type="cluster", cov_kwds={"groups": use.a7}, method="bfgs", maxiter=2000)
            me = m.get_margeff(at="overall").summary_frame().loc["local"]
            lg.append({"b": {"local": me["dy/dx"]}, "se": {"local": me["Std. Err."]}, "p": {"local": me["Pr(>|z|)"]}})
        except Exception:
            m = smf.logit(f"{y} ~ local + C(stratum)", use).fit(disp=0, cov_type="cluster",
                                                                cov_kwds={"groups": use.a7}, method="bfgs", maxiter=2000)
            me = m.get_margeff(at="overall").summary_frame().loc["local"]
            lg.append({"b": {"local": me["dy/dx"]}, "se": {"local": me["Std. Err."]}, "p": {"local": me["Pr(>|z|)"]}})
    add("(9) Logit, average marginal effect", lg)
    add("(10) Control for share of Local neighbours", [ols(OWN, y, ["local", "share_adj_local"]) for y, _ in ys])
    own_c, xc = add_missing_dummies(OWN, CONTROLS)
    add("(11) Owner covariates (Table 4, Panel B)", [ols(own_c, y, ["local"] + xc) for y, _ in ys])
    add("(12) Registered sample, any owner data", [ols(REG, "exempt_age", ["local"]), None, ols(REG, "exempt", ["local"]), None])
    # (13) all midline-matched owners; an unrecorded exemption decision counts as "not exempt"
    M0 = F[(F.s_midline == 1) & F.owner_age.notna() & F.female.notna()].copy()
    M0["exempt_age"] = M0.exempt_age.fillna(0)
    M0["exempt"] = M0.exempt.fillna(0)
    M0["disc_age"] = ((M0.exempt_age == 1) & (M0.owner_age < 55)).astype(float)
    M0["exempt_no_basis"] = M0.exempt_no_basis.fillna(0)
    add("(13) All midline owners, unrecorded = 0", [ols(M0, y, ["local"]) for y, _ in ys])
    r13 = ols(M0, "disc_age", ["local"])
    RESULTS.update({"m0_disc_b": r13["b"]["local"], "m0_disc_p": r13["p"]["local"], "N_m0": r13["N"],
                    "m0_age_b": ols(M0, "exempt_age", ["local"])["b"]["local"], "m0_age_p": ols(M0, "exempt_age", ["local"])["p"]["local"]})

    # randomization inference: re-draw Local across neighbourhoods within strata, 2,000 permutations
    NPERM = 2000
    ri = {}
    nbs = OWN.groupby("a7").agg(stratum=("stratum", "first"), local=("local", "first")).reset_index()
    for y, _ in ys:
        use = OWN.dropna(subset=[y, "time_fe"]).copy()
        Z = pd.get_dummies(use[FE].astype(int).astype(str), drop_first=True).astype(float).values
        Z = np.column_stack([np.ones(len(use)), Z])
        Q, _ = np.linalg.qr(Z)
        ry = use[y].values - Q @ (Q.T @ use[y].values)

        def coef(dv):
            rd_ = dv - Q @ (Q.T @ dv)
            return (rd_ @ ry) / (rd_ @ rd_)
        b0 = coef(use.local.values.astype(float))
        idx = use.a7.map(dict(zip(nbs.a7, range(len(nbs))))).values
        draws = np.empty(NPERM)
        prng = np.random.default_rng(SEED)
        strata = nbs.stratum.values
        for k in range(NPERM):
            perm = nbs.local.values.copy()
            for s_ in np.unique(strata):
                ii = np.where(strata == s_)[0]
                perm[ii] = prng.permutation(perm[ii])
            draws[k] = coef(perm[idx].astype(float))
        ri[y] = (b0, draws, (np.abs(draws) >= abs(b0)).mean())
    rows.append(["\\midrule"])
    rows.append(["Randomization-inference $p$ (2,000 draws)"] + [f"{ri[y][2]:.3f}" for y, _ in ys])
    rows.append(["Central mean"] + [f"{OWN.loc[OWN.local == 0, y].mean():.3f}" for y, _ in ys])
    write_table("tableA3_robustness", ["Specification", "Old age", "Old age, owner $<$ cut-off", "Any exemption",
                                      "No basis"], rows,
                "Robustness of the Local effect", "tab:robust",
                "Owner-linked sample unless stated. Each cell is the coefficient on Local (standard error clustered by "
                "neighbourhood). Rows 2--4 move the age cut-off that defines a discretionary old-age exemption (legal "
                "cut-off 55). Row 5 drops owners whose age the respondent gave as a five-year band. Row 8 collapses to "
                "neighbourhood means (robust SE). Row 9 reports logit average marginal effects. Row 12 uses all "
                f"registered properties. The randomization-inference $p$-value re-assigns Local across neighbourhoods "
                f"within strata {NPERM:,} times (seed {SEED}) and compares $|\\hat\\beta|$ with the permutation "
                "distribution. $^{*}p<0.1$, $^{**}p<0.05$, $^{***}p<0.01$.", colspec="lcccc", size="\\scriptsize")
    fig, axes = plt.subplots(1, 3, figsize=(9.2, 2.6))
    for ax, y, t in zip(axes, ["exempt_age", "disc_age", "exempt"],
                        ["(a) Old-age exemption", "(b) Old age, owner under 55", "(c) Any exemption"]):
        b0, dr, p = ri[y]
        ax.hist(dr, bins=50, color=C_GREY, alpha=0.8)
        ax.axvline(b0, color=C_LOC, lw=2)
        ax.set_title(f"{t}\nRI $p$ = {p:.3f}", fontsize=9)
        ax.set_xlabel("Placebo coefficient on Local")
    axes[0].set_ylabel("Count")
    fig.tight_layout()
    savefig(fig, "figA1_ri")
    RESULTS.update({f"ri_{y}": ri[y][2] for y, _ in ys})
    r_ex = ols(exact, "disc_age", ["local"])
    RESULTS.update({"exact_disc_b": r_ex["b"]["local"], "exact_disc_p": r_ex["p"]["local"], "N_exact": r_ex["N"]})
    for c in [50, 60, 65]:
        r = ols(OWN, f"disc_age{c}", ["local"])
        RESULTS[f"disc{c}_b"], RESULTS[f"disc{c}_p"] = r["b"]["local"], r["p"]["local"]
    print("S11 done")

# =============================================================================
# S12. Tree, bagging, random forest, boosting (Y = exempt)
# =============================================================================
if run("S12"):
    MLX = ["local", "owner_age", "female", "luluwa", "work_gov", "family_gov", "employed", "years_avenue",
           "walls_good", "coethnic_chief", "chief_luluwa", "chief_age", "dist_city_center", "log_pred_value",
           "assigned_rate", "tmt_2016"]
    df = OWN.dropna(subset=["exempt"]).reset_index(drop=True)
    gss = GroupShuffleSplit(n_splits=1, test_size=0.2, random_state=SEED)
    tr, te = next(gss.split(df, groups=df.a7))
    med = df.iloc[tr][MLX].median()
    X = df[MLX].fillna(med)
    Xtr, Xte = X.iloc[tr], X.iloc[te]
    gtr = df.a7.iloc[tr].values
    RESULTS.update({"ml_ntr": len(tr), "ml_nte": len(te), "ml_jtr": len(set(gtr)), "ml_jte": df.a7.iloc[te].nunique()})
    cvf = list(GroupKFold(10).split(Xtr, groups=gtr))

    def cv_mse(model, Xa, ya):
        out = []
        for a_, b_ in cvf:
            model.fit(Xa.iloc[a_], ya.iloc[a_])
            out.append(mean_squared_error(ya.iloc[b_], model.predict(Xa.iloc[b_])))
        return np.mean(out), np.std(out) / np.sqrt(len(out))

    results = {}

    def fit_all(yname):
        ytr, yte = df[yname].iloc[tr], df[yname].iloc[te]
        out = {"Mean only (benchmark)": (mean_squared_error(yte, np.full(len(yte), ytr.mean())), np.nan)}
        lr = LinearRegression().fit(Xtr, ytr)
        out["OLS (linear probability)"] = (mean_squared_error(yte, lr.predict(Xte)), np.nan)
        # pruned tree: alpha by grouped CV with 1-SE rule
        path = DecisionTreeRegressor(random_state=SEED, min_samples_leaf=20).cost_complexity_pruning_path(Xtr, ytr)
        alphas = np.unique(path.ccp_alphas)
        alphas = alphas[np.linspace(0, len(alphas) - 2, 40).astype(int)]
        cvs = [cv_mse(DecisionTreeRegressor(random_state=SEED, min_samples_leaf=20, ccp_alpha=a), Xtr, ytr) for a in alphas]
        m_ = np.array([c[0] for c in cvs]); s_ = np.array([c[1] for c in cvs])
        best = alphas[np.max(np.where(m_ <= m_.min() + s_[m_.argmin()])[0])]
        tree = DecisionTreeRegressor(random_state=SEED, min_samples_leaf=20, ccp_alpha=best).fit(Xtr, ytr)
        out["Regression tree (pruned)"] = (mean_squared_error(yte, tree.predict(Xte)), np.nan)
        bag = RandomForestRegressor(n_estimators=500, max_features=None, min_samples_leaf=5, oob_score=True,
                                    random_state=SEED, n_jobs=-1).fit(Xtr, ytr)
        out[f"Bagging ($m=p={len(MLX)}$)"] = (mean_squared_error(yte, bag.predict(Xte)), mean_squared_error(ytr, bag.oob_prediction_))
        # RF: choose m by OOB error
        oob = {}
        for m in [2, 3, 4, 5, 6, 8]:
            rf_ = RandomForestRegressor(n_estimators=300, max_features=m, min_samples_leaf=5, oob_score=True,
                                        random_state=SEED, n_jobs=-1).fit(Xtr, ytr)
            oob[m] = mean_squared_error(ytr, rf_.oob_prediction_)
        mbest = min(oob, key=oob.get)
        rf = RandomForestRegressor(n_estimators=500, max_features=mbest, min_samples_leaf=5, oob_score=True,
                                   random_state=SEED, n_jobs=-1).fit(Xtr, ytr)
        out[f"Random forest ($m={mbest}$)"] = (mean_squared_error(yte, rf.predict(Xte)), mean_squared_error(ytr, rf.oob_prediction_))
        # boosting: number of trees by grouped CV on the training set
        B = 800
        errs = np.zeros(B)
        for a_, b_ in cvf:
            gb = GradientBoostingRegressor(n_estimators=B, learning_rate=0.01, max_depth=3, subsample=0.8,
                                           random_state=SEED).fit(Xtr.iloc[a_], ytr.iloc[a_])
            errs += np.array([mean_squared_error(ytr.iloc[b_], p) for p in gb.staged_predict(Xtr.iloc[b_])])
        Bbest = int(np.argmin(errs) + 1)
        gb = GradientBoostingRegressor(n_estimators=Bbest, learning_rate=0.01, max_depth=3, subsample=0.8,
                                       random_state=SEED).fit(Xtr, ytr)
        out[f"Boosting ($B={Bbest}$, $\\lambda=0.01$, $d=3$)"] = (mean_squared_error(yte, gb.predict(Xte)), np.nan)
        return out, tree, rf, Bbest, mbest, best

    res_ex, tree, rf, Bbest, mbest, alpha = fit_all("exempt")
    res_age, tree_age, rf_age, _, _, _ = fit_all("exempt_age")
    base_ex = res_ex["Mean only (benchmark)"][0]
    base_age = res_age["Mean only (benchmark)"][0]
    rows = []
    for (k, (mse, oob)), (k2, (mse2, _)) in zip(res_ex.items(), res_age.items()):
        rows.append([k, f"{mse:.4f}", f"{np.sqrt(mse):.4f}", f"{100 * (mse / base_ex - 1):+.1f}",
                     "--" if np.isnan(oob) else f"{oob:.4f}", f"{mse2:.4f}", f"{100 * (mse2 / base_age - 1):+.1f}"])
    write_table("table6_ml_errors", ["Model", "Test MSE", "Test RMSE", "\\% vs mean", "OOB MSE", "Test MSE",
                                     "\\% vs mean"], rows,
                "Out-of-sample error of tree-based models", "tab:ml",
                f"Owner-linked sample split 80/20 by neighbourhood ({RESULTS['ml_jtr']} training and "
                f"{RESULTS['ml_jte']} test neighbourhoods; {nfmt(len(te))} test properties; seed {SEED}). "
                f"{len(MLX)} pre-determined features including Local. MSE of a 0/1 outcome is the Brier score. The "
                "tree's complexity parameter (1-SE rule) and the number of boosting iterations are chosen by 10-fold "
                "CV grouped by neighbourhood inside the training set; the random forest's $m$ is chosen by OOB error. "
                "OOB MSE is computed on the training set.", colspec="lcccccc",
                groups=[("", 1), ("$Y$ = any exemption", 4), ("$Y$ = old-age exemption", 2)])
    for k, (mse, oob) in res_ex.items():
        RESULTS[f"ml_{k.split(' ')[0].lower()}"] = mse
    RESULTS.update({"ml_mbest": mbest, "ml_B": Bbest, "ml_leaves": tree.get_n_leaves(), "ml_depth": tree.get_depth(),
                    "ml_base": base_ex})
    # Figure 8: tree for exempt
    names = [LABEL.get(c, c) for c in MLX]
    fig, ax = plt.subplots(figsize=(10, 4.6))
    plot_tree(tree, feature_names=names, filled=True, impurity=False, rounded=True, precision=2, fontsize=7,
              ax=ax, max_depth=4)
    ax.set_title(f"Pruned regression tree for P(exempt) ({tree.get_n_leaves()} leaves; value = share exempt)", fontsize=9)
    savefig(fig, "fig4_tree")
    # Figure 9: importance
    mdi = pd.Series(rf.feature_importances_, index=names).sort_values()
    pi = permutation_importance(rf, Xte, df.exempt.iloc[te], n_repeats=20, random_state=SEED,
                                scoring="neg_mean_squared_error")
    pim = pd.Series(pi.importances_mean, index=names).loc[mdi.index] * 1e3
    pis = pd.Series(pi.importances_std, index=names).loc[mdi.index] * 1e3
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(8.6, 3.8), sharey=True)
    a1.barh(mdi.index, mdi.values, color=C_CEN)
    a1.set_title("Impurity decrease (MDI), training data", fontsize=9)
    a2.barh(pim.index, pim.values, xerr=pis.values, color=C_LOC)
    a2.axvline(0, color="k", lw=0.6)
    a2.set_title("Permutation: test MSE increase ($\\times 10^3$)", fontsize=9)
    fig.tight_layout()
    savefig(fig, "fig5_rf_importance")
    pd.DataFrame({"MDI": mdi, "perm_mse_x1000": pim, "perm_sd": pis}).to_csv(TAB / "table6b_rf_importance.csv")
    RESULTS.update({"imp_top": mdi.index[-1], "imp_local_rank_mdi": int(len(mdi) - list(mdi.index).index("Local")),
                    "perm_local": pim["Local"], "perm_age": pim["Owner age"], "perm_female": pim["Owner female"]})
    # Figure 10: partial dependence of P(old-age exemption) on age, Local = 0 vs 1 (random forest on exempt_age)
    grid = np.arange(25, 86, 1.0)
    pdp = {}
    for arm in (0, 1):
        vals = []
        for g in grid:
            Xg = X.copy()
            Xg["owner_age"], Xg["local"] = g, arm
            vals.append(rf_age.predict(Xg).mean())
        pdp[arm] = np.array(vals)
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(8.6, 2.8))
    a1.plot(grid, pdp[0], color=C_CEN, label="Local = 0 (Central)")
    a1.plot(grid, pdp[1], color=C_LOC, label="Local = 1")
    a1.axvline(55, ls="--", color="k", lw=0.8)
    a1.set_xlabel("Owner age")
    a1.set_ylabel("Partial dependence, P(old-age exempt)")
    a1.legend(frameon=False)
    a2.plot(grid, (pdp[1] - pdp[0]) * 100, color="k")
    a2.axhline(0, color=C_GREY, lw=0.7)
    a2.axvline(55, ls="--", color="k", lw=0.8)
    a2.set_xlabel("Owner age")
    a2.set_ylabel("Local $-$ Central (pp)")
    fig.tight_layout()
    savefig(fig, "figA5_pdp")
    RESULTS.update({"pdp_gap_u55": float((pdp[1] - pdp[0])[grid < 55].mean()),
                    "pdp_gap_55p": float((pdp[1] - pdp[0])[grid >= 55].mean())})
    print("S12 done")

# =============================================================================
# Save the numbers quoted in the text
# =============================================================================
# A full run rewrites the file from scratch, so no stale number survives a renamed key. A partial run
# (e.g. "S7 S9") updates only its own keys and stamps them, so the timestamp shows which numbers are older.
kn = TAB / "key_numbers.csv"
stamp = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")
if ONLY and kn.exists():
    prev = pd.read_csv(kn)
    prev = prev[~prev.key.isin(RESULTS.keys())]
else:
    prev = pd.DataFrame(columns=["key", "value", "updated"])
new = pd.DataFrame({"key": list(RESULTS), "value": list(RESULTS.values()), "updated": stamp})
pd.concat([prev, new], ignore_index=True).to_csv(kn, index=False)
print("key numbers ->", kn, "(full rewrite)" if not ONLY else f"(updated sections {' '.join(ONLY)})")
