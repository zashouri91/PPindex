"""Safety & Security report card — every site across both rounds.

Built on the combined context (rounds 1 + 2 pooled, 40 sites, one combined average; see
waves.py and combined_report.py). Three kinds of evidence:

  * Q12, the survey's own agreement question "I feel comfortable and safe while working at
    the PulsePoint" (1-5), by site with a 95% interval and a standing against the combined
    average (same rule as the other cards).
  * The three Service Level items closest to safety & security — entry and reception,
    reliability of building operations, cleanliness and upkeep — by site, as Friction with
    the official status.
  * Comments read through the safety & security lens (safety.py): four topics, a tone for
    each mention, people counted once per topic, short quotes with site-only labels.

    import reports as R, safety_report as SR
    html = SR.build_safety_report(R.load_context(True, "combined"))
"""
import html as _html

import numpy as np
import pandas as pd
from scipy import stats

import design
import reports as R
import safety as S
import waves

Q12_COL = "score_space"
Q12_TEXT = "I feel comfortable and safe while working at the PulsePoint"
ITEMS = [("Service Level", "Entry and reception", "Entry & reception"),
         ("Service Level", "Reliability of building operations (e.g., elevators, restrooms, etc.)", "Building operations"),
         ("Service Level", "Cleanliness and upkeep of PulsePoint", "Cleanliness & upkeep")]
CONCERN_TONES = {S.CONCERN, S.MIXED}
POSITIVE_TONES = {S.POSITIVE, S.MIXED}
FLAG_MIN_N = waves.LOW_N     # a site is tested for "more concerns than the rest" only from this many respondents
FLAG_ALPHA = 0.05            # Benjamini–Hochberg-adjusted threshold across the sites tested
AGREE_MIN_N = 10             # same as reports.agreement_sig: no standing under 10 answers


def _bh(pvals):
    """Benjamini–Hochberg adjusted p-values (same order as given)."""
    p = np.asarray(pvals, float)
    if not len(p):
        return p
    order = np.argsort(p)
    ranked = p[order] * len(p) / (np.arange(len(p)) + 1)
    q = np.minimum.accumulate(ranked[::-1])[::-1].clip(max=1.0)
    out = np.empty_like(q)
    out[order] = q
    return out


def _two_prop_p(x1, n1, x2, n2):
    if min(n1, n2) == 0:
        return 1.0
    pool = (x1 + x2) / (n1 + n2)
    se = np.sqrt(pool * (1 - pool) * (1 / n1 + 1 / n2))
    if se == 0:
        return 1.0
    return float(2 * (1 - stats.norm.cdf(abs((x1 / n1 - x2 / n2) / se))))


def safety_data(ctx):
    """Everything the card prints, from one context (the combined context in the app)."""
    ten = sorted(ctx.meta.get("ten_sites", []))
    site_round = (ctx.meta or {}).get("site_round") or {}
    rs = R.company_respondents(ctx)
    n_resp = int(len(rs))
    n_by = rs.groupby("site").size().astype(int).to_dict()
    real = R.company_comments(ctx)
    M = S.safety_mentions(real)
    dd = {"n_resp": n_resp, "n_sites": len(ten), "n_by_site": n_by, "site_round": site_round,
          "n_comments": int(len(real)), "n_commenters": int(real["respondent"].nunique()) if len(real) else 0}

    # 1. Q12 — combined and by site
    q = pd.to_numeric(rs.get(Q12_COL), errors="coerce").dropna()
    h = float(stats.t.ppf(0.975, len(q) - 1) * q.std(ddof=1) / np.sqrt(len(q))) if len(q) > 1 else np.nan
    dd["q12"] = {"mean": float(q.mean()) if len(q) else np.nan, "margin": h, "n": int(len(q)),
                 "agree": float((q >= 4).mean() * 100) if len(q) else np.nan,
                 "disagree": float((q <= 2).mean() * 100) if len(q) else np.nan}
    sites = []
    for s in ten:
        sig = R.agreement_sig(ctx, s, Q12_COL) or {}
        qs = pd.to_numeric(rs.loc[rs["site"] == s, Q12_COL], errors="coerce").dropna()
        sites.append({"site": s, "round": site_round.get(s, ""), "n": int(n_by.get(s, 0)), "q_n": int(len(qs)),
                      "mean": sig.get("site_mean", np.nan), "margin": sig.get("margin", np.nan),
                      "standing": sig.get("standing"), "agree": float((qs >= 4).mean() * 100) if len(qs) else np.nan,
                      "disagree": float((qs <= 2).mean() * 100) if len(qs) else np.nan})
    dd["q12_comp_printed"] = round(dd["q12"]["mean"], 2) if pd.notna(dd["q12"]["mean"]) else np.nan

    # 2. related survey items by site (Friction + official status)
    ss = ctx.scores_site if ctx.scores_site is not None else pd.DataFrame()
    sc = ctx.scores if ctx.scores is not None else pd.DataFrame()
    items = []
    for dim, item, short in ITEMS:
        crow = sc[(sc["dimension"] == dim) & (sc["item"] == item)] if len(sc) else pd.DataFrame()
        by_site = {}
        if len(ss):
            for _, r in ss[(ss["dimension"] == dim) & (ss["item"] == item)].iterrows():
                by_site[r["site"]] = r
        items.append({"item": item, "short": short, "company": crow.iloc[0] if len(crow) else None, "by_site": by_site})
    dd["items"] = items

    # 3. comment topics — people once per topic; concern / positive by mention tone
    def people(df):
        return int(df["respondent"].nunique()) if len(df) else 0
    topics = []
    for t in S.TOPIC_ORDER:
        g = M[M["topic"] == t]
        topics.append({"topic": t, "short": S.TOPIC_SHORT[t], "scope": S.TOPIC_SCOPE[t], "people": people(g),
                       "pct": people(g) / n_resp * 100 if n_resp else np.nan, "comments": int(g["comment_id"].nunique()),
                       "concern": people(g[g["tone"].isin(CONCERN_TONES)]), "positive": people(g[g["tone"].isin(POSITIVE_TONES)]),
                       "sites": int(g["site"].nunique()), "about": S.subtopic_people(M, t),
                       "about_concern": S.subtopic_people(M, t, CONCERN_TONES)})
    dd["topics"] = topics
    dd["any"] = {"people": people(M), "concern": people(M[M["tone"].isin(CONCERN_TONES)]),
                 "positive": people(M[M["tone"].isin(POSITIVE_TONES)])}
    dd["any"]["pct"] = dd["any"]["people"] / n_resp * 100 if n_resp else np.nan
    dd["any"]["concern_pct"] = dd["any"]["concern"] / n_resp * 100 if n_resp else np.nan

    # 4. site x topic: share of the site's respondents raising a concern (and speaking positively)
    conc = M[M["tone"].isin(CONCERN_TONES)]
    posm = M[M["tone"].isin(POSITIVE_TONES)]
    grid = {}
    for s in ten:
        n = n_by.get(s, 0)
        row = {t: (people(conc[(conc["site"] == s) & (conc["topic"] == t)]) / n * 100 if n else np.nan)
               for t in S.TOPIC_ORDER}
        row["_any_n"] = people(conc[conc["site"] == s])
        row["_any"] = row["_any_n"] / n * 100 if n else np.nan
        row["_pos_n"] = people(posm[posm["site"] == s])
        row["_pos"] = row["_pos_n"] / n * 100 if n else np.nan
        top = [(t, people(conc[(conc["site"] == s) & (conc["topic"] == t)])) for t in S.TOPIC_ORDER]
        top = [kv for kv in top if kv[1] > 0]
        row["_top"] = max(top, key=lambda kv: kv[1])[0] if top else None
        grid[s] = row
    dd["grid"] = grid

    # 5. sites to look at: Q12 Below the combined average, or significantly more people raising a
    #    safety / security concern than at the other sites (n >= FLAG_MIN_N, BH-adjusted)
    tot_conc, tot_n = dd["any"]["concern"], n_resp
    tested = [s for s in ten if n_by.get(s, 0) >= FLAG_MIN_N]
    p = [_two_prop_p(grid[s]["_any_n"], n_by[s], tot_conc - grid[s]["_any_n"], tot_n - n_by[s]) for s in tested]
    qv = dict(zip(tested, _bh(p)))
    rest = {s: (tot_conc - grid[s]["_any_n"]) / max(1, tot_n - n_by.get(s, 0)) * 100 for s in ten}
    flags = []
    for row in sites:
        s = row["site"]
        more = s in qv and qv[s] < FLAG_ALPHA and grid[s]["_any"] > rest[s]
        below = row["standing"] == R.STANDING_BELOW
        grid[s]["_more"] = bool(more)
        if more or below:
            flags.append({"site": s, "round": row["round"], "n": row["n"], "below": below, "more": bool(more),
                          "q_mean": row["mean"], "concern": grid[s]["_any"], "rest": rest[s], "top": grid[s]["_top"],
                          "q": qv.get(s, np.nan)})
    dd["flags"] = flags
    dd["n_tested"] = len(tested)
    dd["above"] = [r["site"] for r in sites if r["standing"] == R.STANDING_ABOVE]
    dd["below"] = [r["site"] for r in sites if r["standing"] == R.STANDING_BELOW]
    dd["sites"] = sites

    # 6. quotes — concerns and positives per topic (site-only labels; see safety.pick_quotes).
    #    `common` = ordinary words in these comments, so a name opening a sentence is caught.
    common = S.common_words(real["comment"]) if len(real) else set()
    quotes = {}
    for t in S.TOPIC_ORDER:
        quotes[t] = {"concern": S.pick_quotes(M, t, {S.CONCERN}, n_by, n=2, common=common),
                     "positive": S.pick_quotes(M, t, {S.POSITIVE}, n_by, n=2 if t == S.SECURITY else 1, common=common)}
    dd["quotes"] = quotes
    dd["mentions"] = M
    return dd


SAFETY_CSS = """
 .hdr{display:flex;gap:16px;align-items:center;border:1px solid var(--rule);border-radius:10px;padding:12px 16px;
   background:var(--panel);margin:6px 0 10px}
 .hdr .t{font-size:14px;font-weight:700;color:var(--navy)} .hdr .s{font-size:13px;color:var(--ink-2)}
 .rtag{font-size:11px;font-weight:700;padding:1px 6px;border-radius:8px;border:1px solid var(--rule);white-space:nowrap}
 .lown{font-size:11px;color:var(--ink-2);font-weight:400}
 td.hm{font-weight:700}
 .keypts{border:1px solid var(--rule);border-radius:10px;padding:6px 14px 8px;margin:8px 0}
 .keypts ul{margin:4px 0;padding-left:18px} .keypts li{margin:3px 0}
 .flag{font-weight:700;color:var(--navy)}
 .qt h3{margin-top:12px}
 table.safety td.sn{min-width:140px}
 table.safety th.nw{text-align:right;white-space:normal;vertical-align:bottom}
 .tag-c{font-size:11px;font-weight:700;color:var(--sent-neg)} .tag-p{font-size:11px;font-weight:700;color:var(--sent-pos)}
 @media print{ table.safety{font-size:9.5px} }
"""


def _pct(v, nd=0):
    return "—" if pd.isna(v) else f"{v:.{nd}f}%"


def _people(n, pct):
    return f"{n:,} ({pct:.1f}%)" if pd.notna(pct) else f"{n:,}"


def _item_cell(r):
    if r is None or pd.isna(r.get("mean_support")):
        return "<td class='num st-na' title='no data'>n/a</td>"
    stt = R.item_status(r)
    tip = (f"Importance {r['mean_importance']:.1f} · Support {r['mean_support']:.1f} · "
           f"Friction {r['friction']:.0f} · {r['friction_pct']:.0f}% under-supported · {R.status_words(r)}")
    return (f"<td class='num'><span class='st {design.STATUS_CLASS.get(stt, 'st-na')}' title='{_html.escape(tip)}'>"
            f"{design.STATUS_ICON.get(stt, '')} {r['friction']:.0f}</span></td>")


def _join_names(xs):
    xs = list(xs)
    if not xs:
        return ""
    if len(xs) == 1:
        return xs[0]
    return ", ".join(xs[:-1]) + " and " + xs[-1]


def key_points(dd):
    """Data-driven summary lines (plain text; the builder escapes them)."""
    q, a, ts = dd["q12"], dd["any"], {t["topic"]: t for t in dd["topics"]}
    pts = [f"{q['agree']:.0f}% of respondents agree they feel comfortable and safe at their PulsePoint and "
           f"{q['disagree']:.0f}% disagree (Q12, combined average {q['mean']:.2f} on 1–5)."]
    if dd["below"]:
        pts.append(f"{len(dd['below'])} of {dd['n_sites']} sites are below the combined average on Q12: "
                   f"{_join_names(dd['below'])}.")
    else:
        pts.append(f"No site is below the combined average on Q12 beyond its margin of error.")
    pts.append(f"{a['people']:,} people ({a['pct']:.0f}% of respondents) mention safety or security in their comments: "
               f"{a['concern']:,} raise a concern and {a['positive']:,} speak positively.")
    by_conc = sorted(dd["topics"], key=lambda t: (-t["concern"], S.TOPIC_ORDER.index(t["topic"])))
    top = by_conc[0]
    about = [(lab, n) for lab, n in top["about_concern"] if n > 0][:2]
    detail = "; ".join(f"{lab} ({n:,})" for lab, n in about)
    pts.append(f"The most common concern is {top['topic'].lower()}: {top['concern']:,} people"
               + (f" — most often {detail}." if about else "."))
    sec = ts.get(S.SECURITY)
    if sec and sec["positive"]:
        pts.append(f"Security staff and access draw praise as well as concern: {sec['positive']:,} people speak positively "
                   f"and {sec['concern']:,} raise a concern, at {sec['sites']} sites.")
    more = [f["site"] for f in dd["flags"] if f["more"]]
    if more:
        pts.append(f"{len(more)} site{'s' if len(more) != 1 else ''} {'have' if len(more) != 1 else 'has'} significantly more "
                   f"people raising a safety or security concern than the other sites: {_join_names(more)}.")
    return pts


def build_safety_report(ctx, data=None):
    """Self-contained HTML — the Safety & Security report card (no images)."""
    esc = _html.escape
    dd = data if data is not None else safety_data(ctx)
    pop = R.population_label(ctx.completers_only)
    W = R.wave_info(ctx)
    low_n = W.get("low_n", waves.LOW_N)
    rounds = (ctx.meta or {}).get("combined_from") or []
    cmb = R.is_combined(ctx)
    q, a = dd["q12"], dd["any"]
    sr = dd["site_round"]

    def lown(s):
        n = dd["n_by_site"].get(s)
        return f" <span class='lown'>(small sample, n={n})</span>" if n is not None and n < low_n else ""

    def rtag(s):
        return f"<td><span class='rtag'>{esc(sr.get(s, ''))}</span></td>" if sr else ""

    round_th = "<th>Round</th>" if sr else ""
    sub = (f"{esc(' and '.join(rounds))} pooled · {dd['n_sites']} sites ({esc(R.combined_rounds_phrase(ctx))})"
           if cmb else f"{esc(W['label'])} · {dd['n_sites']} sites")
    header = (f"<div class='hdr keep'><div class='badge'>{q['mean']:.2f}</div><div>"
              f"<div class='t'>“{esc(Q12_TEXT)}” (Q12): {q['mean']:.2f} ± {q['margin']:.2f} on 1–5</div>"
              f"<div class='s'>{q['agree']:.0f}% agree · {q['disagree']:.0f}% disagree · {q['n']:,} respondents · {esc(pop)}</div>"
              f"<div class='s'>Comments: {a['people']:,} people ({a['pct']:.0f}%) mention safety or security — "
              f"<span class='sent-neg'>{a['concern']:,} raise a concern</span> · "
              f"<span class='sent-pos'>{a['positive']:,} speak positively</span></div></div></div>")
    kp = "".join(f"<li>{esc(x)}</li>" for x in key_points(dd))

    # Q12 by site
    vals = [r["mean"] for r in dd["sites"] if pd.notna(r["mean"])]
    vmin, vmax = (min(vals), max(vals)) if vals else (1, 5)
    q_rows = ""
    for r in dd["sites"]:
        txt = (f"{r['mean']:.2f}" + (f" ± {r['margin']:.2f}" if pd.notna(r["margin"]) else "")) if pd.notna(r["mean"]) else "—"
        stand = R.STANDING_SHORT.get(r["standing"], "") if r["standing"] else ("—" if r["q_n"] < AGREE_MIN_N else "")
        q_rows += (f"<tr><td class='sn'>{esc(r['site'])}{lown(r['site'])}</td>{rtag(r['site'])}"
                   f"{R._seq_cell(r['mean'], vmin, vmax, txt)}<td class='stand'>{esc(stand)}</td>"
                   f"<td class='num'>{_pct(r['agree'])}</td><td class='num'>{_pct(r['disagree'])}</td></tr>")

    # topics
    t_rows = ""
    for t in dd["topics"]:
        about = "; ".join(f"{esc(lab)} ({n:,})" for lab, n in t["about"] if n > 0) or "—"
        t_rows += (f"<tr><td><b>{esc(t['topic'])}</b><div class='note'>{esc(t['scope'])}</div></td>"
                   f"<td class='num'>{_people(t['people'], t['pct'])}</td>"
                   f"<td class='num'><span class='sent-neg'>{t['concern']:,}</span></td>"
                   f"<td class='num'><span class='sent-pos'>{t['positive']:,}</span></td>"
                   f"<td class='num'>{t['sites']}</td><td>{about}</td></tr>")

    # site x topic concerns
    g = dd["grid"]
    gv = [g[s][t] for s in g for t in S.TOPIC_ORDER + ["_any"] if pd.notna(g[s][t])]
    gmax = max(gv) if gv else 1
    g_rows = ""
    for s in sorted(g):
        r = g[s]
        cells = "".join(R._seq_cell(r[t], 0, gmax, f"{r[t]:.0f}%") for t in S.TOPIC_ORDER)
        mark = " <span class='flag'>(more)</span>" if r.get("_more") else ""
        any_txt = ("—" if pd.isna(r["_any"]) else f"{r['_any']:.0f}%") + mark
        g_rows += (f"<tr><td class='sn'>{esc(s)}{lown(s)}</td>{rtag(s)}{cells}"
                   f"{R._seq_cell(r['_any'], 0, gmax, any_txt)}"
                   f"<td class='num'>{_pct(r['_pos'])}</td></tr>")
    g_heads = "".join(f"<th class='nw'>{esc(S.TOPIC_SHORT[t])}</th>" for t in S.TOPIC_ORDER)

    # sites to look at
    if dd["flags"]:
        f_rows = ""
        for f in dd["flags"]:
            why = []
            if f["below"]:
                why.append(f"Q12 below the combined average ({f['q_mean']:.2f} vs {dd['q12_comp_printed']:.2f})")
            if f["more"]:
                why.append(f"{f['concern']:.0f}% raise a safety or security concern vs {f['rest']:.0f}% at the other sites")
            top = S.TOPIC_SHORT.get(f["top"], "—") if f["top"] else "—"
            f_rows += (f"<tr><td class='sn'>{esc(f['site'])}{lown(f['site'])}</td>{rtag(f['site'])}"
                       f"<td>{esc('; '.join(why))}</td><td>{esc(top)}</td></tr>")
        flags_html = (f"<table class='safety'><thead><tr><th>Site</th>{round_th}<th>Why it is listed</th>"
                      f"<th>Most-raised concern</th></tr></thead>{f_rows}</table>")
        by_round = sorted({f["round"] for f in dd["flags"] if f["round"]})
        if cmb and len(by_round) == 1:
            ri = (ctx.meta or {}).get("round_index") or {}
            low = min(ri, key=ri.get) if len(ri) == 2 else None
            flags_html += (f"<p class='note'>All {len(dd['flags'])} listed sites are {esc(by_round[0])} sites"
                           + (f"; {esc(by_round[0])}'s sites score lower overall on their own cards, so read each listing "
                              f"alongside the site's round." if low == by_round[0] else ".") + "</p>")
    else:
        flags_html = "<p>No site is below the combined average on Q12 or has significantly more safety concerns than the rest.</p>"

    # related survey items
    i_heads = "".join(f"<th class='num'>{esc(i['short'])}</th>" for i in dd["items"])
    comp_cells = "".join(_item_cell(i["company"]) for i in dd["items"])
    i_rows = (f"<tr><td class='sn'><b>{esc(W.get('bench_title', 'Combined average'))}</b></td>{'<td></td>' if sr else ''}"
              f"{comp_cells}</tr>")
    for s in sorted(g):
        i_rows += (f"<tr><td class='sn'>{esc(s)}{lown(s)}</td>{rtag(s)}"
                   + "".join(_item_cell(i["by_site"].get(s)) for i in dd["items"]) + "</tr>")

    # quotes
    qt = ""
    for t in S.TOPIC_ORDER:
        qs = dd["quotes"][t]
        blocks = "".join(
            f"<blockquote>{esc(x['text'])}<cite><span class='{'tag-c' if kind == 'concern' else 'tag-p'}'>"
            f"{'Concern' if kind == 'concern' else 'Positive'}</span> · {esc(x['site'])}"
            f"{' · ' + esc(x['survey_round']) if x.get('survey_round') else ''}</cite></blockquote>"
            for kind in ("concern", "positive") for x in qs[kind])
        if blocks:
            qt += f"<h3>{esc(t)}</h3>{blocks}"
    qt = qt or "<p class='note'>No sentence met the quote rules.</p>"

    css = design.stylesheet(R.PORTFOLIO_CSS + SAFETY_CSS)
    rounds_note = (" The two rounds surveyed <b>different sites</b>, possibly at different times; each site shows its round."
                   if cmb else "")
    heading = "PulsePoints — Safety & Security Report Card"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>{esc(heading)}</title>
<style>{css}</style></head><body>
<h1>{esc(heading)}</h1>
<div class="sub">{sub} · {esc(pop)}</div>
{header}
<div class="keypts keep"><h2>Key points</h2><ul>{kp}</ul></div>
<h2>Feeling comfortable and safe, by site</h2>
<table class='safety'><thead><tr><th>Site</th>{round_th}<th class='num'>Q12 (1–5) ± 95% margin</th><th>Standing</th>
<th class='num'>% agree</th><th class='num'>% disagree</th></tr></thead>{q_rows}</table>
<p class="note">Q12 asks for agreement with “{esc(Q12_TEXT)}” (1 = strongly disagree, 5 = strongly agree). It asks about
comfort and safety together, so it is not a pure safety measure. Sites are alphabetical — no ranking; cells are shaded from
lighter (lower) to darker (higher). Standing: Above / Below when the {esc(W['bench_noun'])} average ({dd['q12_comp_printed']:.2f}) lies
outside the site's 95% interval; otherwise In line; no standing under {AGREE_MIN_N} answers. % agree = 4–5, % disagree = 1–2.
{R.company_def(ctx)}{rounds_note} Sites with fewer than {low_n} responses are marked “small sample”.</p>
<h2>What people raise about safety and security</h2>
<table class='safety'><thead><tr><th>Topic</th><th class='num'>People (% of respondents)</th><th class='num'>Raise a concern</th>
<th class='num'>Speak positively</th><th class='num'>Sites</th><th>Most often about (people)</th></tr></thead>{t_rows}</table>
<p class="note">People are counted once per topic; one comment can touch several topics. Each mention is read sentence by
sentence and gets a tone: a concern, positive, or both (counted in both columns). “Most often about” counts the people whose
mention touches each sub-topic; a mention can touch more than one.</p>
<h2>Safety concerns by site</h2>
<table class='safety'><thead><tr><th>Site</th>{round_th}{g_heads}<th class='nw'>Any concern</th><th class='nw'>Speak positively</th>
</tr></thead>{g_rows}</table>
<p class="note">Each cell is the share of the site's respondents who raised a concern on that topic, shaded on one scale
(lighter = fewer). “Any concern” counts each person once across topics; <b>(more)</b> marks a site where it is significantly
higher than at the other sites (two-proportion test, Benjamini–Hochberg-adjusted across the {dd['n_tested']} sites with at least
{FLAG_MIN_N} respondents, p &lt; {FLAG_ALPHA}). Small sites swing widely: one person can be 5–10% of a small site.</p>
<h2>Sites to look at</h2>
{flags_html}
<p class="note">Listed when Q12 is below the combined average beyond the margin of error, or when significantly more people
raise a safety or security concern than at the other sites. Alphabetical. Read a listing alongside the site's round and
sample size.</p>
<h2>Related survey items by site</h2>
<table class='safety'><thead><tr><th>Site</th>{round_th}{i_heads}</tr></thead>{i_rows}</table>
<p class="note">The three Service Level items closest to safety and security. Each cell is Friction (0–100, higher = worse)
with the official status: ▼ Needs attention · ● On track · ▲ Exceeds needs. Hover a cell (HTML) for Importance, Support and the
share under-supported.</p>
<section class='qt'><h2>In their words</h2>{qt}
<p class="note">Short single sentences, labelled with the site and round only — never role or tenure — and only from sites with
at least {S.QUOTE_MIN_SITE_N} respondents. Sentences that appear to name a person or describe a specific incident are left out.</p></section>
<div class="foot"><b>Data source &amp; method.</b> {('PulsePoint survey exports (' + esc(' and '.join(rounds)) + ')') if cmb else 'PulsePoint survey export'}
· {esc(pop)} · {esc(W['scope_phrase'])}. Comments are read with a dedicated safety &amp; security keyword lens (safety.py),
separate from the theme taxonomy used on the other cards, across four topics; each mention's tone comes from safety-specific cues,
falling back to the cards' sentiment model. The lens and its tones are automated and have not been validated against labels made
by a person — expect some misreads. Survey items: Friction and status per the official Tableau spec; Q12 and the three items
were asked in both rounds. {R.company_def(ctx)} {R.tagging_accuracy_note()}</div>
</body></html>"""


def build_safety_pdf(ctx, data=None):
    return R.html_to_pdf(build_safety_report(ctx, data))
