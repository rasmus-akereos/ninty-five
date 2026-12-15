from pathlib import Path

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


# --------------------------------------------------------------- bet rule, measures, verdict

def test_pick_rule_boundary():
    p = np.array([0.65, 0.2, 0.15])
    assert rt.pick(p, np.array([1.59, 4.5, 6.0])) is None      # 0.021 short of the 0.03 bar below 1.60
    assert rt.pick(p, np.array([1.61, 4.5, 6.0])) == 0         # 0.029 clears the 0.02 bar
    assert rt.pick(np.array([0.4, 0.3, 0.3]), np.array([2.4, 4.0, 3.7])) == 1  # gaps −0.017, 0.05, 0.03: largest wins
    assert rt.pick(np.array([np.nan] * 3), np.array([2.0, 3.0, 4.0])) is None


def test_against_close_note_example():
    assert rt.against_close(0.4865, 2.15) == pytest.approx(0.046, abs=0.0005)


def _pred(n, p, pin, soft, outcome, src="B365"):
    hg = np.where(outcome == 0, 1, 0)
    ag = np.where(outcome == 2, 1, 0)
    return pd.DataFrame({"league": "E0", "season": "2024-25", "model": "x",
                         "date": pd.Timestamp("2024-08-01"), "home": "A", "away": "B", "hg": hg, "ag": ag,
                         "ph": pin[:, 0], "pd_": pin[:, 1], "pa": pin[:, 2],
                         "sh": soft[:, 0], "sd": soft[:, 1], "sa": soft[:, 2], "soft_src": src,
                         "p1": p[:, 0], "px": p[:, 1], "p2": p[:, 2]})


def test_missing_odds_never_picked():
    p = np.array([[0.7, 0.2, 0.1]] * 3)
    pin = np.array([[1.5, 4.0, 8.0], [np.nan, 4.0, 8.0], [1.5, 4.0, 8.0]])
    soft = np.array([[2.0, 4.0, 8.0], [2.0, 4.0, 8.0], [np.nan, 4.0, 8.0]])
    pk = rt.picks(_pred(3, p, pin, soft, np.array([0, 0, 0])))
    assert len(pk) == 1
    assert pk.iloc[0]["profit"] == pytest.approx(1.0)


def _market(n, seed):
    rng = np.random.default_rng(seed)
    p1 = rng.uniform(0.2, 0.7, n)
    px = rng.uniform(0.22, 0.3, n)
    true = np.column_stack([p1, px, 1 - p1 - px])
    outcome = np.array([rng.choice(3, p=t) for t in true])
    pin = 1 / (true * 1.03)
    soft = 1 / true * np.exp(rng.normal(0, 0.06, true.shape)) / 1.05
    return true, pin, soft, outcome


def test_true_chances_pass_and_useless_chances_fail():
    true, pin, soft, outcome = _market(10_000, 3)
    pred = _pred(len(true), true, pin, soft, outcome)
    v = rt.verdict(rt.picks(pred), rt.picks(pred, cut=0.98))
    assert v["status"] == "pass", v
    avg = np.tile(true.mean(axis=0), (len(true), 1))
    pred = _pred(len(true), avg, pin, soft, outcome)
    v = rt.verdict(rt.picks(pred), rt.picks(pred, cut=0.98))
    assert v["status"] != "pass" and v["mean_value"] < 0, v


def test_under_200_is_too_few():
    true, pin, soft, outcome = _market(500, 4)
    pred = _pred(len(true), true, pin, soft, outcome)
    pk = rt.picks(pred)
    assert len(pk) < 200
    assert rt.verdict(pk, rt.picks(pred, cut=0.98))["status"] == "too few picks"


def _picks(values, profits, src="B365"):
    return pd.DataFrame({"value_close": values, "profit": profits, "odds": 2.0, "won": np.array(profits) > 0,
                         "soft_src": src})


def test_cut_prices_must_also_hold():
    full = _picks([0.05] * 300, [0.5] * 300)
    cut = _picks([-0.01] * 300, [0.4] * 300)
    v = rt.verdict(full, cut)
    assert v["status"] == "fail"
    assert rt.verdict(full, full)["status"] == "pass"


def test_soft_basis_marks_market_average():
    full = _picks([0.05] * 300, [0.5] * 300, src="Avg")
    assert rt.verdict(full, full)["soft_basis"] == "market average"


def test_report_lists_passes_first_and_chance_line():
    rows = pd.DataFrame([
        {"league": "E0", "model": "elo", "status": "fail", "n": 300},
        {"league": "E2", "model": "form", "status": "pass", "n": 250},
        {"league": "I2", "model": "elo", "status": "too few picks", "n": 50},
    ])
    text = rt.report(rows)
    assert text.index("E2") < text.index("E0")
    assert "3 league × model tests" in text and "about 0 would pass by chance" in text


def test_command_runs_the_test(tmp_path, monkeypatch, capsys):
    from ninety_five import cli
    seen = {}

    def fake_run(data_dir, out_dir):
        seen.update(data=data_dir, out=out_dir)
        path = tmp_path / "rating-test-x.md"
        path.write_text("| E2 | form | pass |\n| E0 | elo | fail |\n")
        return path

    monkeypatch.setattr(rt, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["ninety-five", "rating-test", "--data", "d", "--out", str(tmp_path)])
    cli.main()
    out = capsys.readouterr().out
    assert seen == {"data": Path("d"), "out": tmp_path}
    assert "rating-test-x.md" in out and "| E2 | form | pass |" in out and "elo | fail" not in out


def test_soft_basis_gives_the_majority_and_its_share():
    mixed = pd.concat([_picks([0.05] * 95, [0.5] * 95, src="Avg"), _picks([0.05] * 5, [0.5] * 5)])
    assert rt.verdict(mixed, mixed)["soft_basis"] == "market average (95%)"
