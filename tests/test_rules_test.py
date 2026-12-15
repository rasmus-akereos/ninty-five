import numpy as np
import pandas as pd
import pytest

from ninety_five import rules_test as rt
from ninety_five.rating_data import chain_of, _tier


def frame(rows, odds=None):
    """rows: (date, league, season, home, away, hg, ag); odds: soft (h, d, a) per row."""
    m = pd.DataFrame(rows, columns=["date", "league", "season", "home", "away", "hg", "ag"])
    m["date"] = pd.to_datetime(m["date"])
    m["chain"] = m["league"].map(chain_of)
    m["tier"] = m["league"].map(_tier)
    odds = odds or [(2.0, 3.4, 3.8)] * len(m)
    m[["sh", "sd", "sa"]] = odds
    m[["ph", "pd_", "pa"]] = [(h * 1.05, d * 1.05, a * 1.05) for h, d, a in odds]
    m["soft_src"] = "B365"
    return m


def test_features_previous_result_and_rest():
    m = frame([("2024-08-01", "E0", "2024-25", "A", "B", 0, 4),
               ("2024-08-03", "E0", "2024-25", "C", "A", 1, 1),
               ("2024-08-10", "E0", "2024-25", "B", "C", 2, 0)])
    f = rt.features(m)
    assert np.isnan(f.loc[0, "prev_gd_home"])
    assert f.loc[1, "prev_gd_away"] == -4 and f.loc[1, "rest_away"] == 2
    assert f.loc[2, "prev_gd_home"] == 4 and f.loc[2, "rest_home"] == 9 and f.loc[2, "rest_away"] == 7


def test_features_promoted_for_first_six_matches():
    rows = [("2023-08-01", "E1", "2023-24", "P", "Q", 1, 0), ("2023-08-01", "E0", "2023-24", "X", "Y", 1, 0)]
    rows += [(f"2024-08-{d:02d}", "E0", "2024-25", "P", f"T{d}", 0, 0) for d in range(1, 9)]
    f = rt.features(frame(rows))
    assert list(f["promoted_home"][2:]) == [True] * 6 + [False] * 2
    assert not f["promoted_home"][0] and not f["promoted_away"].any()


def test_features_league_goals_last_season():
    m = frame([("2023-08-01", "E0", "2023-24", "A", "B", 3, 1), ("2023-08-08", "E0", "2023-24", "B", "A", 0, 0),
               ("2024-08-01", "E0", "2024-25", "A", "B", 9, 9)])
    f = rt.features(m)
    assert np.isnan(f.loc[0, "league_prev_goals"]) and f.loc[2, "league_prev_goals"] == 2.0


def test_rules_pick_the_right_outcome():
    m = frame([("2024-08-01", "E0", "2024-25", "A", "B", 0, 4),      # A loses by 4, B wins by 4
               ("2024-08-08", "E0", "2024-25", "A", "C", 0, 0),      # A after heavy loss: back A (home)
               ("2024-08-08", "E0", "2024-25", "D", "B", 0, 0),      # B after big win: back D (home)
               ("2024-08-15", "E0", "2024-25", "E", "F", 0, 0),
               ("2024-08-15", "E0", "2024-25", "G", "H", 0, 0)],
              odds=[(2.0, 3.4, 3.8), (2.0, 3.4, 3.8), (4.0, 3.6, 1.9), (1.25, 6.0, 11.0), (2.7, 3.1, 2.6)])
    f = rt.features(m)
    assert list(rt.RULES["after_heavy_loss"](m, f)) == [-1, 0, -1, -1, -1]
    assert list(rt.RULES["against_big_win"](m, f)) == [-1, -1, 0, -1, -1]
    assert list(rt.RULES["fav_130"](m, f)) == [-1, -1, -1, 0, -1]
    assert list(rt.RULES["fav_160"](m, f)) == [-1, -1, -1, 0, -1]
    assert list(rt.RULES["home_dog"](m, f)) == [-1, -1, 0, -1, 0]
    assert list(rt.RULES["even_draw"](m, f)) == [-1, -1, -1, -1, 1]


def test_rule_is_skipped_when_both_teams_qualify():
    m = frame([("2024-08-01", "E0", "2024-25", "A", "B", 0, 4), ("2024-08-01", "E0", "2024-25", "C", "D", 0, 3),
               ("2024-08-08", "E0", "2024-25", "A", "C", 0, 0)])
    assert rt.RULES["after_heavy_loss"](m, rt.features(m))[2] == -1


def test_rested_backs_the_rested_side():
    m = frame([("2024-08-01", "E0", "2024-25", "A", "X", 0, 0), ("2024-08-06", "E0", "2024-25", "B", "Y", 0, 0),
               ("2024-08-08", "E0", "2024-25", "A", "B", 0, 0)])
    assert rt.RULES["rested"](m, rt.features(m))[2] == 0   # A rested 7 days, B 2


def test_rule_picks_are_valued_against_the_close():
    m = frame([("2024-08-15", "E0", "2024-25", "E", "F", 1, 0)], odds=[(1.25, 6.0, 11.0)])
    pk = rt.rule_picks(m, np.array([0]))
    assert pk.loc[0, "profit"] == pytest.approx(0.25)
    assert pk.loc[0, "odds"] == 1.25 and pk.loc[0, "value_close"] < 0   # Pinnacle 5% higher prices, de-margined
    assert rt.rule_picks(m, np.array([0]), cut=0.98).loc[0, "odds"] == pytest.approx(1.225)


def test_report_has_pooled_rows_and_chance_line():
    rows = pd.DataFrame([{"rule": "fav_130", "league": "all", "status": "fail", "n": 900},
                         {"rule": "fav_130", "league": "E0", "status": "pass", "n": 250}])
    text = rt.report(rows)
    assert text.index("| E0 |") < text.index("| all |") or "pooled" in text
    assert "2 rule × league tests" in text


def test_command_runs_the_rules(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    from ninety_five import cli
    seen = {}

    def fake_run(data_dir, out_dir):
        seen.update(data=data_dir, out=out_dir)
        path = tmp_path / "rules-test-x.md"
        path.write_text("| fav_130 | all | pass |\n| home_dog | E0 | fail |\n")
        return path

    monkeypatch.setattr(rt, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["ninety-five", "rules-test", "--out", str(tmp_path)])
    cli.main()
    out = capsys.readouterr().out
    assert seen == {"data": Path("data"), "out": tmp_path}
    assert "| fav_130 | all | pass |" in out and "home_dog" not in out
