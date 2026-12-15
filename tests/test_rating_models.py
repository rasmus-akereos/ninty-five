import math

import numpy as np
import pandas as pd
import pytest
from scipy.stats import poisson

from ninety_five import rating_models as rm


def frame(rows):
    """rows: (date, league, season, home, away, hg, ag)."""
    from ninety_five.rating_data import chain_of, _tier
    out = pd.DataFrame(rows, columns=["date", "league", "season", "home", "away", "hg", "ag"])
    out["date"] = pd.to_datetime(out["date"])
    out["chain"] = out["league"].map(chain_of)
    out["tier"] = out["league"].map(_tier)
    return out.sort_values("date", kind="stable").reset_index(drop=True)


def expected(diff):
    return 1 / (1 + 10 ** (-diff / 400))


def test_upset_win_raises_rating_more():
    s = rm.EloSettings()
    up_h, _ = rm.elo_update(1400, 1600, 1, 0, s)
    fav_h, _ = rm.elo_update(1600, 1400, 1, 0, s)
    assert up_h - 1400 > fav_h - 1600 > 0


def test_same_day_results_not_seen():
    s = rm.EloSettings()
    base = [("2024-08-01", "E0", "2024-25", "A", "B", 3, 0),
            ("2024-08-08", "E0", "2024-25", "D", "A", 0, 0)]
    with_same_day = base + [("2024-08-08", "E0", "2024-25", "A", "C", 4, 0)]
    a = rm.elo_diffs(frame(base), s)
    m = frame(with_same_day)
    b = rm.elo_diffs(m, s)
    row = m.index[(m.home == "D") & (m.away == "A")][0]
    assert b[row] == pytest.approx(a[1])


def test_promoted_team_keeps_rating():
    s = rm.EloSettings(k=20, home=60, regress=0, newcomer=-100)
    m = frame([("2023-08-01", "E0", "2023-24", "Y", "Z", 3, 0),
               ("2023-08-01", "E1", "2023-24", "X", "W", 5, 0),
               ("2024-08-01", "E0", "2024-25", "X", "Y", 1, 1)])
    d = rm.elo_diffs(m, s)
    e = expected(60)
    y = 1500 + 20 * (math.log(4) + 1) * (1 - e)
    x = 1500 - rm.TIER_GAP + 20 * (math.log(6) + 1) * (1 - e)
    assert d[2] == pytest.approx(x + 60 - y)


def test_season_regression():
    s = rm.EloSettings(regress=1.0)
    m = frame([("2023-08-01", "E0", "2023-24", "A", "B", 3, 0),
               ("2024-08-01", "E0", "2024-25", "A", "B", 0, 0)])
    assert rm.elo_diffs(m, s)[1] == pytest.approx(s.home)


def test_newcomer_after_first_season_starts_below_mean():
    s = rm.EloSettings(regress=0, newcomer=-50)
    m = frame([("2023-08-01", "E0", "2023-24", "A", "B", 0, 0),
               ("2024-08-01", "E0", "2024-25", "N", "A", 0, 0)])
    r_a = 1500 + s.k * (0.5 - expected(s.home))  # A drew at home: a little below 1500
    assert rm.elo_diffs(m, s)[1] == pytest.approx(1500 - 50 + s.home - r_a)


def test_ordered_logit_recovers_direction_and_sums_to_one():
    rng = np.random.default_rng(1)
    x = rng.normal(0, 150, 3000)
    latent = x / 150 + rng.logistic(size=x.size)
    outcome = np.where(latent > 0.6, 0, np.where(latent > -0.4, 1, 2))
    params = rm.fit_ordered_logit(x, outcome)
    assert params[0] > 0
    p = rm.ordered_logit_probs(np.array([-200.0, 0.0, 200.0]), params)
    assert np.allclose(p.sum(axis=1), 1)
    assert p[0, 0] < p[1, 0] < p[2, 0]
    assert rm.log_loss(rm.ordered_logit_probs(x, params), outcome) < math.log(3)


def test_outcome_of():
    m = pd.DataFrame({"hg": [2, 1, 0], "ag": [0, 1, 3]})
    assert list(rm.outcome_of(m)) == [0, 1, 2]


def _form_scenario(last_opponent):
    rows = [(f"2024-08-0{i + 1}", "E0", "2024-25", "S", f"X{i}", 3, 0) for i in range(3)]
    rows += [(f"2024-08-0{i + 1}", "E0", "2024-25", f"Y{i}", "W", 3, 0) for i in range(3)]
    rows += [(f"2024-08-1{i}", "E0", "2024-25", "T", f"F{i}", 1, 1) for i in range(4)]
    rows += [("2024-08-20", "E0", "2024-25", "T", last_opponent, 1, 0),
             ("2024-08-27", "E0", "2024-25", "T", "Q", 0, 0)]
    m = frame(rows)
    home, _ = rm.form_scores(m, 5)
    return home[len(m) - 1]


def test_form_weights_strong_opponents_more():
    assert _form_scenario("S") > _form_scenario("W") > 0


def test_form_needs_five_matches():
    m = frame([(f"2024-08-1{i}", "E0", "2024-25", "T", f"F{i}", 1, 1) for i in range(5)]
              + [("2024-08-20", "E0", "2024-25", "T", "F0", 1, 1)])
    home, away = rm.form_scores(m, 5)
    assert np.isnan(home[:5]).all() and not np.isnan(home[5])
    assert np.isnan(away[5])  # F0 has played only one match before
    assert np.isnan(rm.form_diffs(m, 5)[5])


def test_buckets_sum_to_one_and_follow_the_data():
    rng = np.random.default_rng(2)
    x = rng.normal(size=3000)
    outcome = np.where(x + rng.normal(size=x.size) > 0.3, 0, np.where(x > -0.5, 1, 2))
    fitted = rm.fit_buckets(x, outcome, 6)
    p = rm.bucket_probs(np.array([-3.0, 0.0, 3.0, np.nan]), fitted)
    assert np.allclose(p[:3].sum(axis=1), 1)
    assert p[0, 0] < p[1, 0] < p[2, 0]
    assert np.isnan(p[3]).all()


def test_recent_goals_example():
    p = rm.recent_goals_probs(np.array([2.0]), np.array([1.0]), np.array([1.0]), np.array([1.6]), (1.4, 1.0))
    lh, la = 2.0 * 1.6 / 1.4, 1.0 * 1.0 / 1.4
    grid = np.outer(poisson.pmf(range(11), lh), poisson.pmf(range(11), la))
    grid /= grid.sum()
    assert p[0, 0] == pytest.approx(np.tril(grid, -1).sum())
    assert lh == pytest.approx(2.29, abs=0.01)


def test_poisson_probs_sum_to_one():
    p = rm.recent_goals_probs(np.array([1.2, 3.0]), np.array([1.0, 0.5]), np.array([0.8, 1.1]),
                              np.array([1.5, 2.0]), (1.35, 1.1))
    assert np.allclose(p.sum(axis=1), 1)


def test_recent_goals_window_and_same_day():
    rows = [(f"2024-08-1{i}", "E0", "2024-25", "A", f"F{i}", 2, 1) for i in range(6)]
    rows += [("2024-08-20", "E0", "2024-25", "A", "B", 0, 0), ("2024-08-20", "E0", "2024-25", "C", "A", 0, 9)]
    m = frame(rows)
    att_h, con_h, _, _ = rm.recent_goals(m, 6)
    assert np.isnan(att_h[5]) and att_h[6] == 2.0 and con_h[6] == 1.0
    _, _, att_a, _ = rm.recent_goals(m, 6)
    assert att_a[7] == 2.0  # A's same-day 9 goals are not seen


def test_fit_recent_goals():
    m = pd.DataFrame({"hg": [2, 1], "ag": [0, 1]})
    avg, hf = rm.fit_recent_goals(m)
    assert avg == pytest.approx(1.0) and hf == pytest.approx(math.sqrt(1.5 / 0.5))
