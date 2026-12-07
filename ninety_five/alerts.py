"""Alerts: the app tells the user when there is something to do.

Why
---
Most of what matters on Tips happens when the user isn't looking: a coupon
that paid, later a coupon worth playing or a hedge worth placing. The app
decides when that is and sends a short notification to the user's own ntfy
server (docs/notifications.md), which passes it to the phone and the laptop
inside the tailnet. Nothing goes to any other service.

An alert only hints: what it is about and the kind of thing to do, with a
link into the app. The bets, stakes and odds stay in the app.

Every alert has a key naming what it is about ("paid:<coupon id>"). A key
already stored is never stored or sent again. Without an ntfy address
alerts are still decided, stored and listed on the page; they just wait.
"""

from __future__ import annotations

import re
from zoneinfo import ZoneInfo

import pandas as pd

TZ = ZoneInfo("Europe/Copenhagen")
KINDS = ("hedge", "worth_playing", "new_coupons", "all_right", "paid", "trouble", "test")
DEFAULTS: dict = {
    "budget": 20.0,            # kr: the coupon size judged for "worth playing"
    "min_profit_pct": 0.10,    # expected profit, as a share of the cost, that is worth an alert
    "judge_hours": 3.0,        # a coupon is judged this long before it closes
    "quiet_from": "23:00",     # Danish time; alerts in quiet hours arrive without sound
    "quiet_to": "07:00",
    "kinds": {k: True for k in KINDS if k != "test"},
    "muted_coupons": [],       # kinds of coupon ("<name>|<game>") that get no "new coupons" alert
}
QUIET, NORMAL, LOUD = 2, 3, 4          # ntfy priorities: 2 has no sound or vibration
ALWAYS_QUIET = ("paid", "trouble")
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


# ---------------------------------------------------------------- settings
def settings(stored: dict | None) -> dict:
    """The defaults with the stored choices on top."""
    stored = stored or {}
    out = {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS and k != "kinds"}}
    out["kinds"] = {**DEFAULTS["kinds"], **(stored.get("kinds") or {})}
    out["muted_coupons"] = list(out["muted_coupons"])
    return out


def _number(patch: dict, key: str, ok, problem: str) -> float:
    try:
        v = float(patch[key])
    except (TypeError, ValueError):
        raise ValueError(problem) from None
    if not ok(v):
        raise ValueError(problem)
    return v


def checked(patch: dict) -> dict:
    """The known settings in `patch`, checked. ValueError says what is wrong."""
    out: dict = {}
    if "budget" in patch:
        out["budget"] = _number(patch, "budget", lambda v: v > 0, "The budget must be more than 0 kr.")
    if "min_profit_pct" in patch:
        out["min_profit_pct"] = _number(patch, "min_profit_pct", lambda v: 0 <= v <= 1,
                                        "The minimum expected profit is a share of the cost between 0 and 1.")
    if "judge_hours" in patch:
        out["judge_hours"] = _number(patch, "judge_hours", lambda v: 0 < v <= 24,
                                     "Hours before closing must be more than 0 and at most 24.")
    for key in ("quiet_from", "quiet_to"):
        if key in patch:
            if not isinstance(patch[key], str) or not _TIME.match(patch[key]):
                raise ValueError("Quiet hours are times like 23:00.")
            out[key] = patch[key]
    if "kinds" in patch:
        kinds = patch["kinds"]
        if not isinstance(kinds, dict) or any(k not in DEFAULTS["kinds"] or not isinstance(v, bool)
                                              for k, v in kinds.items()):
            raise ValueError("Each kind of alert is switched on or off; one of them isn't known.")
        out["kinds"] = dict(kinds)
    if "muted_coupons" in patch:
        muted = patch["muted_coupons"]
        if not isinstance(muted, list) or any(not isinstance(m, str) for m in muted):
            raise ValueError("Muted coupons are a list of names.")
        out["muted_coupons"] = list(muted)
    return out


def _quiet(at: pd.Timestamp, s: dict) -> bool:
    start, end = s["quiet_from"], s["quiet_to"]
    now = at.tz_convert(TZ).strftime("%H:%M")
    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end  # the quiet hours cross midnight


def priority(kind: str, at: pd.Timestamp, s: dict) -> int:
    """How loudly an alert arrives (ntfy's 1-5): quiet in quiet hours and
    for news that can wait, loud for a hedge, which can't."""
    if kind in ALWAYS_QUIET or _quiet(at, s):
        return QUIET
    return LOUD if kind == "hedge" else NORMAL


# ------------------------------------------------------------------- texts
def _label(coupon: dict) -> str:
    return " ".join(x for x in (coupon.get("name"), coupon.get("game")) if x) or "Tips coupon"


def _kr(amount: float) -> str:
    return f"{round(amount):,} kr."


def paid_alert(coupon: dict, outcomes: list[str], paid: float) -> dict | None:
    """A played coupon that the results paid something on (None when they
    paid nothing: a lost coupon sends no alert)."""
    if not paid or paid <= 0:
        return None
    n = len(coupon["coupon"])
    # The coupon's best row: a match is right when its result is among the signs picked.
    right = sum(o.upper() in signs.upper() for signs, o in zip(coupon["coupon"], outcomes))
    hits = f"All {n} right." if right == n else f"{right} of {n} right."
    return {"key": f"paid:{coupon['id']}", "kind": "paid", "title": f"{_label(coupon)}: paid",
            "body": f"{hits} Paid {_kr(paid)}", "coupon_id": coupon["id"]}


def test_alert(at: pd.Timestamp) -> dict:
    """An alert that only proves the phone and the laptop are reached."""
    return {"key": f"test:{at.isoformat(timespec='seconds')}", "kind": "test", "title": "ninety-five: test alert",
            "body": "If you can read this on the phone and the laptop, alerts work.", "coupon_id": None}
