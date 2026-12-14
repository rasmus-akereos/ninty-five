"""The watcher's app side (docs/superpowers/specs/2026-12-07-tips-watcher-design.md).

The watcher (watch.py) only reads pages; everything that decides lives here:
reading Danske Spil's coupon list cards, what is due to be read next, storing
what was read, judging open coupons near closing, and the alerts that follow.
"""

from __future__ import annotations

import re
from zoneinfo import ZoneInfo

import pandas as pd

from .tips import POOL

TZ = ZoneInfo("Europe/Copenhagen")
BASE = "https://danskespil.dk"

_SPACES = str.maketrans({"\xa0": " ", " ": " ", " ": " "})
_HREF = re.compile(r"^(?:https://danskespil\.dk)?/tips/kupon/(\d+)/")
_GAME = re.compile(r"^Tips \d+$", re.I)
_HM = r"([01]?\d|2[0-3])[:.]([0-5]\d)"
_WEEKDAYS = ["man", "tir", "ons", "tor", "fre", "lør", "søn"]
_MONTHS = ["jan", "feb", "mar", "apr", "maj", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]
_TODAY = re.compile(rf"^i dag {_HM}$")
_TOMORROW = re.compile(rf"^i morgen {_HM}$")
_WEEKDAY = re.compile(rf"^([a-zæøå]{{3}})\.? {_HM}$")
_DATE = re.compile(rf"^(?:[a-zæøå]{{3}}\.? )?(\d{{1,2}})\.? ([a-zæøå]{{3}})[a-zæøå]*\.? {_HM}$")
_COUNTDOWN = re.compile(rf"^spilstop om .*, {_HM}$")


def _at(day: pd.Timestamp, h: str, m: str) -> pd.Timestamp:
    return pd.Timestamp(day.year, day.month, day.day, int(h), int(m), tz=TZ).tz_convert("UTC")


def parse_closes(text: str, now: pd.Timestamp) -> pd.Timestamp | None:
    """When a coupon closes, from the time shown on its card or page (Danish
    time), in UTC; None for "Lukket" or a form not known."""
    t = " ".join((text or "").translate(_SPACES).split()).lower()
    today = now.tz_convert(TZ).normalize()
    if m := _TODAY.match(t):
        return _at(today, *m.groups())
    if m := _TOMORROW.match(t):
        return _at(today + pd.Timedelta(days=1), *m.groups())
    if m := _COUNTDOWN.match(t):
        # "Spilstop om 2t 28m, 00:25": the next time it is that time of day.
        at = _at(today, *m.groups())
        return at if at >= now else _at(today + pd.Timedelta(days=1), *m.groups())
    if (m := _WEEKDAY.match(t)) and m.group(1) in _WEEKDAYS:
        ahead = (_WEEKDAYS.index(m.group(1)) - today.weekday()) % 7
        return _at(today + pd.Timedelta(days=ahead), m.group(2), m.group(3))
    if (m := _DATE.match(t)) and m.group(2) in _MONTHS:
        day, month = int(m.group(1)), _MONTHS.index(m.group(2)) + 1
        for year in (today.year, today.year + 1):
            try:
                at = _at(pd.Timestamp(year, month, day), m.group(3), m.group(4))
            except ValueError:
                return None
            if at >= today.tz_convert("UTC"):
                return at
    return None


def parse_card(href: str | None, text: str, now: pd.Timestamp) -> dict | None:
    """A coupon card on danskespil.dk/tips: the link and its visible text,
    e.g. "Garanti til enlig 13'er / 150.000 kr. / I dag 17:55 / Mandagstips /
    Tips 13". None for any other link."""
    m = _HREF.match(href or "")
    lines = [l.strip() for l in (text or "").translate(_SPACES).splitlines() if l.strip()]
    game_at = next((i for i, l in enumerate(lines) if _GAME.match(l)), None)
    if not m or game_at is None:
        return None
    before = lines[:game_at]
    name = before[-1] if before and not POOL.match(before[-1]) else None
    pool = next((float(POOL.match(l).group(1).replace(".", "")) for l in before if POOL.match(l)), None)
    closed = any(l.lower() == "lukket" for l in before)
    closes = None if closed else next((c for l in before if (c := parse_closes(l, now)) is not None), None)
    return {"id": int(m.group(1)), "url": BASE + href if href.startswith("/") else href,
            "game": lines[game_at], "name": name, "pool": pool,
            "sole_guarantee": any(l.lower().startswith("garanti til enlig") for l in before),
            "closed": closed, "closes": closes.isoformat() if closes is not None else None}
