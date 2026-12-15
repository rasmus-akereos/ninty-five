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

## Part 2: timing and price strategies, and four more rules (2026-12-15)

Asked for in conversation ("Try and do that"). These use more columns of
the season files:
- the earlier prices, collected a day or two before kick-off (Bet365
  `B365H/D/A`, Pinnacle `PSH/D/A`, best of about 40 books `MaxH/D/A`);
- over/under 2.5 goals, early and closing (`B365>2.5`, `P>2.5`,
  `B365C>2.5`, `PC>2.5`);
- Asian handicap at the closing line (`AHCh`, `B365CAHH/A`, `PCAHH/A`).

The single-file leagues have none of these. They take part only in the
rules that use closing 1X2 prices.

Every pick is still valued against Pinnacle's closing fair price for its
own market (1X2, the over/under pair, or the handicap pair). It is still
judged by the same verdict.

| Name | Pick |
|---|---|
| `board_early` | Bet365's early 1X2 price when it beats Pinnacle's early fair price by 3% (the board's own rule, min edge 0.03); the outcome with the largest edge |
| `board_early_goals` | The same, on over/under 2.5 |
| `best_early` | The best early price across bookmakers (MaxH/D/A) when it beats Pinnacle's early fair price by 3% |
| `consensus_early` | Bet365's early price when it beats the de-margined average of all bookmakers' early prices (AvgH/D/A) by 3%: the user's idea, "if multiple bookies agree, take the bet at Danske Spil" |
| `board_close` | Bet365's closing price when it beats Pinnacle's closing fair price by 3%. Its value against the close is positive by construction, so only its profit says anything; compared with `board_early` it answers "early or late" |
| `under_25` | Under 2.5 goals, at Bet365's closing price |
| `under_25_low` | As `under_25`, in leagues whose previous season averaged under 2.5 goals |
| `ah_fav` / `ah_dog` | The favourite or the underdog on the closing Asian handicap line, when the line is 1 goal or more |
| `dead_rubber` | The opponent of a team with nothing to play for: 6 or fewer matches left, safe from the bottom 3, and out of reach of 6th place (a proxy; leagues' real places differ) |
| `home_midweek` / `home_weekend` | The home team, in Tuesday–Thursday matches and in weekend matches |

`best_early` uses the best price among about 40 bookmakers, several of
which Danish players can't use. It is an upper bound on what comparing
prices could give.

A diagnostic, not a rule: when Pinnacle's fair price moved by 3 points or
more between early and close, the report shows how much of the move
Bet365's price followed. It also shows what Bet365's early price on the
side that firmed would have been worth against the close. That figure
assumes the move was known, so it is an upper bound on following moves.

Asian handicap quarter lines settle half on each neighbouring line. A
push returns the stake.
