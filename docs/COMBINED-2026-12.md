# PPIndex — Combined portfolio card: rounds 1 + 2 pooled (December 2026)

The combined portfolio card no longer puts Round 1 and Round 2 side by side. It now pools both
rounds into **one portfolio of 40 sites** with one benchmark, the combined average.

## Decisions (owner, 2026-12-15)

| Question | Decision |
|---|---|
| The side-by-side comparison card | Replaced by the pooled card (same download buttons and file names). |
| Benchmark for a site's standing on the combined card | The combined average: the 40 sites pooled. |
| Two Service Level items Round 2 did not ask | Left out for every site; all 40 sites are scored on the 28 items both rounds asked. |

Unchanged: each round's own cards (site and portfolio) and every Round 1 / Round 2 number. A
site's own card still compares it with its own round.

## How the combined data is built

`python build_data.py --wave combined` reads both rounds' `raw_deid.xlsx` and writes the pooled
scores, intervals and `meta.json` to `data/combined/`. Rerun it after rebuilding either round.

- **Scope:** each round keeps its own in-scope respondents only. Round 1's 53 completed
  respondents at sites that were in scope only in Round 2 (24 of them at Bryn Mawr) stay out, as
  they were never part of Round 1's results.
- **Items:** an item a round did not ask is blanked for everyone, so all sites are scored the same
  way. Round 2 sites' numbers are identical to their Round 2 cards. A Round 1 site's Service Level
  and Index move slightly, because they now average 6 Service items instead of 8: Index changes are
  at most 0.4 (Chicago-Willis Tower −0.4, Richmond −0.4, Norfolk −0.3, Indianapolis +0.3).
- **Q19:** Round 2's header text is matched to Round 1's by question number (owner: same question).
- **Intervals:** each site is resampled with its own round's bootstrap stream (seed 20261110), so
  Round 2 sites' margins are identical to their own cards. The combined row resamples within every
  site and pools, as the single-round company rows do.
- **Comments and respondent scores** are not copied. `reports.load_combined_context()` reads them
  from each round's folder, so tagging overrides saved in either round reach the combined card.
  Respondent and comment IDs restart in every export, so Round 2's get `waves.ID_OFFSET` (1,000,000)
  added to keep them unique.

## Results (completed responses)

| Measure | Combined (40 sites) |
|---|---:|
| Index | 66.0 ± 0.4 |
| Work Activity | 59.2 ± 0.7 |
| Physical Feature | 63.4 ± 0.5 |
| Service Level (6 shared items) | 71.5 ± 0.4 |
| Digital & Tech | 70.0 ± 0.5 |

5,216 respondents (2,928 Round 1, 2,288 Round 2); 9,059 comments from 3,613 people.

Standing against the combined average:

| Sites | Above | In line | Below |
|---|---:|---:|---:|
| Round 1 (10) | 7 | 3 | 0 |
| Round 2 (30) | 2 | 12 | 16 |

25 of the 40 standings differ from the sites' own cards. Round 1's sites average 69.0 on their own
card and Round 2's 62.3, so Round 1 sites tend to sit above the combined average and Round 2 sites
below it. The card says this beside the standings and shows each site's round. The rounds surveyed
different sites, possibly at different times, so a difference between a Round 1 and a Round 2
site is not a change at either site.

Status at the combined average (22 items with Importance): 9 Under Supported, 12 Target, 1 Over.
Highest Friction: focused individual work (31), spaces for focused work (28), spaces for discretion
(28), tasks requiring discretion (25), thermal comfort (22).

## Code

- `waves.py`: the `combined` wave (not offered in the round selector: `selectable_waves()`),
  `COMBINED_FROM`, `ID_OFFSET`.
- `build_data.py --wave combined`: pooled scores only. Single-round builds are byte-identical to
  before, checked by rebuilding both rounds.
- `reports.py`: `load_context(..., "combined")`, combined wording (`company_def`,
  `shared_items_note`), and a Round column on the combined portfolio card. Round 1 and Round 2
  cards render byte-identical to before.
- `combined_report.py`: now a thin wrapper around the portfolio card on the combined data. The
  side-by-side comparison code is in git history (before this change).
- App, Site Reports tab: the Combined downloads produce the pooled card, and a *Preview* switch
  shows it in the app.
- `tests/test_waves.py`: the comparison test is replaced by combined-card tests. They check scope,
  that sites keep their own round's numbers, pooling, IDs, standing against the combined average,
  and that no comment text appears.
