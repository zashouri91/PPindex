"""Safety & Security card: the comment lens (safety.py) and the card (safety_report.py).
Lens tests use made-up sentences; card tests read the combined data but assert no
comment text."""
import os
import re

import pandas as pd
import pytest

import design
import reports as R
import safety as S
import safety_report as SR
import waves
from conftest import strip_comment_text

CB_DIR = waves.WAVES["combined"]["data_dir"]
needs_combined = pytest.mark.skipif(not os.path.exists(os.path.join(CB_DIR, "meta.json")),
                                    reason="combined not built")


# --- the lens --------------------------------------------------------------------------
@pytest.mark.parametrize("sentence,topic", [
    ("I don't feel safe walking to the parking garage after dark.", S.PERSONAL),
    ("There have been several car break-ins in the lot.", S.PERSONAL),
    ("The parking garage is poorly lit.", S.PERSONAL),
    ("Security at the front desk is always friendly.", S.SECURITY),
    ("The turnstiles are slow and the badge reader often fails.", S.SECURITY),
    ("There is nowhere to lock up my valuables.", S.SECURITY),
    ("The loose carpet is a trip hazard.", S.BUILDING),
    ("Nobody knew where to go during the fire drill.", S.BUILDING),
    ("I was stuck in the elevator for ten minutes.", S.BUILDING),
    ("There are mice in the kitchen.", S.HEALTH),
    ("The wipes are always empty so desks never get sanitized.", S.HEALTH),
    ("The air quality makes me sick.", S.HEALTH),
])
def test_lens_finds_topic(sentence, topic):
    assert topic in S.topics_in(sentence)


@pytest.mark.parametrize("sentence", [
    "Keyboards and mice are often missing.",                         # computer mice
    "The app has bugs when I book a desk.",                           # software bugs
    "My weekly trip to the office takes an hour.",                   # travel
    "People keep stealing desks that were reserved.",                 # etiquette, not theft
    "I come in only to get a badge swipe for tracking.",              # attendance, not security
    "Prior to COVID I worked from home.",                            # a date, not illness
    "I feel like a visitor in my own office.",                        # not visitor management
    "Job security matters to me.",
    "Security assessment work for clients needs private rooms.",      # security as a subject
    "We are often stuck in a booth with only our laptop.",           # not trapped
    "I had to leave for a family emergency.",
    "It's safe to say the office is noisy.",
])
def test_lens_skips_false_hits(sentence):
    assert S.topics_in(sentence) == []


@pytest.mark.parametrize("text,tone", [
    ("I don't feel safe in the parking garage.", S.CONCERN),
    ("Currently the security covering the front desk is not very friendly.", S.CONCERN),
    ("There should be more security patrols in the lot.", S.CONCERN),
    ("The security staff makes me feel safe and are always kind.", S.POSITIVE),
    ("The parking lot is well-lit and I feel safe walking to my car.", S.POSITIVE),
    ("I feel safe in the office, but the crime in the area worries me.", S.MIXED),
])
def test_tone(text, tone):
    assert S.mention_tone(text) == tone


def test_topic_words_do_not_drive_the_fallback_model():
    # VADER scores "safety" / "security" as positive words; with no safety cue the tone
    # must not turn positive just because they appear
    assert S.mention_tone("Security is on the other side of the building.") != S.POSITIVE


def test_sentences_keep_abbreviations():
    assert S.sentences("Badge access from 6:00 a.m. is unreliable. The St. Louis lot is dark.") == [
        "Badge access from 6:00 a.m. is unreliable.", "The St. Louis lot is dark."]


@pytest.mark.parametrize("sentence,named", [
    ("Ricky is consistently present in the garage.", True),           # a name opening the sentence
    ("Our guard Jay is great.", True),
    ("Security is always kind and welcoming at the front desk.", False),
    ("The Mason security team is always pleasant.", False),           # a site, not a person
    ("Dawn (office manager) does a great job.", True),
])
def test_name_screen(sentence, named):
    common = S.common_words(["security is kind", "the guard is great", "the team is pleasant"] * 3)
    assert S.looks_like_name(sentence, common) == named


def test_incidents_are_not_quotable():
    assert not S.quotable("I was stuck in the elevator for several minutes once this year.")
    assert not S.quotable("Last weekend someone was assaulted in the garage next door.")
    assert S.quotable("The parking garage does not feel safe after dark for anyone walking alone.")


# --- the card --------------------------------------------------------------------------
@pytest.fixture(scope="module", params=[True, False], ids=["completed", "all"])
def cb(request):
    return R.load_context(request.param, "combined")


@pytest.fixture(scope="module")
def card(cb):
    dd = SR.safety_data(cb)
    return dd, SR.build_safety_report(cb, dd)


@needs_combined
def test_card_sections_and_scope(cb, card):
    dd, h = card
    body = h.split("</style>", 1)[1]
    order = ["Key points", "Feeling comfortable and safe, by site", "What people raise about safety and security",
             "Safety concerns by site", "Sites to look at", "Related survey items by site", "In their words",
             "Data source &amp; method"]
    pos = [body.find(x) for x in order]
    assert all(p >= 0 for p in pos) and pos == sorted(pos)
    assert dd["n_sites"] == 40 and body.count("<span class='rtag'>Round 1</span>") >= 10
    sites = [r["site"] for r in dd["sites"]]
    assert sites == sorted(sites) == sorted(cb.meta["ten_sites"])          # alphabetical, every site


@needs_combined
def test_q12_numbers(cb, card):
    dd, h = card
    rs = R.company_respondents(cb)
    q = pd.to_numeric(rs[SR.Q12_COL], errors="coerce").dropna()
    assert dd["q12"]["n"] == len(q) and abs(dd["q12"]["mean"] - q.mean()) < 1e-9
    assert abs(dd["q12"]["agree"] - (q >= 4).mean() * 100) < 1e-9
    comp = round(q.mean(), 2)
    for r in dd["sites"]:
        sig = R.agreement_sig(cb, r["site"], SR.Q12_COL)
        assert r["standing"] == sig["standing"]
        if r["standing"] == R.STANDING_BELOW:
            assert sig["hi"] < comp
    assert set(dd["below"]) <= {f["site"] for f in dd["flags"]}


@needs_combined
def test_topic_counts_are_people(cb, card):
    dd, _h = card
    M, n = dd["mentions"], dd["n_resp"]
    for t in dd["topics"]:
        g = M[M["topic"] == t["topic"]]
        assert t["people"] == g["respondent"].nunique() <= n
        assert t["concern"] <= t["people"] and t["positive"] <= t["people"]
    assert dd["any"]["people"] == M["respondent"].nunique()
    assert set(M["respondent"]) <= set(R.company_respondents(cb)["respondent"])


@needs_combined
def test_flags_follow_the_rule(card):
    dd, _h = card
    for f in dd["flags"]:
        assert f["below"] or f["more"]
        if f["more"]:
            assert f["n"] >= SR.FLAG_MIN_N and f["q"] < SR.FLAG_ALPHA and f["concern"] > f["rest"]


@needs_combined
def test_quotes_are_verbatim_site_only_and_screened(cb, card):
    dd, h = card
    texts = R.company_comments(cb)["comment"].astype(str)
    n_by = dd["n_by_site"]
    common = S.common_words(texts)
    tenures, roles = set(cb.meta.get("tenures", [])), set(cb.meta.get("roles", []))
    for t, qs in dd["quotes"].items():
        for kind in ("concern", "positive"):
            for x in qs[kind]:
                assert texts.str.contains(x["text"], regex=False).any()       # a real sentence, unedited
                assert n_by.get(x["site"], 0) >= S.QUOTE_MIN_SITE_N
                assert not S.looks_like_name(x["text"], common) and S.quotable(x["text"], common)
    for cite in re.findall(r"<cite>(.*?)</cite>", h, re.S):
        assert not any(v and v in cite for v in tenures | roles)


@needs_combined
def test_card_follows_house_style(card):
    _dd, h = card
    css = "".join(re.findall(r"<style>(.*?)</style>", h, re.S))
    assert not re.findall(r"#[0-9a-fA-F]{3,6}\b", css.replace(design.css_vars(), ""))
    body = re.sub(r"<style>.*?</style>", "", h, flags=re.S)
    assert not re.findall(r"style='[^']*#[0-9a-fA-F]{3,6}", body)
    screen = re.sub(r"@media print\s*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css)
    assert min(float(s) for s in re.findall(r"font-size:\s*([\d.]+)px", screen)) >= design.MIN_NOTE_PX_SCREEN
    own = strip_comment_text(h)
    assert not re.search(r"\bthird\b", own, re.I) and not re.search(r"#\d+ of \d+", own)
    assert "data:image/png" not in h
    assert "not a pure safety measure" in own and "not been validated" in own
