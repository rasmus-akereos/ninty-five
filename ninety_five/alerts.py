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

import json
import logging
import os
import re
import threading
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

import pandas as pd

from . import fixtures

TZ = ZoneInfo("Europe/Copenhagen")
KINDS = ("hedge", "value", "worth_playing", "new_coupons", "all_right", "paid", "trouble", "test")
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
RETRY_FOR = pd.Timedelta(hours=1)      # a send that keeps failing is given up after this
NTFY_URL, PUBLIC_URL = "NINETY_FIVE_NTFY_URL", "NINETY_FIVE_PUBLIC_URL"
log = logging.getLogger("ninety_five")
_TOPIC = re.compile(r"^[-_A-Za-z0-9]{1,64}$")
_sending = threading.Lock()            # one delivery at a time: two at once would send an alert twice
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
    return LOUD if kind in ("hedge", "value") else NORMAL  # both: the odds may move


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


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _hm(iso: str) -> str:
    return pd.Timestamp(iso).tz_convert(TZ).strftime("%H:%M")


def new_coupons_alert(coupons: list[dict]) -> dict:
    """Coupons the watcher saw for the first time, all in one alert. Coupons
    with the same name are told together ("Aftentips Tips 4, 6 and 8")."""
    groups: dict[str, list[str]] = {}
    for c in coupons:
        groups.setdefault(c.get("name") or "", []).append(c.get("game") or "Tips")
    labels = []
    for name, games in groups.items():
        numbers = [g.split()[-1] for g in games]
        labels.append(" ".join(x for x in (name, f"Tips {_and(numbers)}") if x)
                      if all(g.lower().startswith("tips ") for g in games) else " ".join(x for x in (name, _and(games)) if x))
    times = sorted(c["closes"] for c in coupons if c.get("closes"))
    closing = f", closing {_hm(times[0])}" if times else ""
    head = f"{len(coupons)} new coupons" if len(coupons) > 1 else "New coupon"
    return {"key": "new:" + ",".join(str(i) for i in sorted(c["id"] for c in coupons)), "kind": "new_coupons",
            "title": "New Tips coupons" if len(coupons) > 1 else "New Tips coupon",
            "body": f"{head}: {'; '.join(labels)}{closing}.", "coupon_id": None}


def worth_playing_alert(coupon: dict, profit: float, cost: float) -> dict:
    """An open coupon, close to closing, whose suggestion within the budget
    looks worth more than it costs."""
    label = _label(coupon)
    return {"key": f"worth:{coupon['id']}", "kind": "worth_playing", "title": f"{label}: worth playing",
            "body": f"{label} closes {_hm(coupon['closes'])}. A {_kr(cost)} coupon looks worth about +{_kr(profit)}",
            "coupon_id": None, "open_id": coupon["id"]}


def _market_label(market: str, match: dict) -> str:
    fixed = {"1": f"{match['home']} to win", "X": "draw", "2": f"{match['away']} to win",
             "BTTS Yes": "both teams to score", "BTTS No": "not both teams to score"}
    if market in fixed:
        return fixed[market]
    side, _, line = market.partition(" ")
    if side in ("Over", "Under") and line:
        return f"{side.lower()} {line} goals"
    return market


def value_alert(match: dict, sel: dict, sharp_at: str, key: str, now: pd.Timestamp | None = None) -> dict:
    """An Oddset price above the stored Pinnacle price (oddset_watch.judge): a
    hint, so the user opens the match and checks the odds still stand. With
    `now`, it says how old Pinnacle's price is."""
    teams = f"{match['home']} – {match['away']}"
    age = "" if now is None else f", {max(int((now - pd.Timestamp(sharp_at)).total_seconds() // 60), 0)} min old"
    body = (f"{teams}: {_market_label(sel['market'], match)} at {sel['odds']:.2f}, about +{round(sel['ev'] * 100)}% "
            f"(Pinnacle {_hm(sharp_at)}{age}). Starts {_hm(match['kickoff'])}.")
    if sel.get("basis") == "implied":
        body += " Goals line priced from Pinnacle's goal expectation."
    return {"key": key, "kind": "value", "title": f"Value: {teams}", "body": body, "coupon_id": None,
            "match_key": match["key"]}


_TROUBLE = {
    "blocked": ("stopped", "Reading Danske Spil stopped: {}. Resume in the app when you've looked."),
    "unreadable": ("pages can't be read", "{} pages can't be read any more; the others go on."),
    "silent": ("silent", "The watcher has been silent since {}."),
}


def trouble_alert(cause: str, detail: str, when: str) -> dict:
    """The watcher is blocked, can't read a kind of page, or has gone quiet.
    `when` makes the key: a day for blocked and unreadable (once a day per
    cause), the last heartbeat for silent (once per silence)."""
    title, body = _TROUBLE[cause]
    return {"key": f"trouble:{cause}:{when}", "kind": "trouble", "title": f"ninety-five watcher: {title}",
            "body": body.format(detail), "coupon_id": None}


def test_alert(at: pd.Timestamp) -> dict:
    """An alert that only proves the phone and the laptop are reached."""
    return {"key": f"test:{at.isoformat(timespec='seconds')}", "kind": "test", "title": "ninety-five: test alert",
            "body": "If you can read this on the phone and the laptop, alerts work.", "coupon_id": None}


# ----------------------------------------------------------------- sending
def _env(name: str) -> str | None:
    """A setting from the environment, else from the project's .env."""
    if os.environ.get(name):
        return os.environ[name].strip()
    if fixtures.ENV_FILE.exists():
        for line in fixtures.ENV_FILE.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() == name and v.strip():
                return v.strip().strip('"').strip("'")
    return None


def config() -> dict:
    """Where alerts go: the ntfy server and topic (NINETY_FIVE_NTFY_URL is
    the server's address with the topic as the last part of the path) and
    the app's own address for links. `problem` says what is wrong with an
    address that is set but can't be used."""
    public = (_env(PUBLIC_URL) or "").rstrip("/") or None
    raw = _env(NTFY_URL)
    if not raw:
        return {"server": None, "topic": None, "public": public, "problem": None}
    try:
        u = urllib.parse.urlsplit(raw)
        topic = u.path.strip("/")
        # .port raises on a port that isn't a number; ntfy's topics are letters, digits, - and _.
        ok = u.scheme in ("http", "https") and bool(u.hostname) and u.port != 0 and bool(_TOPIC.match(topic))
    except ValueError:
        ok = False
    if not ok:
        return {"server": None, "topic": None, "public": public,
                "problem": f"{NTFY_URL} should look like http://127.0.0.1:2586/ninety-five"}
    return {"server": f"{u.scheme}://{u.netloc}", "topic": topic, "public": public, "problem": None}


def _post(server: str, payload: dict) -> None:
    """Hand one message to ntfy (its JSON form, so Danish letters need no
    header encoding). Raises when ntfy doesn't take it."""
    req = urllib.request.Request(server, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        if not 200 <= resp.status < 300:
            raise OSError(f"ntfy answered {resp.status}")


def payload(alert: dict, cfg: dict) -> dict:
    out = {"topic": cfg["topic"], "title": alert["title"], "message": alert["body"], "priority": alert["priority"]}
    if cfg["public"]:
        out["click"] = (f"{cfg['public']}/#tips-coupon={alert['coupon_id']}" if alert.get("coupon_id")
                        else f"{cfg['public']}/#tips-open={alert['open_id']}" if alert.get("open_id")
                        else f"{cfg['public']}/#match={alert['match_key']}" if alert.get("match_key") else cfg["public"])
    return out


def deliver(history, now: pd.Timestamp) -> int:
    """Send every alert still waiting; returns how many ntfy took. A send
    that fails is tried again at the next call, for an hour. Never raises."""
    sent = 0
    try:
        cfg = config()
        if not cfg["server"]:
            return 0
        with _sending:
            sent = _deliver(history, now, cfg)
    except Exception as exc:
        log.warning("alerts could not be sent: %s", exc)
    return sent


def _deliver(history, now: pd.Timestamp, cfg: dict) -> int:
    sent = 0
    for a in history.undelivered_alerts():
        try:
            _post(cfg["server"], payload(a, cfg))
        except Exception as exc:
            gave_up = now - pd.Timestamp(a["created_at"]) > RETRY_FOR
            history.mark_alert(a["id"], failed=gave_up, error=type(exc).__name__)
            log.warning("alert %s not sent (%s)%s", a["key"], type(exc).__name__, ": given up" if gave_up else "")
            continue
        history.mark_alert(a["id"], delivered_at=now.isoformat(timespec="seconds"))
        sent += 1
    return sent


def raise_alert(history, alert: dict | None, now: pd.Timestamp) -> int | None:
    """Store an alert and send it. None when there is nothing to raise: no
    alert, its kind switched off, or one with its key raised before. Never
    raises: an alert must not break what caused it."""
    if alert is None:
        return None
    try:
        s = settings(history.alert_settings())
        if not s["kinds"].get(alert["kind"], True):
            return None
        new_id = history.add_alert(alert, priority(alert["kind"], now, s), now.isoformat(timespec="seconds"))
    except Exception as exc:
        log.warning("alert %s could not be stored: %s", alert.get("key"), exc)
        return None
    if new_id is not None:
        deliver(history, now)
    return new_id


def start(history, wake: float = 300, stop: threading.Event | None = None) -> threading.Thread | None:
    """Start the thread that sends alerts still waiting and checks that the
    watcher isn't silent, every five minutes (None when background work is switched off with NINETY_FIVE_SCHEDULER=0)."""
    if os.environ.get("NINETY_FIVE_SCHEDULER", "1") == "0":
        return None
    stop = stop or threading.Event()

    def loop() -> None:
        from . import tips_watch  # imports this module

        while not stop.is_set():
            now = pd.Timestamp.now(tz="UTC")
            try:  # silence is the one thing no data announces: look for it here
                tips_watch.check_silence(history, now)
            except Exception as exc:
                log.warning("could not check the watcher's heartbeat: %s", exc)
            deliver(history, now)
            stop.wait(wake)

    t = threading.Thread(target=loop, name="ninety-five-alerts", daemon=True)
    t.start()
    return t
