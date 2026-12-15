import json
from pathlib import Path

from ninety_five import oddset_watch

DATA = Path(__file__).parent / "data"


def test_league_urls_from_competitions_list():
    urls = oddset_watch.league_urls(json.loads((DATA / "danskespil_oddset_competitions.json").read_text()))
    assert urls["England"] == ("https://danskespil.dk/oddset/sports/competition/14853/fodbold/england/"
                               "england-premier-league/matches")
    assert urls["Champions League"].endswith("/23705/fodbold/europa/uefa-champions-league/matches")
    assert set(urls) == {"England", "Spain", "Italy", "Germany", "Denmark 1", "Champions League", "Europa League"}


def test_event_links_premier_league():
    links = json.loads((DATA / "danskespil_oddset_premier_league.json").read_text())
    ev = oddset_watch.event_links(links, ("england-premier-league",))
    assert len(ev) == 21 and len({e["event_id"] for e in ev}) == 21
    assert ev[0] == {"event_id": "10552396", "league": "england-premier-league", "teams": "hull-tottenham",
                     "url": "https://danskespil.dk/oddset/sports/event/10552396/fodbold/england/"
                            "england-premier-league/hull-tottenham"}
    assert all("?" not in e["url"] for e in ev)
    assert oddset_watch.event_links(links, ("spanien-la-liga",)) == [] or all(
        e["league"] == "spanien-la-liga" for e in oddset_watch.event_links(links, ("spanien-la-liga",)))


def test_tie_tries_every_split():
    board = [{"key": "fd:1", "home": "Nottingham Forest", "away": "Everton", "kickoff": "2026-12-20T15:00:00+00:00"},
             {"key": "fd:2", "home": "Hull", "away": "Tottenham", "kickoff": "2026-12-20T17:30:00+00:00"}]
    assert oddset_watch.tie("nottingham-forest-everton", board)["key"] == "fd:1"
    assert oddset_watch.tie("hull-tottenham", board)["key"] == "fd:2"
    assert oddset_watch.tie("chelsea-aston-villa", board) is None


# ------------------------------------------------------------ reading list
import pandas as pd
import pytest

from ninety_five import tips_watch
from ninety_five.history import HistoryStore

TZ = tips_watch.TZ
PL = "https://danskespil.dk/oddset/sports/competition/14853/fodbold/england/england-premier-league/matches"
HULL = "https://danskespil.dk/oddset/sports/event/10552396/fodbold/england/england-premier-league/hull-tottenham"


def local(s: str) -> pd.Timestamp:
    return pd.Timestamp(s, tz=TZ).tz_convert("UTC")


def _row(key, home, away, kickoff, competition="England"):
    return {"key": key, "dataset": "EUROPE", "match_id": 1, "kickoff": kickoff.isoformat(), "competition": competition,
            "detail": "", "stage": "", "home": home, "away": away, "neutral": False, "rated": True,
            "xg": [1.2, 1.0], "data_matches": [100, 100], "leagues": ["", ""], "model_as_of": "2026-12-01",
            "probabilities": {"1": 0.4, "X": 0.3, "2": 0.3}, "form": {"home": [], "away": []}}


@pytest.fixture
def h(tmp_path):
    return HistoryStore(tmp_path / "h.db")


def _links(name):
    return json.loads((DATA / name).read_text())


def _tied(h, now, kickoff="2026-12-20 17:30"):
    """Hull–Tottenham on the board, its league page read and tied."""
    h.save_board([_row("fd:2", "Hull", "Tottenham", local(kickoff))], "t")
    oddset_watch.take_competitions(h, [{"href": x, "text": ""} for x in _links("danskespil_oddset_competitions.json")], now)
    oddset_watch.take_league(h, "England", _links("danskespil_oddset_premier_league.json"), now)


def _match_items(plan):
    return [i for i in plan if i["kind"] == "match"]


def test_competitions_then_league_then_matches(h):
    now = local("2026-12-19 07:30")
    h.save_board([_row("fd:2", "Hull", "Tottenham", local("2026-12-20 17:30"))], "t")
    h.save_sharp("fd:2", local("2026-12-19 07:10").isoformat(), {"1": {"odds": 4.0, "book": "pinnacle"}})
    assert oddset_watch.reading_list(h, now) == [{"kind": "competitions", "url": oddset_watch.COMPETITIONS_URL}]
    oddset_watch.take_competitions(h, [{"href": x, "text": ""} for x in _links("danskespil_oddset_competitions.json")], now)
    assert oddset_watch.reading_list(h, now) == [{"kind": "league", "competition": "England", "url": PL}]
    r = oddset_watch.take_league(h, "England", _links("danskespil_oddset_premier_league.json"), now)
    assert r["tied"] == 1
    assert oddset_watch.reading_list(h, now) == [{"kind": "match", "match_key": "fd:2", "slot": "morning", "url": HULL}]


def test_league_pages_every_six_hours_only_in_hours(h):
    now = local("2026-12-19 07:30")
    _tied(h, now)
    later = [i["kind"] for i in oddset_watch.reading_list(h, local("2026-12-19 13:00"))]
    assert "league" not in later and "competitions" not in later
    assert "league" in [i["kind"] for i in oddset_watch.reading_list(h, local("2026-12-19 13:31"))]
    assert "league" not in [i["kind"] for i in oddset_watch.reading_list(h, local("2026-12-19 23:10"))]


def test_morning_waits_for_todays_pinnacle_until_nine(h):
    now = local("2026-12-19 07:30")
    _tied(h, now)
    h.save_sharp("fd:2", local("2026-12-18 07:10").isoformat(), {"1": {"odds": 4.0, "book": "pinnacle"}})
    assert _match_items(oddset_watch.reading_list(h, local("2026-12-19 08:00"))) == []
    assert _match_items(oddset_watch.reading_list(h, local("2026-12-19 09:00")))[0]["slot"] == "morning"


def test_three_and_one_hour_slots(h):
    now = local("2026-12-20 06:40")
    _tied(h, now)
    h.mark_oddset_read("fd:2", "morning", "2026-12-20", now.isoformat())
    slot = lambda t: [i["slot"] for i in _match_items(oddset_watch.reading_list(h, local(t)))]
    assert slot("2026-12-20 14:09") == []
    assert slot("2026-12-20 14:10") == ["3h"] and slot("2026-12-20 14:50") == ["3h"]
    assert slot("2026-12-20 15:30") == []
    assert slot("2026-12-20 16:10") == ["1h"] and slot("2026-12-20 16:51") == []
    oddset_watch.take_match(h, "fd:2", "1h", "", "", local("2026-12-20 16:15"), lambda m, o: [])
    assert slot("2026-12-20 16:20") == []


def test_no_read_after_kickoff(h):
    now = local("2026-12-20 07:30")
    _tied(h, now, kickoff="2026-12-20 17:30")
    assert _match_items(oddset_watch.reading_list(h, local("2026-12-20 17:31"))) == []


def test_at_most_six_matches_per_round_soonest_first(h):
    now = local("2026-12-19 09:30")
    rows = [_row(f"fd:{i}", "Hull", "Tottenham", local("2026-12-20 12:00") + pd.Timedelta(hours=i)) for i in range(10)]
    h.save_board(rows, "t")
    h.save_oddset_events([{"match_key": f"fd:{i}", "event_id": str(i), "url": f"{HULL}/{i}", "league": "x"}
                          for i in range(10)], "t")
    items = _match_items(oddset_watch.reading_list(h, now))
    assert [i["match_key"] for i in items] == [f"fd:{i}" for i in range(6)]


def test_match_page_of_other_teams_stores_nothing(h):
    now = local("2026-12-19 09:30")
    _tied(h, now)
    text = (DATA / "danskespil_oddset_match_hull_tottenham.txt").read_text()
    priced = []
    r = oddset_watch.take_match(h, "fd:2", "morning", text, "Chelsea - Aston Villa | England Premier League Odds", now,
                                lambda m, o: priced.append(o) or [])
    assert r["ok"] is False and priced == []
    r = oddset_watch.take_match(h, "fd:2", "morning", text,
                                (DATA / "danskespil_oddset_match_hull_tottenham.title").read_text(), now,
                                lambda m, o: priced.append(o) or [])
    assert r["ok"] is True and len(priced[0]) == 15


def test_resume_keeps_oddset_off(h):
    now = local("2026-12-19 07:30")
    oddset_watch.set_off(h, True)
    tips_watch.pause(h, "x")
    tips_watch.resume(h)
    assert tips_watch.state(h)["oddset_off"] is True
    assert oddset_watch.reading_list(h, now) == []


def test_conference_league_never_read(h):
    now = local("2026-12-19 07:30")
    h.save_board([_row("fd:9", "A", "B", local("2026-12-20 17:30"), competition="Conference League")], "t")
    oddset_watch.take_competitions(h, [{"href": x, "text": ""} for x in _links("danskespil_oddset_competitions.json")], now)
    assert oddset_watch.reading_list(h, now) == []


def test_one_odd_match_does_not_pause_the_rest(h):
    now = local("2026-12-19 09:30")
    _tied(h, now)
    for i in range(3):
        oddset_watch.take_match(h, "fd:2", "morning", "", "", now + pd.Timedelta(minutes=i), lambda m, o: [])
    st = tips_watch.state(h)
    assert st["match_fails"]["fd:2"] == 3 and "match" not in st["kind_paused"]
    assert _match_items(oddset_watch.reading_list(h, local("2026-12-20 14:20"))) == []


# ------------------------------------------------------------ judging
def _sel(market="1", odds=4.4, ev=0.05, basis="sharp", rec=True, p=0.2386):
    return {"market": market, "odds": odds, "ev": ev, "basis": basis, "recommended": rec, "p_sharp": p}


def _match(h):
    h.save_board([_row("fd:2", "Hull", "Tottenham", local("2026-12-20 17:30"))], "t")
    h.save_sharp("fd:2", "2026-12-19T06:10:00+00:00", {"1": {"odds": 4.0, "book": "pinnacle"},
                                                       "X": {"odds": 3.6, "book": "pinnacle"},
                                                       "2": {"odds": 1.95, "book": "pinnacle"}})
    return {**h.match("fd:2"), "neutral": False}


def test_judge_alerts_once_and_again_after_three_points(h):
    m, now = _match(h), local("2026-12-19 09:30")
    first = oddset_watch.judge(h, m, [_sel(ev=0.04)], now)
    assert [a["key"] for a in first] == ["value:fd:2:1"]
    assert oddset_watch.judge(h, m, [_sel(ev=0.04)], now) == []
    assert oddset_watch.judge(h, m, [_sel(ev=0.06)], now) == []
    assert [a["key"] for a in oddset_watch.judge(h, m, [_sel(ev=0.07)], now)] == ["value:fd:2:1:2"]
    row = h.last_value("fd:2", "1")
    assert row["ev"] == 0.07 and row["sharp_at"] == "2026-12-19T06:10:00+00:00" and row["p"] == 0.2386
    assert len(h.undelivered_alerts()) == 2


def test_judge_ignores_blend_model_and_unrecommended(h):
    m, now = _match(h), local("2026-12-19 09:30")
    sels = [_sel(basis="blend"), _sel(market="X", basis="model"), _sel(market="2", rec=False, ev=0.01)]
    assert oddset_watch.judge(h, m, sels, now) == []
    assert h.values("2026-12-01") == []


def test_judge_makes_no_odds_api_call(h, monkeypatch):
    from ninety_five import sharp_odds
    for name in ("update", "fetch_sport"):
        if hasattr(sharp_odds, name):
            monkeypatch.setattr(sharp_odds, name, lambda *a, **k: 1 / 0)
    m = _match(h)
    assert len(oddset_watch.judge(h, m, [_sel()], local("2026-12-19 09:30"))) == 1


def test_tally_counts_still_value_and_not(h):
    m, now = _match(h), local("2026-12-19 09:30")
    oddset_watch.judge(h, m, [_sel(market="1", odds=4.4, ev=0.05), _sel(market="2", odds=2.2, ev=0.06, p=0.48)], now)
    # the next Pinnacle fetch: 4.4 on the home win is still value, 2.2 on the away win no longer is
    h.save_sharp("fd:2", "2026-12-20T06:10:00+00:00", {"1": {"odds": 4.0, "book": "pinnacle"},
                                                       "X": {"odds": 3.6, "book": "pinnacle"},
                                                       "2": {"odds": 2.3, "book": "pinnacle"}})
    t = oddset_watch.tally(h, "2026-12-01T00:00:00+00:00")
    assert (t["alerts"], t["checked"]) == (2, 2)
    by = {r["market"]: r["still_value"] for r in t["rows"]}
    assert by == {"1": True, "2": False}
    assert t["still_value"] == 1 and t["median_age_hours"] == pytest.approx(2.33, abs=0.01)


def test_tally_without_a_later_fetch_is_unchecked(h):
    m = _match(h)
    oddset_watch.judge(h, m, [_sel()], local("2026-12-19 09:30"))
    t = oddset_watch.tally(h, "2026-12-01T00:00:00+00:00")
    assert (t["alerts"], t["checked"], t["still_value"]) == (1, 0, 0) and t["rows"][0]["still_value"] is None


# ------------------------------------------------------------ review fixes
def test_no_match_item_in_the_last_quarter_hour(h):
    now = local("2026-12-20 07:30")
    _tied(h, now, kickoff="2026-12-20 17:30")
    assert _match_items(oddset_watch.reading_list(h, local("2026-12-20 17:16"))) == []   # morning not read, too late now


def test_a_match_page_read_after_kickoff_stores_and_judges_nothing(h):
    now = local("2026-12-20 07:30")
    _tied(h, now, kickoff="2026-12-20 17:30")
    text = (DATA / "danskespil_oddset_match_hull_tottenham.txt").read_text()
    title = (DATA / "danskespil_oddset_match_hull_tottenham.title").read_text()
    priced = []
    r = oddset_watch.take_match(h, "fd:2", "1h", text, title, local("2026-12-20 17:31"), lambda m, o: priced.append(o) or [])
    assert r["ok"] is False and r.get("late") is True and priced == []
    st = tips_watch.state(h)
    assert st["match_fails"].get("fd:2", 0) == 0 and st["fails"]["match"] == 0


def test_a_page_without_odds_yet_is_retried_once_then_counted(h):
    now = local("2026-12-19 09:30")
    _tied(h, now)
    title = (DATA / "danskespil_oddset_match_hull_tottenham.title").read_text()
    r = oddset_watch.take_match(h, "fd:2", "morning", "Fodbold\nHull Tottenham", title, now, lambda m, o: [])
    assert r["ok"] is False and r.get("retry") is True
    assert tips_watch.state(h)["match_fails"].get("fd:2", 0) == 0
    assert _match_items(oddset_watch.reading_list(h, now + pd.Timedelta(minutes=1)))[0]["slot"] == "morning"
    oddset_watch.take_match(h, "fd:2", "morning", "Fodbold\nHull Tottenham", title, now + pd.Timedelta(minutes=1), lambda m, o: [])
    assert tips_watch.state(h)["match_fails"]["fd:2"] == 1
    assert _match_items(oddset_watch.reading_list(h, now + pd.Timedelta(minutes=2))) == []


def test_oddset_read_at_only_when_prices_were_stored(h):
    now = local("2026-12-19 09:30")
    _tied(h, now)
    oddset_watch.read_failed(h, "match", "fd:2", "morning", None, now)
    assert h.oddset_events()["fd:2"]["read_at"] is None
    assert ("fd:2", "morning") in h.oddset_slots_done("2026-12-19")


# ------------------------------------------------------------ confirming on a fresh Pinnacle price
def _page():
    return ((DATA / "danskespil_oddset_match_hull_tottenham.txt").read_text(),
            (DATA / "danskespil_oddset_match_hull_tottenham.title").read_text())


def test_morning_read_never_alerts_or_fetches(h):
    now = local("2026-12-20 09:00")
    _tied(h, now)
    calls = []
    r = oddset_watch.take_match(h, "fd:2", "morning", *_page(), now, lambda m, o: [_sel()],
                                lambda m, t: calls.append(1) or "fetched")
    assert r["ok"] and r["alerts"] == [] and calls == []


def test_three_hour_read_alerts_on_a_fresh_price_after_repricing(h):
    now = local("2026-12-20 14:30")
    _tied(h, now)
    priced = []

    def price(m, o):
        priced.append(1)
        return [_sel(ev=0.05)]
    r = oddset_watch.take_match(h, "fd:2", "3h", *_page(), now, price, lambda m, t: "fetched")
    assert r["alerts"] == ["value:fd:2:1"] and len(priced) == 2


def test_fresh_stored_price_alerts_without_repricing(h):
    now = local("2026-12-20 14:30")
    _tied(h, now)
    priced = []
    r = oddset_watch.take_match(h, "fd:2", "3h", *_page(), now, lambda m, o: priced.append(1) or [_sel()],
                                lambda m, t: "fresh")
    assert r["alerts"] == ["value:fd:2:1"] and len(priced) == 1


@pytest.mark.parametrize("outcome", ["no_credits", "failed"])
def test_no_fresh_price_no_alert_and_counted(h, outcome):
    now = local("2026-12-20 14:30")
    _tied(h, now)
    r = oddset_watch.take_match(h, "fd:2", "3h", *_page(), now, lambda m, o: [_sel()], lambda m, t: outcome)
    assert r["alerts"] == [] and h.values("2026-12-01") == []
    assert oddset_watch.view(h, now)["unconfirmed_today"] == 1
    assert oddset_watch.view(h, now + pd.Timedelta(days=1))["unconfirmed_today"] == 0


def test_no_refresh_given_means_no_alert(h):
    now = local("2026-12-20 16:30")
    _tied(h, now)
    r = oddset_watch.take_match(h, "fd:2", "1h", *_page(), now, lambda m, o: [_sel()])
    assert r["alerts"] == []


def test_no_candidate_no_fetch(h):
    now = local("2026-12-20 16:30")
    _tied(h, now)
    calls = []
    for sels in (None, [_sel(rec=False)], [_sel(basis="model")]):
        oddset_watch.take_match(h, "fd:2", "1h", *_page(), now, lambda m, o: sels,
                                lambda m, t: calls.append(1) or "fetched")
    assert calls == []


def test_one_hour_read_does_not_refetch_for_a_market_that_already_alerted(h):
    _tied(h, local("2026-12-20 14:30"))
    oddset_watch.take_match(h, "fd:2", "3h", *_page(), local("2026-12-20 14:30"), lambda m, o: [_sel(ev=0.05)],
                            lambda m, t: "fresh")
    calls = []
    refresh = lambda m, t: calls.append(1) or "fetched"
    r = oddset_watch.take_match(h, "fd:2", "1h", *_page(), local("2026-12-20 16:30"), lambda m, o: [_sel(ev=0.05)], refresh)
    assert calls == [] and r["alerts"] == [] and oddset_watch.view(h, local("2026-12-20 16:30"))["unconfirmed_today"] == 0
    # Within CONFIRM_MARGIN of a re-alert, a fresh Pinnacle price may still lift it over RAISE_STEP: fetched.
    oddset_watch.take_match(h, "fd:2", "1h", *_page(), local("2026-12-20 16:31"), lambda m, o: [_sel(ev=0.065)], refresh)
    assert calls == [1]
