"""Combined portfolio report card — round 1 and round 2 pooled into one portfolio.

The combined card is the portfolio card built on the "combined" data (waves.py): the 40
sites of both rounds (each round's own in-scope respondents), scored on the items both
rounds asked, with ONE benchmark — the combined average, the 40 sites pooled. Every
site's Above / In line / Below standing is measured against that combined average; a
site's own card still compares it with its own round.

The rounds surveyed different sites (possibly at different times), and round 1's sites
average higher than round 2's, so the card says so beside the standings and shows each
site's round.

    python build_data.py --wave combined          # pooled scores and intervals -> data/combined/
    import combined_report as C
    html = C.build_combined_portfolio(C.load_context(True))

(Until December 2026 this module built a side-by-side Round 1 vs Round 2 comparison card;
the owner replaced it with this pooled card.)
"""
import os

import reports as R
import waves


def is_built():
    """True once `build_data.py --wave combined` has written data/combined/."""
    return os.path.exists(os.path.join(waves.WAVES["combined"]["data_dir"], "meta.json"))


def load_context(completers_only=True):
    return R.load_context(completers_only, "combined")


def build_combined_portfolio(ctx=None, data=None, completers_only=True):
    """Self-contained HTML — the combined (rounds 1 + 2 pooled) portfolio report card."""
    ctx = ctx if ctx is not None else load_context(completers_only)
    return R.build_portfolio_report(ctx, data)


def build_combined_pdf(ctx=None, data=None, completers_only=True):
    return R.html_to_pdf(build_combined_portfolio(ctx, data, completers_only))
