"""Alerts: what is sent, how loudly, and what it says (alerts.py)."""
import json
import threading
import time

import pandas as pd
import pytest

from ninety_five import alerts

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
