# Rating models for single bets: a walk-forward test before anything goes live

## Why

Value against Pinnacle is the app's working edge, but very few prices
qualify, so the user wants a team-strength model that picks single bets
on Danske Spil (Oddset) by itself. They call it the Elo model. Their inbox
note (`docs/inbox/ninety-five-betting-strategy.md`, §6) describes a
calibrated *form score*, and warns (§1) that Elo-type ratings alone rarely
beat the closing price, with any edge more likely in lower and niche
leagues. In November the app's own Dixon-Coles goals model lost to
Pinnacle's prices over 8,000 matches. On 2026-12-15 a backtest showed the
Tips coupon "value" was mostly forecasts disagreeing with a crowd that was
right.

So the question comes first: **does either model find bets that beat the
market, in which leagues?** It is answered from the season files already
in `data/`, at no cost and with nothing live.

## Goals

1. Three rating models, run over the season files without look-ahead:
   - **Elo:** one rating per team, updated after every match.
   - **Form score:** the note's §6 model, described below.
   - **Recent goals** (the user's idea, 2026-12-15): goals scored and
     conceded over each team's last few matches, to track momentum.

   The board's existing Dixon-Coles goals model is also run through the
   same test as a fourth row, unchanged, for comparison.
2. Each model turned into home/draw/away probabilities, calibrated only on
   seasons before the one being tested.
3. A bet rule fixed in advance (below) that picks bets at a soft book's
   closing price.
4. A report per league and model:
   - the number of picks;
   - how the picks stand against Pinnacle's closing fair price;
   - profit at the soft book's closing prices;
   - the model's accuracy against Pinnacle's;
   - **whether the league passes**.
5. One command runs it all again, so it can be repeated as seasons are
   added.

## Non-goals

- Live logging of picks, a board column, notifications. These are built
  later, in their own design, and only for leagues that pass. Decided
  2026-12-14: model picks never notify before passing.
- Changing the board's goals model or its Pinnacle pricing.
- Markets other than 1X2. Tips. Cups and European competitions (no
  closing prices in the files).
- Downloading anything. Only the files in `data/` are used.

## Anti-goals

- **Look-ahead.** No rating, calibration or setting may use a match on or
  after the day being predicted. A test that leaks is worse than none: it
  would send the user to bet.
- **Tuning on the test.** Every setting (Elo constants, buckets, bet
  rule) is fixed from calibration seasons, or fixed in this document,
  before test seasons are scored. Test seasons are scored once per run,
  with frozen settings.
- **Calling luck a pass.** About 30 leagues × 4 models are tested, so a
  few will look good by chance. A pass needs enough picks and a margin
  that survives resampling. The report says how many passes chance alone
  would give.

## Decided by the user (2026-12-15)

- Build the test first; anything live only for leagues that pass
  (approach 1).
- Test big and lower leagues, report by league (option 2). The user would
  bet a lower league such as England 3 or Spain 2 if the model works
  there.
- The pass bar is 200 picks, in every league; anything below is flagged
  "too few picks".
- Both Elo and the note's form score: Elo as the main model (designer's
  proposal, not objected to).
- A third model from the user: teams' recent goal averages ("if they on
  average score two goals per match, and the other score 1.2, then the
  two beats 1.2 ... just to track momentum"). Built as "recent goals"
  below. The board's goals model is added as a fourth row (designer's
  call: it is the long-memory version of the same idea, and lost to
  Pinnacle in November).

## The data (checked 2026-12-15)

| Files | Seasons on disk | Pinnacle closing (PSCH/D/A) | Soft closing |
|---|---|---|---|
| Main leagues (E0, SP1, I1, D1, F1, N1, P1, B1, T1, G1, SC0) `<code>_<yyyy>.csv` | 2021-22 to 2026-27 | full 2021-22 to 2024-25; ~25–55% of 2025-26; none 2026-27 | B365CH/D/A, all matches |
| Lower tiers (E1, E2, E3, SP2, I2, D2, F2) | 2023-24 to 2026-27 | full 2023-24, 2024-25; ~25–50% of 2025-26 | B365C, all |
| Single-file leagues (AUT, DNK, FIN, IRL, NOR, POL, ROU, SWE, SWZ) `<code>.csv` | 2012 to 2026 | ~92% of matches | B365C only ~10%; AvgCH/D/A (market average closing) all |

Column names differ: main files use `HomeTeam, AwayTeam, FTHG, FTAG, FTR`,
single-file leagues use `Home, Away, HG, AG, Res, Season`. `data.py`'s
loaders drop the odds, so the test reads the cached CSVs itself.

Matches without results are skipped. Matches without Pinnacle closing
prices still update ratings, but can't be test picks.

## Approaches

1. **Test first, live only for what passes (chosen).** A self-contained
   module and a command. Nothing new runs in the app.
2. Test plus quiet live logging now. Not chosen: twice the building, likely
   wasted if nothing passes.
3. Elo as an input to the goals model. Not chosen: it blurs whether Elo
   adds anything, and that model already lost to Pinnacle.

## How it works

### Ratings

**Elo.**
- One rating chain per country across its tiers (England E0–E3; Spain
  SP1–SP2; Italy I1–I2; Germany D1–D2; France F1–F2), so promoted and
  relegated teams keep their rating. Each single-file league is its own
  chain.
- Update after each match: `R += K · g(goal difference) · (score − expected)`.
  Here `expected = 1 / (1 + 10^(−(R_home + H − R_away)/400))`, score is
  1/½/0, and `g` grows with the margin (e.g. `ln(|gd|+1)+1`).
- At each new season, ratings move part of the way back to the tier's
  mean.
- A team first seen starts at the mean of its tier's teams, less a fixed
  amount for promoted sides.
- K, H, the season regression and the newcomer offset are chosen per
  chain by 1X2 log loss on that chain's calibration seasons only. The
  rest of the formula is fixed here.

**Form score** (note §6).
- For each team, points per game over its last 5 league matches. Each
  result is weighted by the opponent's own points per game at that time
  (strong opponent = more weight).
- Form difference = home form − away form + a fixed home bonus.
- Calibration: group calibration-season matches into 6 buckets by form
  difference (equal counts). Each bucket's home/draw/away frequencies are
  the probabilities.
- A team with fewer than 5 matches in the data has no form score and gets
  no pick.

**Recent goals.**
- For each team, goals scored and conceded per match over its last 6
  league matches, home and away together.
- Expected goals: `home attack × away conceded ÷ league average × home
  factor`, and `away attack × home conceded ÷ league average ÷ home
  factor`. The league average and home factor come from calibration
  seasons.
- Probabilities from two independent Poisson goal counts (score grid up
  to 10 goals).
- A team with fewer than 6 matches in the data gets no pick.
- The window length (6) is fixed here; the builder may report 4 and 10 as
  extra rows marked "not used for passing".

**The board's goals model** (`model.DixonColes` with the board's
settings). Refitted per test season on the earlier data only, as
`validate.py` / `cli.py backtest` already do. If refitting per match is
too slow, refit weekly (no look-ahead either way). It is not tuned
further.

### From rating to probabilities (Elo)

An ordered-logit model on the rating difference (home advantage
included), fitted per league on its calibration seasons: two cut-points
giving P(home), P(draw), P(away).

### Walk-forward

- Ratings run through every season in date order, from the first file.
- **Test seasons**, per league: every season with Pinnacle closing prices
  that has at least one full earlier season of that league in the files
  (designer's call after the builder check: two would leave the lower
  tiers almost nothing). Main leagues: 2022-23, 2023-24, 2024-25 and the
  part of 2025-26 with prices. Lower tiers: 2024-25 and the priced part of
  2025-26; their Elo is warmed up through the country chain, whose top
  tier starts 2021-22. Single-file leagues: 2014 onward.
- For each test season, calibration (Elo constants, ordered logit,
  buckets) uses only the seasons before it. That is an expanding window,
  refitted once per test season.

### The bet rule (fixed here, from the note)

- **Soft price:** Bet365 closing (B365C*) where present, otherwise the
  market average closing (AvgC*). The report says which was used.
- A pick is any outcome with `p_model − 1/soft_odds ≥ 0.02`, or
  `≥ 0.03` when `soft_odds < 1.60`. At most one pick per match: the one
  with the largest gap.
- Flat 1-unit stakes.

### Measures, per pick and summed per league and model

- **Against the closing price:** `fair_close × soft_odds − 1`, where
  `fair_close` is Pinnacle's closing probability for that outcome,
  de-margined as the app does (`value.market_probabilities`). It is the
  sharpest estimate of what the bet was worth.
  - Ordinary closing-line value (odds taken ÷ closing odds) is meaningless
    here, because the pick is taken at the closing price.
- **Profit:** units won at the soft price.
- **Model accuracy:** 1X2 log loss of the model and of Pinnacle's closing
  fair prices, on all test matches of the league.
- **Picks:** count, average odds, hit rate.

### Prices the user can actually get (designer's call)

The user bets at Danske Spil, whose prices sit lower than Bet365's or the
market average. So every profit and against-the-close figure is also
given with the soft price cut by 2% (`soft_odds × 0.98`), and a pass must
hold there too. Where the soft price is the market average (AvgC: most
single-file seasons), the verdict is marked "on market-average prices", a
weaker stand-in than Bet365. Betfair exchange prices are not used to fill
Pinnacle's gaps.

### Passing

A league × model passes when, over its test seasons, all three hold:
- at least 200 picks (decided by the user 2026-12-15, after the builder
  check showed the lower tiers have too few priced matches for 400);
- the average against-the-close value is above 0, with its 95% one-sided
  bootstrap lower bound (resampling picks) also above 0;
- profit at the soft prices is above 0;
- both of the above also hold with the soft price cut by 2%.

The report lists every league × model with these figures. Passes come
first. Leagues with too few picks are marked "too few picks", never
"fail". With 200 picks a pass is more often luck than with 400, so the
report gives each pass's bootstrap lower bound and number of picks next to
it. The report also states how many passes ~120 tests would give at a
5% false-pass rate (about 6), so one or two passes are read with care.

## Constraints

- Offline. Reads `data/*.csv` only; the cached files are used as they
  are, without refreshing.
- Python, inside `ninety_five`, with numpy, pandas and scipy as the
  project already uses. No new dependencies.
- Deterministic: the same files give the same report (seeded bootstrap).
- Runs in a few minutes on the PC.
- Must not change the app's behaviour. There is nothing new in the app or
  on the page.

## Left to the builder

- Module, function and command names. Where the report is written
  (somewhere git ignores) and its layout (a Markdown table, plus a CSV of
  every pick for inspection).
- The search grid for the Elo constants and the optimiser for the ordered
  logit.
- How team names are matched across a country's tiers. They come from the
  same source, so exact names are expected; report any that don't chain.
- How promoted teams are recognised (a team new to a tier this season).

## Verification

- **Unit tests on small synthetic seasons:**
  - Elo updates (a win against a stronger side raises the rating more);
  - season regression and newcomer starts;
  - the form score and its weighting;
  - bucket and ordered-logit calibration giving probabilities that sum
    to 1;
  - the bet rule at the 1.60 boundary;
  - the against-the-close measure on a worked example (fair 0.4865 ×
    2.15 − 1 = +4.6%, the note's own example).
- **A look-ahead test:**
  - changing a result on or after a match's date must not change that
    match's prediction;
  - changing a result in the test season must not change that season's
    calibration.
- **A sanity check:** a model that is handed Pinnacle's own closing
  probabilities must show about −margin against the close and fail. A
  model handed the actual results must pass. This checks the measures,
  not the models.
- One full run on the real files. Report the table and the overall
  answer to the user.
