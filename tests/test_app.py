import warnings

import numpy as np
import pandas as pd
import pytest

with warnings.catch_warnings():  # starlette's httpx deprecation notice on import
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from ninety_five import app as app_mod
from ninety_five import service
from ninety_five.history import HistoryStore
from ninety_five.model import CLUB_PARAMS, DixonColes
from ninety_five.store import BetStore


def _model():
    rng = np.random.default_rng(0)
    teams = ["A", "B", "C", "D"]
    rows = []
    for i in range(120):
        h, a = rng.choice(teams, 2, replace=False)
        rows.append((pd.Timestamp("2026-01-01") + pd.Timedelta(days=i), h, a, rng.poisson(1.5), rng.poisson(1.1), False, "L"))
    df = pd.DataFrame(rows, columns=["date", "home", "away", "hg", "ag", "neutral", "competition"])
    return DixonColes(**CLUB_PARAMS).fit(df)


MODEL = _model()


def _row():
    kickoff = (pd.Timestamp.now(tz="UTC") + pd.Timedelta(days=1)).isoformat()
    return {
        "key": "fd:1", "dataset": "EUROPE", "match_id": 1, "kickoff": kickoff, "competition": "England 2",
        "detail": "", "stage": "", "home": "A", "away": "B", "neutral": False, "rated": True,
        "xg": [1.2, 1.0], "data_matches": [100, 100], "leagues": ["", ""], "model_as_of": "2026-11-02",
        "probabilities": {m: 0.5 for m in service.BOARD_MARKETS}, "form": {"home": [], "away": []},
    }


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "history", HistoryStore(tmp_path / "h.sqlite"))
    monkeypatch.setattr(app_mod, "store", BetStore(tmp_path / "h.sqlite"))
    monkeypatch.setattr(service, "get_model", lambda key, refresh=False: MODEL)
    monkeypatch.setattr(service, "update_results", lambda history, bets, now: [])
    return TestClient(app_mod.app)


def test_get_board_empty_db(client):
    r = client.get("/api/fixtures").json()
    assert r == {"fixtures": [], "sharp": {"enabled": False}, "fetched_at": None, "stale": True, "last_auto": None}


def test_refresh_then_get_serves_stored(client, monkeypatch):
    monkeypatch.setattr(service, "build_board", lambda days: ([_row()], ["ESPN slow"]))
    r = client.post("/api/fixtures/refresh").json()
    assert r["fixtures"][0]["key"] == "fd:1" and r["warnings"] == ["ESPN slow"] and r["auto_settled"] == []

    def no_fetch(days):
        raise AssertionError("GET must not fetch")

    monkeypatch.setattr(service, "build_board", no_fetch)
    r = client.get("/api/fixtures").json()
    assert r["fixtures"][0]["key"] == "fd:1" and r["stale"] is False and r["fetched_at"]


def test_refresh_fails_when_both_sources_fail(client, monkeypatch):
    def broken(days):
        raise RuntimeError("all down")

    monkeypatch.setattr(service, "build_board", broken)
    assert client.post("/api/fixtures/refresh").status_code == 502


def test_stored_board_min_odds_follow_edge(client, monkeypatch):
    monkeypatch.setattr(service, "build_board", lambda days: ([_row()], []))
    client.post("/api/fixtures/refresh")
    a = client.get("/api/fixtures?min_edge=0.08").json()["fixtures"][0]["min_odds"]["1"]
    b = client.get("/api/fixtures?min_edge=0.0").json()["fixtures"][0]["min_odds"]["1"]
    assert a == pytest.approx(b * 1.08)


def test_evaluate_records_odds_and_returns_previous(client):
    body = {"dataset": "EUROPE", "home": "A", "away": "B", "match_key": "fd:1", "odds": {"1": 2.7}}
    assert client.post("/api/evaluate", json=body).json()["last_odds"] == {}
    assert client.post("/api/evaluate", json=body).json()["last_odds"]["1"]["odds"] == 2.7


def test_track_record_endpoint(client):
    h = app_mod.history
    row = {**_row(), "kickoff": "2026-11-01T20:00:00+00:00"}
    h.save_board([row], "2026-11-01T10:00:00+00:00")
    h.record_odds("fd:1", "EUROPE", "A", "B",
                  [{"market": m, "odds": o} for m, o in (("1", 2.5), ("X", 3.2), ("2", 3.0))],
                  "2026-11-01T12:00:00+00:00")
    h.set_result("fd:1", 2, 1, "FINISHED")
    app_mod.store.add({"dataset": "EUROPE", "home": "A", "away": "B", "market": "1", "odds": 2.5, "stake": 10,
                       "match_key": "fd:1"})
    r = client.get("/api/track-record").json()
    assert r["summary"]["1X2"]["n"] == 1 and r["summary"]["1X2"]["n_compared"] == 1
    [m] = r["matches"]
    assert m["result"] == "2-1" and m["bets"] == ["1 @ 2.50"]
    assert m["model"]["1"] == 0.5 and m["market"]["1"] == pytest.approx(0.38, abs=0.02)
    assert client.get("/api/track-record?competition=Spain").json()["matches"] == []


def test_import_odds_finds_board_match(client, monkeypatch):
    row = {**_row(), "home": "Blackburn Rovers FC", "away": "Stoke City FC", "key": "fd:7"}
    monkeypatch.setattr(service, "build_board", lambda days: ([row], []))
    client.post("/api/fixtures/refresh")
    text = "Kampvinder\n1\n2,70\nX\n3,40\n2\n2,60"
    r = client.post("/api/import-odds", json={"text": text, "title": "Blackburn - Stoke | England Championship Odds"}).json()
    assert r["match_key"] == "fd:7" and r["odds"] == {"1": 2.7, "X": 3.4, "2": 2.6}
    assert (r["home"], r["away"]) == ("Blackburn", "Stoke")
    miss = client.post("/api/import-odds", json={"text": text, "title": "Leeds - Hull | x"}).json()
    assert miss["match_key"] is None and miss["odds"]["1"] == 2.7


def test_page_is_not_cached(client):
    r = client.get("/")
    assert r.status_code == 200 and "no-cache" in r.headers.get("cache-control", "")


def _league_row(key, competition):
    return {**_row(), "key": key, "dataset": "ESP", "match_id": None, "competition": competition}


def test_board_marks_unproven_division(client, monkeypatch):
    rows = [_league_row("fdcu:SP2:x", "Spain 2"), _league_row("fdcu:I2:x", "Italy 2"), _row()]
    monkeypatch.setattr(service, "build_board", lambda days: (rows, []))
    app_mod.history.set_validation({"Spain 2": {"model": 1.02, "baseline": 1.01, "matches": 300},
                                    "Italy 2": {"model": 1.00, "baseline": 1.01, "matches": 280}}, as_of="2026-11-03")
    board = {f["key"]: f for f in client.post("/api/fixtures/refresh").json()["fixtures"]}
    assert board["fdcu:SP2:x"]["unproven"] == {"model": 1.02, "baseline": 1.01}
    assert "unproven" not in board["fdcu:I2:x"]
    assert "unproven" not in board["fd:1"]  # existing leagues never carry it


def test_board_unvalidated_new_division_is_unproven(client, monkeypatch):
    monkeypatch.setattr(service, "build_board", lambda days: ([_league_row("fdcu:F2:x", "France 2")], []))
    f = client.post("/api/fixtures/refresh").json()["fixtures"][0]
    assert f["unproven"] == {"model": None, "baseline": None}


def test_refresh_while_leased(client, monkeypatch):
    app_mod.history.take_lease("refresh", "auto-1", pd.Timestamp.now(tz="UTC"))
    monkeypatch.setattr(service, "build_board", lambda days: pytest.fail("must not fetch"))
    r = client.post("/api/fixtures/refresh")
    assert r.status_code == 200 and r.json()["warnings"] == ["Refresh already running"]


def test_board_shows_last_auto_run(client):
    app_mod.history.record_run("auto", "2026-11-03T06:00:00+00:00", "2026-11-03T06:01:00+00:00", 40, [], None)
    assert client.get("/api/fixtures").json()["last_auto"]["finished"] == "2026-11-03T06:01:00+00:00"


def test_took_profit_endpoint(client):
    bid = client.post("/api/bets", json={"dataset": "EUROPE", "home": "A", "away": "B", "market": "1",
                                         "odds": 1.37, "stake": 25}).json()["id"]
    r = client.post(f"/api/bets/{bid}/settle", json={"cash_out": 20}).json()
    assert r["status"] == "took profit" and r["pnl"] == pytest.approx(-5)
    assert client.post(f"/api/bets/{bid}/settle", json={"cash_out": -1}).status_code == 422


def test_settle_with_nothing_to_do_is_rejected(client):
    bid = client.post("/api/bets", json={"dataset": "EUROPE", "home": "A", "away": "B", "market": "1",
                                         "odds": 1.37, "stake": 25}).json()["id"]
    r = client.post(f"/api/bets/{bid}/settle", json={"unknown_field": 20})
    assert r.status_code == 400
    assert client.get("/api/bets").json()["bets"][0]["status"] == "open"


def test_board_keeps_european_only_flag(client, monkeypatch):
    euro = {**_row(), "key": "espn:2", "dataset": "UEFA", "match_id": None, "competition": "Europa League",
            "european_only": True, "leagues": ["European only", "England 1"]}
    dom = {**_row(), "key": "espn:1", "dataset": "UEFA", "match_id": None, "competition": "Europa League",
           "european_only": False, "leagues": ["Scotland 1", "Turkey 1"]}
    monkeypatch.setattr(service, "build_board", lambda days: ([euro, dom], []))
    client.post("/api/fixtures/refresh")
    board = {f["key"]: f for f in client.get("/api/fixtures").json()["fixtures"]}
    assert board["espn:2"]["european_only"] is True
    assert not board["espn:1"].get("european_only")


def test_page_is_named_ninety_five(client):
    html = client.get("/").text
    assert "<title>ninety-five</title>" in html and "ninty" not in html


def test_duplicate_bet_is_409(client):
    bet = {"dataset": "E0", "home": "Watford", "away": "Lincoln", "market": "1", "odds": 2.0, "stake": 10,
           "match_key": "fd:9"}
    assert client.post("/api/bets", json=bet).status_code == 200
    r = client.post("/api/bets", json=bet)
    assert r.status_code == 409 and "Already logged: 1 on" in r.json()["detail"]


def test_stats_betting_endpoint(client):
    r = client.get("/api/stats/betting")
    assert r.status_code == 200
    body = r.json()
    assert body["tiles"]["n_settled"] == 0 and body["curve"] == []


def test_stats_betting_uses_competition(client):
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    app_mod.store.add({"dataset": "EUROPE", "home": "A", "away": "B", "market": "1", "odds": 2.0, "stake": 10,
                       "match_key": "fd:1"})
    open_ = client.get("/api/stats/betting").json()
    assert open_["tiles"]["n_open"] == 1
    assert app_mod.history.competitions() == {"fd:1": "England 2"}


def test_stats_model_endpoint(client):
    assert client.get("/api/stats/model").json() == {"teams": [], "leagues": []}


FULL_1X2 = {"1": 2.2, "X": 3.4, "2": 3.3}


def test_evaluate_uses_league_alpha(client):
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    app_mod.history.set_tuned("alpha", "England 2", 0.7, "2026-11-04T07:00:00+00:00")
    body = {"dataset": "EUROPE", "home": "A", "away": "B", "match_key": "fd:1", "odds": FULL_1X2}
    r = client.post("/api/evaluate", json=body).json()
    assert r["alpha"] == {"value": 0.7, "scope": "England 2"}
    s = next(x for x in r["selections"] if x["market"] == "1")
    assert s["p_blend"] == pytest.approx(0.7 * s["p_model"] + 0.3 * s["p_market"])


def test_evaluate_manual_falls_back_to_overall(client):
    body = {"dataset": "EUROPE", "home": "A", "away": "B", "odds": FULL_1X2}
    assert client.post("/api/evaluate", json=body).json()["alpha"] == {"value": 0.5, "scope": "default"}
    app_mod.history.set_tuned("alpha", "all", 0.4, "2026-11-04T07:00:00+00:00")
    assert client.post("/api/evaluate", json=body).json()["alpha"] == {"value": 0.4, "scope": "all"}


def test_client_alpha_ignored(client):
    body = {"dataset": "EUROPE", "home": "A", "away": "B", "odds": FULL_1X2, "settings": {"alpha": 1.0}}
    r = client.post("/api/evaluate", json=body).json()
    assert r["alpha"]["value"] == 0.5
    s = next(x for x in r["selections"] if x["market"] == "1")
    assert s["p_blend"] == pytest.approx(0.5 * s["p_model"] + 0.5 * s["p_market"])


def test_tuning_endpoint_and_revert(client):
    h = app_mod.history
    h.set_tuned("alpha", "all", 0.6, "2026-11-04T07:00:00+00:00")
    log_id = h.log_tuning({"at": "2026-11-04T07:00:00+00:00", "setting": "alpha", "scope": "all", "old": 0.5,
                           "new": 0.6, "action": "changed", "n": 150, "loss_old": 1.0, "loss_new": 0.98, "se": 0.005})
    t = client.get("/api/tuning").json()
    assert {"setting": "alpha", "scope": "all", "value": 0.6, "default": False} in t["settings"]
    assert any(s["setting"] == "half_life" and s["default"] for s in t["settings"])
    prog = next(p for p in t["progress"] if p["setting"] == "alpha" and p["scope"] == "all")
    assert prog["needed"] == 100 and prog["last_action"] == "changed"
    assert t["log"][0]["id"] == log_id and t["deferred"] == ["Team corrections"]
    r = client.post(f"/api/tuning/{log_id}/revert")
    assert r.status_code == 200 and r.json()["action"] == "reverted"
    assert client.post(f"/api/tuning/{log_id}/revert").status_code == 400
    assert ("alpha", "all") not in h.tuned()  # first change undone: back to the default


def _page(client):
    return client.get("/").text


def test_page_has_statistics_tab(client):
    html = _page(client)
    for s in ('data-tab="stats"', 'data-sub="betting"', 'data-sub="model"', 'data-sub="tuning"', 'id="tab-stats"'):
        assert s in html


def test_page_has_no_alpha_input(client):
    html = _page(client)
    assert 'id="alpha"' not in html and "tuned automatically" in html


def test_track_record_lives_in_statistics(client):
    html = _page(client)
    assert html.index('id="tab-stats"') < html.index('id="track"')
    assert html.index('id="tab-bets"') < html.index('id="tab-stats"')


def test_evaluate_counts_open_bets_on_the_match(client):
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    app_mod.store.add({"dataset": "EUROPE", "home": "A", "away": "B", "market": "X", "odds": 3.2, "stake": 45,
                       "match_key": "fd:1"})
    voided = app_mod.store.add({"dataset": "EUROPE", "home": "A", "away": "B", "market": "2", "odds": 3.0,
                                "stake": 30, "match_key": "fd:1"})
    app_mod.store.settle(voided, void=True)
    app_mod.store.add({"dataset": "EUROPE", "home": "C", "away": "D", "market": "1", "odds": 2.0, "stake": 30,
                       "match_key": "fd:2"})
    body = {"dataset": "EUROPE", "home": "A", "away": "B", "match_key": "fd:1", "odds": FULL_1X2,
            "settings": {"bankroll": 1000, "match_limit_pct": 0.05}}
    r = client.post("/api/evaluate", json=body).json()
    assert r["match_exposure"] == {"staked": 45, "limit": 50}
    assert all(s["stake"] <= 5 for s in r["selections"])


def test_evaluate_uses_stored_sharp_prices(client):
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    app_mod.history.save_sharp("fd:1", "2026-11-03T09:00:00+00:00", {
        "1": {"odds": 2.0, "book": "pinnacle"}, "X": {"odds": 3.6, "book": "pinnacle"},
        "2": {"odds": 4.2, "book": "pinnacle"}})
    body = {"dataset": "EUROPE", "home": "A", "away": "B", "match_key": "fd:1", "odds": FULL_1X2}
    r = client.post("/api/evaluate", json=body).json()
    assert r["sharp"]["books"] == ["Pinnacle"] and r["sharp"]["odds"]["1"] == 2.0
    sel = {s["market"]: s for s in r["selections"]}
    assert sel["1"]["basis"] == "sharp" and sel["1"]["p_blend"] == pytest.approx(r["sharp"]["probabilities"]["1"])
    # Without a board match there are no sharp prices.
    r = client.post("/api/evaluate", json={**body, "match_key": None}).json()
    assert r["sharp"] is None and all(s["basis"] != "sharp" for s in r["selections"])


def test_stats_betting_compares_bets_with_pinnacle_at_kickoff(client):
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    kickoff = app_mod.history.match("fd:1")["kickoff"]
    before = (pd.Timestamp(kickoff) - pd.Timedelta(hours=2)).isoformat(timespec="seconds")
    app_mod.history.save_sharp("fd:1", before, {"1": {"odds": 2.0, "book": "pinnacle"},
                                                "X": {"odds": 4.0, "book": "pinnacle"},
                                                "2": {"odds": 4.0, "book": "pinnacle"}})  # no margin: 1 = 50%
    app_mod.store.add({"dataset": "EUROPE", "home": "A", "away": "B", "market": "1", "odds": 2.2, "stake": 10,
                       "match_key": "fd:1", "kickoff": kickoff})
    t = client.get("/api/stats/betting").json()["tiles"]
    assert t["n_vs_pinnacle"] == 1 and t["avg_vs_pinnacle"] == pytest.approx(0.1)


def test_bet_detail_shows_the_prices_around_the_bet(client):
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    kickoff = app_mod.history.match("fd:1")["kickoff"]
    k = pd.Timestamp(kickoff)
    app_mod.history.save_sharp("fd:1", (k - pd.Timedelta(hours=30)).isoformat(timespec="seconds"),
                               {"1": {"odds": 2.0, "book": "pinnacle"}, "X": {"odds": 4.0, "book": "pinnacle"},
                                "2": {"odds": 4.0, "book": "pinnacle"}})
    app_mod.history.save_sharp("fd:1", (k - pd.Timedelta(hours=1)).isoformat(timespec="seconds"),
                               {"1": {"odds": 2.5, "book": "pinnacle"}, "X": {"odds": 2.5, "book": "pinnacle"},
                                "2": {"odds": 5.0, "book": "pinnacle"}})
    # Typed Danske Spil prices: one before the bet, one long after it.
    app_mod.history.record_odds("fd:1", "EUROPE", "A", "B", [{"market": "1", "odds": 2.2}, {"market": "X", "odds": 3.5}],
                                "2026-11-03T09:00:00.000+00:00")
    bet_id = app_mod.store.add({"dataset": "EUROPE", "home": "A", "away": "B", "market": "1", "odds": 2.2, "stake": 10,
                                "match_key": "fd:1", "kickoff": kickoff, "p_model": 0.5, "p_blend": 0.5, "ev": 0.1})
    app_mod.history.record_odds("fd:1", "EUROPE", "A", "B", [{"market": "1", "odds": 1.9}],
                                (pd.Timestamp.now(tz="UTC") + pd.Timedelta(hours=1)).isoformat())
    d = client.get(f"/api/bets/{bet_id}/detail").json()
    assert d["bet"]["id"] == bet_id
    assert d["danske_spil"] == {"1": 2.2, "X": 3.5}           # as typed when the bet was logged
    assert d["model"]["1"] == 0.5                               # board snapshot
    assert d["pinnacle_kickoff"]["odds"]["1"] == 2.5            # last price before kick-off
    assert d["pinnacle_kickoff"]["vs"] == pytest.approx(2.2 * 0.4 - 1)
    assert d["pinnacle_logged"]["odds"]["1"] == 2.0             # the price when the bet was logged
    assert d["pinnacle_logged"]["vs"] == pytest.approx(0.1)


def test_bet_detail_unknown_bet_is_404(client):
    assert client.get("/api/bets/999/detail").status_code == 404


def _pinnacle(key="fd:1"):
    app_mod.history.save_sharp(key, "2026-11-03T09:00:00+00:00", {
        "1": {"odds": 2.0, "book": "pinnacle"}, "X": {"odds": 3.6, "book": "pinnacle"},
        "2": {"odds": 4.2, "book": "pinnacle"}, "Over 2.5": {"odds": 1.95, "book": "pinnacle"},
        "Under 2.5": {"odds": 1.95, "book": "pinnacle"}})


def test_evaluate_prices_btts_from_pinnacle_implied_goals(client):
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    _pinnacle()
    body = {"dataset": "EUROPE", "home": "A", "away": "B", "match_key": "fd:1",
            "odds": {"BTTS Yes": 1.9, "BTTS No": 1.9, "1": 2.1, "X": 3.4, "2": 3.9}}
    r = client.post("/api/evaluate", json=body).json()
    sel = {s["market"]: s for s in r["selections"]}
    assert sel["1"]["basis"] == "sharp" and sel["BTTS Yes"]["basis"] == "implied"
    assert len(r["sharp"]["implied"]["xg"]) == 2
    assert sel["BTTS Yes"]["p_blend"] == pytest.approx(r["sharp"]["implied"]["probabilities"]["BTTS Yes"])


def test_combo_is_priced_from_pinnacle_when_known(client):
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    _pinnacle()
    body = {"dataset": "EUROPE", "home": "A", "away": "B", "match_key": "fd:1", "legs": ["X", "Under 2.5"], "odds": 6.0}
    r = client.post("/api/combo", json=body).json()
    s = r["selection"]
    assert s["market"] == "X + Under 2.5" and s["basis"] == "implied"
    assert s["ev"] == pytest.approx(s["p_blend"] * 6.0 - 1)
    assert s["p_blend"] > r["independent"]  # the legs go together
    # Without Pinnacle prices the model prices it.
    r = client.post("/api/combo", json={**body, "match_key": None}).json()
    assert r["selection"]["basis"] == "model"


def test_combo_rejects_unknown_or_too_few_legs(client):
    body = {"dataset": "EUROPE", "home": "A", "away": "B", "legs": ["X", "Corners 9.5"], "odds": 6.0}
    assert client.post("/api/combo", json=body).status_code == 400
    assert client.post("/api/combo", json={**body, "legs": ["X"]}).status_code == 422  # request validation
    assert client.post("/api/combo", json={**body, "legs": ["1", "2"]}).status_code == 400  # can't both win


def test_stats_soft_compares_typed_prices_with_pinnacle(client):
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    _pinnacle()
    app_mod.history.record_odds("fd:1", "EUROPE", "A", "B", [{"market": "1", "odds": 2.1}, {"market": "BTTS No", "odds": 2.0}],
                                "2026-11-03T10:00:00.000+00:00")
    r = client.get("/api/stats/soft").json()
    assert r["n"] == 2
    assert {g["label"] for g in r["by_market"]} == {"1X2", "BTTS"}
    assert r["by_league"][0]["label"] == "England 2"


def test_stats_soft_counts_only_the_last_price_per_market(client):
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    _pinnacle()
    for t, o in (("10:00", 2.1), ("10:01", 4.0), ("10:02", 2.05)):  # a slip, corrected
        app_mod.history.record_odds("fd:1", "EUROPE", "A", "B", [{"market": "1", "odds": o}], f"2026-11-03T{t}:00.000+00:00")
    r = client.get("/api/stats/soft").json()
    assert r["n"] == 1 and r["top"][0]["odds"] == 2.05


def test_evaluate_flags_goal_markets_priced_from_1x2_only_and_overlapping_bets(client):
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    app_mod.history.save_sharp("fd:1", "2026-11-03T09:00:00+00:00", {
        "1": {"odds": 3.12, "book": "pinnacle"}, "X": {"odds": 3.22, "book": "pinnacle"},
        "2": {"odds": 2.5, "book": "pinnacle"}})
    body = {"dataset": "EUROPE", "home": "A", "away": "B", "match_key": "fd:1",
            "odds": {"Under 2.5": 2.2, "Under 1.5": 4.5, "BTTS No": 2.4, "1": 2.0}}
    r = client.post("/api/evaluate", json=body).json()
    sel = {s["market"]: s for s in r["selections"]}
    assert r["sharp"]["goals_from_1x2"] is True
    assert sel["Under 2.5"]["goals_from_1x2"] and sel["Under 2.5"]["caution"]
    assert not sel["1"]["goals_from_1x2"]
    o = r["overlap"]
    assert set(o["markets"]) == {s["market"] for s in r["selections"] if s["recommended"] and s["stake"] > 0}
    assert len(o["markets"]) >= 2 and o["together"] and o["p_all_lose"] > o["p_all_lose_independent"]


def test_evaluate_quarter_line_counts_as_a_goals_line(client):
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    app_mod.history.save_sharp("fd:1", "2026-11-03T09:00:00+00:00", {
        "1": {"odds": 3.12, "book": "pinnacle"}, "X": {"odds": 3.22, "book": "pinnacle"},
        "2": {"odds": 2.5, "book": "pinnacle"}, "Over 2.75": {"odds": 2.0, "book": "pinnacle"},
        "Under 2.75": {"odds": 1.88, "book": "pinnacle"}})
    body = {"dataset": "EUROPE", "home": "A", "away": "B", "match_key": "fd:1", "odds": {"Under 2.5": 1.77}}
    r = client.post("/api/evaluate", json=body).json()
    assert r["sharp"]["goals_from_1x2"] is False
    assert not r["selections"][0]["goals_from_1x2"]
    assert "Over 2.75" not in r["sharp"]["probabilities"]


# ------------------------------------------------------------- NFL / NBA
def _us_game():
    app_mod.history.save_us_games([{"key": "us:ev1", "sport": "NFL", "home": "Detroit Lions", "away": "Chicago Bears",
                                    "kickoff": "2099-11-09T18:00:00+00:00"}], "2026-11-09T07:00:00+00:00")
    app_mod.history.save_sharp("us:ev1", "2026-11-09T07:00:00+00:00", {
        "ML 1": {"odds": 1.4, "book": "pinnacle"}, "ML 2": {"odds": 3.1, "book": "pinnacle"},
        "Spread 1 -7.5": {"odds": 1.91, "book": "pinnacle"}, "Spread 2 +7.5": {"odds": 1.95, "book": "pinnacle"},
        "Over 47": {"odds": 1.9, "book": "pinnacle"}, "Under 47": {"odds": 1.95, "book": "pinnacle"}})


def test_us_games_lists_games_with_pinnacle_fair_prices(client):
    _us_game()
    r = client.get("/api/us/games", params={"sport": "NFL"}).json()
    (g,) = r["games"]
    assert g["key"] == "us:ev1" and g["prices"]["ML 1"] == 1.4
    assert g["fair"]["ML 1"] + g["fair"]["ML 2"] == pytest.approx(1)
    assert "credits" in r
    assert client.get("/api/us/games", params={"sport": "Cricket"}).status_code == 400


def test_us_evaluate_judges_typed_prices_against_pinnacle_and_records_them(client):
    _us_game()
    body = {"key": "us:ev1", "odds": {"ML 2": 3.6, "Spread 1 -7.5": 1.8, "Over 48": 1.9}}
    r = client.post("/api/us/evaluate", json=body).json()
    sel = {s["market"]: s for s in r["selections"]}
    assert set(sel) == {"ML 2", "Spread 1 -7.5"}  # no Pinnacle price for Over 48: not judged
    assert sel["ML 2"]["basis"] == "sharp" and sel["ML 2"]["recommended"]
    assert sel["ML 2"]["ev"] == pytest.approx(3.6 * r["sharp"]["probabilities"]["ML 2"] - 1)
    assert not sel["Spread 1 -7.5"]["recommended"]
    assert r["unmatched"] == ["Over 48"]
    soft = client.get("/api/stats/soft").json()
    assert soft["n"] == 2 and {g["label"] for g in soft["by_league"]} == {"NFL"}
    assert client.post("/api/us/evaluate", json={**body, "key": "us:nope"}).status_code == 404


def test_us_bet_logs_settles_with_push_and_shows_pinnacle(client):
    _us_game()
    bet = {"dataset": "NFL", "home": "Detroit Lions", "away": "Chicago Bears", "market": "Spread 1 -7",
           "odds": 1.95, "stake": 10, "match_key": "us:ev1", "kickoff": "2099-11-09T18:00:00+00:00"}
    bid = client.post("/api/bets", json=bet).json()["id"]
    s = client.post(f"/api/bets/{bid}/settle", json={"home_goals": 24, "away_goals": 17}).json()
    assert s["status"] == "void" and s["pnl"] == 0
    bid = client.post("/api/bets", json={**bet, "market": "ML 2", "odds": 3.6}).json()["id"]
    d = client.get(f"/api/bets/{bid}/detail").json()
    assert d["pinnacle_logged"]["vs"] == pytest.approx(3.6 * d["pinnacle_logged"]["probabilities"]["ML 2"] - 1)


def test_import_keeps_the_last_pages_for_building_parsers(client):
    from ninety_five import import_odds
    for i in range(import_odds.KEEP_IMPORTS + 3):
        client.post("/api/import-odds", json={"text": f"page {i}", "title": f"t{i}"})
    files = sorted(import_odds.IMPORT_DIR.glob("*.json"))
    assert len(files) == import_odds.KEEP_IMPORTS
    import json
    assert json.loads(files[-1].read_text()) ["text"] == f"page {import_odds.KEEP_IMPORTS + 2}"


def test_import_of_an_nfl_page_finds_the_game_on_the_us_tab(client):
    _us_game()
    text = ("Sportsgrene\n/\nAmerikansk fodbold\n/\nUSA\n/\nUSA NFL\nKampvinder (Inkl. OT)\n1\n3,40\n2\n1,35\n"
            "Handicap (inkl. OT)\nChicago Bears\n+7.5\n1,90\nDetroit Lions\n-7.5\n1,90\nVis mere")
    r = client.post("/api/import-odds", json={"text": text, "title": "Chicago Bears - Detroit Lions | USA NFL Odds"}).json()
    # Danske Spil lists the Bears first; on the tab the Lions are home (1).
    assert r["us"] == {"sport": "NFL", "key": "us:ev1"}
    assert r["match_key"] is None
    assert r["odds"] == {"ML 2": 3.4, "ML 1": 1.35, "Spread 2 +7.5": 1.9, "Spread 1 -7.5": 1.9}
    other = client.post("/api/import-odds", json={"text": text, "title": "Green Bay Packers - Detroit Lions | USA NFL Odds"}).json()
    assert other["us"] == {"sport": "NFL", "key": None} and other["odds"]["ML 1"] == 3.4


def test_college_football_is_a_us_sport(client):
    assert client.get("/api/us/games", params={"sport": "NCAAF"}).status_code == 200


# ----------------------------------------------------------------- Tips
from tests.test_tips import PLAIN as TIPS_PAGE, TITLE as TIPS_TITLE, M as TIPS_M  # noqa: E402


def test_import_of_a_tips_coupon(client):
    r = client.post("/api/import-odds", json={"text": TIPS_PAGE, "title": TIPS_TITLE}).json()
    assert r["tips"]["game"] == "Tips 5" and len(r["tips"]["matches"]) == 5
    assert r["us"] is None and r["match_key"] is None


def test_tips_analyse(client):
    body = {"matches": TIPS_M, "payout": 0.5, "stake": 5, "pool": 7500, "budget": 20, "mine": ["1", "2", "12", "X2", "2"]}
    r = client.post("/api/tips/analyse", json=body).json()
    assert r["mine"]["rows"] == 4 and r["suggestion"]["cost"] <= 20 and r["rows_sold"] == 3000
    assert len(r["matches"][0]["ratio"]) == 3


def test_tips_pinnacle_uses_stored_board_prices_for_free(client, monkeypatch):
    row = {**_row(), "home": "Leeds", "away": "Hull"}
    monkeypatch.setattr(service, "build_board", lambda days: ([row], []))
    client.post("/api/fixtures/refresh")
    app_mod.history.save_sharp("fd:1", "2026-11-29T08:00:00+00:00",
                               {"1": {"odds": 2.0, "book": "pinnacle"}, "X": {"odds": 3.6, "book": "pinnacle"},
                                "2": {"odds": 4.0, "book": "pinnacle"}})
    matches = [{"home": "Leeds United", "away": "Hull City", "odds": [2.1, 3.4, 3.6], "crowd": [50, 25, 25], "league": "Championship"},
               {"home": "Hull City", "away": "Leeds United", "odds": [3.6, 3.4, 2.1], "crowd": [25, 25, 50], "league": "Championship"}]
    r = client.post("/api/tips/pinnacle", json={"matches": matches, "fetch": False}).json()
    p, q = r["matches"][0]["p"], r["matches"][1]["p"]
    assert p[0] > p[2] and abs(sum(p) - 1) < 1e-9 and r["matches"][0]["p_source"].startswith("Pinnacle")
    assert q == pytest.approx(p[::-1])  # teams the other way round: 1 and 2 swap
    assert r["cost"] == 0  # nothing left to fetch


def _played(client):
    body = {"game": "Tips 6", "name": "NBA", "matches": [{"home": "Knicks", "away": "Hawks"}, {"home": "Blazers", "away": "Pelicans"}],
            "coupon": ["1", "X"], "rows": 1, "cost": 5, "chance": 0.01, "ev": 9.3,
            "settings": {"pool": 7500, "payout": 0.5, "stake": 5, "guarantee": None}}
    return client.post("/api/tips/coupons", json=body).json()


def test_tips_coupon_logged_then_settled_from_the_results(client):
    c = _played(client)
    assert c["status"] == "open" and c["coupon"] == ["1", "X"]
    lost = client.post(f"/api/tips/coupons/{c['id']}/settle", json={"outcomes": ["1", "1"]}).json()
    assert lost["status"] == "lost" and lost["received"] == 0
    won = client.post(f"/api/tips/coupons/{c['id']}/settle", json={"outcomes": ["1", "X"], "received": 3750}).json()
    assert won["status"] == "won" and won["received"] == 3750
    r = client.get("/api/tips/coupons").json()
    assert r["summary"] == {"coupons": 1, "settled": 1, "staked": 5, "expected": 9.3, "received": 3750, "profit": 3745,
                            "expected_profit": 4.3}


def test_tips_a_hit_needs_the_amount_paid(client):
    c = _played(client)
    r = client.post(f"/api/tips/coupons/{c['id']}/settle", json={"outcomes": ["1", "X"]})
    assert r.status_code == 400 and "amount" in r.json()["detail"]


def test_tips_an_open_coupon_can_be_removed_a_settled_one_cannot(client):
    a, b = _played(client), _played(client)
    client.post(f"/api/tips/coupons/{b['id']}/settle", json={"outcomes": ["2", "1"]})
    assert client.delete(f"/api/tips/coupons/{a['id']}").status_code == 200
    assert client.delete(f"/api/tips/coupons/{b['id']}").status_code == 409
    assert [c["id"] for c in client.get("/api/tips/coupons").json()["coupons"]] == [b["id"]]


def test_tips_analyse_takes_the_payout_share_from_the_rules(client):
    r = client.post("/api/tips/analyse", json={"matches": TIPS_M, "stake": 5, "pool": 8000}).json()
    assert r["payout"] == pytest.approx(0.8) and r["rows_sold"] == 2000


def test_tips_results_are_imported_and_summed_up(client):
    from tests.test_tips_results import coupon
    body = {"coupons": [coupon(), coupon(date="søn, 29 nov 2026, 00:25", pool="7.497,00", prizes=[(2, 7, "1.071,00")]),
                        {"game": "Tips 5", "date": "nonsense", "matches": []}]}
    r = client.post("/api/tips/results", json=body).json()
    assert r == {"added": 2, "skipped": 1, "total": 2, "settled": 0, "alerts": 0}
    assert client.post("/api/tips/results", json=body).json()["added"] == 0
    s = client.get("/api/tips/results").json()
    t = s["types"][0]
    assert (t["name"], t["game"], t["coupons"], t["pool_guarantee"]) == ("Nattens kampe", "Tips 5", 2, 7500)
    assert s["coupons"] == 2 and s["calibration"]["crowd"]


def test_tips_analyse_with_rows_sold(client):
    r = client.post("/api/tips/analyse", json={"matches": TIPS_M, "stake": 5, "pool": 7500, "rows_sold": 1000}).json()
    assert r["rows_sold"] == 1000 and r["pool"] == 7500


def test_importing_results_settles_played_coupons(client):
    from tests.test_tips_results import coupon
    played = {"game": "Tips 5", "name": "Nattens kampe", "coupon": ["X", "1"], "rows": 1, "cost": 5, "chance": 0.1,
              "ev": 4, "settings": {}, "matches": [{"home": "A", "away": "B"}, {"home": "C", "away": "D"}]}
    cid = client.post("/api/tips/coupons", json=played).json()["id"]
    r = client.post("/api/tips/results", json={"coupons": [coupon(prizes=[(2, 13, "602,00")])]}).json()
    assert r["settled"] == 1
    c = client.get("/api/tips/coupons").json()["coupons"][0]
    assert c["id"] == cid and c["outcomes"] == ["X", "1"] and c["received"] == 602 and c["status"] == "won"


def test_tips_hedge_endpoint(client):
    body = {"game": "Tips 4", "name": "Aftentips", "coupon": ["1", "X"], "rows": 1, "cost": 5, "chance": 0.1, "ev": 6,
            "matches": [{"home": "A", "away": "B", "odds": [2.0, 3.5, 4.0], "crowd": [50, 30, 20]},
                        {"home": "C", "away": "D", "odds": [1.8, 3.6, 4.5], "crowd": [60, 25, 15]}],
            "settings": {"pool": 10000, "rows": 2000, "stake": 5}}
    c = client.post("/api/tips/coupons", json=body).json()
    r = client.post(f"/api/tips/coupons/{c['id']}/hedge", json={"results": ["1", ""]}).json()
    assert r["alive"] and len(r["bets"]) == 2 and r["locked"] > 0
    assert r["kickoffs"] == [None, None]  # no fixtures stored for these teams
    assert client.post("/api/tips/coupons/999/hedge", json={"results": ["1", ""]}).status_code == 404
    assert client.post(f"/api/tips/coupons/{c['id']}/hedge", json={"results": ["1"]}).status_code == 400


# ------------------------------------------------------------------ alerts
from ninety_five import alerts  # noqa: E402


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setenv("NINETY_FIVE_NTFY_URL", "http://127.0.0.1:2586/ninety-five")
    monkeypatch.setattr(alerts, "_post", lambda server, payload: out.append(payload))
    return out


def _nattens(client, signs):
    """A played Tips 5 'Nattens kampe' that test_tips_results.coupon() decides (it ends X, 1)."""
    played = {"game": "Tips 5", "name": "Nattens kampe", "coupon": signs, "rows": 1, "cost": 5, "chance": 0.1,
              "ev": 4, "settings": {}, "matches": [{"home": "A", "away": "B"}, {"home": "C", "away": "D"}]}
    return client.post("/api/tips/coupons", json=played).json()


def _result():
    from tests.test_tips_results import coupon
    return coupon(prizes=[(2, 13, "602,00")])


def test_results_that_pay_a_played_coupon_raise_one_alert(client, sent):
    c = _nattens(client, ["X", "1"])
    r = client.post("/api/tips/results", json={"coupons": [_result()]}).json()
    assert r["settled"] == 1 and r["alerts"] == 1
    assert len(sent) == 1 and sent[0]["message"] == "All 2 right. Paid 602 kr." and sent[0]["priority"] == 2
    assert sent[0]["title"] == "Nattens kampe Tips 5: paid"
    again = client.post("/api/tips/results", json={"coupons": [_result()]}).json()
    assert again["alerts"] == 0 and len(sent) == 1
    listed = client.get("/api/alerts").json()
    assert [a["key"] for a in listed["alerts"]] == [f"paid:{c['id']}"] and listed["alerts"][0]["state"] == "delivered"
    assert listed["delivery"] == {"configured": True, "problem": None}


def test_results_that_pay_nothing_raise_no_alert(client, sent):
    _nattens(client, ["1", "2"])
    r = client.post("/api/tips/results", json={"coupons": [_result()]}).json()
    assert r["settled"] == 1 and r["alerts"] == 0 and sent == []


def test_the_import_succeeds_with_ntfy_down_and_the_alert_goes_later(client, monkeypatch):
    monkeypatch.setenv("NINETY_FIVE_NTFY_URL", "http://127.0.0.1:2586/ninety-five")
    def down(server, payload):
        raise ConnectionRefusedError()
    monkeypatch.setattr(alerts, "_post", down)
    _nattens(client, ["X", "1"])
    r = client.post("/api/tips/results", json={"coupons": [_result()]})
    assert r.status_code == 200 and r.json()["settled"] == 1
    assert client.get("/api/alerts").json()["alerts"][0]["state"] == "waiting"
    later = []
    monkeypatch.setattr(alerts, "_post", lambda server, payload: later.append(payload))
    assert alerts.deliver(app_mod.history, pd.Timestamp.now(tz="UTC")) == 1 and len(later) == 1


def test_alert_settings_are_changed_and_checked(client):
    assert client.get("/api/alerts").json()["settings"]["quiet_from"] == "23:00"
    r = client.put("/api/alerts/settings", json={"quiet_from": "22:00", "kinds": {"new_coupons": False}})
    assert r.json()["quiet_from"] == "22:00" and r.json()["kinds"]["new_coupons"] is False and r.json()["kinds"]["hedge"] is True
    r = client.put("/api/alerts/settings", json={"kinds": {"paid": False}})
    assert r.json()["kinds"]["new_coupons"] is False and r.json()["kinds"]["paid"] is False
    assert client.put("/api/alerts/settings", json={"budget": -5}).status_code == 400


def test_the_test_alert_is_sent_and_listed(client, sent):
    a = client.post("/api/alerts/test").json()["alert"]
    assert a["kind"] == "test" and a["state"] == "delivered" and sent[0]["title"] == "ninety-five: test alert"


def test_without_ntfy_the_page_is_told(client, monkeypatch, tmp_path):
    monkeypatch.delenv("NINETY_FIVE_NTFY_URL", raising=False)
    monkeypatch.setattr("ninety_five.fixtures.ENV_FILE", tmp_path / "no.env")
    assert client.get("/api/alerts").json()["delivery"] == {"configured": False, "problem": None}
    assert client.post("/api/alerts/test").json()["alert"]["state"] == "waiting"


def test_a_wrong_ntfy_address_is_told_to_the_page(client, monkeypatch):
    monkeypatch.setenv("NINETY_FIVE_NTFY_URL", "http://[::1/ninety-five")
    r = client.get("/api/alerts")
    assert r.status_code == 200
    assert r.json()["delivery"]["configured"] is False and "NINETY_FIVE_NTFY_URL" in r.json()["delivery"]["problem"]


# ------------------------------------------------------------------ watcher
import json as _json  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

_DATA = _Path(__file__).parent / "data"
_TITLE = "Spil Tips 13 eller Tips 12 -APP_POOLS_SEO_PAGE_TITLE_POOL"


def _cards():
    return _json.loads((_DATA / "danskespil_tips_list.json").read_text())


def test_watcher_hands_in_the_list_and_a_coupon(client):
    r = client.post("/api/watch/list", json={"cards": _cards()}).json()
    assert r["cards"] == 5 and len(r["new"]) == 5
    text = (_DATA / "danskespil_tips_coupon_crowd.txt").read_text()
    r = client.post("/api/watch/coupon", json={"id": 1020794, "text": text, "title": _TITLE}).json()
    assert r["read"] is True
    got = client.get("/api/tips/open/1020794").json()
    assert got["tips"]["game"] == "Tips 13" and len(got["tips"]["matches"]) == 13
    assert got["tips"]["matches"][0]["crowd"] == [74, 17, 9]
    w = client.get("/api/watch").json()
    assert [o["name"] for o in w["open"]][:1] == ["Mandagstips"] and w["state"]["last"]["coupon"]
    assert "reading" not in w["open"][0] and w["open"][0]["read"] is True


def test_a_coupon_not_on_the_list_is_refused(client):
    assert client.post("/api/watch/coupon", json={"id": 1, "text": "x", "title": ""}).status_code == 404
    assert client.get("/api/tips/open/1").status_code == 404


def test_pause_and_resume_the_watcher(client):
    client.post("/api/watch/list", json={"cards": _cards()})
    assert client.post("/api/watch/pause").json()["state"]["paused"] is True
    assert client.get("/api/watch/plan").json()["items"] == []
    client.post("/api/watch/resume")
    assert client.get("/api/watch/plan").json()["items"]


def test_a_block_pauses_and_raises_one_alert(client):
    client.post("/api/watch/trouble", json={"cause": "blocked", "detail": "bot check"})
    client.post("/api/watch/trouble", json={"cause": "blocked", "detail": "bot check"})
    w = client.get("/api/watch").json()
    assert w["state"]["paused"] and w["state"]["reason"] == "bot check"
    assert [a["kind"] for a in client.get("/api/alerts").json()["alerts"]] == ["trouble"]


def test_heartbeat_is_kept(client):
    assert client.post("/api/watch/heartbeat").json() == {"ok": True}
    assert client.get("/api/watch").json()["state"]["heartbeat"]


def test_watcher_results_are_imported_and_none_counts_as_unreadable(client):
    assert client.post("/api/watch/results", json={"coupons": []}).json()["added"] == 0
    assert client.get("/api/watch").json()["state"]["fails"]["results"] == 1


def test_an_odd_reading_never_breaks_the_watcher(client, monkeypatch):
    from ninety_five import tips_watch

    def boom(*a, **k):
        raise RuntimeError("odd page")

    monkeypatch.setattr(tips_watch, "take_list", boom)
    r = client.post("/api/watch/list", json={"cards": _cards()})
    assert r.status_code == 200 and r.json() == {"ok": False, "error": "RuntimeError: odd page"}


def test_the_results_reader_script_is_served(client, tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "STATIC", tmp_path)
    (tmp_path / "tips_results_read.js").write_text("async function n95ReadTipsResults(say) { return []; }")
    r = client.get("/tips_results_read.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")


def test_a_failed_read_is_stamped(client):
    client.post("/api/watch/list", json={"cards": _cards()})
    r = client.post("/api/watch/failed", json={"kind": "coupon", "id": 1020794, "error": "TimeoutError"}).json()
    assert r == {"ok": True}
    assert ("coupon", 1020794) not in [(i["kind"], i.get("id")) for i in client.get("/api/watch/plan").json()["items"]]


def test_a_reading_that_throws_is_still_stamped(client, monkeypatch):
    from ninety_five import tips_watch

    monkeypatch.setattr(app_mod, "import_tips_results", lambda coupons: 1 / 0)
    client.post("/api/watch/results", json={"coupons": [{"x": 1}]})
    st = client.get("/api/watch").json()["state"]
    assert st["last"]["results"] and st["fails"]["results"] == 1


# ------------------------------------------------------------ Oddset watcher
from pathlib import Path as _Path  # noqa: E402

DATA = _Path(__file__).parent / "data"
json = _json

def _oddset_board(client, monkeypatch, now="2026-12-19 09:30"):
    from tests.test_oddset_watch import _row, local
    monkeypatch.setattr(app_mod, "_now", lambda: local(now))
    app_mod.history.save_board([_row("fd:2", "Hull", "Tottenham", local("2026-12-20 17:30"))], "t")


def test_watch_plan_has_oddset_items(client, monkeypatch):
    _oddset_board(client, monkeypatch)
    items = client.get("/api/watch/plan").json()["items"]
    assert {"kind": "competitions", "url": "https://danskespil.dk/oddset/sport/12/fodbold/matches"} in items


def test_watch_oddset_readings_tie_and_take_a_match(client, monkeypatch):
    _oddset_board(client, monkeypatch)
    comps = json.loads((DATA / "danskespil_oddset_competitions.json").read_text())
    assert client.post("/api/watch/oddset/competitions", json={"links": [{"href": c, "text": ""} for c in comps]}).json()["ok"]
    links = json.loads((DATA / "danskespil_oddset_premier_league.json").read_text())
    assert client.post("/api/watch/oddset/league", json={"competition": "England", "links": links}).json()["tied"] == 1
    items = client.get("/api/watch/plan").json()["items"]
    assert [i["match_key"] for i in items if i["kind"] == "match"] == ["fd:2"]
    w = client.get("/api/watch").json()["oddset"]
    assert w == {"off": False, "last": w["last"], "tied_today": 0, "wanted_today": 0, "untied": 20,
                 "unconfirmed_today": 0}


def test_watch_oddset_match_404_for_untied_key(client, monkeypatch):
    _oddset_board(client, monkeypatch)
    r = client.post("/api/watch/oddset/match", json={"match_key": "fd:2", "slot": "morning", "text": "x", "title": ""})
    assert r.status_code == 404


def test_watch_oddset_switch_off_empties_oddset_items(client, monkeypatch):
    _oddset_board(client, monkeypatch)
    assert client.post("/api/watch/oddset/switch", json={"off": True}).json()["oddset"]["off"] is True
    assert [i for i in client.get("/api/watch/plan").json()["items"] if i["kind"] in ("competitions", "league", "match")] == []


def test_watch_failed_match_load_keeps_its_slot(client, monkeypatch):
    _oddset_board(client, monkeypatch)
    app_mod.history.save_oddset_events([{"match_key": "fd:2", "event_id": "1", "url": "u", "league": "x"}], "t")
    assert client.post("/api/watch/failed", json={"kind": "match", "match_key": "fd:2", "slot": "morning",
                                                   "error": "Timeout"}).json()["ok"]
    assert app_mod.history.oddset_slots_done("2026-12-19") == {("fd:2", "morning")}


def _hull_page():
    return (DATA / "danskespil_oddset_match_hull_tottenham.txt").read_text()


def test_watch_oddset_match_stores_prices_as_watcher_and_alerts(client, monkeypatch):
    from tests.test_oddset_watch import _row, local
    monkeypatch.setattr(app_mod, "_now", lambda: local("2026-12-20 14:30"))  # the 3 h read
    app_mod.history.save_board([_row("fd:2", "A", "B", local("2026-12-20 17:30"))], "t")
    app_mod.history.save_oddset_events([{"match_key": "fd:2", "event_id": "1", "url": "u", "league": "x"}], "t")
    app_mod.history.save_sharp("fd:2", "2026-12-20T13:10:00+00:00", {"1": {"odds": 3.3, "book": "pinnacle"},
                                                                     "X": {"odds": 3.6, "book": "pinnacle"},
                                                                     "2": {"odds": 2.3, "book": "pinnacle"}})
    r = client.post("/api/watch/oddset/match", json={"match_key": "fd:2", "slot": "3h", "text": _hull_page(),
                                                      "title": "A - B | England Premier League Odds | Spil på kampen her"}).json()
    assert r["ok"] is True and r["markets"] == 15 and "value:fd:2:1" in r["alerts"]
    with app_mod.history._conn() as c:
        rows = c.execute("SELECT DISTINCT source FROM odds_entries").fetchall()
    assert [x["source"] for x in rows] == ["watcher"]
    a = [x for x in app_mod.history.alerts() if x["key"] == "value:fd:2:1"][0]
    assert a["body"].startswith("A – B: A to win at 4.00, about +") and a["match_key"] == "fd:2"
    assert "(Pinnacle 14:10, 20 min old)" in a["body"]


def test_watch_oddset_match_unpriceable_team_still_stores(client, monkeypatch):
    from tests.test_oddset_watch import _row, local
    monkeypatch.setattr(app_mod, "_now", lambda: local("2026-12-19 09:30"))
    app_mod.history.save_board([_row("fd:2", "Hull", "Tottenham", local("2026-12-20 17:30"))], "t")
    app_mod.history.save_oddset_events([{"match_key": "fd:2", "event_id": "1", "url": "u", "league": "x"}], "t")
    r = client.post("/api/watch/oddset/match", json={"match_key": "fd:2", "slot": "morning", "text": _hull_page(),
                                                      "title": "Hull - Tottenham | England Premier League Odds"}).json()
    assert r["ok"] is True and r["alerts"] == []
    with app_mod.history._conn() as c:
        assert c.execute("SELECT COUNT(*) AS n FROM odds_entries WHERE source = 'watcher'").fetchone()["n"] == 15


def test_stats_value_alerts(client):
    assert client.get("/api/stats/value-alerts").json() == {"alerts": 0, "checked": 0, "still_value": 0,
                                                             "median_age_hours": None, "rows": []}


def test_board_rows_carry_oddset_read_at(client):
    app_mod.history.save_board([_row()], pd.Timestamp.now(tz="UTC").isoformat())
    assert "oddset_read_at" not in client.get("/api/fixtures").json()["fixtures"][0]
    app_mod.history.save_oddset_events([{"match_key": "fd:1", "event_id": "1", "url": "u", "league": "x"}], "t")
    app_mod.history.mark_oddset_read("fd:1", "morning", "2026-12-14", "2026-12-14T08:05:00+00:00")
    assert client.get("/api/fixtures").json()["fixtures"][0]["oddset_read_at"] == "2026-12-14T08:05:00+00:00"


def test_watch_oddset_match_pricing_error_still_stores(client, monkeypatch):
    from tests.test_oddset_watch import _row, local
    monkeypatch.setattr(app_mod, "_now", lambda: local("2026-12-19 09:30"))
    app_mod.history.save_board([_row("fd:2", "A", "B", local("2026-12-20 17:30"))], "t")
    app_mod.history.save_oddset_events([{"match_key": "fd:2", "event_id": "1", "url": "u", "league": "x"}], "t")
    def broken(req, source=None):
        raise app_mod.HTTPException(502, "could not load the match data")
    monkeypatch.setattr(app_mod, "_evaluate", broken)
    r = client.post("/api/watch/oddset/match", json={"match_key": "fd:2", "slot": "morning", "text": _hull_page(),
                                                      "title": "A - B | England Premier League Odds"})
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["alerts"] == []
    with app_mod.history._conn() as c:
        assert c.execute("SELECT COUNT(*) AS n FROM odds_entries WHERE source = 'watcher'").fetchone()["n"] == 15


def test_watch_maintenance_endpoint(client):
    assert client.post("/api/watch/maintenance", json={"detail": "Oddset og Tips opdateres"}).json()["ok"] is True
    assert client.get("/api/watch/plan").json()["items"] == []
    assert client.get("/api/watch").json()["state"]["maintenance_until"]


def test_board_ignores_a_pinnacle_market_too_wide_to_be_fair(client):
    """Doncaster – Leyton Orient, 13 Nov: over/under 2.5 stored at 1.55 / 1.23
    (46% margin) made every under look like big value."""
    app_mod.history.save_board([_row()], "2026-11-03T08:00:00+00:00")
    app_mod.history.save_sharp("fd:1", "2026-11-03T09:00:00+00:00", {
        "1": {"odds": 2.42, "book": "pinnacle"}, "X": {"odds": 3.0, "book": "pinnacle"},
        "2": {"odds": 3.1, "book": "pinnacle"}, "Over 2.5": {"odds": 1.55, "book": "betfair_ex_eu"},
        "Under 2.5": {"odds": 1.23, "book": "betfair_ex_eu"}})
    body = {"dataset": "EUROPE", "home": "A", "away": "B", "match_key": "fd:1",
            "odds": {"1": 2.36, "X": 3.35, "2": 2.85, "Over 2.5": 1.74, "Under 2.5": 1.98}}
    r = client.post("/api/evaluate", json=body).json()
    assert "Under 2.5" not in r["sharp"]["odds"]
    under = {s["market"]: s for s in r["selections"]}["Under 2.5"]
    # Now priced from goals estimated from the 1X2 alone: a weaker basis, cautioned.
    assert under["basis"] == "implied" and under["caution"] in ("amber", "red")
