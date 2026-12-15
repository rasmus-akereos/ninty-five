"""Alerts: what is sent, how loudly, and what it says (alerts.py)."""
import json
import threading
import time

import pandas as pd
import pytest

from ninety_five import alerts

REAL_POST = alerts._post  # conftest replaces alerts._post in every test
UTC = lambda s: pd.Timestamp(s, tz="UTC")
COUPON = {"id": 7, "game": "Tips 4", "name": "Formiddagstips", "coupon": ["1", "X2", "1", "2"], "cost": 10.0}


def test_settings_overlay_the_defaults():
    s = alerts.settings({"budget": 15, "kinds": {"new_coupons": False}})
    assert s["budget"] == 15 and s["judge_hours"] == 3.0
    assert s["kinds"]["new_coupons"] is False and s["kinds"]["hedge"] is True
    assert alerts.settings(None) == alerts.DEFAULTS


@pytest.mark.parametrize("patch", [{"budget": 0}, {"min_profit_pct": 1.5}, {"quiet_from": "25:00"},
                                   {"quiet_to": "7"}, {"kinds": {"nonsense": True}}, {"judge_hours": 0}])
def test_bad_settings_are_refused(patch):
    with pytest.raises(ValueError):
        alerts.checked(patch)


def test_unknown_settings_are_dropped_and_good_ones_kept():
    assert alerts.checked({"budget": "25", "colour": "red", "quiet_from": "22:30"}) == {"budget": 25.0, "quiet_from": "22:30"}


def test_priority_by_kind_and_quiet_hours_in_danish_time():
    s = alerts.DEFAULTS
    assert alerts.priority("hedge", UTC("2026-12-07 12:00"), s) == 4
    assert alerts.priority("new_coupons", UTC("2026-12-07 12:00"), s) == 3
    assert alerts.priority("paid", UTC("2026-12-07 12:00"), s) == 2
    assert alerts.priority("trouble", UTC("2026-12-07 12:00"), s) == 2
    assert alerts.priority("hedge", UTC("2026-12-07 22:30"), s) == 2   # 23:30 in Copenhagen
    assert alerts.priority("hedge", UTC("2026-12-07 05:30"), s) == 2   # 06:30 in Copenhagen
    assert alerts.priority("hedge", UTC("2026-12-07 06:00"), s) == 4   # 07:00: quiet hours are over
    assert alerts.priority("hedge", UTC("2026-07-07 21:30"), s) == 2   # summer time: 23:30


def test_equal_quiet_times_mean_no_quiet_hours():
    s = {**alerts.DEFAULTS, "quiet_from": "00:00", "quiet_to": "00:00"}
    assert alerts.priority("hedge", UTC("2026-12-07 02:00"), s) == 4


def test_a_paid_coupon_says_what_it_paid():
    a = alerts.paid_alert(COUPON, ["1", "X", "1", "2"], 1240.0)
    assert a["key"] == "paid:7" and a["kind"] == "paid" and a["coupon_id"] == 7
    assert a["title"] == "Formiddagstips Tips 4: paid"
    assert a["body"] == "All 4 right. Paid 1,240 kr."


def test_a_lower_prize_group_is_paid_without_claiming_every_match():
    a = alerts.paid_alert({**COUPON, "game": "Tips 8", "coupon": ["1"] * 8}, ["1"] * 7 + ["2"], 35.5)
    assert a["body"] == "7 of 8 right. Paid 36 kr."


def test_nothing_paid_is_no_alert():
    assert alerts.paid_alert(COUPON, ["2", "1", "1", "2"], 0.0) is None


def test_a_coupon_without_a_name_still_has_a_title():
    assert alerts.paid_alert({**COUPON, "name": None}, ["1", "X", "1", "2"], 50)["title"] == "Tips 4: paid"


from ninety_five.history import HistoryStore

A = {"key": "paid:7", "kind": "paid", "title": "Formiddagstips Tips 4: paid", "body": "All 4 right. Paid 1,240 kr.", "coupon_id": 7}
T0 = "2026-12-07T12:00:00+00:00"


@pytest.fixture
def history(tmp_path):
    return HistoryStore(tmp_path / "h.sqlite")


def test_an_alert_is_stored_once_per_key(history):
    first = history.add_alert(A, 2, T0)
    assert first is not None and history.add_alert(A, 2, T0) is None
    rows = history.alerts()
    assert len(rows) == 1 and rows[0]["state"] == "waiting" and rows[0]["priority"] == 2 and rows[0]["coupon_id"] == 7


def test_delivery_and_failure_are_recorded(history):
    a = history.add_alert(A, 2, T0)
    b = history.add_alert({**A, "key": "paid:8"}, 2, T0)
    history.mark_alert(a, error="ConnectionRefusedError")
    assert [r["id"] for r in history.undelivered_alerts()] == [a, b]
    history.mark_alert(a, delivered_at=T0)
    history.mark_alert(b, failed=True, error="ConnectionRefusedError")
    assert history.undelivered_alerts() == []
    assert {r["id"]: r["state"] for r in history.alerts()} == {a: "delivered", b: "failed"}


def test_alert_settings_are_kept(history):
    assert history.alert_settings() is None
    history.set_alert_settings({"budget": 15.0})
    assert HistoryStore(history.path).alert_settings() == {"budget": 15.0}


@pytest.fixture
def ntfy(monkeypatch):
    """ntfy configured, with sends collected instead of made."""
    sent = []
    monkeypatch.setenv("NINETY_FIVE_NTFY_URL", "http://127.0.0.1:2586/ninety-five/")
    monkeypatch.setenv("NINETY_FIVE_PUBLIC_URL", "https://pc.example.ts.net/")
    monkeypatch.setattr(alerts, "_post", lambda server, payload: sent.append((server, payload)))
    return sent


@pytest.fixture
def no_ntfy(monkeypatch, tmp_path):
    monkeypatch.delenv("NINETY_FIVE_NTFY_URL", raising=False)
    monkeypatch.delenv("NINETY_FIVE_PUBLIC_URL", raising=False)
    monkeypatch.setattr("ninety_five.fixtures.ENV_FILE", tmp_path / "no.env")
    monkeypatch.setattr(alerts, "_post", lambda server, payload: pytest.fail("sent without ntfy set up"))


def test_an_alert_is_sent_as_json_with_a_link_to_the_coupon(history, ntfy):
    a = {**A, "title": "Nattens kampe · Århus Tips 4: paid"}
    assert alerts.raise_alert(history, a, UTC("2026-12-07 12:00")) is not None
    assert ntfy == [("http://127.0.0.1:2586", {
        "topic": "ninety-five", "title": "Nattens kampe · Århus Tips 4: paid", "message": "All 4 right. Paid 1,240 kr.",
        "priority": 2, "click": "https://pc.example.ts.net/#tips-coupon=7"})]
    assert history.alerts()[0]["state"] == "delivered"


def test_the_request_body_is_utf8_json(monkeypatch):
    seen = {}

    class Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"{}"

    def fake_urlopen(req, timeout):
        seen.update(body=req.data, type=req.get_header("Content-type"), timeout=timeout)
        return Resp()

    monkeypatch.setattr(alerts.urllib.request, "urlopen", fake_urlopen)
    REAL_POST("http://127.0.0.1:2586", {"topic": "t", "title": "Århus", "message": "1,240 kr."})
    assert json.loads(seen["body"].decode("utf-8")) == {"topic": "t", "title": "Århus", "message": "1,240 kr."}
    assert seen["type"] == "application/json" and seen["timeout"] == 10


def test_the_same_thing_is_not_sent_twice(history, ntfy):
    alerts.raise_alert(history, A, UTC("2026-12-07 12:00"))
    assert alerts.raise_alert(history, A, UTC("2026-12-07 12:05")) is None
    assert len(ntfy) == 1


def test_a_kind_switched_off_is_neither_stored_nor_sent(history, ntfy):
    history.set_alert_settings({"kinds": {"paid": False}})
    assert alerts.raise_alert(history, A, UTC("2026-12-07 12:00")) is None
    assert ntfy == [] and history.alerts() == []
    assert alerts.raise_alert(history, alerts.test_alert(UTC("2026-12-07 12:00")), UTC("2026-12-07 12:00")) is not None


def test_without_ntfy_alerts_are_stored_and_wait(history, no_ntfy):
    assert alerts.config() == {"server": None, "topic": None, "public": None, "problem": None}
    assert alerts.raise_alert(history, A, UTC("2026-12-07 12:00")) is not None
    assert history.alerts()[0]["state"] == "waiting"


@pytest.mark.parametrize("url", ["http://127.0.0.1:2586", "http://127.0.0.1:2586/", "ninety-five", "ftp://x/y",
                                 "http://[::1/topic", "http://127.0.0.1:abc/t", "http://:2586/t",
                                 "http://127.0.0.1:2586/ninety five", "http://127.0.0.1:2586/a/b"])
def test_a_wrong_address_sends_nothing_and_says_so(history, monkeypatch, url):
    monkeypatch.setenv("NINETY_FIVE_NTFY_URL", url)
    monkeypatch.setattr(alerts, "_post", lambda server, payload: pytest.fail("sent to a wrong address"))
    cfg = alerts.config()
    assert cfg["server"] is None and "NINETY_FIVE_NTFY_URL" in cfg["problem"]
    assert alerts.raise_alert(history, A, UTC("2026-12-07 12:00")) is not None  # stored, waiting


def test_a_failed_send_is_retried_for_an_hour_then_given_up(history, ntfy, monkeypatch):
    def down(server, payload):
        raise ConnectionRefusedError()
    monkeypatch.setattr(alerts, "_post", down)
    alerts.raise_alert(history, A, UTC("2026-12-07 12:00"))          # never raises
    assert history.alerts()[0]["state"] == "waiting" and history.alerts()[0]["last_error"] == "ConnectionRefusedError"
    assert alerts.deliver(history, UTC("2026-12-07 12:30")) == 0
    assert history.alerts()[0]["state"] == "waiting"
    monkeypatch.setattr(alerts, "_post", lambda server, payload: ntfy.append(payload))
    assert alerts.deliver(history, UTC("2026-12-07 12:35")) == 1 and history.alerts()[0]["state"] == "delivered"


def test_an_alert_that_can_not_be_sent_for_an_hour_is_marked_not_delivered(history, ntfy, monkeypatch):
    def down(server, payload):
        raise ConnectionRefusedError()
    monkeypatch.setattr(alerts, "_post", down)
    alerts.raise_alert(history, A, UTC("2026-12-07 13:00"))
    alerts.deliver(history, UTC("2026-12-07 13:59"))
    assert history.alerts()[0]["state"] == "waiting"
    alerts.deliver(history, UTC("2026-12-07 14:01"))
    assert history.alerts()[0]["state"] == "failed" and history.undelivered_alerts() == []


def test_the_timer_is_off_in_tests_and_delivers_when_on(history, ntfy, monkeypatch):
    assert alerts.start(history) is None            # NINETY_FIVE_SCHEDULER=0 (conftest)
    monkeypatch.setenv("NINETY_FIVE_SCHEDULER", "1")
    history.add_alert(A, 2, T0)
    stop = threading.Event()
    t = alerts.start(history, wake=0.01, stop=stop)
    for _ in range(200):
        if ntfy:
            break
        time.sleep(0.01)
    stop.set(); t.join(1)
    assert len(ntfy) == 1


def test_no_test_reaches_ntfy_unless_it_sets_it_up(history):
    """conftest: no address from the environment or .env, and a send fails loudly."""
    assert alerts.config()["server"] is None
    with pytest.raises(AssertionError):
        alerts._post("http://127.0.0.1:9", {"topic": "t"})


def test_two_deliveries_at_once_send_an_alert_once(history, ntfy, monkeypatch):
    sending, sent = threading.Event(), []

    def slow(server, payload):
        sending.set()
        time.sleep(0.2)
        sent.append(payload)

    monkeypatch.setattr(alerts, "_post", slow)
    history.add_alert(A, 2, T0)
    first = threading.Thread(target=alerts.deliver, args=(history, UTC("2026-12-07 12:00")))
    first.start()
    assert sending.wait(2)
    alerts.deliver(history, UTC("2026-12-07 12:00"))   # while the first is still sending
    first.join(2)
    assert len(sent) == 1 and history.alerts()[0]["state"] == "delivered"


# ------------------------------------------------------- watcher alert texts
OPEN = {"id": 1020794, "game": "Tips 6", "name": "Aftentips", "closes": "2026-12-14T17:30:00+00:00"}


def test_new_coupons_are_one_alert_grouped_by_name():
    a = alerts.new_coupons_alert([{**OPEN, "id": 3, "game": "Tips 8"}, {**OPEN, "id": 1, "game": "Tips 4"},
                                  {**OPEN, "id": 2, "closes": "2026-12-14T19:00:00+00:00"}])
    assert a["key"] == "new:1,2,3" and a["kind"] == "new_coupons"
    assert a["body"] == "3 new coupons: Aftentips Tips 8, 4 and 6, closing 18:30."


def test_one_new_coupon_without_a_known_time():
    a = alerts.new_coupons_alert([{**OPEN, "closes": None}])
    assert a["body"] == "New coupon: Aftentips Tips 6."


def test_worth_playing_hints_cost_and_value():
    a = alerts.worth_playing_alert(OPEN, 6.4, 15.0)
    assert a["key"] == "worth:1020794" and a["open_id"] == 1020794 and a["coupon_id"] is None
    assert a["title"] == "Aftentips Tips 6: worth playing"
    assert a["body"] == "Aftentips Tips 6 closes 18:30. A 15 kr. coupon looks worth about +6 kr."


def test_trouble_texts():
    b = alerts.trouble_alert("blocked", "bot check", "2026-12-14")
    assert b["key"] == "trouble:blocked:2026-12-14" and b["kind"] == "trouble"
    assert b["body"] == "Reading Danske Spil stopped: bot check. Resume in the app when you've looked."
    assert alerts.trouble_alert("unreadable", "Coupon", "2026-12-14")["body"] == \
        "Coupon pages can't be read any more; the others go on."
    s = alerts.trouble_alert("silent", "14:32", "2026-12-14T13:32:00+00:00")
    assert s["key"] == "trouble:silent:2026-12-14T13:32:00+00:00" and s["body"] == "The watcher has been silent since 14:32."


def test_an_open_coupon_alert_links_to_it():
    cfg = {"topic": "t", "public": "https://pc.example"}
    p = alerts.payload({**alerts.worth_playing_alert(OPEN, 6, 15), "priority": 3}, cfg)
    assert p["click"] == "https://pc.example/#tips-open=1020794"


# ------------------------------------------------------------ Oddset value
ARS = {"key": "fd:2", "home": "Arsenal", "away": "Chelsea", "kickoff": "2026-12-19T16:30:00+00:00"}


def test_value_alert_text():
    a = alerts.value_alert(ARS, {"market": "Over 2.5", "odds": 2.1, "ev": 0.04, "basis": "implied"},
                           "2026-12-19T06:10:00+00:00", "value:fd:2:Over 2.5")
    assert a["body"] == ("Arsenal – Chelsea: over 2.5 goals at 2.10, about +4% (Pinnacle 07:10). Starts 17:30. "
                         "Goals line priced from Pinnacle's goal expectation.")
    assert a["title"] == "Value: Arsenal – Chelsea"
    assert a["kind"] == "value" and a["match_key"] == "fd:2" and a["key"] == "value:fd:2:Over 2.5"


def test_value_alert_says_how_old_the_pinnacle_price_is():
    a = alerts.value_alert(ARS, {"market": "X", "odds": 3.5, "ev": 0.04, "basis": "sharp"},
                           "2026-12-19T06:10:00+00:00", "k", now=UTC("2026-12-19 06:18"))
    assert a["body"] == "Arsenal – Chelsea: draw at 3.50, about +4% (Pinnacle 07:10, 8 min old). Starts 17:30."


@pytest.mark.parametrize("market,label", [("1", "Arsenal to win"), ("X", "draw"), ("2", "Chelsea to win"),
                                          ("Under 3.5", "under 3.5 goals"), ("BTTS Yes", "both teams to score"),
                                          ("BTTS No", "not both teams to score"), ("Spread -1.5", "Spread -1.5")])
def test_value_alert_labels(market, label):
    a = alerts.value_alert(ARS, {"market": market, "odds": 3.0, "ev": 0.05, "basis": "sharp"}, "2026-12-19T06:10:00+00:00", "k")
    assert a["body"] == f"Arsenal – Chelsea: {label} at 3.00, about +5% (Pinnacle 07:10). Starts 17:30."


def test_value_alert_is_loud_outside_quiet_hours():
    assert alerts.priority("value", UTC("2026-12-07 12:00"), alerts.DEFAULTS) == 4
    assert alerts.priority("value", UTC("2026-12-07 22:30"), alerts.DEFAULTS) == 2
    assert alerts.DEFAULTS["kinds"]["value"] is True


def test_value_alert_links_to_the_match(tmp_path):
    cfg = {"topic": "t", "public": "https://pc.example"}
    a = alerts.value_alert(ARS, {"market": "X", "odds": 3.5, "ev": 0.04, "basis": "sharp"}, "2026-12-19T06:10:00+00:00", "k")
    assert alerts.payload({**a, "priority": 4}, cfg)["click"] == "https://pc.example/#match=fd:2"
    h = HistoryStore(tmp_path / "h.sqlite")
    h.add_alert(a, 4, "2026-12-19T07:00:00+00:00")
    assert h.undelivered_alerts()[0]["match_key"] == "fd:2"
