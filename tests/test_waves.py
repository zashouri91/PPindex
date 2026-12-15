"""Round 2 (second wave): built separately, benchmarked against its own sites, and
never allowed to move a round 1 number. No comment text appears in these tests."""
import os

import pandas as pd
import pytest

import reports as R
import waves
from deid import pii_columns

R2_DIR = waves.WAVES["round2"]["data_dir"]
pytestmark = pytest.mark.skipif(not os.path.exists(os.path.join(R2_DIR, "meta.json")),
                                reason="round 2 not built")


@pytest.fixture(scope="module")
def c1():
    return R.load_context(True, "round1")


@pytest.fixture(scope="module")
def c2():
    return R.load_context(True, "round2")


def test_round2_raw_is_deidentified():
    cols = pd.read_excel(waves.WAVES["round2"]["raw"], nrows=0).columns
    assert pii_columns(cols) == []


def test_site_name_normalisation():
    f = waves.normalise_round2_site
    assert f("CT-WALLINGFORD, 1 EXAMPLE RD") == "CT-Wallingford"
    assert f("NV-LAS VEGAS, 9133 W RUSSELL RD") == "NV-Las Vegas-Russell"
    assert f("NV-LAS VEGAS, 3634 S MARYLAND PKWY") == "NV-Las Vegas-Maryland Pkwy"
    assert f("IL-CHICAGO, 8600 W BRYN MAWR AVE") == "IL-Chicago-Bryn Mawr"
    assert f("Already-Short") == "Already-Short"


def test_round2_scope_and_wave_meta(c2):
    sites = c2.meta["ten_sites"]
    assert len(sites) == 30 and all("," not in s for s in sites)
    assert not set(sites) & set(waves.ROUND1_SITES)
    w = c2.meta["wave"]
    assert w["key"] == "round2" and w["company_row"] == "Round 2 (30 sites)"
    assert set(c2.intervals["site"]) == set(sites) | {"Round 2 (30 sites)"}


def test_round1_meta_untouched_in_substance(c1):
    assert c1.meta["ten_sites"] == waves.ROUND1_SITES
    assert c1.meta["wave"]["key"] == "round1"
    assert c1.meta["items_not_asked"] == []
    assert R.company_value(c1, "Index") == 69.0


def test_unasked_items_are_left_out_not_given_a_status(c2):
    na = {i["item"] for i in c2.meta["items_not_asked"]}
    assert na == {"Ability to get help resolving workplace or technology issues while on site",
                  "Support from a community manager"}
    assert not set(c2.scores["item"]) & na
    assert c2.scores["n"].min() > 0
    assert (c2.scores_site["n"] > 0).all()


def test_round2_site_card_uses_round2_benchmark(c2):
    small = min(c2.meta["ten_sites"], key=lambda s: (c2.resp_scores["site"] == s).sum())
    big = max(c2.meta["ten_sites"], key=lambda s: (c2.resp_scores["site"] == s).sum())
    for site in (small, big):
        h = R.build_site_report(c2, site)
        body = h.split("</style>", 1)[1]
        assert "round 2 avg" in body and "the round 2 average" in body
        assert "the company average" not in body
        assert "id='plan'" not in body                       # no stored plans for round 2
        assert "Not asked in Round 2" in body
    assert "Small sample:" in R.build_site_report(c2, small)
    assert "Small sample:" not in R.build_site_report(c2, big)


def test_round2_portfolio(c2):
    h = R.build_portfolio_report(c2)
    assert "Round 2 PulsePoints — Portfolio Report Card" in h
    assert h.count("<table class='qgrid'>") == 2            # 30 sites split into two grids
    assert "For the 22 items with an Importance rating" in h
    assert "small sample, n=" in h


def test_round1_cards_unchanged(c1):
    h = R.build_site_report(c1, "GA-Atlanta")
    assert "the company average" in h and "round 2" not in h.lower().split("</style>", 1)[1]
    p = R.build_portfolio_report(c1)
    assert "10 PulsePoints — Portfolio Report Card" in p and "For the 24 items" in p


# --- Combined card: rounds 1 + 2 pooled into one 40-site portfolio ---------------------
CB_DIR = waves.WAVES["combined"]["data_dir"]
NOT_SHARED = {"Ability to get help resolving workplace or technology issues while on site",
              "Support from a community manager"}
KEY = ["dimension", "item", "site"]
needs_combined = pytest.mark.skipif(not os.path.exists(os.path.join(CB_DIR, "meta.json")),
                                    reason="combined not built")


@pytest.fixture(scope="module", params=[True, False], ids=["completed", "all"])
def cb(request):
    return R.load_context(request.param, "combined")


def _rows(df):
    return df.sort_values(KEY).reset_index(drop=True)


@needs_combined
def test_combined_is_not_a_selectable_round():
    assert "combined" not in waves.selectable_waves()
    assert waves.selectable_waves()[:2] == ["round1", "round2"]


@needs_combined
def test_combined_scope_and_items(cb, c1, c2):
    """c1 / c2 give the site lists (the same in both populations)."""
    m = cb.meta
    assert m["ten_sites"] == c1.meta["ten_sites"] + c2.meta["ten_sites"] and len(m["ten_sites"]) == 40
    assert m["site_round"]["GA-Atlanta"] == "Round 1" and m["site_round"]["CT-Wallingford"] == "Round 2"
    assert {i["item"] for i in m["items_not_shared"]} == NOT_SHARED
    assert len(cb.scores) == 28 and not set(cb.scores["item"]) & NOT_SHARED
    assert set(cb.intervals["site"]) == set(m["ten_sites"]) | {"Combined (40 sites)"}
    # round 1's stray respondents at round 2 sites stay out: every combined respondent is in
    # scope for its own round, and each round contributes exactly its own respondents
    rs = cb.resp_scores
    for lab, key in (("Round 1", "round1"), ("Round 2", "round2")):
        own = R.load_context(cb.completers_only, key)
        part = rs[rs["survey_round"] == lab]
        assert set(part["site"]) <= set(own.meta["ten_sites"])
        assert len(part) == len(R.company_respondents(own))


@needs_combined
@pytest.mark.parametrize("suffix", ["", "_all"])
def test_combined_sites_keep_their_own_numbers(suffix):
    """Round 2 sites are identical to their round 2 build; round 1 sites differ only by the
    two items round 2 did not ask; both rounds' sites are resampled as on their own cards."""
    rd = lambda d, f: pd.read_csv(os.path.join(d, f + suffix + ".csv"))
    cbs, r1s, r2s = (rd(d, "scores_by_site") for d in (CB_DIR, R.DATA, R2_DIR))
    s1 = waves.ROUND1_SITES
    assert _rows(cbs[~cbs["site"].isin(s1)]).equals(_rows(r2s))
    assert _rows(cbs[cbs["site"].isin(s1)]).equals(_rows(r1s[r1s["site"].isin(s1) & ~r1s["item"].isin(NOT_SHARED)]))
    civ, iv2 = rd(CB_DIR, "site_intervals"), rd(R2_DIR, "site_intervals")
    r2_sites = set(iv2["site"]) - {"Round 2 (30 sites)"}
    a = civ[civ["site"].isin(r2_sites)].reset_index(drop=True)
    b = iv2[iv2["site"].isin(r2_sites)].reset_index(drop=True)
    assert a.equals(b)


@needs_combined
def test_combined_average_pools_both_rounds(cb):
    o1, o2 = (R.load_context(cb.completers_only, k) for k in ("round1", "round2"))
    s1, s2 = (o.scores.set_index(["dimension", "item"]) for o in (o1, o2))
    sc = cb.scores.set_index(["dimension", "item"])
    assert (sc["n"] == s1.loc[sc.index, "n"] + s2.loc[sc.index, "n"]).all()
    w = (s1.loc[sc.index, "mean_support"] * s1.loc[sc.index, "n"]
         + s2.loc[sc.index, "mean_support"] * s2.loc[sc.index, "n"]) / sc["n"]
    assert (abs(sc["mean_support"] - w) < 0.002).all()       # pooled by respondent
    assert cb.meta["round_index"] == {"Round 1": R.company_value(o1, "Index"), "Round 2": R.company_value(o2, "Index")}
    lo, hi = sorted(cb.meta["round_index"].values())
    assert lo < R.company_value(cb, "Index") < hi
    if cb.completers_only:
        assert R.company_value(cb, "Index") == 66.0


@needs_combined
def test_combined_ids_unique_and_comments_from_each_round(cb):
    c = cb.comments
    assert c["comment_id"].is_unique and cb.resp_scores["respondent"].is_unique
    assert set(R.company_comments(cb)["respondent"]) <= set(R.company_respondents(cb)["respondent"])
    n1 = R.company_comments(R.load_context(cb.completers_only, "round1"))
    n2 = R.company_comments(R.load_context(cb.completers_only, "round2"))
    assert len(R.company_comments(cb)) == len(n1) + len(n2)
    assert c.loc[c["survey_round"] == "Round 2", "comment_id"].min() >= waves.ID_OFFSET
    assert c.loc[c["survey_round"] == "Round 1", "comment_id"].max() < waves.ID_OFFSET


@needs_combined
def test_combined_card(cb):
    h = R.build_portfolio_report(cb)
    body = h.split("</style>", 1)[1]
    assert "PulsePoints — Combined Portfolio Report Card" in body
    assert "Combined Overall PulsePoint Experience Index" in body
    assert "<th>Round</th>" in body and body.count("<span class='rtag'>Round 1</span>") == 10
    assert body.count("<span class='rtag'>Round 2</span>") == 30
    assert h.count("<table class='qgrid'>") == 3            # 40 sites split into three grids
    assert "For the 22 items with an Importance rating" in body
    assert "the combined Index (" in body and "different sites" in body
    assert "items both rounds asked" in body and "treated as the same question" in body
    # no side-by-side comparison any more
    for gone in ("Round 2 − Round 1", "Round averages", "Standing vs own round"):
        assert gone not in body
    # each standing is against the combined average
    comp = R.company_value(cb, "Index")
    for b in R.portfolio_data(cb)["board"]:
        assert b["standing"] == R.standing_label(b["lo"], b["hi"], comp)


@needs_combined
def test_combined_card_has_no_comment_text(cb):
    body = R.build_portfolio_report(cb).split("</style>", 1)[1]
    sample = cb.comments[cb.comments["char_len"] > 80]["comment"].head(200)
    assert not any(t[:60] in body for t in sample)
