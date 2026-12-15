import numpy as np
import pandas as pd
import pytest

from ninety_five import rating_test as rt
from ninety_five.rating_data import chain_of, _tier


def synth(seed=0, seasons=("2021-22", "2022-23", "2023-24"), teams=8):
    """An E0/E1 chain: double round robins, one team up and one down each
    season, Poisson results from fixed strengths, priced odds."""
    rng = np.random.default_rng(seed)
    strength = {f"T{i}": rng.normal(0, 0.4) for i in range(2 * teams)}
    tiers = {"E0": [f"T{i}" for i in range(teams)], "E1": [f"T{i}" for i in range(teams, 2 * teams)]}
    rows = []
    for si, season in enumerate(seasons):
        start = pd.Timestamp(f"20{season[2:4]}-08-01")
        for league, members in tiers.items():
            rnd = 0
            for h in members:
                for a in members:
                    if h == a:
                        continue
                    date = start + pd.Timedelta(days=7 * (rnd // (teams // 2)))
                    rnd += 1
                    lh = np.exp(0.25 + strength[h] - strength[a])
                    la = np.exp(strength[a] - strength[h])
                    hg, ag = rng.poisson(lh), rng.poisson(la)
                    p = np.array([0.45 + 0.3 * np.tanh(strength[h] - strength[a]), 0.27, 0.0])
                    p[2] = 1 - p[0] - p[1]
                    rows.append((league, season, date, h, a, hg, ag, *(0.97 / p), *(0.93 / p)))
        e0_last = sorted(tiers["E0"], key=lambda t: strength[t])[0]
        e1_best = sorted(tiers["E1"], key=lambda t: -strength[t])[0]
        tiers["E0"] = [t for t in tiers["E0"] if t != e0_last] + [e1_best]
        tiers["E1"] = [t for t in tiers["E1"] if t != e1_best] + [e0_last]
    m = pd.DataFrame(rows, columns=["league", "season", "date", "home", "away", "hg", "ag",
                                    "ph", "pd_", "pa", "sh", "sd", "sa"])
    m["chain"] = m["league"].map(chain_of)
    m["tier"] = m["league"].map(_tier)
    m["soft_src"] = "B365"
    return m.sort_values("date", kind="stable").reset_index(drop=True)


def test_predict_all_covers_test_seasons_and_sums_to_one():
    m = synth()
    out = rt.predict_all(m)
    assert set(out["model"]) == set(rt.MODELS)
    assert set(zip(out["league"], out["season"])) == {(lg, s) for lg in ("E0", "E1") for s in ("2022-23", "2023-24")}
    p = out[["p1", "px", "p2"]].dropna().to_numpy()
    assert len(p) > 0.5 * len(out)
    assert np.allclose(p.sum(axis=1), 1)


@pytest.mark.parametrize("model", rt.MODELS)
def test_no_look_ahead_on_dates(model):
    m = synth()
    season = "2023-24"
    rows = m.index[(m.league == "E0") & (m.season == season)]
    day = m.loc[rows[len(rows) // 2], "date"]
    same_day = m.index[(m.date == day) & (m.league == "E0")][:2]
    changed = m.copy()
    # flip each result, so every model (form counts only points) sees a change
    changed.loc[same_day, ["hg", "ag"]] = [[0, 9] if m.loc[i, "hg"] > m.loc[i, "ag"] else [9, 0] for i in same_day]
    a = rt.predict(m, "E0", season, model)
    b = rt.predict(changed, "E0", season, model)
    upto = a["date"] <= day
    pd.testing.assert_frame_equal(a.loc[upto, ["p1", "px", "p2"]], b.loc[upto, ["p1", "px", "p2"]])
    later = ~upto
    assert not a.loc[later, ["p1", "px", "p2"]].equals(b.loc[later, ["p1", "px", "p2"]])  # the change is seen later


@pytest.mark.parametrize("model", ["elo", "form", "recent_goals"])
def test_calibration_uses_only_earlier_seasons(model):
    m = synth()
    season = "2023-24"
    test_rows = m.index[(m.season == season) & (m.date > m.loc[m.season == season, "date"].min())]
    changed = m.copy()
    changed.loc[test_rows, "hg"] = changed.loc[test_rows, "hg"] + 3
    a = rt.calibrate(rt.Context(m), "E0", season, model)
    b = rt.calibrate(rt.Context(changed), "E0", season, model)
    assert repr(a) == repr(b)
