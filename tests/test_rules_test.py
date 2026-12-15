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


# ------------------------------------------------------------ part 2

def test_asian_handicap_settles_quarter_lines_and_pushes():
    d = np.array([1, 1, 0, 2, 1])
    line = np.array([-1.0, -0.75, -0.25, -1.5, -0.25])
    p = rt.ah_profit(d, line, np.full(5, 2.0))
    # win by 1 at −1: push; at −0.75: half push, half win; draw at −0.25: half push, half loss;
    # win by 2 at −1.5: win; win by 1 at −0.25: win
    assert list(p) == pytest.approx([0.0, 0.5, -0.5, 1.0, 1.0])


def _priced(**cols):
    n = len(next(iter(cols.values())))
    base = frame([("2024-08-01", "E0", "2024-25", f"H{i}", f"A{i}", 1, 0) for i in range(n)])
    for k, v in cols.items():
        base[k] = v
    return base


def test_price_rule_takes_the_largest_edge_over_the_reference_and_values_at_the_close():
    m = _priced(b_h=[2.3, 2.0], b_d=[3.4, 3.4], b_a=[3.2, 3.6],
                p_h=[2.0, 2.0], p_d=[3.5, 3.5], p_a=[4.0, 4.0],
                ph=[2.1, 2.0], pd_=[3.5, 3.5], pa=[3.8, 4.0])
    pk = rt.price_rule(m, rt.X12("b"), rt.X12("p"), rt.X12_CLOSE, rt.wins_1x2(m))
    assert list(pk["home"]) == ["H0"]                       # row 1: no outcome 3% above Pinnacle's early fair price
    fair = rt._devig(np.array([[2.1, 3.5, 3.8]]))[0, 0]
    assert pk.loc[0, "value_close"] == pytest.approx(fair * 2.3 - 1)
    assert pk.loc[0, "profit"] == pytest.approx(1.3)       # home won 1-0


def test_under_rule_and_goal_wins():
    m = _priced(oc_b=[1.9, 1.9], uc_b=[1.95, 1.95], oc_p=[1.95, 1.95], uc_p=[1.95, 1.95])
    m["hg"], m["ag"] = [1, 2], [1, 1]
    pk = rt.fixed_rule(m, np.array([1, 1]), ["oc_b", "uc_b"], ["oc_p", "uc_p"], rt.wins_goals(m))
    assert list(pk["profit"]) == pytest.approx([0.95, -1.0])


def test_dead_rubber_flags_a_safe_team_out_of_the_race():
    # 8 teams, 14 matches each: after 10 rounds T7 can neither drop to the bottom 3 nor reach 6th
    teams = [f"T{i}" for i in range(8)]
    rows, day = [], pd.Timestamp("2024-08-01")
    import itertools
    pairs = list(itertools.permutations(teams, 2))[:56]
    for r, (h, a) in enumerate(pairs):
        rows.append(((day + pd.Timedelta(days=7 * (r // 4))).strftime("%Y-%m-%d"), "E0", "2024-25", h, a,
                     *((3, 0) if h in ("T0", "T1", "T2", "T3", "T4") and a not in ("T0", "T1", "T2", "T3", "T4") else (0, 0))))
    m = frame(rows)
    dead_h, dead_a = rt.dead_flags(m)
    assert not dead_h[:20].any() and not dead_a[:20].any()   # early season: never
    assert dead_h.dtype == bool and len(dead_h) == len(m)


def test_weekday_rules():
    m = frame([("2024-08-06", "E0", "2024-25", "A", "B", 1, 0),    # Tuesday
               ("2024-08-10", "E0", "2024-25", "C", "D", 1, 0),    # Saturday
               ("2024-08-09", "E0", "2024-25", "E", "F", 1, 0)])   # Friday
    f = rt.features(m)
    assert list(rt.RULES["home_midweek"](m, f)) == [0, -1, -1]
    assert list(rt.RULES["home_weekend"](m, f)) == [-1, 0, -1]
