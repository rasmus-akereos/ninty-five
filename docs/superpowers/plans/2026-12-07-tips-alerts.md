# Tips alerts over ntfy (watcher build step 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The app can decide, store, list and send alerts through ntfy to the user's phone and laptop, proven end to end with the "coupon paid" alert and a test button.

**Architecture:** A new module `ninety_five/alerts.py` holds everything about alerts: settings, priority, texts, and sending to ntfy over HTTP. `HistoryStore` gets an `alerts` table and the settings (in `meta`). `app.py` raises the "coupon paid" alert where imported results settle coupons, serves the alerts and settings, and starts a five-minute timer that retries unsent alerts. The Tips tab gets an Alerts box. No watcher yet: that is step 2.

**Tech Stack:** Python 3.11+, FastAPI, sqlite3, `urllib.request` (as the rest of the app; no new dependency), plain JS in `static/index.html`, ntfy server (outside the repo).

**Spec:** `docs/superpowers/specs/2026-12-07-tips-watcher-design.md` (build order step 1; sections "Alert rules", "Sending", "On the page", "ntfy").

## Global Constraints

- Alerts go only to the ntfy server at `NINETY_FIVE_NTFY_URL` (e.g. `http://127.0.0.1:2586/ninety-five`: server address plus topic as the last path part). No other service, ever.
- Without `NINETY_FIVE_NTFY_URL` no alert is sent; alerts are still decided, stored and listed.
- An alert with a key already stored is not stored or sent again.
- A failed send is retried for up to one hour after the alert was created, then marked not delivered.
- Times of day (quiet hours) are Europe/Copenhagen; stored timestamps are UTC ISO strings with seconds, as elsewhere (`pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds")`).
- Defaults: budget 20 kr, minimum expected profit 10% of cost, judged 3 hours before closing, quiet hours 23:00–07:00, every kind on.
- Priorities (ntfy 1–5): quiet hours → 2; kinds `paid` and `trouble` → 2 always; `hedge` → 4; everything else → 3. (The spec says "lowest priority (no sound, no vibration)"; ntfy's 2 has no sound or vibration and, unlike 1, isn't tucked away under "other notifications".)
- An alert's text hints only: rounded amounts, no bets, stakes or odds.
- A problem with alerts never fails the request that caused it (a results import must succeed with ntfy down).
- Tests never touch the network: sending is always replaced in tests.
- Commit messages follow the repo's style: one plain sentence starting "Tips: …", ending with the `Co-Authored-By` line the session provides.
- Installing ntfy, `tailscale serve` and editing `.env` are outside the repo: ask the user before each (Task 6).

## Review Focus

1. ntfy is down when imported results settle a winning coupon: the import still answers 200 with `settled` counted, the alert is stored, and a later `deliver` sends it. (Task 4)
2. The same results are imported twice: one alert, sent once. (Tasks 2, 4)
3. Danish letters and "kr." in a coupon's name and text ("Nattens kampe · Århus", "1,240 kr.") arrive intact: the request body is UTF-8 JSON, nothing goes in HTTP headers. (Task 3)
4. Quiet hours cross midnight and are Copenhagen time: 22:30 UTC in December is 23:30 in Copenhagen and quiet; `quiet_from == quiet_to` means no quiet hours. (Task 1)
5. `NINETY_FIVE_NTFY_URL` is set but wrong (no topic, trailing slash, not a URL): nothing crashes, nothing is sent, and the page says ntfy isn't set up correctly. (Tasks 3, 5)

## File Structure

- Create `ninety_five/alerts.py`: settings, priority, alert texts, ntfy sending, retry timer.
- Modify `ninety_five/history.py`: `alerts` table, alert and settings methods.
- Modify `ninety_five/app.py`: three endpoints, the hook in `tips_results_import`, the timer in `lifespan`.
- Modify `ninety_five/static/index.html`: Alerts box on the Tips tab, `#tips-coupon=<id>` link.
- Create `tests/test_alerts.py`; modify `tests/test_app.py`.
- Create `deploy/ntfy-server.yml`, `docs/notifications.md`; modify `.env.example`, `README.md`.

---

### Task 1: Alert settings, priority and texts

**Files:**
- Create: `ninety_five/alerts.py`
- Test: `tests/test_alerts.py`

**Interfaces:**
- Produces:
  - `KINDS = ("hedge", "worth_playing", "new_coupons", "all_right", "paid", "trouble", "test")`
  - `DEFAULTS: dict` = `{"budget": 20.0, "min_profit_pct": 0.10, "judge_hours": 3.0, "quiet_from": "23:00", "quiet_to": "07:00", "kinds": {k: True for every kind except "test"}, "muted_coupons": []}`
  - `settings(stored: dict | None) -> dict`: `DEFAULTS` overlaid with `stored` (`kinds` merged key by key).
  - `checked(patch: dict) -> dict`: the patch with only known keys, values validated and normalised; raises `ValueError` with a sentence for the page on a bad value (`budget > 0`, `0 <= min_profit_pct <= 1`, `0 < judge_hours <= 24`, times `HH:MM`, `kinds` a dict of known kinds to bools, `muted_coupons` a list of strings).
  - `priority(kind: str, at: pd.Timestamp, s: dict) -> int`
  - `paid_alert(coupon: dict, outcomes: list[str], paid: float) -> dict | None`: `{"key": f"paid:{coupon['id']}", "kind": "paid", "title": str, "body": str, "coupon_id": int}`, or `None` when `paid <= 0`. `coupon` is a row from `HistoryStore.tips_coupon`.
  - `test_alert(at: pd.Timestamp) -> dict`: key `f"test:{at.isoformat(timespec='seconds')}"`, kind `"test"`, title `"ninety-five: test alert"`, body `"If you can read this on the phone and the laptop, alerts work."`, `coupon_id` `None`.

- [ ] **Step 1: Write the failing tests**

```python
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
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_alerts.py -q`
Expected: FAIL, `ImportError: cannot import name 'alerts'`.

- [ ] **Step 3: Write `ninety_five/alerts.py` with the interfaces above**

Module docstring in the style of `tips.py` (a "Why" that says: the app decides when there is something to do and sends a hint to the user's own ntfy server; the detail stays in the app). "N of M right" is the best row of the coupon: for each match 1 if the outcome is among its signs, summed (with halv- and helgarderinger one row has that many right). Amounts: rounded to whole kroner, thousands with a comma. Quiet hours: convert `at` to `Europe/Copenhagen`, compare `HH:MM`; from > to means the span crosses midnight; `quiet_to` itself is outside.

- [ ] **Step 4: Run the tests and see them pass**

Run: `.venv/bin/python -m pytest tests/test_alerts.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add ninety_five/alerts.py tests/test_alerts.py
git commit -m "Tips: alert settings, how loudly each kind of alert arrives (quiet hours in Danish time) and the text for a coupon that paid"
```

---

### Task 2: Alerts and their settings are stored

**Files:**
- Modify: `ninety_five/history.py` (`SCHEMA`: after `tips_results`; methods: after `tips_results()`)
- Test: `tests/test_alerts.py`

**Interfaces:**
- Produces (on `HistoryStore`):
  - table `alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, coupon_id INTEGER, priority INTEGER NOT NULL, created_at TEXT NOT NULL, delivered_at TEXT, failed INTEGER NOT NULL DEFAULT 0, last_error TEXT)`, each column with a comment as the other tables have.
  - `add_alert(alert: dict, priority: int, at: str) -> int | None`: the new id, or `None` when the key is already stored (`INSERT OR IGNORE`, `rowcount`).
  - `alerts(limit: int = 30) -> list[dict]`: newest first; each with `"state"`: `"delivered"`, `"failed"` or `"waiting"`.
  - `undelivered_alerts() -> list[dict]`: `delivered_at IS NULL AND failed = 0`, oldest first.
  - `mark_alert(alert_id: int, delivered_at: str | None = None, failed: bool = False, error: str | None = None) -> None`
  - `alert_settings() -> dict | None` and `set_alert_settings(s: dict) -> None`: JSON under `meta` key `alert_settings`.

- [ ] **Step 1: Write the failing tests** (append to `tests/test_alerts.py`)

```python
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
```

- [ ] **Step 2: Run and see them fail**

Run: `.venv/bin/python -m pytest tests/test_alerts.py -q`
Expected: FAIL, `AttributeError: 'HistoryStore' object has no attribute 'add_alert'`.

- [ ] **Step 3: Add the table and the six methods to `ninety_five/history.py`**

Follow `log_tips` / `save_tips_results` for style (one `with self._conn()` per method). `CREATE TABLE IF NOT EXISTS` in `SCHEMA` is enough: an existing database gets the table at the next start.

- [ ] **Step 4: Run the tests and see them pass**

Run: `.venv/bin/python -m pytest tests/test_alerts.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add ninety_five/history.py tests/test_alerts.py
git commit -m "Tips: alerts are stored once per thing they are about, with whether they were delivered, and the alert settings are kept"
```

---

### Task 3: Sending to ntfy, with retry

**Files:**
- Modify: `ninety_five/alerts.py`
- Test: `tests/test_alerts.py`

**Interfaces:**
- Consumes: Task 1 (`settings`, `priority`), Task 2 (`add_alert`, `undelivered_alerts`, `mark_alert`, `alert_settings`).
- Produces:
  - `RETRY_FOR = pd.Timedelta(hours=1)`
  - `config() -> dict`: `{"server": str | None, "topic": str | None, "public": str | None, "problem": str | None}` from `NINETY_FIVE_NTFY_URL` and `NINETY_FIVE_PUBLIC_URL`, read from the environment and then `.env` (the way `sharp_odds.api_key` reads `fixtures.ENV_FILE`). `server` is scheme and host (and port), `topic` the last path part; a trailing slash is ignored. A value that isn't `http(s)://host[:port]/topic` gives `server` and `topic` `None` and `problem` a sentence (`"NINETY_FIVE_NTFY_URL should look like http://127.0.0.1:2586/ninety-five"`). Unset: all `None`, no problem.
  - `_post(server: str, payload: dict) -> None`: `POST server` with the payload as UTF-8 JSON, `Content-Type: application/json`, timeout 10 s; raises on any failure or non-2xx. The only function that touches the network.
  - `payload(alert: dict, cfg: dict) -> dict`: `{"topic", "title", "message", "priority"}` plus `"click"`: `f"{public}/#tips-coupon={coupon_id}"` when both are known, `public` alone when only that is, left out otherwise (`public` without a trailing slash).
  - `deliver(history, now: pd.Timestamp) -> int`: sends every undelivered alert; returns how many were delivered. Not configured: does nothing and returns 0 (alerts stay waiting). A send that raises: `mark_alert(error=type name)`; and when `now - created_at > RETRY_FOR`, `failed=True`. Never raises.
  - `raise_alert(history, alert: dict | None, now: pd.Timestamp) -> int | None`: `None` for `alert is None`, for a kind switched off in the settings (`"test"` can't be switched off), and for a key already stored; otherwise stores it with its priority, calls `deliver`, and returns the id. Never raises.

- [ ] **Step 1: Write the failing tests** (append)

```python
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
    alerts._post("http://127.0.0.1:2586", {"topic": "t", "title": "Århus", "message": "1,240 kr."})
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


@pytest.mark.parametrize("url", ["http://127.0.0.1:2586", "http://127.0.0.1:2586/", "ninety-five", "ftp://x/y"])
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
```

- [ ] **Step 2: Run and see them fail**

Run: `.venv/bin/python -m pytest tests/test_alerts.py -q`
Expected: FAIL, `AttributeError: module 'ninety_five.alerts' has no attribute 'raise_alert'`.

- [ ] **Step 3: Implement `config`, `_post`, `payload`, `deliver`, `raise_alert` in `ninety_five/alerts.py`**

`import urllib.request` at module level (the test patches `alerts.urllib.request.urlopen`). `json.dumps(payload).encode("utf-8")`. `raise_alert` and `deliver` catch `Exception` around everything that can fail and log a warning with the `ninety_five` logger.

- [ ] **Step 4: Run the tests and see them pass**

Run: `.venv/bin/python -m pytest tests/test_alerts.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add ninety_five/alerts.py tests/test_alerts.py
git commit -m "Tips: alerts are sent to the ntfy server named in .env, with a link to the coupon; a failed send is retried for an hour, and without ntfy alerts are only stored"
```

---

### Task 4: The app raises, serves and retries alerts

**Files:**
- Modify: `ninety_five/alerts.py` (the timer)
- Modify: `ninety_five/app.py` (`lifespan`, `tips_results_import`, new endpoints after the Tips ones)
- Test: `tests/test_app.py`, `tests/test_alerts.py`

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces:
  - `alerts.start(history, wake: float = 300, stop: threading.Event | None = None) -> threading.Thread | None`: a daemon thread calling `deliver(history, now)` every `wake` seconds; `None` (not started) when `NINETY_FIVE_SCHEDULER=0`, as `scheduler.start`. Started in `lifespan` after `scheduler.start`.
  - `POST /api/tips/results`: after the settle loop, for each `(coupon_id, outcomes, paid)` with `paid > 0`: `alerts.raise_alert(history, alerts.paid_alert(history.tips_coupon(coupon_id), outcomes, paid), now)`. The response gains `"alerts": <how many were raised>`.
  - `GET /api/alerts` → `{"alerts": history.alerts(), "settings": alerts.settings(history.alert_settings()), "delivery": {"configured": bool, "problem": str | None}}`
  - `PUT /api/alerts/settings` (body: any JSON object) → the merged settings; stores `stored | alerts.checked(body)` with `kinds` merged key by key; `ValueError` → 400 with the sentence.
  - `POST /api/alerts/test` → `{"alert": <the stored row>}` after `raise_alert(history, alerts.test_alert(now), now)`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_app.py`, after `test_importing_results_settles_played_coupons`, which is the model (add `from ninety_five import alerts` to the imports). The existing `test_tips_results_are_imported_and_summed_up` compares the whole answer: add `"alerts": 0` to the dict it expects.

```python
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
```

In `tests/test_alerts.py`:

```python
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
```

- [ ] **Step 2: Run and see them fail**

Run: `.venv/bin/python -m pytest tests/test_app.py tests/test_alerts.py -q`
Expected: the new tests FAIL (404 on `/api/alerts`, `KeyError: 'alerts'`, no `alerts.start`).

- [ ] **Step 3: Implement `alerts.start`, the hook in `tips_results_import`, the three endpoints and the `lifespan` line**

`alerts.start` mirrors `scheduler.start` (thread name `ninety-five-alerts`). Add `alerts` to the `from . import (...)` line in `app.py`.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass (463 before this plan, plus the new ones).

- [ ] **Step 5: Commit**

```bash
git add ninety_five/alerts.py ninety_five/app.py tests/test_app.py tests/test_alerts.py
git commit -m "Tips: results that pay a played coupon raise an alert with the amount; the app lists alerts, keeps their settings, sends a test alert and retries unsent ones every five minutes"
```

---

### Task 5: The Alerts box on the Tips tab

**Files:**
- Modify: `ninety_five/static/index.html` (markup at the top of `#tab-tips`, above the coupon settings; script next to the other Tips functions; `handleImport` for the link)

**Interfaces:**
- Consumes: `GET /api/alerts`, `PUT /api/alerts/settings`, `POST /api/alerts/test` (Task 4); the played-coupons table in `#tips-log` (each coupon row gets `id="tips-coupon-<id>"`).

- [ ] **Step 1: Add the box**

A `<div id="tips-alerts">` holding:
- a heading line "Alerts" with, to the right, the delivery state: nothing when configured; "Not sent anywhere yet: ntfy isn't set up (docs/notifications.md)" when `configured` is false and there is no problem; the `problem` sentence otherwise;
- the latest 10 alerts, newest first: time (Copenhagen, `HH:MM`, with the date when not today), title, body, and an "Open" link to `#tips-coupon=<id>` when there is a coupon; a waiting alert is marked "not sent yet", a failed one "not delivered";
- "No alerts yet." when empty;
- a `<details>` "Alert settings": quiet hours from/to (two `type="time"` inputs), a checkbox for the "paid" kind labelled "A played coupon paid", and a "Send a test alert" button. A change saves at once with `PUT`; a 400 shows its sentence in the box.

Only the settings this step uses are shown; the others arrive with the rules that use them (steps 2 and 3). Style with the classes the Tips tab already uses (`note`, `muted`, `small`, `scroll`); it must fit the phone layout (one column, no horizontal scroll).

- [ ] **Step 2: Load and refresh**

`loadTipsAlerts()` is called when the Tips tab is shown, after a results import is stored (where `loadTipsKinds()` is called today), after the test button, and every 60 s while the Tips tab is the visible one.

- [ ] **Step 3: The link from an alert**

In `handleImport`, before the `#import=` check: a hash `#tips-coupon=<digits>` shows the Tips tab, waits for the played-coupons table to load, scrolls the row `tips-coupon-<id>` into view and gives it a highlight for a few seconds, then clears the hash with `history.replaceState`. A coupon that isn't there (deleted): just show the Tips tab. The same must work when the app is already open and the hash changes (`hashchange` listener).

- [ ] **Step 4: Check in the browser**

Run the app on a spare port against a copy of the data, so the real service and data are untouched:

```bash
mkdir -p "$SCRATCH/n95" && cp data/bets.sqlite "$SCRATCH/n95/"
```

Start it the way the tests point the stores at another file (see how `DB_PATH` is set in `store.py` / `history.py`; if it can only be changed by environment or code, say so and use what exists). Then with the browser tools: open the Tips tab at desktop width and at 390 px; the box shows "No alerts yet." and the "not set up" line; press "Send a test alert": it is listed as "not sent yet"; change quiet hours and reload: they are kept; open `/#tips-coupon=<an existing id>`: the row is scrolled to and highlighted. No errors in the console.
Expected: all of the above, and the rest of the Tips tab unchanged.

- [ ] **Step 5: Run the suite and commit**

Run: `.venv/bin/python -m pytest -q` (expected: all pass)

```bash
git add ninety_five/static/index.html
git commit -m "Tips: an Alerts box on the Tips tab lists the latest alerts and whether they were delivered, with quiet hours, a test alert, and links from an alert straight to its coupon"
```

---

### Task 6: ntfy on vonNeumann, phone and laptop

**Files:**
- Create: `deploy/ntfy-server.yml`, `docs/notifications.md`
- Modify: `.env.example`, `README.md` (a line under the phone-access part pointing at `docs/notifications.md`)

Everything in steps 3–5 changes the machine outside the repo. **Ask the user before each of them**, saying what the command does; do not run any of them on an earlier, general go-ahead.

- [ ] **Step 1: Read ntfy's documentation first**

From docs.ntfy.sh, confirm and note in `docs/notifications.md` what is true for the current version: (a) the install method for Ubuntu/Debian and the service name; (b) the config keys for the listen address and base URL; (c) publishing as JSON to the server root with `topic`, `title`, `message`, `priority`, `click`; (d) that the Android app delivers instantly from a self-hosted server without Firebase (its "instant delivery" setting) and what the user has to switch on; (e) whether the web app notifies only while a tab is open when web push is off. If (c) differs, fix `alerts.payload`/`_post` and their tests. If (e) differs from the spec's "alerts arrive while that tab is open", tell the user what was found before going on.

- [ ] **Step 2: Write the config and the guide**

`deploy/ntfy-server.yml`: listen on `127.0.0.1:2586` only; base URL the tailnet address with ntfy's port (`https://vonneumann.<tailnet>.ts.net:8443`); web push not configured; no upstream server; message cache on (so a phone that was offline gets what it missed, for 12 hours). Comments say why, as `deploy/ninety-five.service` does.

`docs/notifications.md`, in the style of `docs/phone-access.md`: what it is and that nothing leaves the tailnet; once on the PC (install, config, `tailscale serve --bg --https=8443 2586`, the two lines in `.env`, restart the app; "never `tailscale funnel`"); once on the phone (ntfy from the Play Store, "use another server", the tailnet address, topic `ninety-five`, instant delivery, battery setting if the docs call for it); once on the laptop (open the address, subscribe, allow notifications, pin the tab; alerts arrive while it is open); how to test (the "Send a test alert" button); what to check when nothing arrives.

`.env.example`: add, commented like the existing line,
```
# Alerts (docs/notifications.md): the ntfy server and topic, and the app's own tailnet address for links.
NINETY_FIVE_NTFY_URL=
NINETY_FIVE_PUBLIC_URL=
```

- [ ] **Step 3: Install and start ntfy** (ask first)

Install by the documented method, put `deploy/ntfy-server.yml` in place as its config, enable and start the service.
Verify: `curl -s http://127.0.0.1:2586/v1/health` → `{"healthy":true}`.

- [ ] **Step 4: Publish it inside the tailnet** (ask first)

`tailscale serve --bg --https=8443 2586`
Verify: `tailscale serve status` lists both the app and `:8443`; nothing under Funnel.

- [ ] **Step 5: Point the app at it** (ask first)

Add the two lines to `.env` (`NINETY_FIVE_NTFY_URL=http://127.0.0.1:2586/ninety-five`, `NINETY_FIVE_PUBLIC_URL=` the address from `tailscale serve status`), then `systemctl --user restart ninety-five`.
Verify: `curl -s http://127.0.0.1:8000/api/alerts` shows `"configured": true`.

- [ ] **Step 6: End to end, with the user**

The user subscribes on the phone and the laptop following `docs/notifications.md`, then presses "Send a test alert". Expected: it arrives on both, the Alerts box shows it delivered, and tapping it on the phone opens the app. Stop ntfy (`systemctl stop`, ask first), send another test: listed "not sent yet"; start ntfy: it arrives within five minutes. Correct the guide wherever the user had to do something it didn't say.

- [ ] **Step 7: Commit**

```bash
git add deploy/ntfy-server.yml docs/notifications.md .env.example README.md
git commit -m "Tips: how alerts reach the phone and the laptop: an ntfy server on the PC, inside the tailnet only, with a guide for setting up both devices"
```
