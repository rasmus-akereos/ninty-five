import math

import numpy as np
import pandas as pd
import pytest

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
