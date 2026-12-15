# Match-picking rules: a test against Pinnacle's closing prices

Short design (approved in conversation 2026-12-15: "Please do", to "write
this up as a short design and run it").

## Why

The rating models lost in every league (2026-12-15). The user wants to know
whether simple rules for *which* matches and bets to pick, with no opinion
on the game, find systematic mispricing. A first scan showed the
favourite–longshot bias at Bet365 closing prices: −1.1% at odds up to 1.30,
−34.5% above 8.00.

## Approach

Reuse the rating-model test's data, test seasons, measures and verdict
(`rating_data`, `rating_test.verdict`). Each rule turns the season files
into picks: one outcome per match at most. Rules need no calibration, so
there's nothing to fit and nothing to leak, as long as features use only
earlier matches.

Not chosen:
- A model per rule. The point is rules that need no model.
- Every priced season. Test seasons are kept the same as the rating
  test's, so the two can be compared.

## The rules (fixed before the run)

| Rule | Pick |
|---|---|
| `fav_130` | Back the favourite when its soft price ≤ 1.30 |
| `fav_160` | Back the favourite when its soft price ≤ 1.60 |
| `after_heavy_loss` | Back a team whose previous league match was lost by 3+ goals |
| `against_big_win` | Back the opponent of a team whose previous league match was won by 3+ goals |
| `against_promoted` | Back the opponent of a promoted team (in a lower tier in its previous season in the files) in that team's first 6 league matches |
| `even_draw` | Back the draw when the home and away soft prices are within a factor 1.25 |
| `even_draw_low` | As `even_draw`, in a league whose previous season averaged under 2.5 goals per match |
| `home_dog` | Back the home team when its soft price is above the away team's |
| `rested` | Back the team with 6+ days' rest when the other has 3 or fewer |

Where a match qualifies under one rule twice (both teams), the match is
skipped.

## Measures and verdict

As in the rating-model test:
- picks are valued against Pinnacle's de-margined closing price;
- profit is taken at the soft closing price, and again at the price cut 2%;
- a pass needs at least 200 picks, value and its 95% bootstrap lower bound
  above 0, and profit above 0, both at full and at cut prices.

The verdict is given per rule × league and per rule pooled over all
leagues. The report states how many passes chance alone would give.

## Known limits

- The files hold league matches only. Rest days for `rested` miss cup and
  European matches, so congestion is undercounted.
- Late-season "dead rubbers" are left out. They need standings and each
  league's promotion and relegation places, and a rough proxy would test
  something else.

## Constraints

- Offline, deterministic, and no change to the app.
- A command `ninety-five rules-test`, writing the report to `data/reports/`.
