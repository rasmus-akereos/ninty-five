# Rating Models Test Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `ninety-five rating-test` command that walks four 1X2 models (Elo, form score, recent goals, the board's Dixon-Coles) through the cached season files without look-ahead, applies the note's bet rule at soft closing prices, and reports per league × model whether the picks beat Pinnacle's closing fair price and make money, with a pass verdict.

**Architecture:** Three new modules, all offline and outside the app. `rating_data.py` loads the cached CSVs with their odds into one frame. `rating_models.py` holds the four models as functions over that frame. `rating_test.py` holds the walk-forward, bet rule, measures, verdict and Markdown report. `cli.py` gets the command. Nothing in the app or on the page changes.

**Tech Stack:** Python 3.14, numpy, pandas, scipy (already used), pytest.

**Spec:** `docs/superpowers/specs/2026-12-15-rating-models-test-design.md`

## Global Constraints

- Offline: read `data/*.csv` as they are; never download or refresh.
- No look-ahead: a match's prediction uses only matches on earlier dates; a test season's calibration uses only earlier seasons.
- Settings frozen before scoring: Elo constants, buckets, ordered logit, recent-goals league average and home factor come from calibration seasons only.
- Bet rule: pick the outcome with the largest `p_model − 1/soft_odds` if it is `≥ 0.02` (`≥ 0.03` when `soft_odds < 1.60`); at most one pick per match; flat 1-unit stakes.
- Soft price: Bet365 closing (`B365CH/D/A`) where present, else market average closing (`AvgCH/D/A`); record which.
- Against-the-close value: `fair_close × soft_odds − 1`, with `fair_close` from `value.market_probabilities` on Pinnacle closing (`PSCH/D/A`).
- Pass: ≥ 200 picks; mean against-the-close value > 0 with its 95% one-sided bootstrap lower bound (seeded, 5,000 resamples of picks) > 0; profit > 0; and all three again with `soft_odds × 0.98`. Below 200 picks: "too few picks". Market-average-priced verdicts are marked so.
- Test seasons: seasons with Pinnacle closing and at least one full earlier season of that league in the files.
- Elo chains: ENG = E0, E1, E2, E3; ESP = SP1, SP2; ITA = I1, I2; GER = D1, D2; FRA = F1, F2; every other league its own chain.
- No new dependencies. The report and the picks CSV go under `data/reports/` (git-ignored).
- Tests: `/home/lunde/code/ninety-five/.venv/bin/python -m pytest -q` from the repo root.

## Review Focus

1. A team that changes tier mid-chain (promotion) must keep its Elo rating, not restart (test in Task 2).
2. Matches on the same date: no match may see another same-day result (test in Task 4's look-ahead test, which changes a same-day result).
3. Missing odds (no Pinnacle or no soft price): the match updates ratings but is never a pick or a log-loss row (test in Task 5).
4. A season file whose header starts with a byte-order mark (`﻿Div`, as `E0_2425.csv` does): columns still found (test in Task 1).
5. Single-file seasons written `2012/2013` versus calendar-year leagues: season order and "earlier season" are right (test in Task 1).

---

### Task 1: Loading the season files

**Files:** Create `ninety_five/rating_data.py`; Test `tests/test_rating_data.py`

**Interfaces — Produces:**
- `CHAINS: dict[str, list[str]]` (as in Global Constraints) and `chain_of(league: str) -> str`.
- `load_matches(data_dir: Path) -> pd.DataFrame` with columns `league, chain, tier, season, date, home, away, hg, ag, ph, pd_, pa, sh, sd, sa, soft_src`. Here `tier` is the index in its chain (0 = top); `season` is a sortable string `"2023-24"` (main files: from the file name `E0_2324.csv`; single-file: `"2012/2013"` → `"2012-13"`, `"2014"` stays `"2014"`); `ph/pd_/pa` are Pinnacle closing (NaN when missing); `sh/sd/sa` are soft closing; `soft_src` ∈ {`"B365"`, `"Avg"`, None}. Rows without a result are dropped. Sorted by `date`, then file order. Column names have BOMs and whitespace stripped. Read with `encoding="latin-1"`, `on_bad_lines="skip"`, dates `dayfirst=True, format="mixed"`. Skips `international_results.csv` and any file it can't parse (logs it).
- `test_seasons(m: pd.DataFrame) -> dict[str, list[str]]`: league → its test seasons.

- [ ] **Step 1: Write the failing tests** (write small CSVs in `tmp_path`):
  - `test_main_file_with_bom_and_season_from_name`: a file `E0_2324.csv` whose first header is `﻿Div`, with `HomeTeam, AwayTeam, FTHG, FTAG, PSCH.., B365CH.., AvgCH..`, gives `season == "2023-24"`, `league == "E0"`, `chain == "ENG"`, `tier == 0`, `soft_src == "B365"`.
  - `test_single_file_league_uses_average_when_bet365_missing`: `DNK.csv` with `Season "2014/2015"`, B365C empty and AvgC present gives `season == "2014-15"`, `soft_src == "Avg"`, `chain == "DNK"`.
  - `test_rows_without_result_dropped`.
  - `test_test_seasons_need_an_earlier_season_and_pinnacle`: E2 with seasons 2023-24 (priced), 2024-25 (priced), 2025-26 (half priced) gives `["2024-25", "2025-26"]`; a season with no PSCH at all is not a test season.
  - `test_real_files_load` (skip if `data/E0_2425.csv` is absent): `load_matches(Path("data"))` has all 30 leagues, more than 40,000 rows, and E0 2024-25 has 380 rows, all with `ph`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest -q tests/test_rating_data.py` — Expected: FAIL (no module).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** `"Rating models: the season files loaded with Pinnacle and soft closing prices"`

---

### Task 2: Elo and the ordered logit

**Files:** Create `ninety_five/rating_models.py`; Test `tests/test_rating_models.py`

**Interfaces:**
- Consumes the Task 1 frame.
- Produces:
  - `@dataclass(frozen=True) EloSettings(k: float = 20, home: float = 60, regress: float = 1/3, newcomer: float = -50)`
  - `elo_diffs(m: pd.DataFrame, s: EloSettings) -> np.ndarray`: per row (in `m`'s order), `R_home + s.home − R_away` *before* the match.
    - Ratings are kept per `(chain, team)`; all matches on one date are predicted before any of that date's results update.
    - Update: `ΔR = s.k · (ln(|gd|+1)+1) · (score − 1/(1+10^(−diff/400)))`.
    - At a team's first match of a new season, its rating moves `regress` of the way to the mean of its tier's ratings.
    - A team never seen starts at its tier's current mean + `newcomer` (mean 1500 when the tier is empty).
  - `ELO_GRID`: K ∈ {10, 20, 30, 40}, home ∈ {30, 60, 90}, regress ∈ {0, 1/3, 2/3}, newcomer ∈ {0, −50, −100}.
  - `fit_ordered_logit(x: np.ndarray, outcome: np.ndarray) -> tuple[float, float, float]` (slope, cut1, cut2; outcome 0 home, 1 draw, 2 away), by `scipy.optimize.minimize` on the negative log likelihood.
  - `ordered_logit_probs(x, params) -> np.ndarray` (n, 3), rows sum to 1.
  - `outcome_of(m) -> np.ndarray` (0/1/2).
  - `log_loss(p: np.ndarray, outcome: np.ndarray) -> float`.

- [ ] **Step 1: Write the failing tests:**
  - `test_upset_win_raises_rating_more`: two synthetic matches. A weaker team beating a stronger one gains more than a stronger team beating a weaker one by the same score.
  - `test_same_day_results_not_seen`: two matches on one date involving the same team. The second's diff equals what it would be with the first match removed.
  - `test_promoted_team_keeps_rating`: a team plays E1 in 2023-24, then E0 in 2024-25. Its first E0 diff uses its carried, regressed rating, not the newcomer start.
  - `test_season_regression`: with `regress=1`, every team starts the new season at its tier mean.
  - `test_ordered_logit_recovers_direction_and_sums_to_one`: synthetic data where a larger x means more home wins. Fitted slope > 0, and probabilities sum to 1 and rise with x for home.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest -q tests/test_rating_models.py` — Expected: FAIL.
- [ ] **Step 3: Implement.** One pass in date order with a dict of ratings; same-day grouping via `groupby("date", sort=False)` over the sorted frame.
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** `"Rating models: Elo with chains across tiers, and its ordered-logit probabilities"`

---

### Task 3: Form score and recent goals

**Files:** Modify `ninety_five/rating_models.py`; Test `tests/test_rating_models.py`

**Interfaces — Produces:**
- `form_diffs(m: pd.DataFrame, n: int = 5) -> np.ndarray`: home form − away form before each match. Form is the mean, over the team's last `n` matches in the same league, of `points × w`, where `w = opponent's points per game before that match ÷ league mean ppg` (w = 1 when the opponent has no matches yet). NaN when a team has fewer than `n` earlier matches. Same-day rule as Elo.
- `fit_buckets(x, outcome, n=6) -> tuple[np.ndarray, np.ndarray]`: edges by equal-count quantiles; per-bucket H/D/A frequencies with +1 smoothing per outcome.
- `bucket_probs(x, fitted) -> np.ndarray` (n, 3).
- `recent_goals(m: pd.DataFrame, n: int = 6) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]`: home team's scored and conceded per match, away team's scored and conceded per match, over each team's last `n` league matches before the match (home and away together). NaN when fewer than `n`.
- `fit_recent_goals(m_cal: pd.DataFrame) -> tuple[float, float]` (league mean goals per team per match, home factor = sqrt(mean hg ÷ mean ag)).
- `recent_goals_probs(att_h, con_h, att_a, con_a, fitted) -> np.ndarray`: `lh = att_h · con_a ÷ avg · hf`, `la = att_a · con_h ÷ avg ÷ hf`; independent Poisson grid 0..10, renormalised.

- [ ] **Step 1: Write the failing tests:**
  - `test_form_weights_strong_opponents_more`: the same points against a high-ppg opponent give a larger form than against a low-ppg one.
  - `test_form_needs_five_matches`: NaN before.
  - `test_buckets_sum_to_one_and_follow_the_data`.
  - `test_recent_goals_example`: a home team averaging 2.0 scored against an away team conceding 1.6 in a 1.4-average league, hf = 1, gives `lh ≈ 2.29`.
  - `test_poisson_probs_sum_to_one`.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** `"Rating models: the note's form score and recent goals"`

---

### Task 4: Walk-forward predictions

**Files:** Create `ninety_five/rating_test.py`; Test `tests/test_rating_test.py`

**Interfaces:**
- Consumes Tasks 1–3, plus `model.DixonColes(**model.CLUB_PARAMS).fit(df, as_of=...)`, `.score_matrix(h, a)`, `model.markets` (keys `"1","X","2"`).
- Produces:
  - `MODELS = ("elo", "form", "recent_goals", "board_goals")`.
  - `predict(m: pd.DataFrame, league: str, season: str, model: str) -> pd.DataFrame`: the league's rows in that test season, with `p1, px, p2` (NaN where the model has no prediction), plus the odds columns.
    - Calibration rows are the league's rows in seasons before `season`.
    - **elo:** pick the `ELO_GRID` settings with the lowest log loss of ordered-logit probabilities on the chain's calibration seasons. Ratings run over the whole chain, and diffs are only ever from earlier dates. Then fit the ordered logit on the league's calibration rows and predict the test rows.
    - **form:** `fit_buckets` on calibration rows.
    - **recent_goals:** `fit_recent_goals` on calibration rows.
    - **board_goals:** refit `DixonColes` on all the league's rows before each refit date, weekly (Monday before each test match). If a full run takes over 15 minutes, refit monthly and ledger the ruling.
  - `predict_all(m) -> pd.DataFrame`: every league × test season × model, concatenated with `league, season, model` columns.

- [ ] **Step 1: Write the failing tests** (a synthetic two-league chain over 3 seasons, built in a helper):
  - `test_no_look_ahead_on_dates`: change the result of a match on day D (and of another match on the same day D). Predictions for every row on or before D are unchanged, for each of the four models (`board_goals` on a tiny frame).
  - `test_calibration_uses_only_earlier_seasons`: change every result of the test season after its first date. The calibration (chosen Elo settings, buckets, logit params) for that season is unchanged.
  - `test_predict_probabilities_sum_to_one_where_present`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest -q tests/test_rating_test.py` — Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** `"Rating models: walk-forward predictions for each league's test seasons, calibrated on earlier seasons only"`

---

### Task 5: Bet rule, measures, verdict, report and the command

**Files:** Modify `ninety_five/rating_test.py`, `ninety_five/cli.py`; Test `tests/test_rating_test.py`

**Interfaces — Produces:**
- `pick(p: np.ndarray, soft: np.ndarray) -> int | None` (the rule in Global Constraints).
- `against_close(fair: float, odds: float) -> float`.
- `picks(pred: pd.DataFrame, cut: float = 1.0) -> pd.DataFrame`: one row per pick, with `outcome, odds, fair_close, value_close, profit`. Here `odds = soft × cut`, and the pick is re-chosen at the cut prices. Only rows with all of `p`, soft and Pinnacle present count.
- `verdict(pk: pd.DataFrame, pk_cut: pd.DataFrame, seed: int = 0) -> dict`: `n, mean_value, lower_bound, profit, roi, n_cut, mean_value_cut, lower_bound_cut, profit_cut, soft_basis ("Bet365" | "market average" | "mixed"), status ("pass" | "fail" | "too few picks")`.
- `accuracy(pred) -> dict`: model log loss and Pinnacle closing log loss on rows where both exist.
- `report(results: pd.DataFrame) -> str`: a Markdown table, passes first, one row per league × model, plus the line "N tests; at a 5% false-pass rate about K would pass by chance".
- `run(data_dir: Path, out_dir: Path) -> Path`: writes `rating-test-<date>.md` and `rating-test-<date>-picks.csv` and returns the report path.
- CLI `ninety-five rating-test [--data data] [--out data/reports]` prints the report path and the pass lines.

- [ ] **Step 1: Write the failing tests:**
  - `test_pick_rule_boundary`:
    - p = (0.65, 0.2, 0.15) at soft (1.59, 4.5, 6.0): home gap 0.65 − 0.629 = 0.021 < 0.03, so no home pick. Other outcomes have negative gaps, so None.
    - At soft 1.61 the bar is 0.02 and 0.65 − 0.621 = 0.029, so home is picked.
  - `test_against_close_note_example`: `against_close(0.4865, 2.15)` ≈ 0.046.
  - `test_missing_odds_never_picked`: a row without Pinnacle (or without soft) gives no pick.
  - `test_true_chances_pass_and_useless_chances_fail`, on a synthetic league of 4,000 matches. True H/D/A probabilities are drawn per match, results are drawn from them, Pinnacle = true odds with a 3% margin, and soft = true odds × lognormal noise (σ = 0.06) scaled to a 5% average margin.
    - A model handed the true probabilities passes: it picks the soft prices above fair.
    - A model handed the league's average H/D/A frequencies fails.

    This replaces the spec's oracle check, which can't hold under the against-the-close measure: a pick is valued at `fair_close × soft − 1`, which doesn't depend on the result, so an "actual results" model gets about −margin and fails. See the ledger ruling.
  - `test_under_200_is_too_few`.
  - `test_cut_prices_must_also_hold`: a pick set positive at full prices and negative at 0.98 gives "fail".
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement.** The bootstrap uses `np.random.default_rng(seed)`.
- [ ] **Step 4: Run** the full suite — Expected: green.
- [ ] **Step 5: Commit** `"Rating models: the note's bet rule, against-the-close value, profit at soft and cut prices, a verdict per league and model, and the rating-test command"`

---

### Task 6: The real run

- [ ] **Step 1:** `.venv/bin/ninety-five rating-test` (time it). Expected: a report under `data/reports/`; every league with test seasons appears for all four models.
- [ ] **Step 2:** Read the report. Check the sanity signals: Pinnacle's log loss should be lower than every model's in most leagues; picks counts are plausible. Ledger the headline numbers. No deploy: nothing in the app changed.
