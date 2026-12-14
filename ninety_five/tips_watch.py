"""The watcher's app side (docs/superpowers/specs/2026-12-07-tips-watcher-design.md).

The watcher (watch.py) only reads pages; everything that decides lives here:
reading Danske Spil's coupon list cards, what is due to be read next, storing
what was read, judging open coupons near closing, and the alerts that follow.
"""

from __future__ import annotations

import logging
import re
from zoneinfo import ZoneInfo

import pandas as pd

from . import alerts, tips, tips_results
from .tips import POOL

log = logging.getLogger("ninety_five")

TZ = ZoneInfo("Europe/Copenhagen")
BASE = "https://danskespil.dk"

_SPACES = str.maketrans({"\xa0": " ", "\u2007": " ", "\u202f": " "})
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


# ------------------------------------------------------------ paces, state
PACES = {"list_hours": ("07:00", "23:30"), "list_every": 30, "coupon_every": 60, "coupon_last_hours": 3,
         "coupon_last_every": 15, "results_at": ("07:30", "16:00"), "results_after_closing": (2, 12), "results_every": 30}
LIST_URL, RESULTS_URL = BASE + "/tips", BASE + "/tips/resultater"
PAUSE_SECONDS = 5                         # between two pages, in the watcher
UNREADABLE_LIMIT = 3                      # unreadable this many times in a row: that kind (or coupon) is left alone
SILENT_AFTER = pd.Timedelta(minutes=20)
KIND_NAMES = {"list": "Coupon list", "coupon": "Coupon", "results": "Results"}


def _iso(t: pd.Timestamp) -> str:
    return t.tz_convert("UTC").isoformat(timespec="seconds")


def state(history) -> dict:
    """The watcher's state, with every key there."""
    st = {"paused": False, "reason": None, "heartbeat": None, "last": {}, "fails": {}, "kind_paused": {},
          "coupon_fails": {}, "silent_alerted_for": None, **history.watcher_state()}
    st["fails"] = {"list": 0, "coupon": 0, "results": 0, **st["fails"]}
    return st


def _local_hm(now: pd.Timestamp) -> str:
    return now.tz_convert(TZ).strftime("%H:%M")


def _in_list_hours(now: pd.Timestamp) -> bool:
    start, end = PACES["list_hours"]
    return start <= _local_hm(now) < end


def _older(stamp: str | None, now: pd.Timestamp, minutes: float) -> bool:
    return stamp is None or now - pd.Timestamp(stamp) >= pd.Timedelta(minutes=minutes)


def _today_at(now: pd.Timestamp, hm: str) -> pd.Timestamp:
    return _at(now.tz_convert(TZ).normalize(), *hm.split(":"))


def _played_closing(history, played: dict) -> pd.Timestamp | None:
    """When a played coupon closed: the open coupon with its game and name
    that closed first after it was logged."""
    key = ((played.get("game") or "").lower(), (played.get("name") or "").lower())
    times = [pd.Timestamp(o["closes"]) for o in history.open_coupons("")
             if o["closes"] and ((o["game"] or "").lower(), (o["name"] or "").lower()) == key
             and o["closes"] > played["created_at"]]
    return min(times) if times else None


def _results_due(history, st: dict, now: pd.Timestamp) -> bool:
    last = st["last"].get("results")
    for hm in PACES["results_at"]:
        at = _today_at(now, hm)
        if at <= now and (last is None or pd.Timestamp(last) < at):
            return True
    if not _older(last, now, PACES["results_every"]):
        return False
    first, until = (pd.Timedelta(hours=x) for x in PACES["results_after_closing"])
    for played in history.tips_coupons():
        if played.get("settled_at"):
            continue
        closes = _played_closing(history, played)
        if closes is not None and closes + first <= now <= closes + until:
            return True
    return False


def reading_list(history, now: pd.Timestamp) -> dict:
    """What the watcher should read now: the list, coupon pages (soonest
    closing first) and the results page, each when its pace says so."""
    st = state(history)
    if st["paused"]:
        return {"paused": True, "pause_seconds": PAUSE_SECONDS, "items": []}
    items = []
    if "list" not in st["kind_paused"] and _in_list_hours(now) and _older(st["last"].get("list"), now, PACES["list_every"]):
        items.append({"kind": "list", "url": LIST_URL})
    if "coupon" not in st["kind_paused"]:
        last_hours = pd.Timedelta(hours=PACES["coupon_last_hours"])
        for o in history.open_coupons(_iso(now)):
            if o["closed"] or st["coupon_fails"].get(str(o["id"]), 0) >= UNREADABLE_LIMIT:
                continue
            soon = o["closes"] is not None and pd.Timestamp(o["closes"]) - now <= last_hours
            if _older(o["read_at"], now, PACES["coupon_last_every"] if soon else PACES["coupon_every"]):
                items.append({"kind": "coupon", "id": o["id"], "url": o["url"]})
    if "results" not in st["kind_paused"] and _results_due(history, st, now):
        items.append({"kind": "results", "url": RESULTS_URL})
    return {"paused": False, "pause_seconds": PAUSE_SECONDS, "items": items}


def _raise(history, alert: dict | None, now: pd.Timestamp) -> None:
    alerts.raise_alert(history, alert, now)


def read_done(history, kind: str, ok: bool, now: pd.Timestamp) -> None:
    """A page of this kind was read: stamp it, and count it when it couldn't
    be read. The third unreadable one in a row leaves that kind alone and
    tells the user once a day."""
    st = state(history)
    st["last"][kind] = _iso(now)
    st["fails"][kind] = 0 if ok else st["fails"][kind] + 1
    tell = not ok and st["fails"][kind] >= UNREADABLE_LIMIT and kind not in st["kind_paused"]
    if tell:
        st["kind_paused"][kind] = "can't be read"
    history.set_watcher_state(st)
    if tell:
        _raise(history, alerts.trouble_alert("unreadable", KIND_NAMES[kind], now.tz_convert(TZ).strftime("%Y-%m-%d")), now)


def take_list(history, links: list[dict], now: pd.Timestamp) -> dict:
    """The coupon list as the watcher read it: [{"href", "text"}] per link."""
    cards = [c for l in links if isinstance(l, dict) and (c := parse_card(l.get("href"), l.get("text") or "", now))]
    if not cards:
        read_done(history, "list", False, now)
        return {"cards": 0, "new": []}
    first_time = not history.open_coupons("")
    new = history.save_open_cards(cards, _iso(now))
    read_done(history, "list", True, now)
    muted = set(alerts.settings(history.alert_settings())["muted_coupons"])
    fresh = [c for c in cards if c["id"] in new and not c["closed"] and f"{c['name']}|{c['game']}" not in muted]
    if fresh and not first_time:  # the first reading finds every coupon: that isn't news
        _raise(history, alerts.new_coupons_alert(fresh), now)
    return {"cards": len(cards), "new": new}


def take_coupon(history, open_id: int, text: str, title: str, now: pd.Timestamp) -> dict:
    """A coupon page as the watcher read it, with "Andre tippere %" on."""
    reading = tips.parse_page(text or "", title or "")
    history.save_open_reading(open_id, reading, _iso(now))
    ok = bool(reading and reading["matches"] and all(m.get("crowd") for m in reading["matches"]))
    st = state(history)
    st["coupon_fails"][str(open_id)] = 0 if ok else st["coupon_fails"].get(str(open_id), 0) + 1
    # Only a page unlike the last one counts towards leaving all coupon pages
    # alone: one odd coupon read again and again shouldn't stop the others.
    repeat = not ok and st.get("last_unreadable") == open_id
    st["last_unreadable"] = None if ok else open_id
    history.set_watcher_state(st)
    if repeat:
        st = state(history)
        st["last"]["coupon"] = _iso(now)
        history.set_watcher_state(st)
    else:
        read_done(history, "coupon", ok, now)
    return {"read": ok, "judged": judge(history, open_id, now) if ok else None}


def results_done(history, coupons: int, now: pd.Timestamp) -> None:
    """The results page was read; none found on it counts as unreadable."""
    read_done(history, "results", coupons > 0, now)


# ---------------------------------------------------------------- judging
def settings_for(reading: dict, kind: dict | None) -> dict:
    """The pool settings for tips.analyse, as the Tips tab sets them: past
    results of this kind of coupon tell the rows sold and whether the amount
    on the coupon is a guaranteed pool or only what a sole winner gets; the
    card's "Garanti til enlig" says the latter too."""
    kind = kind or {}
    amount = reading.get("pool")
    sole = bool(reading.get("sole_guarantee")) or bool(kind.get("sole_guarantee") and not kind.get("pool_guarantee"))
    guarantee = (amount or kind.get("sole_guarantee")) if sole else None
    return {"rows_sold": kind.get("rows_sold"), "pool": None if sole else amount, "guarantee": guarantee,
            "stake": reading.get("stake") or 5}


def judge(history, open_id: int, now: pd.Timestamp) -> dict | None:
    """An open coupon in its last hours: is its best coupon within the budget
    worth playing? Alerts once when it is. None when it isn't judged yet."""
    row = history.open_coupon(open_id)
    if not row or row["closed"] or not row["closes"] or not row["reading"]:
        return None
    s = alerts.settings(history.alert_settings())
    left = pd.Timestamp(row["closes"]) - now
    if not pd.Timedelta(0) < left <= pd.Timedelta(hours=s["judge_hours"]):
        return None
    matches = [dict(m) for m in row["reading"]["matches"]]
    try:  # Pinnacle's prices already stored, never a fetch (no credits spent)
        for m, found in zip(matches, tips.pinnacle(history, matches, fetch=False, now=now)["matches"]):
            m.update(found)
    except Exception as exc:
        log.warning("stored Pinnacle prices unavailable for coupon %s: %s", open_id, exc)
    kind = tips_results.lookup(tips_results.summary(history.tips_results()), row["name"], row["game"])
    cfg = settings_for({"pool": row["reading"].get("pool") or row["pool"], "stake": row["reading"].get("stake"),
                        "sole_guarantee": row["sole_guarantee"]}, kind)
    r = tips.analyse(matches, cfg, budget=s["budget"])
    sug = r.get("suggestion")
    if r.get("error") or r.get("warning") or not sug or sug.get("error"):
        return {"profit": None, "cost": None, "worth": False}
    profit, cost = float(sug["profit"]), float(sug["cost"])
    worth = profit > 0 and profit >= s["min_profit_pct"] * cost
    if worth:
        _raise(history, alerts.worth_playing_alert(row, profit, cost), now)
    return {"profit": profit, "cost": cost, "worth": worth}


# ---------------------------------------------------------------- trouble
def blocked(history, cause: str, now: pd.Timestamp) -> None:
    """Danske Spil blocked or challenged the watcher: all reading stops until
    the user resumes it."""
    pause(history, cause)
    _raise(history, alerts.trouble_alert("blocked", cause, now.tz_convert(TZ).strftime("%Y-%m-%d")), now)


def pause(history, reason: str) -> None:
    st = state(history)
    st["paused"], st["reason"] = True, reason
    history.set_watcher_state(st)


def resume(history) -> None:
    st = state(history)
    st.update(paused=False, reason=None, kind_paused={}, fails={}, coupon_fails={}, last_unreadable=None)
    history.set_watcher_state(st)


def heartbeat(history, now: pd.Timestamp) -> None:
    st = state(history)
    st["heartbeat"] = _iso(now)
    history.set_watcher_state(st)


def check_silence(history, now: pd.Timestamp) -> None:
    """No heartbeat for 20 minutes while reading is due: tell the user once
    per silence. A watcher never seen (not installed) is not silent."""
    st = state(history)
    hb = st["heartbeat"]
    if st["paused"] or hb is None or st["silent_alerted_for"] == hb:
        return
    if now - pd.Timestamp(hb) < SILENT_AFTER or not _in_list_hours(now):
        return
    st["silent_alerted_for"] = hb
    history.set_watcher_state(st)
    _raise(history, alerts.trouble_alert("silent", _local_hm(pd.Timestamp(hb)), hb), now)
