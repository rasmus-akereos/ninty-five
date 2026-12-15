"""The watcher's app side: Danske Spil's coupon list, what to read next, and what readings mean."""

import json
from pathlib import Path

import pandas as pd
import pytest

from ninety_five import tips_watch

DATA = Path(__file__).parent / "data"
NOW = pd.Timestamp("2026-12-14 06:00", tz="UTC")  # Monday 07:00 in Copenhagen


def _list() -> list[dict]:
    return json.loads((DATA / "danskespil_tips_list.json").read_text())


def test_cards_from_the_saved_list():
    cards = [tips_watch.parse_card(c["href"], c["text"], NOW) for c in _list()]
    assert cards[0] == {"id": 1020794, "url": "https://danskespil.dk/tips/kupon/1020794/tf13/mandagstips", "game": "Tips 13",
                        "name": "Mandagstips", "pool": 150000.0, "sole_guarantee": True, "closed": False,
                        "closes": "2026-12-14T16:55:00+00:00"}
    nhl = next(c for c in cards if c["name"] == "NHL")
    assert nhl["closed"] and nhl["closes"] is None and nhl["pool"] == 7500.0 and not nhl["sole_guarantee"]
    assert next(c for c in cards if c["name"] == "NBA + Argentina")["game"] == "Tips 4"
    assert next(c for c in cards if c["name"] == "Julekalender")["closes"] == "2026-12-14T17:25:00+00:00"


@pytest.mark.parametrize("text, want", [
    ("I dag 17:55", "2026-12-14T16:55:00+00:00"),
    ("i dag 07:30", "2026-12-14T06:30:00+00:00"),
    ("I morgen 12:55", "2026-12-15T11:55:00+00:00"),
    ("tir. 18:25", "2026-12-15T17:25:00+00:00"),
    ("man 18:25", "2026-12-14T17:25:00+00:00"),
    ("ons 16. dec. 18:25", "2026-12-16T17:25:00+00:00"),
    ("2. jan 14:55", "2027-01-02T13:55:00+00:00"),
    ("Spilstop om 2t 28m, 09:25", "2026-12-14T08:25:00+00:00"),
    ("Spilstop om 2t 28m, 00:25", "2026-12-14T23:25:00+00:00"),
    ("Lukket", None), ("snart", None), ("", None), ("I dag 25:99", None)])
def test_closing_times(text, want):
    got = tips_watch.parse_closes(text, NOW)
    assert (got.isoformat() if got is not None else None) == want


def test_not_a_coupon_card():
    assert tips_watch.parse_card("/tips/alt-om-tips", "Alt om Tips\nTips 4", NOW) is None
    assert tips_watch.parse_card("/tips/kupon/1/tf04/x", "7.500 kr.\nLukket", NOW) is None
    assert tips_watch.parse_card(None, "Tips 4", NOW) is None


def test_card_with_an_unknown_time_is_kept():
    c = tips_watch.parse_card("https://danskespil.dk/tips/kupon/7/tf04/x", "7.500 kr.\nsnart\nX\nTips 4", NOW)
    assert c["id"] == 7 and c["closes"] is None and not c["closed"] and c["name"] == "X"


# ------------------------------------------------------------------ storage
import sqlite3  # noqa: E402

from ninety_five.history import HistoryStore  # noqa: E402

CARD = {"id": 1, "url": "u1", "game": "Tips 4", "name": "NHL", "pool": 7500.0, "sole_guarantee": False, "closed": False,
        "closes": "2026-12-14T16:55:00+00:00"}


def test_open_cards_upsert_and_report_new(tmp_path):
    h = HistoryStore(tmp_path / "h.db")
    assert h.save_open_cards([CARD], "2026-12-14T06:00:00+00:00") == [1]
    h.save_open_reading(1, {"matches": []}, "2026-12-14T06:05:00+00:00")
    assert h.save_open_cards([{**CARD, "closed": True}, {**CARD, "id": 2, "closes": None}], "2026-12-14T06:30:00+00:00") == [2]
    row = h.open_coupon(1)
    assert row["closed"] is True and row["sole_guarantee"] is False
    assert row["first_seen"] == "2026-12-14T06:00:00+00:00" and row["last_seen"] == "2026-12-14T06:30:00+00:00"
    assert row["reading"] == {"matches": []} and row["read_at"] == "2026-12-14T06:05:00+00:00"
    assert [r["id"] for r in h.open_coupons("2026-12-14T00:00:00+00:00")] == [1, 2]
    assert [r["id"] for r in h.open_coupons("2026-12-15T00:00:00+00:00")] == [2]
    assert h.open_coupon(99) is None


def test_open_reading_can_be_cleared(tmp_path):
    h = HistoryStore(tmp_path / "h.db")
    h.save_open_cards([CARD], "2026-12-14T06:00:00+00:00")
    h.save_open_reading(1, None, "2026-12-14T06:05:00+00:00")
    assert h.open_coupon(1)["reading"] is None and h.open_coupon(1)["read_at"] == "2026-12-14T06:05:00+00:00"


def test_watcher_state_round_trip(tmp_path):
    h = HistoryStore(tmp_path / "h.db")
    assert h.watcher_state() == {}
    h.set_watcher_state({"paused": True, "reason": "bot check"})
    assert HistoryStore(h.path).watcher_state()["reason"] == "bot check"


def test_alert_keeps_open_id(tmp_path):
    h = HistoryStore(tmp_path / "h.db")
    h.add_alert({"key": "worth:1", "kind": "worth_playing", "title": "t", "body": "b", "coupon_id": None, "open_id": 1}, 3,
                "2026-12-14T06:00:00+00:00")
    assert h.alerts()[0]["open_id"] == 1


def test_old_alerts_table_gets_open_id(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:
        c.execute("""CREATE TABLE alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
                     title TEXT NOT NULL, body TEXT NOT NULL, coupon_id INTEGER, priority INTEGER NOT NULL,
                     created_at TEXT NOT NULL, delivered_at TEXT, failed INTEGER NOT NULL DEFAULT 0, last_error TEXT)""")
    h = HistoryStore(path)
    h.add_alert({"key": "k", "kind": "test", "title": "t", "body": "b", "open_id": 5}, 3, "2026-12-14T06:00:00+00:00")
    assert h.alerts()[0]["open_id"] == 5


# -------------------------------------------------------------------- rules
from ninety_five import alerts, tips  # noqa: E402

UTC = lambda s: pd.Timestamp(s, tz="UTC")  # noqa: E731
CROWD = (DATA / "danskespil_tips_coupon_crowd.txt").read_text()
PLAIN = (DATA / "danskespil_tips_coupon_plain.txt").read_text()
TITLE = "Spil Tips 13 eller Tips 12 -APP_POOLS_SEO_PAGE_TITLE_POOL"
NEW_CARD = {"href": "/tips/kupon/1020800/tf06/aftentips", "text": "7.500 kr.\nI dag 18:30\nAftentips\nTips 6"}


@pytest.fixture
def h(tmp_path):
    return HistoryStore(tmp_path / "h.db")


def _card(i: int, closes: str, name: str = "Aftentips", game: str = "Tips 6") -> dict:
    return {"id": i, "url": f"{tips_watch.BASE}/tips/kupon/{i}/x/y", "game": game, "name": name, "pool": 7500.0,
            "sole_guarantee": False, "closed": False, "closes": closes}


def test_first_list_reading_alerts_nothing_then_new_ones_do(h):
    assert tips_watch.take_list(h, _list(), UTC("2026-12-14 06:00"))["new"] and h.alerts() == []
    assert tips_watch.take_list(h, _list() + [NEW_CARD], UTC("2026-12-14 06:30"))["new"] == [1020800]
    assert [(a["kind"], a["body"]) for a in h.alerts()] == [("new_coupons", "New coupon: Aftentips Tips 6, closing 18:30.")]
    tips_watch.take_list(h, _list() + [NEW_CARD], UTC("2026-12-14 07:00"))
    assert len(h.alerts()) == 1


def test_muted_and_closed_coupons_are_not_new(h):
    h.set_alert_settings({"muted_coupons": ["Aftentips|Tips 6"]})
    tips_watch.take_list(h, _list()[:1], UTC("2026-12-14 06:00"))
    closed = {"href": "/tips/kupon/5/tf04/x", "text": "7.500 kr.\nLukket\nNHL\nTips 4"}
    assert set(tips_watch.take_list(h, _list()[:1] + [NEW_CARD, closed], UTC("2026-12-14 06:30"))["new"]) == {1020800, 5}
    assert h.alerts() == []


def test_an_empty_list_counts_as_unreadable(h):
    assert tips_watch.take_list(h, [], UTC("2026-12-14 06:00")) == {"cards": 0, "new": []}
    assert tips_watch.state(h)["fails"]["list"] == 1
    tips_watch.take_list(h, _list(), UTC("2026-12-14 06:30"))
    assert tips_watch.state(h)["fails"]["list"] == 0 and tips_watch.state(h)["last"]["list"] == "2026-12-14T06:30:00+00:00"


def _kinds(plan: dict) -> list:
    return [(i["kind"], i.get("id")) for i in plan["items"]]


def test_reading_list_paces(h):
    h.save_open_cards([_card(1, "2026-12-14T15:00:00+00:00"), _card(2, "2026-12-14T21:00:00+00:00"),
                       {**_card(3, None), "closed": True}], "2026-12-14T05:00:00+00:00")
    assert _kinds(tips_watch.reading_list(h, UTC("2026-12-14 05:59"))) == [("coupon", 1), ("coupon", 2)]  # 06:59 here
    h.save_open_reading(1, None, "2026-12-14T12:30:00+00:00")
    h.save_open_reading(2, None, "2026-12-14T12:30:00+00:00")
    st = tips_watch.state(h)
    st["last"] = {"list": "2026-12-14T12:30:00+00:00", "results": "2026-12-14T12:30:00+00:00"}
    h.set_watcher_state(st)
    assert _kinds(tips_watch.reading_list(h, UTC("2026-12-14 12:40"))) == []
    # 1 closes in 2 h 15 m: read again after 15 min; 2 closes in 8 h 15 m: after 60 min; the list after 30.
    assert _kinds(tips_watch.reading_list(h, UTC("2026-12-14 12:45"))) == [("coupon", 1)]
    assert _kinds(tips_watch.reading_list(h, UTC("2026-12-14 13:00"))) == [("list", None), ("coupon", 1)]
    assert _kinds(tips_watch.reading_list(h, UTC("2026-12-14 13:30"))) == [("list", None), ("coupon", 1), ("coupon", 2)]
    # no list after 23:30 Danish time, no coupon page after it closed
    assert ("list", None) not in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 22:40")))
    assert ("coupon", 1) not in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 15:01")))
    tips_watch.pause(h, "by hand")
    assert tips_watch.reading_list(h, UTC("2026-12-14 13:30")) == {"paused": True, "pause_seconds": 5, "items": []}
    tips_watch.resume(h)
    st = tips_watch.state(h)
    st["kind_paused"] = {"coupon": "can't be read"}
    h.set_watcher_state(st)
    assert _kinds(tips_watch.reading_list(h, UTC("2026-12-14 13:30"))) == [("list", None)]


def test_results_at_their_times_each_day(h):
    st = tips_watch.state(h)
    st["last"] = {"list": "2026-12-14T06:20:00+00:00", "results": "2026-12-13T15:10:00+00:00"}
    h.set_watcher_state(st)
    assert ("results", None) not in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 06:25")))  # 07:25 here
    assert ("results", None) in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 06:31")))
    st["last"]["results"] = "2026-12-14T06:31:00+00:00"
    h.set_watcher_state(st)
    assert ("results", None) not in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 14:59")))
    assert ("results", None) in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 15:00")))  # 16:00 here


def test_results_due_after_a_played_coupon_closes(h):
    h.save_open_cards([_card(1, "2026-12-14T12:00:00+00:00")], "2026-12-14T07:00:00+00:00")
    played = h.log_tips({"game": "Tips 6", "name": "Aftentips", "matches": [{}], "coupon": ["1"], "rows": 1, "cost": 5,
                         "chance": 0.1, "ev": 4}, "2026-12-14T10:00:00+00:00")
    st = tips_watch.state(h)
    st["last"] = {"list": "2026-12-14T13:50:00+00:00", "results": "2026-12-14T13:30:00+00:00"}
    h.set_watcher_state(st)
    assert ("results", None) not in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 13:55")))  # under 2 h after closing
    assert ("results", None) in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 14:05")))
    st["last"]["results"] = "2026-12-14T13:50:00+00:00"
    h.set_watcher_state(st)
    assert ("results", None) not in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 14:05")))
    st["last"]["results"] = "2026-12-14T23:00:00+00:00"
    h.set_watcher_state(st)
    assert ("results", None) not in _kinds(tips_watch.reading_list(h, UTC("2026-12-15 00:30")))  # over 12 h after
    h.settle_tips(played["id"], ["1"], 0, "2026-12-14T14:10:00+00:00")
    st["last"]["results"] = "2026-12-14T13:30:00+00:00"
    h.set_watcher_state(st)
    assert ("results", None) not in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 14:05")))


def test_a_readable_coupon_is_stored(h):
    h.save_open_cards([_card(1020794, "2026-12-14T16:55:00+00:00", "Mandagstips", "Tips 13")], "2026-12-14T06:00:00+00:00")
    r = tips_watch.take_coupon(h, 1020794, CROWD, TITLE, UTC("2026-12-14 06:05"))
    assert r == {"read": True, "judged": None}  # more than 3 hours before closing: not judged
    assert len(h.open_coupon(1020794)["reading"]["matches"]) == 13


def test_coupon_without_crowd_is_unreadable_and_the_third_in_a_row_pauses(h):
    h.save_open_cards([_card(i, "2026-12-14T16:55:00+00:00") for i in (1, 2, 3)], "2026-12-14T06:00:00+00:00")
    for i, t in ((1, "06:00"), (2, "06:15"), (3, "06:30")):
        assert tips_watch.take_coupon(h, i, PLAIN, TITLE, UTC(f"2026-12-14 {t}"))["read"] is False
    st = tips_watch.state(h)
    assert "coupon" in st["kind_paused"] and [a["kind"] for a in h.alerts()] == ["trouble"]
    assert h.alerts()[0]["body"] == "Coupon pages can't be read any more; the others go on."


def test_one_coupon_that_never_reads_is_skipped_without_pausing_the_others(h):
    h.save_open_cards([_card(1, "2026-12-14T16:55:00+00:00"), _card(2, "2026-12-14T17:55:00+00:00")], "2026-12-14T06:00:00+00:00")
    for t in ("06:00", "07:00", "08:00"):
        tips_watch.take_coupon(h, 1, PLAIN, TITLE, UTC(f"2026-12-14 {t}"))
        tips_watch.take_coupon(h, 2, CROWD, TITLE, UTC(f"2026-12-14 {t}"))
    assert tips_watch.state(h)["kind_paused"] == {} and h.alerts() == []
    assert ("coupon", 1) not in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 10:00")))


@pytest.fixture
def worth(h, monkeypatch):
    seen = []

    def analyse(matches, cfg, mine=None, budget=None):
        seen.append((cfg, budget))
        return {"suggestion": {"profit": worth.profit, "cost": 15.0}}

    worth.profit, worth.seen = 6.0, seen
    monkeypatch.setattr(tips, "analyse", analyse)
    h.save_open_cards([_card(1, "2026-12-14T17:30:00+00:00")], "2026-12-14T06:00:00+00:00")  # 18:30 here
    return worth


def test_worth_playing_only_in_the_last_hours_and_once(h, worth):
    take = lambda t: tips_watch.take_coupon(h, 1, CROWD, TITLE, UTC(t))  # noqa: E731
    assert take("2026-12-14 11:00")["judged"] is None and h.alerts() == []
    assert take("2026-12-14 15:00")["judged"] == {"profit": 6.0, "cost": 15.0, "worth": True}
    take("2026-12-14 15:15")
    assert [(a["kind"], a["open_id"]) for a in h.alerts()] == [("worth_playing", 1)]
    assert worth.seen[0][1] == 20.0  # the default budget
    assert take("2026-12-14 17:31")["judged"] is None


def test_worth_playing_needs_the_minimum(h, worth):
    worth.profit = 1.0  # under 10% of 15 kr.
    assert tips_watch.take_coupon(h, 1, CROWD, TITLE, UTC("2026-12-14 15:00"))["judged"]["worth"] is False
    assert h.alerts() == []


def test_a_closed_coupon_is_never_judged(h, worth):
    h.save_open_cards([{**_card(1, "2026-12-14T17:30:00+00:00"), "closed": True}], "2026-12-14T15:00:00+00:00")
    assert tips_watch.take_coupon(h, 1, CROWD, TITLE, UTC("2026-12-14 15:05"))["judged"] is None


def test_settings_for_follows_the_tips_tab():
    assert tips_watch.settings_for({"pool": 7500, "stake": None}, {"rows_sold": 1800, "pool_guarantee": 7500, "sole_guarantee": None}) == \
        {"rows_sold": 1800, "pool": 7500, "guarantee": None, "stake": 5}
    assert tips_watch.settings_for({"pool": 15000, "stake": 2}, {"rows_sold": None, "pool_guarantee": None, "sole_guarantee": 15000}) == \
        {"rows_sold": None, "pool": None, "guarantee": 15000, "stake": 2}
    assert tips_watch.settings_for({"pool": 150000, "stake": None, "sole_guarantee": True}, None) == \
        {"rows_sold": None, "pool": None, "guarantee": 150000, "stake": 5}
    assert tips_watch.settings_for({"pool": 7500, "stake": None}, None) == {"rows_sold": None, "pool": 7500, "guarantee": None, "stake": 5}


def test_blocked_pauses_everything(h):
    tips_watch.blocked(h, "bot check", UTC("2026-12-14 11:00"))
    st = tips_watch.state(h)
    assert st["paused"] and st["reason"] == "bot check" and len(h.alerts()) == 1
    assert tips_watch.reading_list(h, UTC("2026-12-14 11:30"))["items"] == []


def test_silence_alerts_once_per_silence_and_not_at_night_or_when_paused(h):
    tips_watch.check_silence(h, UTC("2026-12-14 12:00"))  # never seen: the watcher isn't installed
    tips_watch.heartbeat(h, UTC("2026-12-14 12:00"))
    tips_watch.check_silence(h, UTC("2026-12-14 12:15"))
    assert h.alerts() == []
    tips_watch.check_silence(h, UTC("2026-12-14 12:25"))
    tips_watch.check_silence(h, UTC("2026-12-14 12:35"))
    assert [a["body"] for a in h.alerts()] == ["The watcher has been silent since 13:00."]
    tips_watch.heartbeat(h, UTC("2026-12-14 22:40"))  # 23:40 here
    tips_watch.check_silence(h, UTC("2026-12-15 01:00"))
    assert len(h.alerts()) == 1
    tips_watch.heartbeat(h, UTC("2026-12-15 08:00"))
    tips_watch.pause(h, "by hand")
    tips_watch.check_silence(h, UTC("2026-12-15 09:00"))
    assert len(h.alerts()) == 1


def test_the_alerts_timer_checks_for_silence(h, monkeypatch):
    import threading
    import time

    monkeypatch.setenv("NINETY_FIVE_SCHEDULER", "1")
    tips_watch.heartbeat(h, pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=1))
    monkeypatch.setattr(tips_watch, "_in_list_hours", lambda now: True)
    stop = threading.Event()
    t = alerts.start(h, wake=0.05, stop=stop)
    for _ in range(40):
        if h.alerts():
            break
        time.sleep(0.05)
    stop.set()
    t.join(1)
    assert [a["kind"] for a in h.alerts()] == ["trouble"]


# ------------------------------------------------------- review fix pass
def test_a_failed_read_keeps_its_pace_and_counts(h):
    h.save_open_cards([_card(1, "2026-12-14T21:00:00+00:00")], "2026-12-14T07:00:00+00:00")
    tips_watch.read_failed(h, "coupon", 1, UTC("2026-12-14 07:05"))
    tips_watch.read_failed(h, "list", None, UTC("2026-12-14 07:05"))
    assert [k for k in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 07:06"))) if k[0] != "results"] == []
    assert tips_watch.state(h)["fails"]["list"] == 1


def test_pages_that_keep_failing_to_load_stop_the_watcher(h):
    for t in ("07:00", "07:01", "07:02"):
        tips_watch.read_failed(h, "list", None, UTC(f"2026-12-14 {t}"))
    st = tips_watch.state(h)
    assert st["paused"] and "load" in st["reason"]
    assert [a["kind"] for a in h.alerts()] == ["trouble"]


def test_a_good_reading_resets_the_load_failures(h):
    tips_watch.read_failed(h, "list", None, UTC("2026-12-14 07:00"))
    tips_watch.read_failed(h, "list", None, UTC("2026-12-14 07:01"))
    tips_watch.take_list(h, _list(), UTC("2026-12-14 07:02"))
    tips_watch.read_failed(h, "list", None, UTC("2026-12-14 07:03"))
    assert not tips_watch.state(h)["paused"]


def test_a_coupon_without_a_time_that_left_the_list_is_dropped(h):
    h.save_open_cards([_card(1, None)], "2026-12-13T07:00:00+00:00")
    coupons = lambda t: [k for k in _kinds(tips_watch.reading_list(h, UTC(t))) if k[0] == "coupon"]  # noqa: E731
    assert coupons("2026-12-14 06:59") == [("coupon", 1)]
    assert coupons("2026-12-14 07:01") == []


def test_two_broken_coupons_dont_pause_the_others(h):
    h.save_open_cards([_card(i, "2026-12-14T16:55:00+00:00") for i in (1, 2, 3)], "2026-12-14T06:00:00+00:00")
    for i, t in ((1, "06:00"), (2, "06:01"), (1, "06:15"), (2, "06:16")):
        tips_watch.take_coupon(h, i, PLAIN, TITLE, UTC(f"2026-12-14 {t}"))
    assert tips_watch.state(h)["kind_paused"] == {} and h.alerts() == []
    tips_watch.take_coupon(h, 3, PLAIN, TITLE, UTC("2026-12-14 06:17"))  # a third, different one
    assert "coupon" in tips_watch.state(h)["kind_paused"]


def test_results_window_and_limit(h):
    h.save_open_cards([_card(1, "2026-12-14T12:00:00+00:00")], "2026-12-14T07:00:00+00:00")
    h.log_tips({"game": "Tips 6", "name": "Aftentips", "matches": [{}], "coupon": ["1"], "rows": 1, "cost": 5,
                "chance": 0.1, "ev": 4}, "2026-12-14T10:00:00+00:00")
    st = tips_watch.state(h)
    st["last"] = {"list": "2026-12-14T19:50:00+00:00", "results": "2026-12-14T19:20:00+00:00"}
    h.set_watcher_state(st)
    item = next(i for i in tips_watch.reading_list(h, UTC("2026-12-14 19:55"))["items"] if i["kind"] == "results")
    assert item["limit"] == tips_watch.RESULTS_LIMIT
    assert ("results", None) not in _kinds(tips_watch.reading_list(h, UTC("2026-12-14 20:05")))  # over 8 h after


def test_a_second_block_the_same_day_alerts_again(h):
    tips_watch.blocked(h, "bot check", UTC("2026-12-14 10:00"))
    tips_watch.blocked(h, "bot check", UTC("2026-12-14 10:00:30"))  # the same block handed in twice
    tips_watch.resume(h)
    tips_watch.blocked(h, "bot check", UTC("2026-12-14 15:00"))
    assert len(h.alerts()) == 2


def test_state_changes_from_two_threads_are_not_lost(h, monkeypatch):
    import threading

    real = h.watcher_state
    gate = threading.Event()

    def slow_state():
        s = real()
        if threading.current_thread().name == "beat":
            gate.wait(1)
        return s

    monkeypatch.setattr(h, "watcher_state", slow_state)
    tips_watch.pause(h, "by hand")
    beat = threading.Thread(target=tips_watch.heartbeat, args=(h, UTC("2026-12-14 10:00")), name="beat")
    beat.start()
    resumer = threading.Thread(target=tips_watch.resume, args=(h,))
    resumer.start()
    resumer.join(0.3)  # unlocked, Resume is written while the heartbeat still holds its old copy
    gate.set()
    beat.join(2)
    resumer.join(2)
    assert tips_watch.state(h)["paused"] is False


# ------------------------------------------------------------ maintenance
def test_maintenance_stops_reading_for_half_an_hour_without_counting(h):
    from ninety_five import oddset_watch
    now = pd.Timestamp("2026-12-15 08:30", tz="UTC")  # 09:30 in Copenhagen: the list is due
    assert tips_watch.reading_list(h, now)["items"]
    tips_watch.maintenance(h, "Oddset og Tips opdateres", now)
    st = tips_watch.state(h)
    assert st["maintenance_until"] == "2026-12-15T09:00:00+00:00" and not st["paused"] and st["fails"]["coupon"] == 0
    assert tips_watch.reading_list(h, now + pd.Timedelta(minutes=29))["items"] == []
    assert oddset_watch.reading_list(h, now + pd.Timedelta(minutes=29)) == []
    assert tips_watch.reading_list(h, now + pd.Timedelta(minutes=30))["items"]
    assert h.alerts() == []


def test_resume_clears_maintenance(h):
    now = pd.Timestamp("2026-12-15 05:30", tz="UTC")
    tips_watch.maintenance(h, "x", now)
    tips_watch.resume(h)
    assert tips_watch.state(h)["maintenance_until"] is None
