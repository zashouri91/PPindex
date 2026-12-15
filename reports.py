"""
PulsePoint report core — data loading, computation and HTML/PDF/PPTX builders.

Importable without Streamlit. Everything that depends on the selected population
(completed responses only vs all) reads it from an explicit ``Ctx`` object built
by :func:`make_context`, so the builders can be called from tests and scripts:

    import reports as R
    ctx = R.load_context(completers_only=True)
    html = R.build_site_report(ctx, "IN-Indianapolis")

``app.py`` keeps the Streamlit UI and wraps the expensive calls in st.cache_data.
"""
import os, json, re, html as _html, io
from collections import defaultdict
from dataclasses import dataclass, field
import pandas as pd
import numpy as np

import design
import waves
import action_plan  # Operational Action Plan — "What to Do Next" section (LLM-generated, stored per site)
from taxonomy import THEME_TO_CATEGORY, GENERIC_THEMES, THEMES, CATEGORIES

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OVERRIDES = os.path.join(DATA, "overrides.csv")

N_THEMES, N_CATEGORIES = len(THEMES), len(CATEGORIES)   # quoted in card copy — never hard-code
THEMES_ALL = list(THEMES) + ["Unclassified"]


def population_label(completers_only):
    return "completed responses" if completers_only else "all responses (including partial)"


# theme -> category (Unclassified rolls up to Uncategorized), same as meta["theme_to_category"]
THEME_TO_CAT = {**THEME_TO_CATEGORY, "Unclassified": "Uncategorized"}


def wave_data_dir(wave="round1"):
    return waves.WAVES[wave]["data_dir"]


def plans_dir(ctx):
    """Stored action plans for the context's wave (round 1 = data/action_plans)."""
    return None if ctx is None or ctx.data_dir == DATA else os.path.join(ctx.data_dir, "action_plans")


@dataclass
class Ctx:
    """The data a report is built from, for one population (completed-only or all)."""
    comments: pd.DataFrame
    resp_scores: pd.DataFrame
    scores: pd.DataFrame
    scores_site: pd.DataFrame
    scores_dim: pd.DataFrame
    meta: dict
    completers_only: bool
    theme_friction_all: dict = field(default_factory=dict)
    intervals: pd.DataFrame = field(default_factory=pd.DataFrame)  # data/site_intervals*.csv
    data_dir: str = DATA               # the wave's data folder (round 1 = data/)


def make_context(comments_full, resp_scores_full, scores, meta, completers_only, data_dir=DATA):
    """Select the population and bundle everything the builders read."""
    k = "comp" if completers_only else "all"
    if completers_only:
        c = comments_full[comments_full["reached_end"] == 1].copy()
        r = resp_scores_full[resp_scores_full["reached_end"] == 1].copy()
    else:
        c, r = comments_full.copy(), resp_scores_full.copy()
    ctx = Ctx(comments=c, resp_scores=r, scores=scores[k], scores_site=scores[k + "_site"],
              scores_dim=scores[k + "_dim"], meta=meta, completers_only=bool(completers_only),
              intervals=scores.get(k + "_iv", pd.DataFrame()), data_dir=data_dir)
    ctx.theme_friction_all = _theme_friction_from(ctx.scores)
    return ctx


def load_context(completers_only=True, wave="round1"):
    """Convenience for scripts/tests: load one wave's data folder and build a Ctx."""
    if wave == "combined":
        return load_combined_context(completers_only)
    dd = wave_data_dir(wave)
    comments_full, meta, _gaps = load_all(dd)
    resp_scores_full, _emg = load_extra(dd)
    return make_context(comments_full, resp_scores_full, load_scores(dd), meta, completers_only, data_dir=dd)


def load_combined_context(completers_only=True):
    """Rounds 1 + 2 pooled (the combined portfolio card). Scores and intervals come from
    data/combined/ (`build_data.py --wave combined`); comments and respondent scores are read
    from each round's own folder — so tagging overrides saved in either round apply here too —
    restricted to that round's in-scope sites, tagged with their round, and given IDs that
    stay unique across rounds (waves.ID_OFFSET per source round)."""
    dd = wave_data_dir("combined")
    with open(os.path.join(dd, "meta.json")) as f:
        meta = json.load(f)
    cparts, rparts, round_index = [], [], {}
    for i, key in enumerate(waves.COMBINED_FROM):
        src = wave_data_dir(key)
        c, m, _gaps = load_all(src)
        r, _emg = load_extra(src)
        scope = set(m.get("ten_sites", []))
        c, r = c[c["site"].isin(scope)].copy(), r[r["site"].isin(scope)].copy()
        off = i * waves.ID_OFFSET
        if max(c["comment_id"].max(), r["respondent"].max()) >= waves.ID_OFFSET:
            raise ValueError(f"{key}: IDs reach waves.ID_OFFSET ({waves.ID_OFFSET:,}); raise it so rounds stay apart")
        label = waves.WAVES[key]["label"]
        c["survey_round"], r["survey_round"] = label, label
        c["comment_id"] = c["comment_id"] + off
        c["respondent"] = c["respondent"] + off
        r["respondent"] = r["respondent"] + off
        cparts.append(c); rparts.append(r)
        sd = load_scores(src)["comp_dim" if completers_only else "all_dim"]
        v = pd.to_numeric(sd.loc[sd["dimension"] == "OVERALL (equal)", "composite"], errors="coerce")
        round_index[label] = round(float(v.iloc[0]), 1) if len(v) else np.nan
    meta = {**meta, "round_index": round_index}   # each round's own average, for the card's note
    return make_context(pd.concat(cparts, ignore_index=True), pd.concat(rparts, ignore_index=True),
                        load_scores(dd), meta, completers_only, data_dir=dd)

# ---------------------------------------------------------------------------
# Palette
# ---------------------------------------------------------------------------
# Sentiment has its own blue / purple pair — red / amber / green are reserved for support status
SENT_COLORS = {"Positive": design.COLORS["--sent-pos"], "Neutral / Mixed": "#9AA0A6",
               "Negative": design.COLORS["--sent-neg"], "Junk / No comment": "#D9DCE1"}
GAP_SCHEME = "redyellowblue"  # high gap (under-supported) = red

# Map each rating item to the comment themes that explain it (for drill-down)
ITEM_THEME_MAP = {
    # Work Types
    "Focused individual work": ["Focus / Concentration", "Noise & Distraction", "Space Availability & Crowding"],
    "Tasks requiring discretion": ["Privacy & Confidentiality"],
    "Planned in-person meetings": ["Meeting & Conference Rooms", "In-Person / Team Presence"],
    "Informal or spontaneous collaboration": ["Collaboration Space", "In-Person / Team Presence"],
    "Working with others on shared": ["Collaboration Space", "Meeting & Conference Rooms"],
    "Virtual collaboration": ["AV / Video Conferencing", "Privacy & Confidentiality", "Noise & Distraction"],
    "Learning, training": ["Collaboration Space", "Meeting & Conference Rooms"],
    # Physical Space
    "spaces that support focused work": ["Focus / Concentration", "Noise & Distraction", "Space Availability & Crowding"],
    "spaces that support discretion": ["Privacy & Confidentiality"],
    "meeting and collaboration spaces": ["Meeting & Conference Rooms", "Collaboration Space"],
    "community spaces": ["Community & Events"],
    "Furniture comfort": ["Furniture & Ergonomics"],
    "personal wellbeing": ["Wellbeing / Wellness Spaces"],
    "Lighting comfort": ["Lighting"],
    "Thermal / temperature": ["Temperature / Thermal"],
    "navigating and finding spaces": ["Navigation / Wayfinding", "Desk Availability & Reservations"],
    # Workplace Services
    "Entry and reception": ["Reception & Entry"],
    "help resolving workplace": ["Support / Help Services", "Hardware (Monitors / Peripherals)", "Connectivity (WiFi / Login / Power)"],
    "community manager": ["Community & Events", "Support / Help Services"],
    "food and beverage": ["Food & Beverage", "Cost / Pricing"],
    "workplace support services": ["Support / Help Services", "Wellbeing / Wellness Spaces"],
    "Cleanliness and upkeep": ["Cleanliness & Upkeep"],
    "building operations": ["Building Operations", "Parking & Commute"],
    "Communication about workplace": ["Communication & Updates"],
    # Digital & Tech (agreement-only items)
    "connect and start working": ["Connectivity (WiFi / Login / Power)", "Hardware (Monitors / Peripherals)"],
    "Video conferencing and meeting room technology": ["AV / Video Conferencing", "Meeting & Conference Rooms"],
    "Workplace-provided hardware": ["Hardware (Monitors / Peripherals)"],
    "Digital collaboration tools": ["Software / Tools", "AV / Video Conferencing"],
    "Technical issues that affect my ability to work are resolved": ["Support / Help Services"],
    "Reservation tools are easy to use": ["Software / Tools", "Desk Availability & Reservations"],
}

def themes_for_item(item):
    for key, themes in ITEM_THEME_MAP.items():
        if key.lower() in str(item).lower():
            return themes
    return []

# ---------------------------------------------------------------------------
# Data loading (with overrides merged in)
# ---------------------------------------------------------------------------
def load_all(data_dir=DATA):
    comments = pd.read_csv(os.path.join(data_dir, "comments.csv"))
    with open(os.path.join(data_dir, "meta.json")) as f:
        meta = json.load(f)
    gaps = {
        "comp": pd.read_csv(os.path.join(data_dir, "gap_overall.csv")),
        "comp_site": pd.read_csv(os.path.join(data_dir, "gap_by_site.csv")),
    }
    for key, fn in [("all", "gap_overall_all.csv"), ("all_site", "gap_by_site_all.csv")]:
        p = os.path.join(data_dir, fn)
        gaps[key] = pd.read_csv(p) if os.path.exists(p) else gaps["comp" if key == "all" else "comp_site"]
    if "reached_end" not in comments.columns:
        comments["reached_end"] = 1
    # ensure override columns
    for col, default in [("themes_override",""),("sentiment_override",""),
                         ("junk_override",""),("notes",""),("reviewed",False)]:
        if col not in comments.columns:
            comments[col] = default
    comments["themes"] = comments["themes"].fillna("")
    # merge saved overrides
    ovp = os.path.join(data_dir, "overrides.csv")
    if os.path.exists(ovp):
        ov = pd.read_csv(ovp)
        comments = comments.drop(columns=[c for c in
                    ["themes_override","sentiment_override","junk_override","notes","reviewed"]
                    if c in comments.columns])
        comments = comments.merge(ov, on="comment_id", how="left")
    for col, default in [("themes_override",""),("sentiment_override",""),
                         ("junk_override",""),("notes",""),("reviewed",False)]:
        if col not in comments.columns:
            comments[col] = default
        comments[col] = comments[col].fillna(default)
    # effective values
    def eff_junk(r):
        o = str(r["junk_override"]).strip().lower()
        if o in ("true","yes","1"): return True
        if o in ("false","no","0"): return False
        return bool(r["is_junk"])
    comments["eff_junk"] = comments.apply(eff_junk, axis=1)
    comments["eff_sentiment"] = np.where(
        comments["sentiment_override"].astype(str).str.strip() != "",
        comments["sentiment_override"], comments["sentiment_label"])
    comments["eff_sentiment"] = np.where(comments["eff_junk"], "Junk / No comment",
                                         comments["eff_sentiment"])
    comments["eff_themes"] = np.where(
        comments["themes_override"].astype(str).str.strip() != "",
        comments["themes_override"], comments["themes"])
    return comments, meta, gaps


def load_scores(data_dir=DATA):
    """Official Tableau-spec scores (Friction/Composite/RYG) for both populations."""
    numcols = ["n", "mean_importance", "mean_support", "importance_100", "support_100",
               "composite", "friction", "friction_pct", "weight"]
    def rd(fn):
        p = os.path.join(data_dir, fn)
        if not os.path.exists(p):
            return pd.DataFrame()
        d = pd.read_csv(p)
        for c in numcols:
            if c in d.columns:
                d[c] = pd.to_numeric(d[c], errors="coerce")
        return d
    return {
        "comp": rd("scores_overall.csv"), "comp_site": rd("scores_by_site.csv"), "comp_dim": rd("scores_dimension.csv"),
        "all": rd("scores_overall_all.csv"), "all_site": rd("scores_by_site_all.csv"), "all_dim": rd("scores_dimension_all.csv"),
        "comp_iv": rd("site_intervals.csv"), "all_iv": rd("site_intervals_all.csv"),
    }


# ---------------------------------------------------------------------------
# Friction (Tableau spec) attributed to themes / categories — feeds priorities
# ---------------------------------------------------------------------------
def _theme_friction_from(sdf):
    tmp = defaultdict(list)
    if sdf is None or sdf.empty:
        return {}
    for _, r in sdf.iterrows():
        fr = r.get("friction")
        if pd.isna(fr) or pd.isna(pd.to_numeric(r.get("mean_importance"), errors="coerce")):
            continue   # agreement-only (Digital & Tech) items carry no comparable Friction
        for th in themes_for_item(r["item"]):
            tmp[th].append(float(fr))
    return {th: float(np.mean(v)) for th, v in tmp.items()}

def theme_friction_map(ctx, site=None):
    """Theme->Friction (0-100). Site-specific when a single site is selected."""
    scores_site, THEME_FRICTION_ALL = ctx.scores_site, ctx.theme_friction_all
    if site and not scores_site.empty and site in set(scores_site["site"]):
        m = _theme_friction_from(scores_site[scores_site["site"] == site])
        return {**THEME_FRICTION_ALL, **m}
    return THEME_FRICTION_ALL

def category_friction_map(tfric):
    tmp = defaultdict(list)
    for th, g in tfric.items():
        tmp[THEME_TO_CAT.get(th, "Uncategorized")].append(g)
    return {c: float(np.mean(v)) for c, v in tmp.items()}

def explode_level(df, level, exclude_generic=False):
    """Explode eff_themes to one row per theme; roll up to category if requested.
    exclude_generic drops taxonomy.GENERIC_THEMES before any roll-up — use it
    wherever themes are ranked or rolled up for priorities."""
    t = df.assign(_k=df["eff_themes"].str.split("|")).explode("_k")
    t["_k"] = t["_k"].str.strip()
    t = t[(t["_k"] != "") & (t["_k"] != "Unclassified")]
    if exclude_generic:
        t = t[~t["_k"].isin(GENERIC_THEMES)]
    if level == "Categories":
        t["_k"] = t["_k"].map(lambda x: THEME_TO_CAT.get(x, "Uncategorized"))
        t = t[t["_k"] != "Uncategorized"]
    # reset index: explode leaves duplicate labels, which break crosstab/alignment
    return t.rename(columns={"_k": "key"}).reset_index(drop=True)

def build_priority(df, level, tfric):
    """Rank themes/categories. Volume is PEOPLE (unique respondents) — one person can
    answer five open questions, so comment counts over-weight frequent writers; comment
    counts are kept as a secondary column. % negative is over UNIQUE comments (a comment
    with two themes in one category counts once for that category)."""
    real = df[~df["eff_junk"]]
    if real.empty:
        return pd.DataFrame()
    ex = explode_level(real, level, exclude_generic=True)
    fmap = category_friction_map(tfric) if level == "Categories" else tfric
    rows = []
    for k, gg in ex.groupby("key"):
        uniq = gg.drop_duplicates("comment_id")
        rows.append((k, gg["respondent"].nunique(), uniq["comment_id"].nunique(),
                     (uniq["eff_sentiment"] == "Negative").mean(), fmap.get(k, np.nan)))
    P = pd.DataFrame(rows, columns=["key", "people", "volume", "neg_share", "friction"])
    P["vol_norm"] = P["people"] / P["people"].max()
    fr = P["friction"].clip(lower=0)
    denom = fr.max() if fr.max() and fr.max() > 0 else 1.0
    fn = fr / denom
    P["fric_norm"] = fn.fillna(fn.median() if fn.notna().any() else 0.0)
    P["Priority"] = (0.40 * P["vol_norm"] + 0.35 * P["neg_share"] + 0.25 * P["fric_norm"]) * 100
    return P.sort_values("Priority", ascending=False)


def theme_stats(real, n_respondents):
    """Per-theme prevalence led by PEOPLE: people, % of respondents, comments, and the
    negative/positive shares over unique comments. Generic buckets excluded. Sorted by
    people (desc)."""
    tex = explode_level(real, "Themes", exclude_generic=True)
    if tex.empty:
        return pd.DataFrame(columns=["people", "pct_resp", "comments", "neg", "pos"])
    g = tex.groupby("key")
    st_ = pd.DataFrame({
        "people": g["respondent"].nunique(),
        "comments": g["comment_id"].nunique(),
        "neg": g["eff_sentiment"].apply(lambda s: (s == "Negative").mean()),
        "pos": g["eff_sentiment"].apply(lambda s: (s == "Positive").mean()),
    })
    st_["pct_resp"] = st_["people"] / max(1, int(n_respondents)) * 100
    return st_.sort_values(["people", "comments"], ascending=False)


def fmt_people(people, pct_resp, comments=None):
    """'N people (P% of respondents)' with comment count secondary."""
    s = f"{int(people):,} {'person' if int(people) == 1 else 'people'} ({pct_resp:.0f}% of respondents)"
    if comments is not None:
        s += f" · {int(comments):,} comments"
    return s


def exemplars(df, key, level, n=3):
    real = df[~df["eff_junk"]]
    if level == "Categories":
        mask = real["eff_themes"].apply(
            lambda s: any(THEME_TO_CAT.get(t.strip()) == key for t in str(s).split("|")
                          if t.strip() not in GENERIC_THEMES))
    else:
        mask = real["eff_themes"].str.contains(re.escape(key), na=False)
    sub = real[mask & (real["eff_sentiment"] == "Negative")]
    sub = sub[(sub["char_len"] >= 40) & (sub["char_len"] <= 280)]
    return sub.sort_values("sentiment_score").head(n)

# ---------------------------------------------------------------------------
# Extra data: respondent-level scores (key drivers) + emerging clusters
# ---------------------------------------------------------------------------
def load_extra(data_dir=DATA):
    try:
        rs = pd.read_csv(os.path.join(data_dir, "respondent_scores.csv"))
    except Exception:
        rs = pd.DataFrame()
    try:
        with open(os.path.join(data_dir, "emerging_themes.json")) as f:
            emg = json.load(f)
    except Exception:
        emg = []
    return rs, emg

SCORE_LABELS = {"Overall (all sections)": "composite", "Workspace support": "score_work",
                "Physical space": "score_space", "Services": "score_services",
                "Technology": "score_tech"}

def build_hotspots(comments_df, dim="site", min_n=40, min_lift=1.15, alpha=0.05):
    """Theme rates in a group significantly above the rest (two-proportion z-test)."""
    from scipy.stats import norm
    real = comments_df[~comments_df["eff_junk"]]
    ex = explode_level(real, "Themes", exclude_generic=True)
    org_tot = real["comment_id"].nunique()
    org_theme = ex.groupby("key")["comment_id"].nunique()
    grp_tot = real.groupby(dim)["comment_id"].nunique()
    rows = []
    for (g, th), gg in ex.groupby([dim, "key"]):
        n_g = int(grp_tot.get(g, 0))
        if n_g < min_n:
            continue
        x_g = gg["comment_id"].nunique()
        x_r = int(org_theme.get(th, 0)) - x_g
        n_r = org_tot - n_g
        if n_r <= 0:
            continue
        p_g, p_r = x_g / n_g, x_r / n_r
        org_rate = int(org_theme.get(th, 0)) / org_tot
        if p_g <= org_rate:
            continue
        pool = (x_g + x_r) / (n_g + n_r)
        se = np.sqrt(pool * (1 - pool) * (1 / n_g + 1 / n_r))
        z = (p_g - p_r) / se if se > 0 else 0.0
        pval = 1 - norm.cdf(z)
        lift = p_g / org_rate if org_rate > 0 else np.nan
        if lift >= min_lift and pval < alpha:
            rows.append((g, th, n_g, x_g, round(p_g * 100, 1),
                         round(org_rate * 100, 1), round(lift, 2), round(pval, 4)))
    return pd.DataFrame(rows, columns=[dim, "theme", "group_n", "mentions",
                        "group_rate", "org_rate", "lift", "p"]).sort_values("lift", ascending=False)

def _theme_sets(comments_df):
    real = comments_df[~comments_df["eff_junk"]]
    return real.groupby("respondent")["eff_themes"].apply(
        lambda s: set(t for t in "|".join(s).split("|")
                      if t and t != "Unclassified" and t not in GENERIC_THEMES))

def build_driver(comments_df, rs, score_col="composite"):
    """Association between raising a theme and an overall-agreement score (1–5).

    Compares people who raised the theme with OTHER COMMENTERS only — people who wrote
    nothing are excluded, because commenters as a group score lower than non-commenters
    and including them made almost every theme look like a drag. Returns the difference
    with a 95% Welch interval. This is an association, not a causal effect."""
    from scipy import stats
    if rs.empty or score_col not in rs.columns:
        return pd.DataFrame()
    d = rs.set_index("respondent").join(_theme_sets(comments_df).rename("ts"), how="inner")
    real = comments_df[~comments_df["eff_junk"]]
    d = d[d.index.isin(set(real["respondent"]))]          # commenters only
    d = d.dropna(subset=[score_col])
    N = len(d)
    themes = sorted({t for S in d["ts"].dropna() for t in S})
    rows = []
    for th in themes:
        has = d["ts"].apply(lambda S: isinstance(S, set) and th in S)
        a = d.loc[has, score_col].dropna()
        b = d.loc[~has, score_col].dropna()
        if len(a) < 20 or len(b) < 20:
            continue
        delta = a.mean() - b.mean()
        va, vb = a.var(ddof=1) / len(a), b.var(ddof=1) / len(b)
        se = float(np.sqrt(va + vb))
        df_w = (va + vb) ** 2 / (va ** 2 / (len(a) - 1) + vb ** 2 / (len(b) - 1))
        h = float(stats.t.ppf(0.975, df_w)) * se
        try:
            _, p = stats.ttest_ind(a, b, equal_var=False)
        except Exception:
            p = np.nan
        rows.append((th, len(a), round(a.mean(), 2), round(b.mean(), 2),
                     round(delta, 2), round(delta - h, 2), round(delta + h, 2), p,
                     round(delta * len(a) / N, 3)))
    return pd.DataFrame(rows, columns=["theme", "n", "sat_with", "sat_without",
                        "delta", "lo", "hi", "p", "impact"]).sort_values("impact")

def _norm_text(t):
    return re.sub(r"\s+", " ", str(t).strip().lower())[:90]

def select_quotes(real, key, level, kind, n, seen_ids, seen_texts):
    """Pick deduped, representative quotes for a theme/category.
    kind: 'critical' (most negative), 'representative' (typical negative), 'positive'."""
    if level == "Categories":
        mask = real["eff_themes"].apply(
            lambda s: any(THEME_TO_CAT.get(t.strip()) == key for t in str(s).split("|")
                          if t.strip() not in GENERIC_THEMES))
    else:
        mask = real["eff_themes"].str.contains(re.escape(key), na=False)
    pool = real[mask].copy()
    pool = pool[(pool["char_len"] >= 45) & (pool["char_len"] <= 300)]
    if kind == "positive":
        pool = pool[pool["eff_sentiment"] == "Positive"].sort_values("sentiment_score", ascending=False)
    else:
        pool = pool[pool["eff_sentiment"] == "Negative"]
        pool["_nth"] = pool["eff_themes"].str.count(r"\|") + 1  # fewer themes = more focused
        if kind == "representative":
            med = pool["sentiment_score"].median() if len(pool) else 0
            pool["_dist"] = (pool["sentiment_score"] - med).abs()
            pool = pool.sort_values(["_nth", "_dist", "char_len"])
        else:  # critical
            pool = pool.sort_values(["sentiment_score", "_nth"])
    out = []
    for _, r in pool.iterrows():
        nt = _norm_text(r["comment"])
        if r["comment_id"] in seen_ids or nt in seen_texts:
            continue
        seen_ids.add(r["comment_id"]); seen_texts.add(nt)
        out.append(r)
        if len(out) >= n:
            break
    return out

# RYG colors matching the official Tableau legend
RYG_HEX = {"Under Supported": design.COLORS["--st-under"], "Target": design.COLORS["--st-target"],
           "Over Supported": design.COLORS["--st-over"], "Agreement-only": design.COLORS["--st-na"]}
DIM_ORDER = {"Work Activity": 0, "Physical Feature": 1, "Service Level": 2, "Digital & Tech": 3}
# each dimension's single summary "agreement" question (Q8/Q12/Q16/Q19) -> respondent score column
DIM_TO_SCORECOL = {"Work Activity": "score_work", "Physical Feature": "score_space",
                   "Service Level": "score_services", "Digital & Tech": "score_tech"}

def item_status(r):
    """Official status for one item row: the stored `ryg` column from build_data.py
    (computed on unrounded means). This is the single source for item-level status —
    never recompute it from a rounded gap. Agreement-only items return "Agreement-only"."""
    v = r.get("ryg") if hasattr(r, "get") else None
    if isinstance(v, str) and v.strip():
        return v.strip()
    return "Agreement-only"


# --- Severity (added to, never replacing, the official status) ---------------------
# For Under Supported items, from the gap rounded to 1 dp:
SEVERITY_MODERATE_AT = -0.5    # -0.1 .. -0.4 -> slight
SEVERITY_SEVERE_AT = -1.0      # -0.5 .. -0.9 -> moderate; -1.0 or worse -> severe
LOW_SUPPORT_BELOW = 60.0       # Target items with Support (0–100) under this are flagged
SEV_SLIGHT, SEV_MODERATE, SEV_SEVERE = "slight", "moderate", "severe"
LOW_SUPPORT_LABEL = "On track, low support"


def item_severity(r):
    """{'severity', 'borderline', 'low_support'} for an item row with the stored status.
    severity: slight / moderate / severe for Under Supported items (else None);
    borderline: the paired gap's 95% interval includes 0;
    low_support: status is Target but Support is under LOW_SUPPORT_BELOW (0–100)."""
    status = item_status(r)
    out = {"severity": None, "borderline": False, "low_support": False}
    if status == "Under Supported":
        g = round(float(r["mean_support"]) - float(r["mean_importance"]), 1)
        out["severity"] = (SEV_SEVERE if g <= SEVERITY_SEVERE_AT else
                           SEV_MODERATE if g <= SEVERITY_MODERATE_AT else SEV_SLIGHT)
        lo, hi = r.get("gap_lo"), r.get("gap_hi")
        out["borderline"] = bool(pd.notna(lo) and pd.notna(hi) and lo <= 0 <= hi)
    elif status == "Target":
        sup = pd.to_numeric(r.get("support_100"), errors="coerce")
        out["low_support"] = bool(pd.notna(sup) and sup < LOW_SUPPORT_BELOW)
    return out


def status_words(r):
    """Status text for an item: official word + severity / borderline / low-support cue."""
    st_ = item_status(r)
    sv = item_severity(r)
    if sv["low_support"]:
        return LOW_SUPPORT_LABEL
    word = STATUS_WORD.get(st_, "")
    if sv["severity"]:
        word += f" · {sv['severity']}" + (" (borderline)" if sv["borderline"] else "")
    return word


def ryg_of(gap5):
    """RYG status from Support − Importance (1–5), per the Tableau spec thresholds.
    Use only for DIMENSION-level averages, which have no stored status; item rows
    must use item_status()."""
    if pd.isna(gap5):
        return "Agreement-only"
    if gap5 < -0.049:
        return "Under Supported"
    if gap5 > 1.5:
        return "Over Supported"
    return "Target"

# "What's working" rule (site card + action-plan payload)
STRENGTH_MIN_COMMENTS = 10     # a theme needs at least this many comments at the site
STRENGTH_MIN_POS_SHARE = 0.50  # ... a positive share of 50% or more
STRENGTH_MIN_THEMES = 2        # fewer qualifying themes -> fill from best-supported items

# --- Report-card grading (Composite 0–100 support score -> letter grade) -----
GRADE_BANDS = [(80, "A", "Excellent"), (72, "B", "Good"), (64, "C", "Fair"),
               (56, "D", "Needs Work"), (0, "F", "Poor")]
GRADE_HEX = {"A": "#1E7D32", "B": "#5A9E3A", "C": "#E0A400", "D": "#E67E22", "F": "#C0392B"}
# lay-language status words for the RYG classification (kept alongside the numbers)
STATUS_WORD = {"Under Supported": "Needs attention", "Target": "On track",
               "Over Supported": "Exceeds needs", "Agreement-only": "Agreement-based"}
# Digital & Tech is agreement-only (no Importance/Gap). Give it a real status from the
# 1–5 agreement level so a 4.0 vs a 3.6 is meaningful (net-agree = strong).
TECH_BANDS = [(4.0, "Strong", "#2E7D32"), (3.5, "Moderate", "#E0A400"), (0.0, "Needs attention", "#C0392B")]

def tech_status(mean_support_1to5):
    """(label, hex) for an agreement-based score on the 1–5 scale."""
    if pd.isna(mean_support_1to5):
        return ("—", "#999999")
    for lo, lab, hx in TECH_BANDS:
        if mean_support_1to5 >= lo:
            return (lab, hx)
    return ("Needs attention", "#C0392B")

def grade_of(score):
    """Return (letter, word, hex) for a 0–100 composite score."""
    if pd.isna(score):
        return ("—", "", "#999999")
    for lo, letter, word in GRADE_BANDS:
        if score >= lo:
            return (letter, word, GRADE_HEX[letter])
    return ("F", "Poor", GRADE_HEX["F"])

def vs_mark(site_val, org_val, thresh=2.0):
    """Professional vs-average indicator (▲/▼/~) with color — no emoji."""
    if pd.isna(site_val) or pd.isna(org_val):
        return ""
    d = site_val - org_val
    if d >= thresh:
        return f"<span style='color:#1E7D32'>&#9650; +{d:.0f}</span>"      # ▲
    if d <= -thresh:
        return f"<span style='color:#C0392B'>&#9660; {d:.0f}</span>"       # ▼
    return "<span style='color:#888'>&#8776; on par</span>"                # ≈

def _f1(v):
    """One-decimal, or em-dash for missing (agreement-only items carry no Importance/Gap)."""
    return "—" if pd.isna(v) else f"{v:.1f}"

def _gp(v):
    """Signed one-decimal gap, or em-dash for agreement-only items."""
    return "—" if pd.isna(v) else f"{v:+.1f}"

# --- Standing vs the company (replaces rank numbers and thirds) -------------------
# A site is Above / Below the company average only when the printed company value
# lies outside the site's 95% interval (respondent bootstrap, data/site_intervals.csv);
# otherwise it is In line. No ranks, no thirds.
STANDING_ABOVE, STANDING_INLINE, STANDING_BELOW = "Above", "In line with", "Below"
STANDING_SHORT = {STANDING_ABOVE: "Above", STANDING_INLINE: "In line", STANDING_BELOW: "Below"}
COMPANY_DEF = ("“Company” means the 10 in-scope sites pooled, in the selected population "
               "(completed responses or all responses).")


_ROUND1_WAVE = waves.wave_meta("round1", waves.ROUND1_SITES)


def wave_info(ctx):
    """The wave fields from meta.json (round 1 defaults when absent)."""
    return {**_ROUND1_WAVE, **((ctx.meta or {}).get("wave") or {})} if ctx is not None else dict(_ROUND1_WAVE)


def is_round1(ctx):
    return wave_info(ctx)["key"] == "round1"


def is_combined(ctx):
    """Rounds 1 + 2 pooled (the combined portfolio card)."""
    return wave_info(ctx)["key"] == "combined"


def combined_rounds_phrase(ctx):
    """'10 from Round 1, 30 from Round 2' — how the combined sites split by round."""
    sr = (ctx.meta or {}).get("site_round") or {}
    labels = list(dict.fromkeys(sr.values()))
    return ", ".join(f"{sum(1 for v in sr.values() if v == lab)} from {lab}" for lab in labels)


def bench_short(ctx):
    """Short benchmark name used beside numbers: 'company' / 'round 2 avg'."""
    w = wave_info(ctx)
    return "company" if w["key"] == "round1" else f"{w['label'].lower()} avg"


def bench_title(ctx):
    """Column-header / title form: 'Company' / 'Round 2 avg'."""
    b = bench_short(ctx)
    return b[0].upper() + b[1:]


def bench_the(ctx):
    """'the company' (round 1, unchanged wording) / 'the round 2 average'."""
    return "the company" if is_round1(ctx) else f"the {wave_info(ctx)['bench_noun']} average"


def not_asked_note(ctx):
    """Round 2 left two Service Level items unasked — say so wherever its scores print."""
    if ctx is not None and is_combined(ctx):
        return shared_items_note(ctx)
    na = ((ctx.meta or {}).get("items_not_asked") or []) if ctx is not None else []
    if not na:
        return ""
    names = "; ".join(f"“{_html.escape(i['item'])}” ({_html.escape(i['dimension'])})" for i in na)
    return (f" Not asked in {wave_info(ctx)['label']}: {names} — those dimensions average the items that were "
            f"asked, so they are not directly comparable with other rounds.")


def shared_items_note(ctx):
    """Combined card: items one round did not ask are left out for every site."""
    ns = (ctx.meta or {}).get("items_not_shared") or []
    if not ns:
        return ""
    names = " or ".join(f"“{_html.escape(i['item'])}”" for i in ns)
    dims = sorted({i["dimension"] for i in ns}, key=lambda d: DIM_ORDER.get(d, 9))
    n_items = len(ctx.scores) if ctx.scores is not None else 0
    asked = sorted({lab for i in ns for lab in i.get("asked_in", [])})
    missing = [lab for lab in (ctx.meta or {}).get("combined_from", []) if lab not in asked]
    who = " and ".join(missing) or "One round"
    return (f" {who} did not ask {names} ({_html.escape(', '.join(dims))}), so this card scores all "
            f"{len((ctx.meta or {}).get('ten_sites', []))} sites on the {n_items} items both rounds asked; a "
            f"{' and '.join(asked) or 'Round 1'} site's {_html.escape(', '.join(dims))} and Index can therefore "
            f"differ slightly from its own card.")


def company_def(ctx=None):
    w = wave_info(ctx)
    if w["key"] == "round1":
        return COMPANY_DEF
    if w["key"] == "combined":
        return (f"“Combined average” means the {w['scope_phrase']} pooled "
                f"({combined_rounds_phrase(ctx)}), in the selected population "
                f"(completed responses or all responses).")
    return (f"“{w['label']} average” means the {w['scope_phrase']} pooled, in the selected population "
            f"(completed responses or all responses). {w['label']} sites are compared only with each other.")


def standing_label(lo, hi, company):
    """Three-way standing from a 95% interval and the printed company value."""
    if any(pd.isna(v) for v in (lo, hi, company)):
        return None
    if company < lo:
        return STANDING_ABOVE
    if company > hi:
        return STANDING_BELOW
    return STANDING_INLINE


def standing_text(label, ctx=None):
    return f"{label} the {wave_info(ctx)['bench_noun']} average" if label else ""


def fmt_margin(est, margin, nd=0):
    """'68 ± 1' — margin shown at the same precision, never as ± 0."""
    if pd.isna(est):
        return "—"
    if pd.isna(margin):
        return f"{est:.{nd}f}"
    m = max(round(float(margin), nd), 10 ** -nd)
    return f"{est:.{nd}f} ± {m:.{nd}f}"


def company_value(ctx, measure):
    """The printed company value (1 decimal) for 'Index' or a dimension name."""
    sd = ctx.scores_dim
    if sd is None or sd.empty:
        return np.nan
    key = "OVERALL (equal)" if measure == "Index" else measure
    v = pd.to_numeric(sd.loc[sd["dimension"] == key, "composite"], errors="coerce")
    return round(float(v.iloc[0]), 1) if len(v) else np.nan


GOLD_MIN_VERIFIED = 30   # print an accuracy figure only once this many rows are human-verified
UNVALIDATED_NOTE = "Comment themes and sentiment are automated and not yet validated."


def tagging_accuracy_note():
    """Method-note sentence on comment-tagging accuracy: the verified gold-set figure
    when enough rows have been checked by a person, otherwise an explicit 'not yet
    validated'. Never quotes draft (AI-prefilled) labels as accuracy."""
    path = os.path.join(DATA, "gold", "gold_labels.csv")   # round 1 gold set; rules are shared
    try:
        import tools.eval_tagging as EV
        g = EV.load_gold(path)
        v = g[g["verified"]]
        if len(v) < GOLD_MIN_VERIFIED:
            return UNVALIDATED_NOTE
        res = EV.score(v, EV.load_rules())
        return (f"Comment themes and sentiment are automated; checked against {res['n']} comments labelled by a "
                f"person: theme F1 {res['micro']['f1']:.0%}, sentiment accuracy {res['sent_acc']:.0%}.")
    except Exception:
        return UNVALIDATED_NOTE


def company_comments(ctx):
    """Company = the 10 in-scope sites pooled, in the selected population (real comments)."""
    c = ctx.comments
    return c[c["site"].isin(ctx.meta.get("ten_sites", [])) & ~c["eff_junk"]]


def company_respondents(ctx):
    """Company = the 10 in-scope sites pooled, in the selected population (respondents)."""
    r = ctx.resp_scores
    return r[r["site"].isin(ctx.meta.get("ten_sites", []))] if len(r) else r


def site_interval(ctx, site, measure):
    iv = ctx.intervals
    if iv is None or iv.empty:
        return {"lo": np.nan, "hi": np.nan, "margin": np.nan, "se": np.nan}
    r = iv[(iv["site"] == site) & (iv["measure"] == measure)]
    if not len(r):
        return {"lo": np.nan, "hi": np.nan, "margin": np.nan, "se": np.nan}
    r = r.iloc[0]
    return {"lo": float(r["lo"]), "hi": float(r["hi"]), "margin": float(r["margin"]), "se": float(r["se"])}


def site_standing(ctx, site, measure):
    """{'lo','hi','margin','company','standing'} for a site's Index or dimension."""
    iv = site_interval(ctx, site, measure)
    comp = company_value(ctx, measure)
    return {**iv, "company": comp, "standing": standing_label(iv["lo"], iv["hi"], comp)}

def site_standings(ctx):
    """Per-site overall Index Score (unweighted mean of the four dimension composites,
    0–100 — this is what matches the Tableau deck) + per-dimension composites."""
    ss = ctx.scores_site
    res = {"overall": {}, "dims": {}}
    if ss is None or ss.empty:
        return res
    dimc = (ss.dropna(subset=["support_100"])
              .groupby(["site", "dimension"])["support_100"].mean().reset_index())
    for dim, g in dimc.groupby("dimension"):
        res["dims"][dim] = dict(zip(g["site"], g["support_100"]))
    for site, g in dimc.groupby("site"):
        dd = dict(zip(g["dimension"], g["support_100"]))
        if dd:
            res["overall"][site] = float(np.mean(list(dd.values())))  # unweighted = deck method
    return res

def agreement_sig(ctx, site, col, ten_sites=None):
    """A site's 1–5 summary-agreement score with its 95% margin (t-interval) against the
    company mean (10 sites pooled). Standing uses the same three-way rule as the Index:
    Above / Below only when the printed company mean (2 dp) lies outside the site's
    interval. `p` (one-sample t-test vs the company mean) is kept for the multiple-
    comparison check in the change report only — it is not printed on the card."""
    from scipy import stats
    resp_scores = ctx.resp_scores
    if resp_scores is None or resp_scores.empty or col not in resp_scores.columns:
        return None
    comp = company_respondents(ctx)
    a = pd.to_numeric(resp_scores.loc[resp_scores["site"] == site, col], errors="coerce").dropna()
    c = pd.to_numeric(comp[col], errors="coerce").dropna()
    sm = float(a.mean()) if len(a) else np.nan
    om = round(float(c.mean()), 2) if len(c) else np.nan
    out = {"n": int(len(a)), "site_mean": sm, "org_mean": om, "delta": sm - om,
           "margin": np.nan, "lo": np.nan, "hi": np.nan, "standing": None, "p": np.nan}
    if len(a) < 10:
        out["standing_note"] = "too few responses"
        return out
    se = float(a.std(ddof=1) / np.sqrt(len(a)))
    h = float(stats.t.ppf(0.975, len(a) - 1)) * se
    out.update(margin=h, lo=sm - h, hi=sm + h, standing=standing_label(sm - h, sm + h, om),
               p=float(stats.ttest_1samp(a, om).pvalue))
    return out

ATTRIBUTION_MIN_GROUP = 10   # show a writer's role only if at least this many site respondents share it
SMALL_COUNT = 5              # demographic counts under this print as "<5"
TECH_WATCH_BELOW = 3.5       # Digital & Tech items under this agreement (1–5) go on the watch line


def attributable_roles(ctx, site):
    rs = ctx.resp_scores
    if rs is None or rs.empty:
        return set()
    vc = rs[rs["site"] == site]["role"].dropna().astype(str).value_counts()
    return set(vc[vc >= ATTRIBUTION_MIN_GROUP].index)


def shown_role(role, roles_ok):
    """The role to print beside a comment, or '' when the group is too small to show."""
    r = "" if role is None or (isinstance(role, float) and np.isnan(role)) else str(role)
    return r if r in roles_ok else ""


def item_standing_vs_company(r, company_mean):
    """Standing of a site item's mean (1–5) vs the company mean, using its 95% t-interval
    (support_se from build_data). Used for agreement-only (Digital & Tech) items."""
    from scipy import stats
    se, n, m = r.get("support_se"), r.get("n"), r.get("mean_support")
    if any(pd.isna(x) for x in (se, n, m, company_mean)) or n < 2:
        return {"lo": np.nan, "hi": np.nan, "margin": np.nan, "standing": None}
    h = float(stats.t.ppf(0.975, int(n) - 1)) * float(se)
    return {"lo": m - h, "hi": m + h, "margin": h,
            "standing": standing_label(m - h, m + h, round(float(company_mean), 2))}


def themes_differ(ctx, site, alpha=0.05):
    """Themes whose share of PEOPLE at the site differs from the other in-scope sites beyond
    chance: two-proportion z-test per theme, Benjamini–Hochberg across themes."""
    from scipy.stats import norm
    comp = company_comments(ctx)
    resp = company_respondents(ctx)
    n1 = int((resp["site"] == site).sum()); n2 = int((resp["site"] != site).sum())
    if n1 < 10 or n2 < 10:
        return [], 0
    ex = explode_level(comp, "Themes", exclude_generic=True)
    rows = []
    for th, g in ex.groupby("key"):
        x1 = g[g["site"] == site]["respondent"].nunique(); x2 = g[g["site"] != site]["respondent"].nunique()
        p1, p2 = x1 / n1, x2 / n2
        pool = (x1 + x2) / (n1 + n2)
        se = np.sqrt(pool * (1 - pool) * (1 / n1 + 1 / n2))
        if se == 0:
            continue
        z = (p1 - p2) / se
        rows.append({"theme": th, "site_pct": p1 * 100, "other_pct": p2 * 100, "site_people": x1,
                     "p": float(2 * (1 - norm.cdf(abs(z))))})
    if not rows:
        return [], 0
    df = pd.DataFrame(rows).sort_values("p").reset_index(drop=True)
    m = len(df)
    df["q"] = (df["p"] * m / (df.index + 1)).iloc[::-1].cummin().iloc[::-1].clip(upper=1.0)   # BH
    sig = df[df["q"] < alpha].sort_values("site_pct", ascending=False)
    return sig.to_dict("records"), m


def demo_compact(vc, total, k=3):
    """'Associate 46% · Manager 21% · Director 12% · other 21%' — groups under SMALL_COUNT folded into other."""
    if not total:
        return ""
    big = vc[vc >= SMALL_COUNT]
    parts = [f"{_html.escape(str(g))} {v / total * 100:.0f}%" for g, v in big.head(k).items()]
    rest = total - int(big.head(k).sum())
    if rest > 0:
        pct = rest / total * 100
        parts.append("other <1%" if pct < 1 else f"other {pct:.0f}%")
    return " · ".join(parts)


def site_card_extras(ctx, site, data, real, roles_ok, seen_ids, seen_texts):
    """Phase 5 site-card pieces built on top of site_report_data."""
    out = {}
    ss = ctx.scores_site[ctx.scores_site["site"] == site].copy() if not ctx.scores_site.empty else pd.DataFrame()
    sc_all = ctx.scores.set_index("item") if not ctx.scores.empty else pd.DataFrame()
    TS = data.get("theme_stats", pd.DataFrame())
    n_resp = max(1, int(data.get("n_respondents") or 0))
    dims = ["Work Activity", "Physical Feature", "Service Level", "Digital & Tech"]
    areas = {a["dim"]: a for a in ((data.get("card") or {}).get("areas") or [])}
    # Importance vs Support by dimension: score ± margin, standing, k of n need attention, worst item
    dim_rows = []
    for dm in dims:
        it = ss[ss["dimension"] == dm] if len(ss) else pd.DataFrame()
        a = areas.get(dm, {})
        if not len(it):
            continue
        if dm == "Digital & Tech":
            need = int((it["mean_support"] < TECH_WATCH_BELOW).sum())
            worst = it.sort_values("mean_support").iloc[0]
            worst_txt = f"{worst['item']} (agreement {worst['mean_support']:.2f})"
            need_txt = f"{need} of {len(it)} items below {TECH_WATCH_BELOW} agreement"
        else:
            need = int((it["ryg"] == "Under Supported").sum())
            worst = it.sort_values("friction", ascending=False).iloc[0]
            worst_txt = f"{worst['item']} (Friction {worst['friction']:.0f})"
            need_txt = f"{need} of {len(it)} items need attention"
        dim_rows.append({"dim": dm, "score": a.get("score"), "margin": a.get("margin"),
                         "standing": a.get("standing"), "company": a.get("org"),
                         "need": need, "n_items": len(it), "need_txt": need_txt, "worst": worst_txt})
    out["dim_rows"] = dim_rows
    # Top priorities anchored on survey items: five highest-Friction (importance) items
    imp = ss[ss["mean_importance"].notna()] if len(ss) else pd.DataFrame()
    top = []
    for _, r in (imp.sort_values("friction", ascending=False).head(5).iterrows() if len(imp) else []):
        links = []
        for th in themes_for_item(r["item"]):
            if th in TS.index:
                links.append({"theme": th, "people": int(TS.at[th, "people"]),
                              "pct_resp": float(TS.at[th, "pct_resp"]), "neg": float(TS.at[th, "neg"])})
        quote = None
        for lk in sorted(links, key=lambda x: -x["people"]):
            qs = select_quotes(real, lk["theme"], "Themes", "representative", 1, seen_ids, seen_texts)
            if qs:
                q = qs[0]
                quote = {"theme": lk["theme"], "text": str(q["comment"]), "role": shown_role(q["role"], roles_ok)}
                break
        sv = item_severity(r)
        top.append({"item": r["item"], "dimension": r["dimension"], "friction": float(r["friction"]),
                    "friction_pct": float(r["friction_pct"]), "status": item_status(r),
                    "status_words": status_words(r), "severity": sv["severity"], "borderline": sv["borderline"],
                    "themes": links, "quote": quote})
    out["top_items"] = top
    # Technology watch: Digital & Tech items under 3.5 agreement or Below the company
    watch = []
    tech = ss[ss["mean_importance"].isna()] if len(ss) else pd.DataFrame()
    for _, r in tech.iterrows():
        comp_m = sc_all["mean_support"].get(r["item"], np.nan) if len(sc_all) else np.nan
        st_ = item_standing_vs_company(r, comp_m)
        if r["mean_support"] < TECH_WATCH_BELOW or st_["standing"] == STANDING_BELOW:
            watch.append({"item": r["item"], "mean": float(r["mean_support"]), "margin": st_["margin"],
                          "company": comp_m, "standing": st_["standing"]})
    out["tech_watch"] = watch
    # What comments add: every category, people / % negative / Friction / priority score
    out["comments_add"] = build_priority(ctx.comments[ctx.comments["site"] == site], "Categories",
                                         theme_friction_map(ctx, site))
    if len(out["comments_add"]):
        out["comments_add"]["pct_resp"] = out["comments_add"]["people"] / n_resp * 100
    out["differ"], out["differ_tested"] = themes_differ(ctx, site)
    # compact demographics
    out["demo_lines"] = {lab: demo_compact(vc, data.get("demo_total") or 0)
                         for lab, vc in (data.get("demographics") or {}).items()}
    plan = action_plan.load_plan(site, plans_dir(ctx)) or {}
    out["plan_top3"] = [p.get("name", "") for p in (plan.get("priorities") or [])[:3]]
    return out


def site_report_data(ctx, site):
    """All computed pieces for a site's report."""
    comments, scores_site, resp_scores = ctx.comments, ctx.scores_site, ctx.resp_scores
    scores, scores_dim, meta = ctx.scores, ctx.scores_dim, ctx.meta
    sc = comments[comments["site"] == site]
    real = sc[~sc["eff_junk"]].copy()
    n = len(real)
    data = {"site": site, "n": n}
    if n == 0:
        return data
    sent = real["eff_sentiment"].value_counts()
    data["neg"] = float((real["eff_sentiment"] == "Negative").mean() * 100)
    data["pos"] = float((real["eff_sentiment"] == "Positive").mean() * 100)
    data["neu"] = 100 - data["neg"] - data["pos"]
    # priorities (categories) + top themes
    n_resp_site = int((resp_scores["site"] == site).sum()) if not resp_scores.empty else 0
    data["n_respondents"] = n_resp_site
    data["n_commenters"] = int(real["respondent"].nunique())
    data["P"] = build_priority(sc, "Categories", theme_friction_map(ctx, site)).head(5)
    if len(data["P"]):
        data["P"]["pct_resp"] = data["P"]["people"] / max(1, n_resp_site) * 100
    # Theme prevalence is led by PEOPLE (unique respondents), comments secondary.
    # Generic buckets (taxonomy.GENERIC_THEMES) are hidden from every theme ranking on
    # the card; their comments still count toward sentiment and the comment appendix.
    tex = explode_level(real, "Themes", exclude_generic=True)
    TS = theme_stats(real, n_resp_site)
    data["theme_stats"] = TS
    data["top_themes"] = TS["people"].head(8)
    tsent, tpos, tvol = TS["neg"], TS["pos"], TS["comments"]

    def _row(t):
        return {"theme": t, "people": int(TS.at[t, "people"]), "pct_resp": float(TS.at[t, "pct_resp"]),
                "comments": int(TS.at[t, "comments"]), "neg": float(TS.at[t, "neg"]),
                "pos": float(TS.at[t, "pos"])}
    fixes = [_row(t) for t in TS.index if tvol[t] >= 5 and tsent[t] >= 0.45][:5]
    # What's working: the TRUE positive share (not 1 − negative). A theme qualifies with
    # enough comments, a positive majority, and more positive than negative comments.
    strengths = [_row(t) for t in TS.index
                 if tvol[t] >= STRENGTH_MIN_COMMENTS
                 and tpos[t] >= STRENGTH_MIN_POS_SHARE and tpos[t] > tsent[t]][:5]
    data["fixes"], data["strengths"] = fixes, strengths
    # official scores (Tableau spec) — only exist for the 10 in-scope sites
    ss = scores_site[scores_site["site"] == site].dropna(subset=["friction"]) if not scores_site.empty else pd.DataFrame()
    imp_items = ss[ss["mean_importance"].notna()] if len(ss) else pd.DataFrame()  # importance-based dims only
    data["under"] = imp_items.sort_values("friction", ascending=False).head(4) if len(imp_items) else pd.DataFrame()
    data["over"] = ss[ss["ryg"] == "Over Supported"].head(2) if len(ss) else pd.DataFrame()
    data["in_scope"] = len(ss) > 0
    # Importance vs Support DETAIL (1–5, Gap = Support − Importance) — the Tableau view.
    # Digital & Tech is agreement-only (no Importance rating): included here with its
    # Support/agreement score, and Gap/Status shown as "Agreement-based" rather than invented.
    det = ss.copy() if len(ss) else pd.DataFrame()
    if len(det):
        det["gap5"] = (det["mean_support"] - det["mean_importance"]).round(1) + 0.0  # NaN for Tech
        det["_o"] = det["dimension"].map(DIM_ORDER).fillna(9)
        # sort within a dimension by gap (importance dims) or by support (agreement-only Tech)
        det["_k"] = det["gap5"].where(det["gap5"].notna(), det["mean_support"] - 5.0)
        det = det.sort_values(["_o", "_k"], ascending=[True, False])
        dsum = det.groupby("dimension", sort=False).agg(
            mean_importance=("mean_importance", "mean"),
            mean_support=("mean_support", "mean")).reset_index()
        dsum["gap5"] = (dsum["mean_support"] - dsum["mean_importance"]).round(1) + 0.0
        dsum["_o"] = dsum["dimension"].map(DIM_ORDER).fillna(9)
        dsum = dsum.sort_values("_o")
        data["detail"], data["dim_summary"] = det, dsum
    else:
        data["detail"], data["dim_summary"] = pd.DataFrame(), pd.DataFrame()

    # Report card: dimension composites (0–100) -> grades, vs org average
    data["participation"] = int((resp_scores["site"] == site).sum()) if not resp_scores.empty else data["n"]
    data["all_participants"] = int(len(company_respondents(ctx)))
    # full comment log for the appendix (all real comments at this site)
    data["real_df"] = real[["respondent", "comment", "eff_sentiment", "eff_themes", "role"]].reset_index(drop=True)
    ten = meta.get("ten_sites", [])
    standings = site_standings(ctx)
    if len(ss):
        dcomp = ss.groupby("dimension")["support_100"].mean()
        orgd = scores_dim.set_index("dimension")["composite"] if not scores_dim.empty else pd.Series(dtype=float)
        # Overall PulsePoint Experience Index Score = unweighted mean of the four dimension
        # composites (0–100). This is the calculation that matches the Tableau deck.
        site_overall = float(dcomp.mean())
        o_st = site_standing(ctx, site, "Index")
        areas = []
        for dm in ["Work Activity", "Physical Feature", "Service Level", "Digital & Tech"]:
            if dm in dcomp.index:
                a_st = site_standing(ctx, site, dm)
                areas.append({"dim": dm, "score": float(dcomp[dm]), "org": a_st["company"],
                              "lo": a_st["lo"], "hi": a_st["hi"], "margin": a_st["margin"],
                              "standing": a_st["standing"]})
        ovals = [v for v in standings["overall"].values() if pd.notna(v)]
        data["card"] = {"overall": site_overall, "org_overall": o_st["company"],
                        "lo": o_st["lo"], "hi": o_st["hi"], "margin": o_st["margin"],
                        "standing": o_st["standing"], "areas": areas,
                        "dist_min": (min(ovals) if ovals else np.nan),
                        "dist_max": (max(ovals) if ovals else np.nan)}
    else:
        data["card"] = None
    # Strengths — best-supported items (mirror of the Friction chart), importance dims
    imp_ss = ss[ss["mean_importance"].notna()] if len(ss) else pd.DataFrame()
    data["top_support"] = (imp_ss.sort_values("support_100", ascending=False).head(4)
                           if len(imp_ss) else pd.DataFrame())
    # If comments give fewer than two clear strengths, fill "What's working" from the
    # best-supported survey items — labelled as ratings, never as comment shares.
    data["strength_items"] = []
    if len(strengths) < STRENGTH_MIN_THEMES and len(imp_ss):
        need = STRENGTH_MIN_THEMES - len(strengths)
        for _, r in imp_ss.sort_values("support_100", ascending=False).head(need).iterrows():
            data["strength_items"].append({"item": str(r["item"]), "dimension": str(r["dimension"]),
                                           "support_100": float(r["support_100"])})
    # Demographics — who responded at this site (counts + % of site)
    rs_site_all = resp_scores[resp_scores["site"] == site] if not resp_scores.empty else pd.DataFrame()
    demo = {}
    for lab, col in [("Role", "role"), ("Tenure", "tenure"), ("Hybrid category", "hybrid")]:
        if len(rs_site_all) and col in rs_site_all.columns:
            vc = rs_site_all[col].dropna().astype(str).value_counts()
            if len(vc):
                demo[lab] = vc
    data["demographics"] = demo
    data["demo_total"] = int(len(rs_site_all))
    # benchmark vs org: theme rate lift
    # share of RESPONDENTS raising each theme: site vs company (10 sites pooled)
    org_real = company_comments(ctx)
    org_n = max(1, len(company_respondents(ctx)))
    org_people = explode_level(org_real, "Themes", exclude_generic=True).groupby("key")["respondent"].nunique()
    data["bench"] = [(t, TS.at[t, "people"] / max(1, n_resp_site), org_people.get(t, 0) / org_n)
                     for t in TS.index[:6]]
    # satisfaction scores vs org
    rs_site = resp_scores[resp_scores["site"] == site]
    scoremap = {"Workspace": "score_work", "Physical space": "score_space",
                "Services": "score_services", "Technology": "score_tech", "Overall": "composite"}
    data["scores"] = []
    for lab, col in scoremap.items():
        if col in resp_scores.columns:
            sv = rs_site[col].mean(); ov = company_respondents(ctx)[col].mean()
            if pd.notna(sv):
                data["scores"].append((lab, float(sv), float(ov)))
    # --- Employee sentiment: the survey's own summary agreement questions (1–5) ------
    #     Each dimension has one summary Likert item (Q8/Q12/Q16/Q19). We surface them
    #     here with a site mean ± 95% margin and a standing vs the company (10 sites pooled).
    # Q16 (services block) and Q19 (technology block) carry identical wording in the export;
    # they are distinguished here by survey position, per confirmation to relabel by position.
    AGREE_Q = {
        "Work Activity": "“My workplace enables me to work productively” (Q8)",
        "Physical Feature": "“I feel comfortable and safe while working at the PulsePoint” (Q12)",
        "Service Level": "Overall ease of using the PulsePoint — Services (Q16)",
        "Digital & Tech": "Overall ease of using the PulsePoint — Technology (Q19)"}
    agreement = []
    for dm in ["Work Activity", "Physical Feature", "Service Level", "Digital & Tech"]:
        sig = agreement_sig(ctx, site, DIM_TO_SCORECOL[dm], ten)
        if sig is not None:
            agreement.append({"dim": dm, "q": AGREE_Q[dm], **sig})
    data["agreement"] = agreement
    data["sentiment_overall"] = agreement_sig(ctx, site, "composite", ten)
    # attach each dimension's summary-agreement score to the Dimension summary table
    if len(data["dim_summary"]):
        amap = {a["dim"]: a for a in agreement}
        ds = data["dim_summary"]
        ds["agree"] = ds["dimension"].map(lambda dm: amap.get(dm, {}).get("site_mean", np.nan))
        ds["agree_standing"] = ds["dimension"].map(lambda dm: amap.get(dm, {}).get("standing"))
    # verbatims: top themes -> representative negative quote each; + positives.
    # Attribution rule: a role is shown only when >= ATTRIBUTION_MIN_GROUP respondents at the
    # site share it; tenure is never shown beside a comment.
    roles_ok = attributable_roles(ctx, site)
    data["roles_ok"] = roles_ok
    seen_ids, seen_texts = set(), set()
    quotes = []
    for t in TS.index[:6]:
        qs = select_quotes(real, t, "Themes", "representative", 1, seen_ids, seen_texts)
        if qs:
            r = qs[0]
            # how many negative comments carry this theme (the quote is one of them) —
            # a count of the pool it was drawn from, not a claim that they say the same
            n_neg = int(((tex["key"] == t) & (tex["eff_sentiment"] == "Negative")).sum())
            quotes.append({"theme": t, "text": str(r["comment"]), "role": shown_role(r["role"], roles_ok),
                           "sentiment": r["eff_sentiment"], "n_negative_in_theme": n_neg})
        if len(quotes) >= 5:
            break
    data["quotes"] = quotes
    pos_quotes = []
    for t in [s["theme"] for s in strengths] or list(TS.index[:4]):
        qs = select_quotes(real, t, "Themes", "positive", 1, seen_ids, seen_texts)
        if qs:
            r = qs[0]
            pos_quotes.append({"theme": t, "text": str(r["comment"]), "role": shown_role(r["role"], roles_ok)})
        if len(pos_quotes) >= 2:
            break
    data["pos_quotes"] = pos_quotes
    # Extra evidence for the Operational Action Plan generator only (not rendered on the
    # card): a top-5 plan needs more candidate themes than the 5-item "fixes" list, real
    # example quotes for each, and the Digital & Tech items vs the company average.
    data["fix_candidates"] = [_row(t) for t in TS.index if tvol[t] >= 5 and tsent[t] >= 0.45][:10]
    cq_ids, cq_txt = set(), set()
    data["cand_quotes"] = [
        {"theme": t, "text": str(r["comment"]), "role": shown_role(r["role"], roles_ok),
         "sentiment": r["eff_sentiment"]}
        for t in [c["theme"] for c in data["fix_candidates"]]
        for r in select_quotes(real, t, "Themes", "representative", 2, cq_ids, cq_txt)]
    _tech = ss[ss["mean_importance"].isna()] if len(ss) else pd.DataFrame()
    _org_t = (scores.set_index("item")["mean_support"]
              if not scores.empty and "item" in scores.columns else pd.Series(dtype=float))
    data["tech_items"] = [(r["item"], float(r["mean_support"]), float(_org_t.get(r["item"], np.nan)))
                          for _, r in _tech.iterrows()]
    data.update(site_card_extras(ctx, site, data, real, roles_ok, seen_ids, seen_texts))
    return data

DIM_ABBR = {"Work Activity": "Work Activity", "Physical Feature": "Physical Feature",
            "Service Level": "Service Level", "Digital & Tech": "Digital & Tech"}

def html_to_pdf(html):
    """Render report HTML to PDF so the PDF export is identical to the HTML report.
    Tries browsers in order — the system Chrome, then Edge (no download, works on
    locked-down/corporate machines), then Playwright's bundled Chromium — and finally
    falls back to WeasyPrint."""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = None
            for _launch in (
                lambda: pw.chromium.launch(channel="chrome", args=["--no-sandbox"]),
                lambda: pw.chromium.launch(channel="msedge", args=["--no-sandbox"]),
                lambda: pw.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"]),
            ):
                try:
                    browser = _launch(); break
                except Exception:
                    continue
            if browser is not None:
                page = browser.new_page()
                page.set_content(html, wait_until="load")
                pdf = page.pdf(format="Letter", print_background=True, prefer_css_page_size=True,
                               margin={"top": "0", "bottom": "0", "left": "0", "right": "0"})
                browser.close()
                return pdf
    except Exception:
        pass
    try:
        from weasyprint import HTML as _WHTML
        return _WHTML(string=html).write_pdf()
    except Exception as exc:
        raise RuntimeError(
            "PDF export needs a browser. Easiest: download the HTML report and use your browser's "
            "Print → Save as PDF (identical output). To enable the in-app button, install Chrome or "
            f"Edge, or run `python -m playwright install chromium`. (renderer error: {exc})")

# ---------------------------------------------------------------------------
# HTML helpers shared by both cards (no images: bars are HTML with real text)
# ---------------------------------------------------------------------------
def status_html(status, words=None):
    """Status chip: colour from the support status only, always with a word + icon."""
    cls = design.STATUS_CLASS.get(status, "st-na")
    icon = design.STATUS_ICON.get(status, "")
    return f"<span class='st {cls}'>{icon} {_html.escape(words or STATUS_WORD.get(status, status))}</span>"


def tech_status_html(mean_1to5):
    lab, _hx = tech_status(mean_1to5)
    return f"<span class='st st-na'>◇ {_html.escape(lab)} (agreement)</span>"


def hbars(rows, vmax=100.0, axis=None):
    """rows: [(label_html, value, text)] -> HTML horizontal bars on a 0..vmax scale."""
    out = []
    for lab, v, txt in rows:
        w = 0 if pd.isna(v) else max(0.0, min(100.0, float(v) / vmax * 100))
        out.append(f"<div class='bar-row'><div class='bar-lab'>{lab}</div>"
                   f"<div class='bar-track' role='img' aria-label='{_html.escape(re.sub('<[^>]+>', '', txt))}'>"
                   f"<div class='bar-fill' style='width:{w:.1f}%'></div>"
                   f"<div class='bar-val' style='left:calc({w:.1f}% + 6px)'>{txt}</div></div></div>")
    ax = (f"<div class='bar-axis'><div></div><span><span>0</span><span>{axis}</span>"
          f"<span>{vmax:.0f}</span></span></div>") if axis else ""
    return f"<div class='bars'>{''.join(out)}{ax}</div>"


def _quote_html(q, extra=""):
    who = q.get("role") or ""
    meta = " · ".join(x for x in [_html.escape(who) if who else "", extra] if x)
    return f"<blockquote>{_html.escape(q['text'])}<cite>{meta}</cite></blockquote>"


SITE_CSS = """
 .hdr{display:flex;gap:16px;align-items:center;border:1px solid var(--rule);border-radius:10px;padding:12px 16px;
   background:var(--panel);margin:6px 0 10px}
 .hdr .t{font-size:14px;font-weight:700;color:var(--navy)} .hdr .s{font-size:13px;color:var(--ink-2)}
 .glance{border:1px solid var(--rule);border-radius:10px;padding:8px 14px 10px;margin-bottom:8px}
 .glance h2{margin-top:6px}
 .dimgrid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin:4px 0 8px}
 .dimbox{border:1px solid var(--rule);border-radius:8px;padding:6px 8px;text-align:center}
 .dimbox .n{font-size:11.5px;color:var(--ink-2)} .dimbox .v{font-size:20px;font-weight:800;color:var(--navy)}
 .dimbox .m{font-size:11.5px;color:var(--muted)}
 .g2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
 .glance .g2{grid-template-columns:3fr 2fr}
 table.compact td,table.compact th{padding:3px 6px;font-size:12px}
 table.compact .st{white-space:normal}
 .pri{border:1px solid var(--rule);border-radius:8px;padding:8px 12px;margin:8px 0}
 .pri .h{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}
 .pri .num{background:var(--navy);color:var(--on-navy);border-radius:50%;width:20px;height:20px;display:inline-flex;
   align-items:center;justify-content:center;font-size:11.5px;font-weight:700;flex:none}
 .pri .it{font-weight:700;color:var(--navy);font-size:13.5px}
 .pri ul{margin:4px 0 2px;padding-left:18px} .pri li{font-size:12.5px}
 ul.clist{margin:2px 0 6px;padding-left:18px} ul.clist li{font-size:12.5px;margin:3px 0}
 details.catblk{border:1px solid var(--rule);border-radius:7px;margin:6px 0;padding:2px 10px}
 details.catblk>summary{cursor:pointer;font-weight:700;color:var(--navy);padding:6px 0;font-size:13px}
 .demo{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
 @media print{ .glance{break-inside:avoid} .dimgrid{gap:4px} .pri{break-inside:avoid} }
"""


def _fric_txt(v):
    return '—' if pd.isna(v) else f'{v:.0f}'


def _lown_banner(ctx, n_resp):
    """Round 2+ cards flag sites below waves.LOW_N responses (round 1 cards are unchanged)."""
    W = wave_info(ctx)
    if W["key"] == "round1" or n_resp >= W.get("low_n", 30):
        return ""
    return (f"<div class='s'><b>Small sample:</b> {n_resp} respondents. Margins are wide, standings rarely move off "
            f"In line, and comment themes rest on a handful of people — read this card as indicative.</div>")


def build_site_report(ctx, site, data=None):
    """Self-contained HTML report card for one site (Nov 2026 layout)."""
    meta, completers_only = ctx.meta, ctx.completers_only
    d = data if data is not None else site_report_data(ctx, site)
    esc = _html.escape
    if d["n"] == 0:
        return f"<html><body style='font-family:sans-serif'><h2>{esc(site)}</h2><p>No comments for this site.</p></body></html>"
    cc = d.get("card") or {}
    pop = population_label(completers_only)
    n_resp, n_comm = d.get("n_respondents") or d.get("participation") or 0, d.get("n_commenters") or 0

    # 1. Header ------------------------------------------------------------------
    if cc:
        header = (f"<div class='hdr keep'><div class='badge' aria-label='Index score'>{cc['overall']:.0f}</div><div>"
                  f"<div class='t'>Overall PulsePoint Experience Index: {fmt_margin(cc['overall'], cc.get('margin'))} "
                  f"(0–100)</div>"
                  f"<div class='s'><span class='stand'>{esc(standing_text(cc.get('standing'), ctx))}</span> · {bench_short(ctx)} "
                  f"{cc['org_overall']:.1f} · 95% interval {cc['lo']:.1f}–{cc['hi']:.1f}</div>"
                  f"<div class='s'>{n_resp:,} respondents · {n_comm:,} people wrote {d['n']:,} comments · {esc(pop)}</div>"
                  f"{_lown_banner(ctx, n_resp)}"
                  f"</div></div>")
    else:
        header = (f"<div class='hdr'><div><div class='s'>Not one of the {wave_info(ctx)['scope_phrase']} — no official scores. "
                  f"{n_resp:,} respondents · {n_comm:,} people commented.</div></div></div>")

    # 2. At a glance -------------------------------------------------------------
    dimboxes = "".join(
        f"<div class='dimbox'><div class='n'>{esc(a['dim'])}</div><div class='v'>{a['score']:.0f}"
        f"<span style='font-size:13px;font-weight:600'> ± {max(round(a['margin']), 1) if pd.notna(a.get('margin')) else '—'}</span></div>"
        f"<div class='m'><b class='stand'>{esc(STANDING_SHORT.get(a.get('standing'), ''))}</b> · {bench_short(ctx)} {a['org']:.1f}</div></div>"
        for a in (cc.get("areas") or []))
    top3 = "".join(
        f"<tr><td>{esc(t['item'])}</td><td class='num'>{t['friction']:.0f}</td>"
        f"<td class='num'>{t['friction_pct']:.0f}%</td><td>{status_html(t['status'], t['status_words'])}</td></tr>"
        for t in d.get("top_items", [])[:3])
    best = d.get("top_support", pd.DataFrame())
    best3 = "".join(f"<tr><td>{esc(str(r['item']))}</td><td class='num'>{r['support_100']:.0f}</td></tr>"
                    for _, r in best.head(3).iterrows()) if len(best) else ""
    plan3 = d.get("plan_top3") or []
    plan_line = ("<p><b>Action plan priorities:</b> " + " · ".join(
        f"<a href='#plan'>{i}. {esc(n)}</a>" for i, n in enumerate(plan3, 1)) + "</p>") if plan3 else ""
    demo_line = "".join(f"<div><b>{esc(lab)}:</b> {txt}</div>" for lab, txt in (d.get("demo_lines") or {}).items() if txt)
    glance = (
        "<section class='glance'><h2>At a glance</h2>"
        f"<div class='dimgrid'>{dimboxes}</div>"
        "<div class='g2'>"
        "<div><h3>Highest Friction</h3><table class='compact'><thead><tr><th>Item</th><th class='num'>Friction</th>"
        f"<th class='num'>Under-supported</th><th>Status</th></tr></thead>{top3}</table></div>"
        "<div><h3>Best supported</h3><table class='compact'><thead><tr><th>Item</th><th class='num'>Support</th></tr>"
        f"</thead>{best3}</table></div></div>"
        f"{plan_line}<div class='note'>{demo_line}</div></section>")

    # 3. Importance vs Support -----------------------------------------------------
    dim_rows = "".join(
        f"<tr><td>{esc(r['dim'])}</td><td class='num'>{fmt_margin(r['score'], r['margin'])}</td>"
        f"<td>{esc(STANDING_SHORT.get(r['standing'], '—'))}</td><td>{esc(r['need_txt'])}</td>"
        f"<td>{esc(r['worst'])}</td></tr>" for r in d.get("dim_rows", []))
    det_rows = ""
    if len(d["detail"]):
        for dim in d["detail"]["dimension"].drop_duplicates():
            det_rows += f"<tr><th colspan='5'>{esc(dim)}</th></tr>"
            for _, r in d["detail"][d["detail"]["dimension"] == dim].iterrows():
                cell = (tech_status_html(r["mean_support"]) if pd.isna(r["gap5"])
                        else status_html(item_status(r), status_words(r)))
                det_rows += (f"<tr><td>{esc(str(r['item']))}</td><td class='num'>{_f1(r['mean_importance'])}</td>"
                             f"<td class='num'>{_f1(r['mean_support'])}</td><td class='num'>{_gp(r['gap5'])}</td>"
                             f"<td>{cell}</td></tr>")
    ivs = (
        "<h2>Importance vs. Support</h2>"
        "<table><thead><tr><th>Dimension</th><th class='num'>Score ± margin</th><th>Standing</th>"
        f"<th>Items needing attention</th><th>Worst item</th></tr></thead>{dim_rows}</table>"
        "<h3>By question</h3>"
        "<table><thead><tr><th>Question</th><th class='num'>Importance</th><th class='num'>Support</th>"
        f"<th class='num'>Gap</th><th>Status</th></tr></thead>{det_rows}</table>"
        "<p class='note'>Gap = Support − Importance (1–5). Status is the official support status: ▼ Needs attention "
        "(Under Supported) · ● On track (Target) · ▲ Exceeds needs (Over Supported). Needs-attention items carry a "
        "severity from the rounded gap (−0.1 to −0.4 slight, −0.5 to −0.9 moderate, −1.0 or worse severe) and are "
        "marked <i>borderline</i> when the gap's 95% interval includes 0; “On track, low support” = on track but "
        "Support under 60/100. Digital &amp; Tech has no Importance rating: ◇ shows its agreement band (Strong ≥ 4.0 · "
        "Moderate 3.5–3.9 · Needs attention &lt; 3.5).</p>")

    # 4. Associate sentiment -------------------------------------------------------
    AREA_SHORT2 = {"Work Activity": "Work Activity", "Physical Feature": "Physical space",
                   "Service Level": "Services", "Digital & Tech": "Technology"}

    def _sent_row(label, q, a, cls=""):
        sm, om = a.get("site_mean"), a.get("org_mean")
        if pd.isna(sm):
            return ""
        site_s = f"{sm:.2f} ± {a['margin']:.2f}" if pd.notna(a.get("margin")) else f"{sm:.2f}"
        stand = STANDING_SHORT.get(a.get("standing")) or a.get("standing_note", "")
        return (f"<tr{cls}><td>{label}</td><td>{esc(q)}</td><td class='num'>{site_s}</td>"
                f"<td class='num'>{'' if pd.isna(om) else f'{om:.2f}'}</td>"
                f"<td class='num'>{'' if pd.isna(om) else f'{sm - om:+.2f}'}</td><td class='stand'>{esc(stand)}</td></tr>")
    sent_rows = "".join(_sent_row(esc(AREA_SHORT2.get(a["dim"], a["dim"])), a.get("q", ""), a)
                        for a in d.get("agreement", []))
    so = d.get("sentiment_overall")
    if so:
        sent_rows += _sent_row("<b>Overall</b>", "Average of the four items", so)
    sentiment = (
        "<h2>Associate sentiment</h2>"
        "<table><thead><tr><th>Dimension</th><th>Summary question</th><th class='num'>Site ± margin</th>"
        f"<th class='num'>{bench_title(ctx)}</th><th class='num'>Difference</th><th>Standing</th></tr></thead>{sent_rows}</table>"
        f"<p class='note'>1–5 agreement. Standing: Above / Below when the {wave_info(ctx)['bench_noun']} mean lies outside the site's 95% "
        "interval; otherwise In line. Q16 = Services and Q19 = Technology by survey position.</p>")

    # 5. Top priorities anchored on survey items -----------------------------------
    pri = ""
    for i, t in enumerate(d.get("top_items", []), 1):
        links = "; ".join(f"{esc(l['theme'])} — {fmt_people(l['people'], l['pct_resp'])}" for l in t["themes"]) or "—"
        q = t.get("quote")
        qh = _quote_html(q, f"comment tagged {esc(q['theme'])}") if q else ""
        pri += (f"<div class='pri'><div class='h'><span class='num'>{i}</span><span class='it'>{esc(t['item'])}</span>"
                f"{status_html(t['status'], t['status_words'])}</div>"
                f"<ul><li>Friction <b>{t['friction']:.0f}</b>/100 · <b>{t['friction_pct']:.0f}% under-supported</b> "
                f"({esc(t['dimension'])})</li><li>Comment themes: {links}</li></ul>{qh}</div>")
    watch = d.get("tech_watch") or []
    watch_line = ("<p><b>Technology watch:</b> " + "; ".join(
        f"{esc(w['item'])} — agreement {w['mean']:.2f}" + (f" ± {w['margin']:.2f}" if pd.notna(w.get('margin')) else "")
        + (f", {bench_short(ctx)} {w['company']:.2f}" if pd.notna(w.get('company')) else "")
        + (f" ({esc(STANDING_SHORT.get(w['standing'], ''))})" if w.get("standing") else "")
        for w in watch) + "</p>") if watch else f"<p><b>Technology watch:</b> no Digital &amp; Tech item is below 3.5 or below {bench_the(ctx)}.</p>"
    CA = d.get("comments_add", pd.DataFrame())
    ca_rows = "".join(
        f"<tr><td>{esc(r['key'])}</td><td class='num'>{int(r['people']):,} ({r['pct_resp']:.0f}%)</td>"
        f"<td class='num'>{r['neg_share'] * 100:.0f}%</td>"
        f"<td class='num'>{_fric_txt(r['friction'])}</td>"
        f"<td class='num'>{r['Priority']:.0f}</td></tr>" for _, r in CA.iterrows()) if len(CA) else ""
    priorities = (
        "<h2>Top priorities — survey items</h2>"
        "<p class='note'>The five survey items with the highest Friction at this site, with the comment themes linked "
        "to each and one illustrative comment.</p>"
        f"{pri}{watch_line}"
        "<h3>What comments add — by category</h3>"
        "<table><thead><tr><th>Category</th><th class='num'>People (% of respondents)</th><th class='num'>% negative</th>"
        f"<th class='num'>Friction</th><th class='num'>Score</th></tr></thead>{ca_rows}</table>"
        "<p class='note'>Score = 40% people raising it + 35% share of comments negative + 25% Friction (each rescaled). "
        "Generic praise / dissatisfaction buckets are excluded.</p>")

    # 6. What needs attention / What's working ---------------------------------------
    fix_rows = "".join(f"<li><b>{esc(f['theme'])}</b> — {fmt_people(f['people'], f['pct_resp'], f['comments'])}, "
                       f"{f['neg'] * 100:.0f}% negative</li>" for f in d["fixes"]) or "<li>No clearly negative themes.</li>"
    str_rows = "".join(f"<li><b>{esc(s['theme'])}</b> — {fmt_people(s['people'], s['pct_resp'], s['comments'])}, "
                       f"{s['pos'] * 100:.0f}% positive</li>" for s in d["strengths"])
    str_rows += "".join(f"<li><b>{esc(si['item'])}</b> — survey rating: support {si['support_100']:.0f}/100 "
                        f"(best-supported item)</li>" for si in d.get("strength_items", []))
    attention = (f"<div class='g2'><div><h2>What needs attention</h2><ul>{fix_rows}</ul></div>"
                 f"<div><h2>What's working</h2><ul>{str_rows or '<li>No clearly positive themes.</li>'}</ul></div></div>")

    # 7. Themes that differ here ------------------------------------------------------
    dif = d.get("differ") or []
    if dif:
        dif_rows = "".join(
            f"<tr><td>{esc(x['theme'])}</td><td class='num'>{x['site_pct']:.0f}%</td><td class='num'>{x['other_pct']:.0f}%</td>"
            f"<td>{'more common here' if x['site_pct'] > x['other_pct'] else 'less common here'}</td></tr>" for x in dif)
        differ = ("<h2>Themes that differ here</h2><table><thead><tr><th>Theme</th><th class='num'>Here (% of respondents)</th>"
                  f"<th class='num'>Other 9 sites</th><th></th></tr></thead>{dif_rows}</table>"
                  f"<p class='note'>Only themes whose share of people differs from the other in-scope sites beyond chance "
                  f"(two-proportion test, Benjamini–Hochberg across {d.get('differ_tested', 0)} themes, q &lt; 0.05).</p>")
    else:
        differ = ("<h2>Themes that differ here</h2><p>No theme's share of people differs from the other in-scope "
                  "sites beyond chance.</p>")

    # 8. Operational Action Plan ------------------------------------------------------
    plan_html = action_plan.render_action_plan_html(action_plan.load_plan(site, plans_dir(ctx)))
    plan_html = f"<div id='plan'>{plan_html}</div>" if plan_html else ""

    # 9. In their words ---------------------------------------------------------------
    def _nq(q):
        n_neg = q.get("n_negative_in_theme", 0)
        tag = (f"one of {n_neg:,} negative comments tagged {esc(q['theme'])}" if n_neg > 1 else esc(q["theme"]))
        return _quote_html(q, tag)
    words = ("<h2>In their words</h2>" + ("".join(_nq(q) for q in d["quotes"]) or "<p>No representative quotes.</p>")
             + "".join(_quote_html(q, f"{esc(q['theme'])} · positive") for q in d.get("pos_quotes", [])))

    # 10. All comments (HTML only) ----------------------------------------------------
    appendix = ""
    rdf = d.get("real_df")
    roles_ok = d.get("roles_ok", set())
    if rdf is not None and len(rdf):
        ex = rdf.assign(_cat=rdf["eff_themes"].str.split("|")).explode("_cat")
        ex["_cat"] = ex["_cat"].str.strip().map(lambda t: THEME_TO_CAT.get(t, "Uncategorized"))
        ex = ex[ex["_cat"] != "Uncategorized"].drop_duplicates(subset=["respondent", "comment", "_cat"])
        for cat in [c for c in (meta.get("categories") or []) if c in set(ex["_cat"])]:
            sub = ex[ex["_cat"] == cat]
            groups = ""
            for sname, scls in (("Negative", "sent-neg"), ("Neutral / Mixed", "sent-neu"), ("Positive", "sent-pos")):
                ssub = sub[sub["eff_sentiment"] == sname]
                if not len(ssub):
                    continue
                lis = "".join(
                    f"<li>{esc(str(r['comment']))}"
                    + (f" <span class='note'>— {esc(shown_role(r['role'], roles_ok))}</span>"
                       if shown_role(r["role"], roles_ok) else "") + "</li>"
                    for _, r in ssub.iterrows())
                groups += f"<div class='{scls}' style='font-size:12px;margin-top:6px'>{sname} · {len(ssub)}</div><ul class='clist'>{lis}</ul>"
            appendix += f"<details class='catblk'><summary>{esc(cat)} ({len(sub)})</summary>{groups}</details>"
    allc = ("<section class='screen-only'><h2>All comments by category</h2>"
            "<p class='note'>Every comment at this site, by category then sentiment. Click a category to expand. A comment "
            "that touches more than one category appears under each.</p>"
            f"{appendix or '<p>No comments to list.</p>'}</section>"
            "<p class='print-only note'>The full list of comments by category is in the HTML version of this card "
            "(left out of print and PDF).</p>")

    # 11. Full demographics -----------------------------------------------------------
    demo = d.get("demographics") or {}
    dt = d.get("demo_total") or 0
    cols = ""
    for label, vc in demo.items():
        rows = "".join(
            f"<tr><td>{esc(str(k))}</td><td class='num'>{'&lt;5' if v < SMALL_COUNT else int(v)}</td>"
            f"<td class='num'>{'' if v < SMALL_COUNT else f'{v / dt * 100:.0f}%'}</td></tr>" for k, v in vc.items())
        cols += (f"<div><table class='compact'><thead><tr><th>{esc(label)}</th><th class='num'>#</th>"
                 f"<th class='num'>%</th></tr></thead>{rows}</table></div>")
    demos = (f"<h2>Respondent profile</h2><div class='demo'>{cols}</div>"
             f"<p class='note'>{dt:,} respondents at this site; counts under {SMALL_COUNT} print as “&lt;{SMALL_COUNT}” "
             f"with the percentage left blank.</p>") if cols else ""

    # 12. Method note -------------------------------------------------------------------
    foot = (f"<div class='foot'><b>Data source &amp; method.</b> PulsePoint survey export"
            f"{'' if is_round1(ctx) else ' (' + wave_info(ctx)['label'] + ')'} · {esc(pop)} · "
            f"{wave_info(ctx)['scope_phrase']}. Support responses map to 0–100; each dimension is the average of its items; the Overall PulsePoint "
            f"Experience Index is the <b>unweighted</b> average of the four Dimension Scores — the same calculation as the "
            f"Tableau deck. ± is the 95% margin from resampling this site's respondents (2,000 resamples). Friction and "
            f"status per the official Tableau spec. Theme prevalence counts people (one person can answer five open "
            f"questions); comment counts are secondary. Themes come from a keyword taxonomy ({N_THEMES} themes across "
            f"{N_CATEGORIES} categories, <code>taxonomy.py</code>). A comment shows the writer's role only when at least "
            f"{ATTRIBUTION_MIN_GROUP} respondents at the site share it; tenure is never shown beside a comment. "
            f"{company_def(ctx)}{not_asked_note(ctx)} {tagging_accuracy_note()}</div>")

    css = design.stylesheet(SITE_CSS + action_plan.ACTION_PLAN_CSS)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>PulsePoint — {esc(site)}</title>
<style>{css}</style></head><body>
<h1>PulsePoint Experience — {esc(site)}</h1>
<div class="sub">Workplace experience report card · {esc(pop)}</div>
{header}
{glance}
{ivs}
{sentiment}
{priorities}
{attention}
{differ}
{plan_html}
{words}
{allc}
{demos}
{foot}
</body></html>"""


def build_site_pdf(ctx, site, data=None):
    """PDF export = an exact render of the HTML site report (identical content and layout)."""
    return html_to_pdf(build_site_report(ctx, site, data))

def build_site_pptx(ctx, sites, get_data=None):
    """One slide per site carrying the same numbers and labels as the site card:
    Index ± margin and standing, dimension scores, the five highest-Friction items with
    severity, the Technology watch line, and quotes under the attribution rule."""
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from pptx.dml.color import RGBColor
    get_data = get_data or (lambda s: site_report_data(ctx, s))
    NAVY, MUTED = RGBColor(0x1F, 0x2D, 0x5A), RGBColor(0x55, 0x60, 0x7A)
    prs = Presentation()
    prs.slide_width = Inches(13.33); prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    def text(slide, x, y, w, h, s, size=12, bold=False, color=None):
        tf = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h)).text_frame
        tf.word_wrap = True
        tf.text = s
        p = tf.paragraphs[0]; p.font.size = Pt(size); p.font.bold = bold
        if color is not None:
            p.font.color.rgb = color
        return tf

    def table(slide, x, y, w, rows, widths, size=10):
        tb = slide.shapes.add_table(len(rows), len(rows[0]), Inches(x), Inches(y), Inches(w),
                                    Inches(0.3 * len(rows))).table
        for j, wd in enumerate(widths):
            tb.columns[j].width = Inches(wd)
        for i, row in enumerate(rows):
            for j, v in enumerate(row):
                c = tb.cell(i, j); c.text = str(v)
                for p in c.text_frame.paragraphs:
                    p.font.size = Pt(size); p.font.bold = (i == 0)
        return tb

    for site in sites:
        d = get_data(site)
        s = prs.slides.add_slide(blank)
        text(s, 0.4, 0.2, 12.5, 0.6, f"PulsePoint — {site}", 26, True, NAVY)
        if d["n"] == 0 or not d.get("card"):
            continue
        cc = d["card"]
        text(s, 0.4, 0.85, 12.5, 0.4,
             f"Index {fmt_margin(cc['overall'], cc.get('margin'))} · {standing_text(cc.get('standing'), ctx)} "
             f"({bench_short(ctx)} {cc['org_overall']:.1f}) · {d.get('n_respondents', 0):,} respondents · "
             f"{d.get('n_commenters', 0):,} people commented · {population_label(ctx.completers_only)}", 13, False, MUTED)
        rows = [["Dimension", "Score ± margin", "Standing", "Items needing attention"]]
        rows += [[r["dim"], fmt_margin(r["score"], r["margin"]), STANDING_SHORT.get(r["standing"], "—"), r["need_txt"]]
                 for r in d.get("dim_rows", [])]
        table(s, 0.4, 1.4, 6.2, rows, [1.6, 1.3, 0.9, 2.4])
        rows = [["Highest-Friction item", "Friction", "Under-supported", "Status"]]
        rows += [[t["item"], f"{t['friction']:.0f}", f"{t['friction_pct']:.0f}%", t["status_words"]]
                 for t in d.get("top_items", [])]
        table(s, 6.9, 1.4, 6.0, rows, [3.0, 0.8, 1.0, 1.2], size=9)
        watch = d.get("tech_watch") or []
        text(s, 0.4, 3.35, 6.2, 0.6, "Technology watch: " + (
            "; ".join(f"{w['item'][:60]} — {w['mean']:.2f}"
                      + (f" ({STANDING_SHORT.get(w['standing'], '')})" if w.get("standing") else "") for w in watch)
            if watch else f"no Digital & Tech item below 3.5 or below {bench_the(ctx)}."), 10, False, MUTED)
        qtf = text(s, 0.4, 4.4, 12.5, 2.8, "In their words", 12, True, NAVY)
        for q in d["quotes"][:3]:
            p = qtf.add_paragraph()
            who = f" — {q['role']}" if q.get("role") else ""
            p.text = f"“{q['text'][:220]}”{who} · {q['theme']}"
            p.font.size = Pt(10); p.font.color.rgb = RGBColor(0x33, 0x41, 0x5C)
    buf = io.BytesIO(); prs.save(buf)
    return buf.getvalue()


# ===========================================================================
# PORTFOLIO — "10 PulsePoints Report Card" (roll-up across the in-scope sites)
# ===========================================================================
def portfolio_data(ctx):
    """Roll-up data for the 10-site portfolio report card."""
    meta, scores_dim, scores = ctx.meta, ctx.scores_dim, ctx.scores
    resp_scores, comments = ctx.resp_scores, ctx.comments
    ten = meta.get("ten_sites", [])
    dd = {}
    sd = scores_dim if scores_dim is not None else pd.DataFrame()
    def _dim_val(name):
        if not sd.empty and (sd["dimension"] == name).any():
            return float(pd.to_numeric(sd.loc[sd["dimension"] == name, "composite"], errors="coerce").iloc[0])
        return np.nan
    dd["comp_index"] = _dim_val("OVERALL (equal)")
    dims = ["Work Activity", "Physical Feature", "Service Level", "Digital & Tech"]
    dd["dim_comp"] = {dm: _dim_val(dm) for dm in dims}
    # per-site index with margin + standing; alphabetical everywhere (no rank)
    stand = site_standings(ctx)
    overalls = stand["overall"]
    board = []
    for site, idx in sorted(overalls.items(), key=lambda kv: kv[0]):
        st_ = site_standing(ctx, site, "Index")
        board.append({"site": site, "index": idx, "margin": st_["margin"], "lo": st_["lo"],
                      "hi": st_["hi"], "standing": st_["standing"]})
    dd["board"] = board
    dd["dim_by_site"] = stand["dims"]
    # company dimension gaps (Importance vs Support, 1–5) from item-level scores
    sc = scores if scores is not None else pd.DataFrame()
    gaps = []
    if not sc.empty:
        for dm in dims:
            sub = sc[sc["dimension"] == dm]
            if not len(sub):
                continue
            mi = pd.to_numeric(sub["mean_importance"], errors="coerce").mean()
            ms = pd.to_numeric(sub["mean_support"], errors="coerce").mean()
            gaps.append({"dim": dm, "imp": mi, "sup": ms,
                         "gap": (ms - mi) if pd.notna(mi) else np.nan,
                         "support100": dd["dim_comp"].get(dm, np.nan)})
    dd["dim_gaps"] = gaps
    # per-site associate sentiment (composite 1–5) + company
    rs = company_respondents(ctx)
    dd["comp_sentiment"] = float(rs["composite"].mean()) if len(rs) else np.nan
    dd["sent_by_site"] = {s: float(g["composite"].mean()) for s, g in rs.groupby("site")} if len(rs) else {}
    dd["n_participants"] = int(len(rs)); dd["n_sites"] = len(board)
    dd["n_by_site"] = rs.groupby("site").size().astype(int).to_dict() if len(rs) else {}
    # company friction items + strengths
    if not sc.empty:
        imp_items = sc[pd.to_numeric(sc["mean_importance"], errors="coerce").notna()].copy()
        imp_items["friction"] = pd.to_numeric(imp_items["friction"], errors="coerce")
        dd["friction"] = imp_items.sort_values("friction", ascending=False).head(6)[
            ["dimension", "item", "friction", "friction_pct"]].to_dict("records")
        sc2 = sc.copy(); sc2["support_100"] = pd.to_numeric(sc2["support_100"], errors="coerce")
        dd["strength"] = sc2.sort_values("support_100", ascending=False).head(6)[
            ["dimension", "item", "support_100"]].to_dict("records")
    else:
        dd["friction"] = []; dd["strength"] = []
    # open-ended: company comment sentiment + top themes + site×theme
    real10 = company_comments(ctx)
    dd["n_comments"] = int(len(real10)); dd["n_commenters"] = int(real10["respondent"].nunique())
    dd["pos"] = float((real10["eff_sentiment"] == "Positive").mean() * 100) if len(real10) else 0.0
    dd["neg"] = float((real10["eff_sentiment"] == "Negative").mean() * 100) if len(real10) else 0.0
    dd["neu"] = 100 - dd["pos"] - dd["neg"]
    # theme prevalence by PEOPLE (share of respondents), comments secondary
    tex = explode_level(real10, "Themes", exclude_generic=True)
    TS = theme_stats(real10, len(rs))
    tops = list(TS.index[:8])
    dd["top_themes"] = [{"theme": t, "people": int(TS.at[t, "people"]), "pct": float(TS.at[t, "pct_resp"]),
                         "n": int(TS.at[t, "comments"]), "neg": float(TS.at[t, "neg"] * 100)}
                        for t in tops]
    site_resp = rs.groupby("site").size()
    dd["site_theme_themes"] = tops
    dd["site_theme"] = {b["site"]: {t: (tex[(tex["site"] == b["site"]) & (tex["key"] == t)]["respondent"].nunique()
                                        / max(1, int(site_resp.get(b["site"], 0))) * 100) for t in tops}
                        for b in board}
    # company demographics
    demo = {}
    for lab, col in [("Role", "role"), ("Tenure", "tenure"), ("Hybrid category", "hybrid")]:
        if len(rs) and col in rs.columns:
            vc = rs[col].dropna().astype(str).value_counts()
            if len(vc):
                demo[lab] = vc
    dd["demographics"] = demo
    # company interval + company dimension rows (same shape as the site card's)
    civ = ctx.intervals[ctx.intervals["site"] == wave_info(ctx)["company_row"]].set_index("measure") \
        if ctx.intervals is not None and len(ctx.intervals) else pd.DataFrame()
    dd["comp_margin"] = float(civ.at["Index", "margin"]) if "Index" in civ.index else np.nan
    dim_rows = []
    for dm in dims:
        it = sc[sc["dimension"] == dm] if not sc.empty else pd.DataFrame()
        if not len(it):
            continue
        if dm == "Digital & Tech":
            need = int((it["mean_support"] < TECH_WATCH_BELOW).sum())
            worst = it.sort_values("mean_support").iloc[0]
            worst_txt = f"{worst['item']} (agreement {worst['mean_support']:.2f})"
            need_txt = f"{need} of {len(it)} items below {TECH_WATCH_BELOW} agreement"
        else:
            need = int((it["ryg"] == "Under Supported").sum())
            worst = it.sort_values("friction", ascending=False).iloc[0]
            worst_txt = f"{worst['item']} (Friction {worst['friction']:.0f})"
            need_txt = f"{need} of {len(it)} items need attention"
        dim_rows.append({"dim": dm, "score": dd["dim_comp"].get(dm, np.nan),
                         "margin": float(civ.at[dm, "margin"]) if dm in civ.index else np.nan,
                         "need_txt": need_txt, "worst": worst_txt})
    dd["dim_rows"] = dim_rows
    dd["dim_standing"] = {dm: {b["site"]: site_standing(ctx, b["site"], dm)["standing"] for b in board} for dm in dims}
    return dd

# --- Question-level detail grid (30 questions × 10 sites, all four metrics/cell) ----
SITE_SHORT = {
    "CA-Woodland Hills": "WH", "FL-Miami": "MIA", "FL-Tampa": "TPA", "GA-Atlanta": "ATL",
    "IL-Chicago-Willis Tower": "CHI", "IN-Indianapolis": "IND", "NY-New York (Penn1)": "NYC",
    "OH-Mason": "MSN", "VA-Norfolk": "NOR", "VA-Richmond": "RIC",
    # round 2
    "CT-Wallingford": "WAL", "NY-Latham": "LAT", "KY-Louisville": "LOU", "MO-St. Louis": "STL",
    "MN-Mendota Heights": "MEN", "GA-Columbus": "COL", "FL-Lake Mary": "LKM", "WI-Waukesha": "WAU",
    "NJ-Iselin": "ISE", "IL-Chicago-Bryn Mawr": "BRM", "NH-Manchester": "MAN", "TN-Nashville": "NAS",
    "CA-Costa Mesa": "CMA", "MD-Hanover": "HAN", "NC-Durham": "DUR", "NV-Las Vegas-Russell": "LVR",
    "NY-Lake Success": "LKS", "DE-Wilmington": "WIL", "MA-Woburn": "WOB", "NV-Las Vegas-Maryland Pkwy": "LVM",
    "VA-Ashburn": "ASH", "CA-Walnut Creek": "WCR", "LA-Harvey": "HAR", "CT-Rocky Hill": "RKH",
    "WA-Seattle": "SEA", "NC-Winston-Salem": "WSA", "IA-Urbandale": "URB", "KS-Overland Park": "OVP",
    "DC-Washington": "DCW", "PA-Seven Fields": "SVF",
}
QGRID_MAX_COLS = 15   # wider portfolios split the question grid into several tables
def _short(site):
    return SITE_SHORT.get(site, "".join(w[:1] for w in re.split(r"[ \-]+", str(site))[:3]).upper())


def _seq_class(v, vmin, vmax):
    """Index into the sequential scale (design.SEQ_STEPS) for a value."""
    if pd.isna(v):
        return None
    k = int((float(v) - vmin) / max(1e-9, vmax - vmin) * (len(design.SEQ_STEPS) - 1) + 0.5)
    return max(0, min(len(design.SEQ_STEPS) - 1, k))


def _seq_cell(v, vmin, vmax, txt):
    k = _seq_class(v, vmin, vmax)
    if k is None:
        return "<td class='num hm'>—</td>"
    return (f"<td class='num hm' style='background:var({design.SEQ_STEPS[k]});"
            f"color:var({design.SEQ_TEXT[k]})'>{txt}</td>")


def _portfolio_qgrid(ctx, site_order):
    """Question x site grid: ONE value per cell — Friction for items with an Importance
    rating, agreement (1–5) for Digital & Tech — coloured by the official status with an
    icon + value, the other values on hover (title)."""
    ss = ctx.scores_site if ctx.scores_site is not None else pd.DataFrame()
    if ss.empty:
        return ""
    ss = ss.copy()
    lut = {(r["dimension"], r["item"], r["site"]): r for _, r in ss.iterrows()}
    dims = sorted(ss["dimension"].dropna().unique(), key=lambda d: DIM_ORDER.get(d, 9))
    comp_fric = ss.groupby(["dimension", "item"])["friction"].mean()
    n_imp = int(pd.to_numeric(ctx.scores["mean_importance"], errors="coerce").notna().sum())
    n_tab = -(-len(site_order) // QGRID_MAX_COLS)
    per = -(-len(site_order) // max(1, n_tab))
    tables = "".join(_qgrid_table(ss, lut, dims, comp_fric, site_order[i:i + per])
                     for i in range(0, len(site_order), per))
    codes = " · ".join(f"<b>{_short(s)}</b> {_html.escape(str(s).split('-', 1)[-1])}" for s in site_order)
    return (
        "<section class='qgrid-sec'><h2>Question-level detail by site</h2>"
        f"<p class='note'>One value per cell. For the {n_imp} items with an Importance rating the value is <b>Friction</b> "
        "(0–100, higher = worse) and the cell carries the official status: ▼ Needs attention · ● On track · ▲ Exceeds "
        "needs. For <b>Digital &amp; Tech</b> (no Importance rating) the value is <b>agreement</b> (1–5) with ◇ — it is "
        "<b>not comparable</b> with Friction. Hover a cell (HTML) for Importance, Support, Gap and severity. Items are "
        f"ordered by {wave_info(ctx)['bench_noun']} Friction within each dimension. Sites (alphabetical): {codes}.</p>"
        f"{tables}</section>")


def _qgrid_table(ss, lut, dims, comp_fric, site_order):
    heads = "".join(f"<th class='num' title='{_html.escape(str(s))}'>{_short(s)}</th>" for s in site_order)
    body = ""
    for dm in dims:
        items = list(pd.unique(ss[ss["dimension"] == dm]["item"].dropna()))
        tech = dm == "Digital & Tech"
        items.sort(key=lambda it: -(comp_fric.get((dm, it)) if pd.notna(comp_fric.get((dm, it), np.nan)) else -1))
        body += (f"<tr class='qg-dim'><td colspan='{len(site_order) + 1}'>{_html.escape(str(dm))} — "
                 f"{'agreement (1–5)' if tech else 'Friction (0–100)'}</td></tr>")
        for it in items:
            cells = ""
            for s in site_order:
                r = lut.get((dm, it, s))
                if r is None or pd.isna(r["mean_support"]):
                    cells += "<td class='num qc st-na' title='no data'>n/a</td>"
                    continue
                if tech:
                    lab, _hx = tech_status(r["mean_support"])
                    tip = f"{s}: agreement {r['mean_support']:.2f} · {lab}"
                    cls, val = "st-na", f"◇ {r['mean_support']:.1f}"
                else:
                    stt = item_status(r)
                    gap = float(r["mean_support"]) - float(r["mean_importance"])
                    tip = (f"{s}: Importance {r['mean_importance']:.1f} · Support {r['mean_support']:.1f} · "
                           f"Gap {gap:+.1f} · Friction {r['friction']:.0f} · {r['friction_pct']:.0f}% under-supported"
                           f" · {status_words(r)}")
                    cls = design.STATUS_CLASS.get(stt, "st-na")
                    val = f"{design.STATUS_ICON.get(stt, '')} {r['friction']:.0f}"
                cells += f"<td class='num qc {cls}' title='{_html.escape(tip)}'>{val}</td>"
            body += f"<tr><td class='qg-q'>{_html.escape(str(it))}</td>{cells}</tr>"
    return f"<table class='qgrid'><thead><tr><th>Survey question</th>{heads}</tr></thead>{body}</table>"


PORTFOLIO_CSS = """
 .hdr{display:flex;gap:16px;align-items:center;border:1px solid var(--rule);border-radius:10px;padding:12px 16px;
   background:var(--panel);margin:6px 0 10px}
 .hdr .t{font-size:14px;font-weight:700;color:var(--navy)} .hdr .s{font-size:13px;color:var(--ink-2)}
 td.hm{font-weight:700}
 table.qgrid{font-size:11px} table.qgrid td,table.qgrid th{padding:3px 4px;border:1px solid var(--rule)}
 table.qgrid td.qg-q{min-width:220px} table.qgrid td.qc{white-space:nowrap;font-weight:700}
 tr.qg-dim td{background:var(--navy);color:var(--on-navy);font-weight:700;font-size:11.5px}
 .demo{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
 @page qgrid{size:Letter landscape;margin:9mm}
 .qgrid-sec{page:qgrid;break-before:page}
 table.qgrid + table.qgrid{margin-top:10px;break-before:page}
 .lown{font-size:11px;color:var(--ink-2);font-weight:400}
 @media print{ table.qgrid{font-size:9px} table.qgrid td.qg-q{min-width:0} tr.qg-dim td{font-size:9.5px} }
"""
# Combined card only (appended so the round 1 / round 2 cards keep their stylesheet byte for byte)
COMBINED_CSS = """
 .rtag{font-size:11px;font-weight:700;padding:1px 6px;border-radius:8px;border:1px solid var(--rule);white-space:nowrap}
"""


def _sent_txt(v):
    return '—' if pd.isna(v) else f'{v:.2f}'


def build_portfolio_report(ctx, data=None):
    """Self-contained HTML — the 10 PulsePoints portfolio report card (no images)."""
    completers_flag = ctx.completers_only
    dd = data if data is not None else portfolio_data(ctx)
    esc = _html.escape
    pop = population_label(completers_flag)
    cx, board = dd["comp_index"], dd["board"]
    ivals = [b["index"] for b in board]
    rng = f"{min(ivals):.0f}–{max(ivals):.0f}" if ivals else "—"
    W = wave_info(ctx)
    r1 = W["key"] == "round1"
    cmb = W["key"] == "combined"          # rounds 1 + 2 pooled: one benchmark, a Round column
    low_n = W.get("low_n", 30)
    title = "10 PulsePoints" if r1 else f"{W['label']} PulsePoints"
    heading = "PulsePoints — Combined Portfolio Report Card" if cmb else f"{title} — Portfolio Report Card"
    site_round = (ctx.meta or {}).get("site_round") or {}
    def _lown(site):
        n = dd.get("n_by_site", {}).get(site)
        return (f" <span class='lown'>(small sample, n={n})</span>" if (not r1 and n is not None and n < low_n) else "")
    def _rcell(site):
        return f"<td><span class='rtag'>{esc(site_round.get(site, ''))}</span></td>" if cmb else ""
    header = (f"<div class='hdr keep'><div class='badge'>{cx:.0f}</div><div>"
              f"<div class='t'>{'Company' if r1 else esc(W['label'])} Overall PulsePoint Experience Index: {fmt_margin(cx, dd.get('comp_margin'))} (0–100)</div>"
              f"<div class='s'>Sites range {rng} · {dd['n_participants']:,} respondents · {dd['n_comments']:,} comments "
              f"from {dd['n_commenters']:,} people · {esc(pop)}</div>"
              f"<div class='s'>Comment sentiment: <span class='sent-pos'>{dd['pos']:.0f}% positive</span> · "
              f"<span class='sent-neu'>{dd['neu']:.0f}% neutral / mixed</span> · "
              f"<span class='sent-neg'>{dd['neg']:.0f}% negative</span></div></div></div>")
    lead = "".join(
        f"<tr><td>{esc(b['site'])}{_lown(b['site'])}</td>{_rcell(b['site'])}<td class='num'><b>{fmt_margin(b['index'], b.get('margin'))}</b></td>"
        f"<td class='stand'>{esc(STANDING_SHORT.get(b.get('standing'), ''))}</td>"
        f"<td class='num'>{_sent_txt(dd['sent_by_site'].get(b['site'], np.nan))}</td></tr>"
        for b in board)
    bars = hbars([(esc(b["site"]), b["index"], f"{b['index']:.0f}") for b in board], 100, "Index (0–100)")
    dims = ["Work Activity", "Physical Feature", "Service Level", "Digital & Tech"]
    dbs, dstd = dd["dim_by_site"], dd.get("dim_standing", {})
    allv = [v for dm in dims for v in dbs.get(dm, {}).values() if pd.notna(v)]
    vmin, vmax = (min(allv), max(allv)) if allv else (0, 100)
    hm_rows = ""
    for b in board:
        s = b["site"]
        cells = ""
        for dm in dims:
            v = dbs.get(dm, {}).get(s, np.nan)
            st_ = STANDING_SHORT.get(dstd.get(dm, {}).get(s))
            mark = "" if st_ in (None, "In line") else f" <span style='font-weight:400'>({st_})</span>"
            cells += _seq_cell(v, vmin, vmax, f"{v:.0f}{mark}" if pd.notna(v) else "—")
        hm_rows += f"<tr><td>{esc(s)}</td>{cells}</tr>"
    comp_rows = "".join(
        f"<tr><td>{esc(r['dim'])}</td><td class='num'>{fmt_margin(r['score'], r['margin'])}</td>"
        f"<td>{esc(r['need_txt'])}</td><td>{esc(r['worst'])}</td></tr>" for r in dd.get("dim_rows", []))
    fr_bars = hbars([(esc(r["item"]), r["friction"], f"{r['friction']:.0f} · {r['friction_pct']:.0f}% under-supported")
                     for r in dd.get("friction", [])], 100, "Friction (0–100, higher = worse)")
    st_bars = hbars([(esc(r["item"]), r["support_100"], f"{r['support_100']:.0f}")
                     for r in dd.get("strength", [])], 100, "Support (0–100, higher = better)")
    th_rows = "".join(
        f"<tr><td>{esc(t['theme'])}</td><td class='num'>{t['people']:,} ({t['pct']:.0f}%)</td><td class='num'>{t['n']:,}</td>"
        f"<td class='num'>{t['neg']:.0f}%</td></tr>" for t in dd["top_themes"])
    themes = dd["site_theme_themes"]; sxt = dd["site_theme"]
    tv = [v for s in sxt for v in sxt[s].values() if pd.notna(v)]
    tmax = max(tv) if tv else 1
    th_head = "".join(f"<th class='num'>{esc(t)}</th>" for t in themes)
    th_hm = "".join(
        f"<tr><td>{esc(b['site'])}</td>" + "".join(_seq_cell(sxt[b['site']].get(t, np.nan), 0, tmax,
                                                              f"{sxt[b['site']].get(t, np.nan):.0f}%") for t in themes) + "</tr>"
        for b in board)
    demo = dd.get("demographics") or {}
    dt = dd.get("n_participants") or 0
    dcols = ""
    for label, vc in demo.items():
        rows = "".join(f"<tr><td>{esc(str(k))}</td><td class='num'>{'&lt;5' if v < SMALL_COUNT else int(v)}</td>"
                       f"<td class='num'>{'' if v < SMALL_COUNT else f'{v / dt * 100:.0f}%'}</td></tr>" for k, v in vc.items())
        dcols += (f"<div><table class='compact'><thead><tr><th>{esc(label)}</th><th class='num'>#</th>"
                  f"<th class='num'>%</th></tr></thead>{rows}</table></div>")
    qgrid_html = _portfolio_qgrid(ctx, [b["site"] for b in board])
    css = design.stylesheet(PORTFOLIO_CSS + (COMBINED_CSS if cmb else ""))
    rounds = (ctx.meta or {}).get("combined_from") or []
    if cmb:
        sub = (f"{esc(' and '.join(rounds))} pooled · {dd['n_sites']} sites ({esc(combined_rounds_phrase(ctx))})")
        ri = {k: v for k, v in ((ctx.meta or {}).get("round_index") or {}).items() if pd.notna(v)}
        hi_r = max(ri, key=ri.get) if len(ri) == 2 else None
        lo_r = min(ri, key=ri.get) if len(ri) == 2 else None
        own = " and ".join(f"{esc(k)}'s {v:.1f}" for k, v in ri.items())
        rounds_note = (f" The two rounds surveyed <b>different sites</b>, possibly at different times. Each round's own "
                       f"average differs ({own}), so a {esc(hi_r)} site is more likely to sit above the combined average "
                       f"and a {esc(lo_r)} site below it; read each standing alongside the site's round. A site's own "
                       f"card still compares it with its own round." if hi_r and hi_r != lo_r else
                       " The two rounds surveyed <b>different sites</b>, possibly at different times.")
    else:
        sub = ('Company-wide brief across the ' + str(dd['n_sites']) + ' in-scope sites' if r1 else
               esc(W['label']) + ' brief across the ' + str(dd['n_sites']) + ' ' + esc(W['label'].lower()) + ' sites')
        rounds_note = ""
    round_th = "<th>Round</th>" if cmb else ""
    src = (f"PulsePoint survey exports ({esc(' and '.join(rounds))})" if cmb else
           f"PulsePoint survey export{'' if r1 else ' (' + esc(W['label']) + ')'}")
    cmb_foot = (" Q19's header text differs between the two exports; it is treated as the same question (owner's "
                "decision)." if cmb else "")
    cmb_theme_note = (" The keyword taxonomy was tuned on Round 1 comments; its precision on Round 2 has not been "
                      "checked." if cmb else "")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>{esc(heading)}</title>
<style>{css}</style></head><body>
<h1>{esc(heading)}</h1>
<div class="sub">{sub} · {esc(pop)}</div>
{header}
<h2>Index Score by site</h2>
<table><thead><tr><th>Site</th>{round_th}<th class='num'>Index ± 95% margin</th><th>Standing</th><th class='num'>Associate sentiment (1–5)</th></tr></thead>{lead}</table>
<p class="note">Sites are alphabetical — no ranking. Standing: Above / Below when the {W['bench_noun']} Index ({cx:.1f}) lies
outside the site's 95% interval (resampling respondents within the site); otherwise In line. {company_def(ctx)}{rounds_note}{'' if r1 else f' Sites with fewer than {low_n} responses are marked “small sample”: their margins are wide and their standings rarely move off In line.'}</p>
{bars}
<h2>Dimension Scores by site</h2>
<table><thead><tr><th>Site</th>{''.join(f"<th class='num'>{esc(d)}</th>" for d in dims)}</tr></thead>{hm_rows}</table>
<p class="note">Each cell is the site's Dimension Score (0–100), shaded from lighter (lower) to darker (higher) on one
colour scale; (Above) / (Below) mark scores outside the {W['bench_noun']} value beyond the margin of error.</p>
<h2>{'Company' if r1 else esc(W['label'])} dimensions — Importance vs. Support</h2>
<table><thead><tr><th>Dimension</th><th class='num'>Score ± margin</th><th>Items needing attention</th><th>Worst item</th></tr></thead>{comp_rows}</table>
<h2>{'Company-wide' if r1 else esc(W['label'])} Friction and strengths</h2>
<h3>Highest-Friction items</h3>{fr_bars}
<h3>Best-supported items</h3>{st_bars}
<h2>Comment themes</h2>
<table><thead><tr><th>Theme</th><th class='num'>People (% of respondents)</th><th class='num'>Comments</th><th class='num'>% negative</th></tr></thead>{th_rows}</table>
<h3>Share of each site's respondents raising the theme</h3>
<table><thead><tr><th>Site</th>{th_head}</tr></thead>{th_hm}</table>
<p class="note">People are counted once per theme (one person can answer five open questions); comment counts are
secondary. Themes come from a keyword taxonomy ({N_THEMES} themes across {N_CATEGORIES} categories); generic praise /
dissatisfaction buckets are excluded.{cmb_theme_note}</p>
<h2>Respondent profile</h2><div class="demo">{dcols}</div>
<p class="note">{dt:,} respondents; counts under {SMALL_COUNT} print as “&lt;{SMALL_COUNT}” with the percentage blank.</p>
{qgrid_html}
<div class="foot"><b>Data source &amp; method.</b> {src} · {esc(pop)} · {esc(W['scope_phrase'])}.
The Index Score is the unweighted average of the four Dimension Scores (0–100) — the same calculation as the Tableau deck.
± is the 95% margin from resampling respondents. Friction and status per the official Tableau spec. {company_def(ctx)}{not_asked_note(ctx)}{cmb_foot}
{tagging_accuracy_note()}</div>
</body></html>"""


def build_portfolio_pdf(ctx, data=None):
    """PDF export = an exact render of the HTML portfolio report (identical content and layout)."""
    return html_to_pdf(build_portfolio_report(ctx, data))

def verbatim_export(ctx, site=None):
    """Long verbatim table grouped by theme for CSV/Excel export."""
    comments = ctx.comments
    base = comments[~comments["eff_junk"]]
    if site:
        base = base[base["site"] == site]
    rows = []
    for _, r in base.iterrows():
        for t in str(r["eff_themes"]).split("|"):
            t = t.strip()
            if t and t != "Unclassified":
                rows.append({"theme": t, "category": THEME_TO_CAT.get(t, "Uncategorized"),
                             "site": r["site"], "role": r["role"], "tenure": r["tenure"],
                             "sentiment": r["eff_sentiment"], "question": r["source_question"],
                             "comment": r["comment"]})
    return pd.DataFrame(rows).sort_values(["theme", "sentiment"])

def build_excel_workbook(ctx):
    """Multi-sheet analysis workbook."""
    comments, scores, scores_dim = ctx.comments, ctx.scores, ctx.scores_dim
    real = comments[~comments["eff_junk"]]
    tex = explode_level(real, "Themes")
    # theme summary
    tsum = tex.groupby("key").agg(
        mentions=("comment_id", "nunique"),
        pct_negative=("eff_sentiment", lambda s: round((s == "Negative").mean() * 100, 1)),
        pct_positive=("eff_sentiment", lambda s: round((s == "Positive").mean() * 100, 1))).reset_index()
    tsum["category"] = tsum["key"].map(lambda t: THEME_TO_CAT.get(t, "Uncategorized"))
    tsum = tsum.rename(columns={"key": "theme"}).sort_values("mentions", ascending=False)
    site_theme = pd.crosstab(tex["site"], tex["key"])
    sent_theme = pd.crosstab(tex["key"], tex["eff_sentiment"])
    comments_out = real[["site", "role", "tenure", "source_question",
                         "eff_sentiment", "eff_themes", "comment"]].rename(
        columns={"eff_sentiment": "sentiment", "eff_themes": "themes"})
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        comments_out.to_excel(w, sheet_name="Comments", index=False)
        tsum.to_excel(w, sheet_name="Theme summary", index=False)
        site_theme.to_excel(w, sheet_name="Site x Theme")
        sent_theme.to_excel(w, sheet_name="Sentiment x Theme")
        verbatim_export(ctx).to_excel(w, sheet_name="Verbatims by theme", index=False)
        if not scores.empty:
            scores.to_excel(w, sheet_name="Scores & Friction", index=False)
            scores_dim.to_excel(w, sheet_name="Dimension scores", index=False)
    return buf.getvalue()

def build_standalone_dashboard(ctx):
    """Self-contained HTML dashboard (embedded data + vanilla JS filtering)."""
    comments, completers_flag = ctx.comments, ctx.completers_only
    real = comments[~comments["eff_junk"]].copy()
    recs = [{"s": r["site"], "r": r["role"], "t": r["tenure"], "q": r["source_question"],
             "m": r["eff_sentiment"], "h": [x.strip() for x in str(r["eff_themes"]).split("|") if x.strip()],
             "c": str(r["comment"])} for _, r in real.iterrows()]
    payload = json.dumps(recs, ensure_ascii=False)
    sites = sorted(real["site"].unique().tolist())
    roles = sorted(real["role"].dropna().unique().tolist())
    tenures = sorted(real["tenure"].dropna().unique().tolist())
    themes = sorted({t for rec in recs for t in rec["h"]})
    opts = lambda xs: "".join(f"<option>{_html.escape(str(x))}</option>" for x in xs)
    scope = "completed responses only" if completers_flag else "all responses"
    return """<!doctype html><html><head><meta charset="utf-8"><title>PulsePoint Comment Browser</title>
<style>
 body{font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;margin:0;color:#1a1a2e;background:#f7f8fa}
 header{background:#2b3a67;color:#fff;padding:14px 22px} header h1{margin:0;font-size:19px}
 header .sub{font-size:12px;opacity:.8}
 .wrap{display:flex;gap:16px;padding:16px 22px}
 .filters{width:240px;flex-shrink:0} .filters label{display:block;font-size:11px;color:#666;margin:10px 0 3px;text-transform:uppercase;letter-spacing:.03em}
 select,input{width:100%;padding:6px;border:1px solid #ccc;border-radius:5px;font-size:13px;box-sizing:border-box}
 .main{flex:1;min-width:0}
 .stat{display:inline-block;background:#fff;border:1px solid #e6e6e6;border-radius:8px;padding:8px 14px;margin:0 8px 8px 0}
 .stat b{font-size:20px;display:block}
 .bars{background:#fff;border:1px solid #e6e6e6;border-radius:8px;padding:12px;margin-bottom:12px}
 .bar{display:flex;align-items:center;gap:8px;margin:3px 0;font-size:12px}
 .bar .lab{width:180px;text-align:right;color:#333} .bar .track{flex:1;background:#eef;border-radius:3px;height:14px}
 .bar .fill{background:#4C78A8;height:14px;border-radius:3px}
 .cmt{background:#fff;border:1px solid #e9e9e9;border-left:4px solid #9AA0A6;border-radius:6px;padding:9px 12px;margin:7px 0;font-size:13px}
 .cmt.Negative{border-left-color:#D1495B} .cmt.Positive{border-left-color:#2E9E6B}
 .cmt .meta{font-size:11px;color:#888;margin-top:5px}
 .chip{display:inline-block;background:#eef1f7;color:#33406b;border-radius:10px;padding:1px 8px;font-size:10px;margin-right:4px}
 .pill{font-weight:600;font-size:11px;padding:1px 7px;border-radius:10px;color:#fff}
 .pill.Negative{background:#D1495B}.pill.Positive{background:#2E9E6B}.pill{background:#9AA0A6}
</style></head><body>
<header><h1>PulsePoint — Comment Browser</h1><div class="sub">Self-contained · """ + scope + """ · filter, search, and read every comment offline</div>
<div class="sub" style="opacity:1;font-weight:700;margin-top:4px">INTERNAL ANALYSIS ONLY — shows role and tenure beside comments; small groups can be identifiable. Do not share outside the analysis team.</div></header>
<div class="wrap">
 <div class="filters">
  <label>Search text</label><input id="kw" placeholder="keyword…" oninput="render()">
  <label>Site</label><select id="fs" onchange="render()"><option value="">All</option>""" + opts(sites) + """</select>
  <label>Role</label><select id="fr" onchange="render()"><option value="">All</option>""" + opts(roles) + """</select>
  <label>Tenure</label><select id="ft" onchange="render()"><option value="">All</option>""" + opts(tenures) + """</select>
  <label>Sentiment</label><select id="fm" onchange="render()"><option value="">All</option><option>Positive</option><option>Neutral / Mixed</option><option>Negative</option></select>
  <label>Theme</label><select id="fh" onchange="render()"><option value="">All</option>""" + opts(themes) + """</select>
 </div>
 <div class="main">
  <div id="stats"></div>
  <div class="bars" id="themebars"></div>
  <div id="list"></div>
 </div>
</div>
<script>
const DATA = """ + payload + """;
function render(){
 const kw=document.getElementById('kw').value.toLowerCase();
 const fs=document.getElementById('fs').value, fr=document.getElementById('fr').value,
  ft=document.getElementById('ft').value, fm=document.getElementById('fm').value, fh=document.getElementById('fh').value;
 let rows=DATA.filter(d=>(!fs||d.s===fs)&&(!fr||d.r===fr)&&(!ft||d.t===ft)&&(!fm||d.m===fm)&&(!fh||d.h.includes(fh))&&(!kw||d.c.toLowerCase().includes(kw)));
 const n=rows.length, neg=rows.filter(d=>d.m==='Negative').length, pos=rows.filter(d=>d.m==='Positive').length;
 document.getElementById('stats').innerHTML=
  `<div class="stat"><b>${n.toLocaleString()}</b>comments</div>`+
  `<div class="stat"><b style="color:#D1495B">${n?Math.round(neg/n*100):0}%</b>negative</div>`+
  `<div class="stat"><b style="color:#2E9E6B">${n?Math.round(pos/n*100):0}%</b>positive</div>`;
 const tc={};rows.forEach(d=>d.h.forEach(h=>tc[h]=(tc[h]||0)+1));
 const top=Object.entries(tc).sort((a,b)=>b[1]-a[1]).slice(0,12);
 const mx=top.length?top[0][1]:1;
 document.getElementById('themebars').innerHTML='<b style="font-size:12px">Top themes in this view</b>'+
  top.map(([t,c])=>`<div class="bar"><span class="lab">${t}</span><span class="track"><span class="fill" style="width:${c/mx*100}%"></span></span><span>${c}</span></div>`).join('');
 const show=rows.slice(0,400);
 document.getElementById('list').innerHTML=show.map(d=>
  `<div class="cmt ${d.m}"><span class="pill ${d.m}">${d.m}</span> ${esc(d.c)}<div class="meta">${d.h.map(h=>`<span class="chip">${h}</span>`).join('')} · ${d.s} · ${d.r} · ${d.t}</div></div>`).join('')
  +(rows.length>400?`<p style="color:#888">Showing first 400 of ${rows.length.toLocaleString()} — narrow the filters to see more.</p>`:'');
}
function esc(s){return s.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}
render();
</script></body></html>"""