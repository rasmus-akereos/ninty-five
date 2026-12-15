"""The watcher's Oddset reading, app side: which big-league match pages to
read and when, tying them to board matches, and judging the prices read
against Pinnacle's (docs/superpowers/specs/2026-12-14-oddset-watcher-design.md).
Only the 3 h and 1 h reads can alert, and only on a Pinnacle price under an
hour old, fetched for the league when needed
(docs/superpowers/specs/2026-12-15-oddset-fresh-pinnacle-design.md).

The watcher process (watch.py) only reads the pages this module asks for;
the state lives with the Tips reading's (tips_watch.state), under its lock."""
from __future__ import annotations

import re

import pandas as pd

from . import alerts, implied, import_odds, tips_watch
from .model import markets
from .value import market_probabilities

BASE = "https://danskespil.dk"
COMPETITIONS_URL = BASE + "/oddset/sport/12/fodbold/matches"

# Board competition -> the Oddset league slugs it goes by, and a shortcut page
# to try when the competitions list doesn't have it. The Conference League is
# left out: The Odds API has no Pinnacle prices for it.
WANTED: dict[str, dict] = {
    "England": {"slugs": ("england-premier-league",), "shortcut": None},
    "Spain": {"slugs": ("spanien-la-liga",), "shortcut": None},
    "Italy": {"slugs": ("italien-serie-a",), "shortcut": None},
    "Germany": {"slugs": ("tyskland-1-bundesliga",), "shortcut": None},
    "France": {"slugs": ("frankrig-ligue-1", "ligue-1"), "shortcut": "/oddset/ligue-1"},
    "Denmark 1": {"slugs": ("danmark-superligaen",), "shortcut": None},
    "Champions League": {"slugs": ("uefa-champions-league",), "shortcut": None},
    "Europa League": {"slugs": ("uefa-europa-league",), "shortcut": None},
}

_COMPETITION = re.compile(r"^(?:https://danskespil\.dk)?(/oddset/sports/competition/\d+/fodbold/[^/]+/([^/?#]+)/matches)")
_EVENT = re.compile(r"^(?:https://danskespil\.dk)?(/oddset/sports/event/(\d+)/fodbold/[^/]+/([^/?#]+)/([^/?#]+))/?(?:[?#].*)?$")


def league_urls(hrefs: list[str]) -> dict[str, str]:
    """Board competition -> its league page, from the competitions list's links."""
    by_slug = {}
    for h in hrefs:
        m = _COMPETITION.match(h or "")
        if m:
            by_slug.setdefault(m.group(2), BASE + m.group(1))
    out = {}
    for comp, w in WANTED.items():
        for slug in w["slugs"]:
            if slug in by_slug:
                out[comp] = by_slug[slug]
                break
    return out


def event_links(links: list[dict], slugs: tuple[str, ...]) -> list[dict]:
    """The match pages of one league on its league page, once each."""
    out, seen = [], set()
    for link in links:
        m = _EVENT.match(link.get("href") or "")
        if not m or m.group(3) not in slugs or "?" in (link.get("href") or "") or m.group(2) in seen:
            continue
        seen.add(m.group(2))
        out.append({"event_id": m.group(2), "url": BASE + m.group(1), "league": m.group(3), "teams": m.group(4)})
    return out


def tie(teams: str, board: list[dict]) -> dict | None:
    """The board match an Oddset address ("<home>-<away>") is for: every split
    of its words into home and away is tried; only one board match may fit."""
    words = [w for w in teams.split("-") if w]
    found = {}
    for i in range(1, len(words)):
        m = import_odds.find_match(" ".join(words[:i]), " ".join(words[i:]), board)
        if m:
            found[m["key"]] = m
    return next(iter(found.values())) if len(found) == 1 else None


# ------------------------------------------------------------ what to read
PACES = {"hours": ("06:30", "23:00"), "league_every_hours": 6, "days_ahead": 3, "morning_from": "07:00",
         "morning_latest": "09:00", "before": {"3h": 180, "1h": 60}, "window": 20}
MATCHES_PER_ROUND = 6          # match pages per plan, so a busy morning is spread over several rounds
LAST_READ = pd.Timedelta(minutes=15)  # no match page is asked for closer to kick-off: it may show live odds by then
KINDS = ("competitions", "league", "match")


def _local(now: pd.Timestamp) -> pd.Timestamp:
    return now.tz_convert(tips_watch.TZ)


def _day(now: pd.Timestamp) -> str:
    return _local(now).strftime("%Y-%m-%d")


def _hm(now: pd.Timestamp) -> str:
    return _local(now).strftime("%H:%M")


def _in_hours(now: pd.Timestamp) -> bool:
    start, end = PACES["hours"]
    return start <= _hm(now) < end


def _upcoming(history, now: pd.Timestamp) -> list[dict]:
    """Board matches of the wanted leagues kicking off in the next days_ahead days."""
    end = now + pd.Timedelta(days=PACES["days_ahead"])
    return [m for m in history.board(days=PACES["days_ahead"] + 1, now=now)
            if m.get("competition") in WANTED and now + LAST_READ < pd.Timestamp(m["kickoff"]) < end]


def _league_url(st: dict, competition: str) -> str | None:
    url = st["oddset_leagues"].get(competition)
    shortcut = WANTED[competition]["shortcut"]
    if url is None and shortcut and st["last"].get("competitions"):
        url = BASE + shortcut
    return url


def _slot(history, m: dict, now: pd.Timestamp, done: set) -> str | None:
    kickoff = pd.Timestamp(m["kickoff"])
    window = pd.Timedelta(minutes=PACES["window"])
    for slot in ("1h", "3h"):
        at = kickoff - pd.Timedelta(minutes=PACES["before"][slot])
        if abs(now - at) <= window and (m["key"], slot) not in done:
            return slot
    if (m["key"], "morning") in done or _hm(now) < PACES["morning_from"]:
        return None
    if _hm(now) >= PACES["morning_latest"]:
        return "morning"
    sharp = history.sharp_for(m["key"])
    fresh = sharp and _day(pd.Timestamp(sharp["fetched_at"])) == _day(now)
    return "morning" if fresh else None


def reading_list(history, now: pd.Timestamp) -> list[dict]:
    """The Oddset pages the watcher should read now (after the Tips pages)."""
    st = tips_watch.state(history)
    if st["paused"] or st["oddset_off"] or tips_watch.under_maintenance(st, now):
        return []
    upcoming = _upcoming(history, now)
    wanted = sorted({m["competition"] for m in upcoming}, key=list(WANTED).index)
    items: list[dict] = []
    every = PACES["league_every_hours"] * 60
    if _in_hours(now):
        last = st["last"].get("competitions")
        never_today = last is None or _day(pd.Timestamp(last)) != _day(now)
        missing = any(_league_url(st, c) is None for c in wanted)
        if "competitions" not in st["kind_paused"] and (never_today or (missing and tips_watch._older(last, now, every))):
            items.append({"kind": "competitions", "url": COMPETITIONS_URL})
        if "league" not in st["kind_paused"]:
            for c in wanted:
                url = _league_url(st, c)
                if url and tips_watch._older(st["last"].get(f"league:{c}"), now, every):
                    items.append({"kind": "league", "competition": c, "url": url})
    if "match" not in st["kind_paused"]:
        events, done = history.oddset_events(), history.oddset_slots_done(_day(now))
        due = []
        for m in upcoming:
            ev = events.get(m["key"])
            if ev is None or st["match_fails"].get(m["key"], 0) >= tips_watch.UNREADABLE_LIMIT:
                continue
            slot = _slot(history, m, now, done)
            if slot:
                due.append({"kind": "match", "match_key": m["key"], "slot": slot, "url": ev["url"]})
        items += due[:MATCHES_PER_ROUND]
    return items


# ------------------------------------------------------------ readings
@tips_watch._locked
def take_competitions(history, links: list[dict], now: pd.Timestamp) -> dict:
    hrefs = [link.get("href") or "" for link in links]
    ok = any(_COMPETITION.match(h) for h in hrefs)
    st = tips_watch.state(history)
    if ok:
        st["oddset_leagues"] = league_urls(hrefs)
        history.set_watcher_state(st)
    tips_watch.read_done(history, "competitions", ok, now)
    return {"ok": ok, "leagues": sorted(st["oddset_leagues"])}


@tips_watch._locked
def take_league(history, competition: str, links: list[dict], now: pd.Timestamp) -> dict:
    """A league page: each match link tied to its board match and kept."""
    ok = bool(links)
    st = tips_watch.state(history)
    st["last"][f"league:{competition}"] = tips_watch._iso(now)
    tied, untied = [], 0
    if ok:
        board = [m for m in history.board(days=PACES["days_ahead"] + 1, now=now) if m.get("competition") == competition]
        for e in event_links(links, WANTED[competition]["slugs"]):
            m = tie(e["teams"], board)
            if m:
                tied.append({"match_key": m["key"], "event_id": e["event_id"], "url": e["url"], "league": e["league"]})
            else:
                untied += 1  # mostly later rounds, not on the board yet
        st["oddset_untied"][competition] = untied
    history.set_watcher_state(st)
    history.save_oddset_events(tied, tips_watch._iso(now))
    tips_watch.read_done(history, "league", ok, now)
    return {"ok": ok, "tied": len(tied), "untied": untied}


@tips_watch._locked
def take_match(history, match_key: str, slot: str, text: str, title: str, now: pd.Timestamp, price,
               refresh=None) -> dict:
    """A match page. `price(match, odds)` evaluates and stores the prices (the
    app's own evaluation); a page naming other teams stores nothing. A 3 h or
    1 h read with a price that would alert first asks `refresh(match, now)`
    (sharp_odds.confirm) for a fresh Pinnacle price: on "fetched" the page is
    priced again, on "fresh" or "fetched" it is judged, otherwise it is
    counted as not rechecked and nothing alerts. A morning read never alerts. A page
    read after kick-off shows live odds: nothing is stored or judged. A page
    of the right match with no odds drawn yet is asked for once more."""
    day, at = _day(now), tips_watch._iso(now)
    match = history.match(match_key)
    if match and now >= pd.Timestamp(match["kickoff"]):
        history.mark_oddset_read(match_key, slot, day, at, stored=False)
        return {"ok": False, "late": True, "markets": 0, "selections": None, "alerts": []}
    parsed = import_odds.parse_page(text, title) if text else {"home": None, "away": None, "odds": {}}
    same = bool(match and parsed["home"] and parsed["away"]
                and import_odds.find_match(parsed["home"], parsed["away"], [{**match, "neutral": bool(match.get("neutral"))}]))
    ok = same and bool(parsed["odds"])
    if same and not ok:
        st = tips_watch.state(history)
        retry = f"{match_key}|{slot}|{day}"
        if retry not in st["match_retry"]:
            st["match_retry"] = st["match_retry"][-50:] + [retry]
            history.set_watcher_state(st)
            return {"ok": False, "retry": True, "markets": 0, "selections": None, "alerts": []}
    history.mark_oddset_read(match_key, slot, day, at, stored=ok)
    selections, raised = None, []
    if ok:
        match = {**match, "neutral": bool(match.get("neutral"))}
        selections = price(match, parsed["odds"])
        if slot in CONFIRM_SLOTS and _could_alert(history, match_key, selections):
            got = refresh(match, now) if refresh else "failed"
            if got == "fetched":
                selections = price(match, parsed["odds"])
            if got in ("fresh", "fetched"):
                raised = judge(history, match, selections, now)
            else:
                _unconfirmed(history, now)
    _match_done(history, match_key, ok, now)
    return {"ok": ok, "markets": len(parsed["odds"]) if ok else 0, "selections": selections,
            "alerts": [a["key"] for a in raised]}


def _unconfirmed(history, now: pd.Timestamp) -> None:
    """One more would-be alert today without a fresh Pinnacle price."""
    st = tips_watch.state(history)
    day = _day(now)
    st["oddset_unconfirmed"] = {day: st["oddset_unconfirmed"].get(day, 0) + 1}
    history.set_watcher_state(st)


def _match_done(history, match_key: str, ok: bool, now: pd.Timestamp) -> None:
    """As tips_watch._coupon_done: a match unreadable three times is no longer
    read; match pages pause only after three different matches in a row."""
    st = tips_watch.state(history)
    st["match_fails"][match_key] = 0 if ok else st["match_fails"].get(match_key, 0) + 1
    failing = [] if ok else st["match_failing"]
    new = not ok and match_key not in failing
    st["match_failing"] = failing + [match_key] if new else failing
    if not ok and not new:
        st["last"]["match"] = tips_watch._iso(now)
    history.set_watcher_state(st)
    if ok or new:
        tips_watch.read_done(history, "match", ok, now)


@tips_watch._locked
def read_failed(history, kind: str, match_key: str | None, slot: str | None, competition: str | None,
                now: pd.Timestamp) -> None:
    """An Oddset page that didn't load keeps its pace (tips_watch.read_failed)."""
    if kind == "match" and match_key and slot:
        history.mark_oddset_read(match_key, slot, _day(now), tips_watch._iso(now), stored=False)
    if kind == "league" and competition:
        st = tips_watch.state(history)
        st["last"][f"league:{competition}"] = tips_watch._iso(now)
        history.set_watcher_state(st)
    done = (lambda: _match_done(history, match_key, False, now)) if kind == "match" and match_key else None
    tips_watch.read_failed(history, kind, None, now, done=done)


@tips_watch._locked
def set_off(history, off: bool) -> None:
    st = tips_watch.state(history)
    st["oddset_off"] = bool(off)
    history.set_watcher_state(st)


def view(history, now: pd.Timestamp) -> dict:
    """The Oddset part of the Watcher line."""
    st = tips_watch.state(history)
    today = [m for m in _upcoming(history, now) if _day(pd.Timestamp(m["kickoff"])) == _day(now)]
    events = history.oddset_events()
    lasts = [st["last"].get(k) for k in KINDS if st["last"].get(k)]
    return {"off": st["oddset_off"], "last": max(lasts) if lasts else None,
            "tied_today": sum(m["key"] in events for m in today), "wanted_today": len(today),
            "untied": sum(st["oddset_untied"].values()),
            "unconfirmed_today": st["oddset_unconfirmed"].get(_day(now), 0)}


# ------------------------------------------------------------ value
VALUE_BASES = ("sharp", "implied")   # judged against Pinnacle; the model's own view never alerts
MIN_EDGE = 0.03                      # value.Settings.min_edge: the board's bet rule
RAISE_STEP = 0.03                    # a market alerts again only when its value grew this much
CONFIRM_SLOTS = ("3h", "1h")         # the reads that may alert, on a fresh Pinnacle price
CONFIRM_MARGIN = 0.02                # how far a fresh Pinnacle price may lift an alerted market's value


def _picks(selections: list[dict] | None) -> list[dict]:
    """The selections worth a Value alert: recommended, judged against Pinnacle."""
    return [s for s in selections or [] if s.get("recommended") and s.get("basis") in VALUE_BASES]


def _could_alert(history, match_key: str, selections: list[dict] | None) -> bool:
    """Is a fresh Pinnacle price worth its credits: a pick not alerted yet, or
    one within CONFIRM_MARGIN of the RAISE_STEP that would alert it again."""
    for s in _picks(selections):
        last = history.last_value(match_key, s["market"])
        if last is None or s["ev"] >= last["ev"] + RAISE_STEP - CONFIRM_MARGIN - 1e-9:
            return True
    return False


def judge(history, match: dict, selections: list[dict] | None, now: pd.Timestamp) -> list[dict]:
    """The evaluated prices of a match page against the stored Pinnacle price
    (take_match has made sure it is fresh): a Value alert for each market worth
    betting, once, and again only when it is worth at least RAISE_STEP more.
    No Odds API call is made here."""
    picks = _picks(selections)
    if not picks:
        return []
    sharp = history.sharp_for(match["key"]) or {}
    raised = []
    for s in picks:
        last = history.last_value(match["key"], s["market"])
        if last and s["ev"] < last["ev"] + RAISE_STEP - 1e-9:
            continue
        base = f"value:{match['key']}:{s['market']}"
        n = 1 if last is None else int(last["alert_key"][len(base) + 1:] or 1) + 1  # value:<key>:<market>[:<n>]
        key = base if n == 1 else f"{base}:{n}"
        alert = alerts.value_alert(match, s, sharp.get("fetched_at") or tips_watch._iso(now), key, now)
        history.add_value({"match_key": match["key"], "market": s["market"], "odds": s["odds"], "ev": s["ev"],
                           "basis": s["basis"], "p": s["p_sharp"], "sharp_at": sharp.get("fetched_at"),
                           "alerted_at": tips_watch._iso(now), "alert_key": key})
        alerts.raise_alert(history, alert, now)
        raised.append(alert)
    return raised


def _later_p(prices: dict[str, float], market: str) -> float | None:
    probs = market_probabilities(prices)
    if probs.get(market) is not None:
        return float(probs[market])
    try:
        fitted = implied.grid(prices)
    except Exception:
        return None
    return markets(fitted[1]).get(market) if fitted else None


def tally(history, since: str) -> dict:
    """Did Pinnacle's next price still agree with each Value alert? The case
    for (or against) paying for fresher Pinnacle prices later."""
    rows = []
    for v in history.values(since):
        later = history.sharp_fetch_after(v["match_key"], v["sharp_at"]) if v["sharp_at"] else None
        p = _later_p(later["odds"], v["market"]) if later else None
        still = None if p is None else bool(p * v["odds"] - 1 >= MIN_EDGE)
        age = None if not v["sharp_at"] else (pd.Timestamp(v["alerted_at"]) - pd.Timestamp(v["sharp_at"])).total_seconds() / 3600
        rows.append({**v, "later_at": later["fetched_at"] if later else None, "later_p": p, "still_value": still,
                     "age_hours": age})
    ages = sorted(r["age_hours"] for r in rows if r["age_hours"] is not None)
    return {"alerts": len(rows), "checked": sum(r["still_value"] is not None for r in rows),
            "still_value": sum(r["still_value"] is True for r in rows),
            "median_age_hours": round(float(pd.Series(ages).median()), 2) if ages else None, "rows": rows}
