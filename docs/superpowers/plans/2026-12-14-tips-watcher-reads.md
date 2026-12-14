# The watcher reads Tips (watcher build step 2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A separate `ninety-five watch` service reads Danske Spil's open Tips coupons, their pages and the results page by itself, hands them to the app, which stores them, settles played coupons and raises "new coupons", "worth playing" and "watcher trouble" alerts.

**Architecture:** The watcher (`ninety_five/watch.py`) drives the installed Chrome headless through Playwright, holds no betting logic and never opens the database: each round it asks the app for a reading list, reads each item, posts what it read, and reports a heartbeat. The app side (`ninety_five/tips_watch.py`) parses the list cards, decides what is due, stores readings (`tips_open` table, watcher state in `meta`), judges open coupons with the existing `tips.analyse`, and raises alerts through `alerts.raise_alert`. The results page is read in the browser by the same JavaScript the results bookmark uses, moved into its own file.

**Tech Stack:** Python 3.11+, FastAPI, sqlite3, Playwright (optional extra `watch`, `channel="chrome"`), plain JS in `static/`.

**Spec:** `docs/superpowers/specs/2026-12-07-tips-watcher-design.md` (build order step 2; sections "The watcher", "The app", "Alert rules", "On the page"). Step 1 (alerts) is merged; step 3 (hedges, scores, Oddset odds) is not part of this plan.

## What the trial run of 2026-12-14 found (real pages, saved in `tests/data/`)

- Headless Chrome (`channel="chrome"`, `locale="da-DK"`, `timezone_id="Europe/Copenhagen"`) gets every page with HTTP 200 and no bot check.
- Consent dialog buttons: "Fravælg alle", "Tillad valgte", "Accepter alle". Clicking "Fravælg alle" closed it; the choice is kept in the persistent profile (no dialog on the next run).
- danskespil.dk/tips: each coupon is an `<a href="/tips/kupon/<id>/<code>/<slug>">` whose `innerText` is the card, e.g. `"Garanti til enlig 13'er\n \n150.000\xa0kr.\nI dag 17:55\nMandagstips\nTips 13"` or `"7.500\xa0kr.\nLukket\nNHL\nTips 4"`. Saved as `tests/data/danskespil_tips_list.json` (`[{"href", "text"}]`). Only "I dag HH:MM" and "Lukket" were seen; other day formats are not known yet.
- A coupon page: `tips.parse_page(main.innerText, title)` already reads it (13 matches, odds, crowd) once "Andre tippere %" is on. The switch: click "Kuponindstillinger", then the hidden `<input type=checkbox>` inside `label:has(span:text-is('Andre tippere %'))` must be clicked from the page (`el.click()`), not with Playwright's click. It is off again on every page load. Saved: `danskespil_tips_coupon_crowd.txt` (on), `danskespil_tips_coupon_plain.txt` (off). The coupon page has no "Indsats per række" line (`stake` is None).
- danskespil.dk/tips/resultater: the bookmark's selectors (`[class^=resultedPoolDetails-]`, `[class*=poolsResultEventRowOutcomeName]`, `winPools`) work headless; panels open on click. Saved with three panels opened and scripts stripped: `danskespil_tips_results.html`.
- The page's own scripts call `danskespil.dk/dli/scapi/...` (robots.txt: `Disallow: /*api*`) and `content.sb.danskespil.dk/content-service/api/v1/q/pools/` (no robots.txt). The watcher only loads `/tips`, `/tips/kupon/...` and `/tips/resultater`, all allowed, and reads what is shown.

## Global Constraints

- Public pages only, never logged in, through a real browser (the installed `/usr/bin/google-chrome`, headless, its ordinary identity), never calls to Danske Spil's data feeds.
- One page at a time, `PAUSE_SECONDS = 5` between pages.
- A block (HTTP 403/429, a captcha or bot check, a login wall, the consent dialog not closing) stops all reading of Danske Spil at once; no retry by itself; a "watcher trouble" alert; the user resumes from the app.
- The watcher holds no betting logic, never opens the database, and talks to the app only over HTTP at `NINETY_FIVE_APP_URL` (default `http://127.0.0.1:8000`).
- A fault in the watcher never affects the board: the app's endpoints for the watcher validate their input and never raise on odd readings; the app runs fine with the watcher stopped.
- Paces (one dict, `tips_watch.PACES`): list 07:00–23:30 every 30 min; an open coupon's page every 60 min, every 15 min in its last 3 hours; results at 07:30 and 16:00, and every 30 min from 2 h to 12 h after an unsettled played coupon's closing time.
- Unreadable: the same kind of page unreadable 3 rounds in a row pauses that kind and sends one "watcher trouble" alert per kind per day. Other kinds go on.
- Silent: no heartbeat for 20 min while reading is due (07:00–23:30) and the watcher isn't paused → one alert per silence.
- No Odds API credits are spent automatically: judging uses stored Pinnacle prices (`tips.pinnacle(..., fetch=False)`), else Danske Spil's odds without margin.
- Times of day are Europe/Copenhagen; stored timestamps are UTC ISO strings with seconds.
- Tests never touch the network. Browser tests load saved pages with `page.set_content` and are skipped when Playwright or Chrome is missing.
- Commit messages: one plain sentence starting "Tips: …", ending with the session's `Co-Authored-By` line.
- Installing and enabling the systemd unit is outside the repo: ask the user first (Task 8).

## Review Focus

1. A card whose closing time isn't "I dag HH:MM" (e.g. "I morgen 12:55", "tir. 15. dec. 18:25", or something unknown): known forms parse; an unknown one gives `closes=None`, the coupon is still stored and listed, its page is read at the 60-minute pace, and it is never judged "worth playing". (Task 1)
2. The very first list reading (empty `tips_open`) stores every coupon without a "new coupons" alert; the next reading with one new coupon alerts once; reading the same list again alerts nothing. (Task 3)
3. A coupon page read with "Andre tippere %" still off (switch not found): stored, counted unreadable, not judged, not crashing. (Tasks 3, 6)
4. The app restarts or is down mid-round: the watcher waits and retries without reading Danske Spil meanwhile, and doesn't lose its place or double-post a block. (Task 6)
5. A coupon that closes while the watcher is paused or silent: no "worth playing" alert after closing time. (Task 3)

## File Structure

- Create `ninety_five/tips_watch.py`: list-card and closing-time parsing, paces and the reading list, coupon judging, the rules that turn readings into alerts, watcher state helpers.
- Create `ninety_five/watch.py`: the watcher process (Playwright reading, block detection, HTTP client, loop).
- Create `ninety_five/static/tips_results_read.js`: the results-page reader, shared by the bookmark and the watcher.
- Modify `ninety_five/alerts.py`: texts for new coupons, worth playing and trouble; click link for an open coupon; the silence check in the timer.
- Modify `ninety_five/history.py`: `tips_open` table, `alerts.open_id` column, watcher state.
- Modify `ninety_five/app.py`: watcher endpoints, open-coupon endpoints, results import as a shared function, route for the JS file.
- Modify `ninety_five/cli.py`: `watch` command.
- Modify `ninety_five/static/index.html`: Watcher box and Open coupons list; bookmark built from the shared reader.
- Modify `pyproject.toml` (extra `watch = ["playwright>=1.40"]`), `README.md`; create `deploy/ninety-five-watch.service`, `docs/watcher.md`.
- Tests: create `tests/test_tips_watch.py`, `tests/test_watch.py`; modify `tests/test_app.py`, `tests/test_alerts.py`.

---

### Task 1: Reading the list cards and closing times

**Files:**
- Create: `ninety_five/tips_watch.py`
- Test: `tests/test_tips_watch.py` (uses `tests/data/danskespil_tips_list.json`)

**Interfaces:**
- Produces:
  - `BASE = "https://danskespil.dk"`
  - `parse_closes(text: str, now: pd.Timestamp) -> pd.Timestamp | None`: UTC. Forms: `I dag HH:MM`, `I morgen HH:MM`, `<weekday>[.] HH:MM` (Danish 3-letter weekday, next one from today, today included), `[<weekday>[.] ]<d>[.] <mon>[.] HH:MM` (Danish month abbreviation, this year or next if passed). Anything else → None.
  - `parse_card(href: str, text: str, now: pd.Timestamp) -> dict | None`: `{"id": int, "url": str (absolute), "game": "Tips 13", "name": "Mandagstips", "pool": 150000.0 | None, "sole_guarantee": bool, "closed": bool, "closes": ISO UTC str | None}`; None when `href` isn't `/tips/kupon/<id>/...` or no line matches `^Tips \d+$`. Text is normalised first (`\xa0`, ` `, ` ` → space). `closed` is True for "Lukket". `sole_guarantee` is True when a line starts "Garanti til enlig".

- [ ] **Step 1: Write the failing tests**

```python
NOW = pd.Timestamp("2026-12-14 06:00", tz="UTC")  # Monday 07:00 in Copenhagen

def test_cards_from_the_saved_list():
    cards = [tips_watch.parse_card(c["href"], c["text"], NOW) for c in json.loads((DATA / "danskespil_tips_list.json").read_text())]
    first = cards[0]
    assert first == {"id": 1020794, "url": "https://danskespil.dk/tips/kupon/1020794/tf13/mandagstips", "game": "Tips 13",
                     "name": "Mandagstips", "pool": 150000.0, "sole_guarantee": True, "closed": False,
                     "closes": "2026-12-14T16:55:00+00:00"}
    nhl = next(c for c in cards if c["name"] == "NHL")
    assert nhl["closed"] and nhl["closes"] is None and nhl["pool"] == 7500.0 and not nhl["sole_guarantee"]
    assert next(c for c in cards if c["name"] == "NBA + Argentina")["game"] == "Tips 4"

@pytest.mark.parametrize("text, want", [
    ("I dag 17:55", "2026-12-14T16:55:00+00:00"),
    ("I morgen 12:55", "2026-12-15T11:55:00+00:00"),
    ("tir. 18:25", "2026-12-15T17:25:00+00:00"),
    ("ons 16. dec. 18:25", "2026-12-16T17:25:00+00:00"),
    ("2. jan 14:55", "2027-01-02T13:55:00+00:00"),
    ("Lukket", None), ("snart", None), ("", None)])
def test_closing_times(text, want):
    got = tips_watch.parse_closes(text, NOW)
    assert (got.isoformat() if got is not None else None) == want

def test_not_a_coupon_card():
    assert tips_watch.parse_card("/tips/alt-om-tips", "Alt om Tips", NOW) is None
    assert tips_watch.parse_card("/tips/kupon/1/tf04/x", "7.500 kr.\nLukket", NOW) is None
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_tips_watch.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'ninety_five.tips_watch'`

- [ ] **Step 3: Implement `parse_closes` and `parse_card` in `ninety_five/tips_watch.py`**

The card's name is the line just before the game line; pool is the line matching `tips.POOL` (reuse it).

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/test_tips_watch.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add ninety_five/tips_watch.py tests/test_tips_watch.py tests/data/danskespil_tips_*
git commit -m "Tips: the watcher's reading of Danske Spil's coupon list, each card's coupon, pool and closing time, with pages saved from a headless trial run"
```

---

### Task 2: Open coupons and the watcher's state are stored

**Files:**
- Modify: `ninety_five/history.py`
- Test: `tests/test_tips_watch.py` (append)

**Interfaces:**
- Consumes: card dicts from Task 1.
- Produces (methods on `HistoryStore`):
  - Table `tips_open (id INTEGER PRIMARY KEY  -- Danske Spil's coupon id, url, game, name, pool REAL, sole_guarantee INTEGER, closed INTEGER, closes TEXT, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, reading TEXT  -- JSON from tips.parse_page, read_at TEXT)`.
  - Column `open_id INTEGER` on `alerts`, added in the schema setup when `PRAGMA table_info(alerts)` lacks it (existing databases).
  - `save_open_cards(cards: list[dict], now: str) -> list[int]`: upsert by id (keeps `first_seen`, `reading`, `read_at`); returns ids not stored before.
  - `save_open_reading(open_id: int, reading: dict | None, now: str) -> None`: sets `reading` (JSON or NULL) and `read_at`.
  - `open_coupon(open_id: int) -> dict | None` and `open_coupons(since: str) -> list[dict]`: rows with `reading` decoded, `closes` ≥ `since` or NULL, ordered by `closes` (NULL last).
  - `watcher_state() -> dict` and `set_watcher_state(state: dict) -> None`: JSON in `meta` key `watcher`. Shape owned by Task 3 (`tips_watch.state`).
  - `add_alert(alert, priority, created_at)` also stores `alert.get("open_id")`; `alerts()` returns it.

- [ ] **Step 1: Write the failing tests**

```python
def test_open_cards_upsert_and_report_new(tmp_path):
    h = HistoryStore(tmp_path / "h.db")
    a = {"id": 1, "url": "u1", "game": "Tips 4", "name": "NHL", "pool": 7500.0, "sole_guarantee": False, "closed": False,
         "closes": "2026-12-14T16:55:00+00:00"}
    assert h.save_open_cards([a], "2026-12-14T06:00:00+00:00") == [1]
    h.save_open_reading(1, {"matches": []}, "2026-12-14T06:05:00+00:00")
    assert h.save_open_cards([{**a, "closed": True}, {**a, "id": 2}], "2026-12-14T06:30:00+00:00") == [2]
    row = h.open_coupon(1)
    assert row["closed"] and row["first_seen"] == "2026-12-14T06:00:00+00:00" and row["reading"] == {"matches": []}
    assert [r["id"] for r in h.open_coupons("2026-12-14T00:00:00+00:00")] == [1, 2]

def test_watcher_state_round_trip(tmp_path):
    h = HistoryStore(tmp_path / "h.db")
    assert h.watcher_state() == {}
    h.set_watcher_state({"paused": True, "reason": "bot check"})
    assert h.watcher_state()["reason"] == "bot check"

def test_alert_keeps_open_id(tmp_path):
    h = HistoryStore(tmp_path / "h.db")
    h.add_alert({"key": "worth:1", "kind": "worth_playing", "title": "t", "body": "b", "coupon_id": None, "open_id": 1}, 3,
                "2026-12-14T06:00:00+00:00")
    assert h.alerts()[0]["open_id"] == 1
```

Also a test that an `alerts` table created without `open_id` (create it by hand in a fresh file with the old DDL) gets the column when `HistoryStore` opens it.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_tips_watch.py -q`
Expected: FAIL, `AttributeError: 'HistoryStore' object has no attribute 'save_open_cards'`

- [ ] **Step 3: Add the table, the column and the methods to `ninety_five/history.py`**

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass

- [ ] **Step 5: Commit**

```bash
git add ninety_five/history.py tests/test_tips_watch.py
git commit -m "Tips: open coupons read from Danske Spil are stored with their latest reading, alerts can point at an open coupon, and the watcher's state is kept"
```

---

### Task 3: What to read next, and what readings mean

**Files:**
- Modify: `ninety_five/tips_watch.py`, `ninety_five/alerts.py`
- Test: `tests/test_tips_watch.py`, `tests/test_alerts.py` (append)

**Interfaces:**
- Consumes: Task 1 parsing, Task 2 storage, `alerts.raise_alert`, `alerts.settings`, `tips.analyse`, `tips.pinnacle(history, matches, fetch=False)`, `tips_results.summary` / `lookup`.
- Produces in `tips_watch.py`:
  - `PACES = {"list_hours": ("07:00", "23:30"), "list_every": 30, "coupon_every": 60, "coupon_last_hours": 3, "coupon_last_every": 15, "results_at": ("07:30", "16:00"), "results_after_closing": (2, 12), "results_every": 30}` (minutes unless named hours).
  - `LIST_URL = BASE + "/tips"`, `RESULTS_URL = BASE + "/tips/resultater"`, `UNREADABLE_LIMIT = 3`, `SILENT_AFTER = pd.Timedelta(minutes=20)`.
  - `state(history) -> dict`: `{"paused": bool, "reason": str | None, "heartbeat": str | None, "last": {"list"|"coupon"|"results": ISO}, "fails": {kind: int}, "kind_paused": {kind: str (reason)}, "silent_alerted_for": str | None}` with defaults filled in.
  - `reading_list(history, now: pd.Timestamp) -> dict`: `{"paused": bool, "pause_seconds": 5, "items": [{"kind": "list", "url"} | {"kind": "coupon", "id": int, "url"} | {"kind": "results", "url"}]}`; no items when paused; a kind in `kind_paused` gets no items. Coupon items: not closed, `closes` in the future or NULL, last `read_at` older than the pace; soonest closing first. Results: due once after each `results_at` time per day (last results read before today's time), or every 30 min while an unsettled played coupon (from `history.tips_coupons()`) matches an open coupon (same game and name, smallest `closes` after the played coupon's `created_at`) whose closing was 2–12 h ago.
  - `take_list(history, items: list[dict], now) -> dict`: cards parsed (`[{"href","text"}]` in), stored; zero cards counts unreadable, else resets fails for `list`; raises a "new coupons" alert for new, not-closed ids that aren't muted (`"<name>|<game>"` in `muted_coupons`), but none when `tips_open` was empty before; returns `{"cards": n, "new": [ids]}`.
  - `take_coupon(history, open_id: int, text: str, title: str, now) -> dict`: `tips.parse_page`; stored (None too); unreadable when None, no matches, or any match without `crowd`; else fails reset and `judge` run; returns `{"read": bool, "judged": dict | None}`.
  - `settings_for(reading: dict, kind: dict | None) -> dict`: the `cfg` for `tips.analyse`, as the Tips tab sets it (`index.html` near "tips-rows"): `rows_sold` = kind's; `pool` = reading's pool unless the kind has a sole guarantee and no pool guarantee; `guarantee` = reading's pool or the kind's sole guarantee when the kind has one; `stake` = reading's stake or 5.
  - `judge(history, open_id: int, now) -> dict | None`: None unless the coupon is not closed, `closes` is known, `0 < closes - now <= judge_hours`. Else `tips.analyse(matches with stored Pinnacle p filled in, settings_for(...), budget=s["budget"])`; worth playing when no `error`, no `warning`, suggestion has no error, `profit > 0` and `profit >= min_profit_pct * cost`; then raises `alerts.worth_playing_alert(...)`. Returns `{"profit", "cost", "worth": bool}`.
  - `unreadable(history, kind: str, now) -> None` and `blocked(history, cause: str, now) -> None`: update state, raise `alerts.trouble_alert(...)` (unreadable only at the 3rd in a row, then the kind is paused).
  - `heartbeat(history, now) -> None`; `resume(history) -> None` (clears `paused`, `reason`, `kind_paused`, `fails`); `pause(history, reason: str) -> None`.
  - `check_silence(history, now) -> None`: raises the silent alert per Global Constraints, remembering `silent_alerted_for = heartbeat`.
- Produces in `alerts.py`:
  - `new_coupons_alert(coupons: list[dict]) -> dict`: key `new:` + comma-joined sorted ids; body like "3 new coupons: Aftentips Tips 4, 6 and 8, closing 18:30." (Danish time of the soonest closing; names joined with commas and "and").
  - `worth_playing_alert(coupon: dict, profit: float, cost: float) -> dict`: key `worth:<open id>`, `open_id` set; body "Aftentips Tips 6 closes 18:30. A 15 kr coupon looks worth about +6 kr." (amounts via the existing `_kr`, rounded).
  - `trouble_alert(cause: str, detail: str, day: str) -> dict`: key `trouble:<cause>:<day>`; bodies: blocked "Reading Danske Spil stopped: <detail>. Resume in the app when you've looked.", unreadable "<kind> pages can't be read any more; the others go on.", silent "The watcher has been silent since HH:MM."
  - `payload` builds the click link `#tips-open=<open_id>` when `open_id` is set.
  - The timer loop in `alerts.start` calls `tips_watch.check_silence(history, now)` (inside `try`, logged) before `deliver`.

- [ ] **Step 1: Write the failing tests**

Fixtures: a `HistoryStore` in `tmp_path`, `alerts._post` replaced as in `tests/test_alerts.py`.

```python
def test_first_list_reading_alerts_nothing_then_new_ones_do(h):
    take = lambda cards, t: tips_watch.take_list(h, cards, pd.Timestamp(t, tz="UTC"))
    assert take(LIST, "2026-12-14 06:00")["new"] and h.alerts() == []
    take(LIST + [CARD_NEW], "2026-12-14 06:30")
    assert [a["kind"] for a in h.alerts()] == ["new_coupons"]
    take(LIST + [CARD_NEW], "2026-12-14 07:00")
    assert len(h.alerts()) == 1

def test_muted_and_closed_coupons_are_not_new(h): ...  # muted "Julekalender|Tips 5" and a "Lukket" card: no alert

def test_reading_list_paces(h):
    # list due at 07:00 local, not at 06:59; coupon closing in 2h read again after 15 min, closing in 8h after 60 min;
    # closed coupon never; paused → no items; kind_paused "coupon" → list items only
    ...

def test_results_due_after_a_played_coupon_closes(h):
    # played coupon logged at 10:00 matching open coupon closing 12:00 UTC: results item at 14:05 (last read 13:30),
    # none at 14:05 if read 13:50, none at 00:30 the next day (more than 12 h), none once it is settled
    ...

def test_coupon_without_crowd_is_unreadable_and_third_time_pauses(h):
    for t in ("06:00", "06:15", "06:30"):
        tips_watch.take_coupon(h, 1, PLAIN, "Tips", pd.Timestamp(f"2026-12-14 {t}", tz="UTC"))
    st = tips_watch.state(h)
    assert st["kind_paused"]["coupon"] and [a["kind"] for a in h.alerts()] == ["trouble"]

def test_worth_playing_only_in_the_last_hours_and_once(h, monkeypatch):
    monkeypatch.setattr(tips, "analyse", lambda *a, **k: {"suggestion": {"profit": 6.0, "cost": 15.0}})
    # closes 18:30 local: nothing at 12:00 local, alert at 16:00 local, no second alert at 16:15, nothing after closing
    ...

def test_worth_playing_needs_the_minimum(h, monkeypatch):  # profit 1.0 on cost 15 (under 10%): judged, no alert
    ...

def test_settings_for_follows_the_tips_tab():
    assert tips_watch.settings_for({"pool": 7500, "stake": None}, {"rows_sold": 1800, "pool_guarantee": 7500, "sole_guarantee": None}) == \
        {"rows_sold": 1800, "pool": 7500, "guarantee": None, "stake": 5}
    assert tips_watch.settings_for({"pool": 15000, "stake": 2}, {"rows_sold": None, "pool_guarantee": None, "sole_guarantee": 15000}) == \
        {"rows_sold": None, "pool": None, "guarantee": 15000, "stake": 2}

def test_blocked_pauses_everything_and_alerts_once_a_day(h): ...
def test_silence_alerts_once_per_silence_and_not_at_night_or_when_paused(h): ...
```

In `tests/test_alerts.py`: the three alert texts (exact bodies above for the given inputs; Danish time in December is UTC+1) and the `#tips-open=` click link.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_tips_watch.py tests/test_alerts.py -q`
Expected: FAIL on the missing functions

- [ ] **Step 3: Implement the functions above**

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass

- [ ] **Step 5: Commit**

```bash
git add ninety_five/tips_watch.py ninety_five/alerts.py tests/test_tips_watch.py tests/test_alerts.py
git commit -m "Tips: the app decides what the watcher reads and when, stores what it read, judges open coupons near closing, and raises new-coupon, worth-playing and watcher-trouble alerts"
```

---

### Task 4: The app's endpoints for the watcher and the page

**Files:**
- Modify: `ninety_five/app.py`
- Test: `tests/test_app.py` (append)

**Interfaces:**
- Consumes: Task 3 functions.
- Produces:
  - `import_tips_results(coupons: list) -> dict`: the body of today's `tips_results_import`, moved into a function both endpoints use (same answer shape).
  - `GET  /api/watch/plan` → `tips_watch.reading_list`
  - `POST /api/watch/list` `{"cards": [{"href": str, "text": str}] (max 200)}` → `take_list`
  - `POST /api/watch/coupon` `{"id": int, "text": str (max 60 000), "title": str}` → `take_coupon`; 404 for an id not in `tips_open`
  - `POST /api/watch/results` `{"coupons": [...]}` → `import_tips_results`; zero coupons counts `results` unreadable, else resets its fails and stamps `last.results`
  - `POST /api/watch/heartbeat` → `{"ok": true}`
  - `POST /api/watch/trouble` `{"cause": "blocked", "detail": str}` → `tips_watch.blocked`
  - `GET  /api/watch` → `{"state": ..., "open": history.open_coupons(today's start)}` for the page
  - `POST /api/watch/pause`, `POST /api/watch/resume`
  - `GET  /api/tips/open/{open_id}` → the stored reading in the shape `/api/import-odds` gives under `"tips"` (so the page can load it like the bookmark does); 404 without a reading
  - `GET  /tips_results_read.js` → `FileResponse(STATIC / "tips_results_read.js", media_type="text/javascript")` (Task 5 creates the file)
  - Every list/coupon/results post stamps `last.<kind>`; each endpoint catches any exception from `tips_watch`, logs it, and answers `{"ok": false, "error": "..."}` with 200 so the watcher goes on.

- [ ] **Step 1: Write the failing tests** with `TestClient` as the existing ones: posting the saved list, then the saved coupon text for one of its ids gives `read: true`; the plan lists items and none after `/api/watch/pause`, items again after `/resume`; a trouble post pauses and raises one alert; the bookmark's `POST /api/tips/results` answers as before; `/api/tips/open/<id>` returns 13 matches with crowd.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_app.py -q`
Expected: FAIL with 404s on the new routes

- [ ] **Step 3: Implement the endpoints and `import_tips_results`**

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass

- [ ] **Step 5: Commit**

```bash
git add ninety_five/app.py tests/test_app.py
git commit -m "Tips: endpoints through which the watcher asks what to read, hands in coupons, coupon pages and results, reports trouble, and the page pauses or resumes it"
```

---

### Task 5: One results reader for the bookmark and the watcher

**Files:**
- Create: `ninety_five/static/tips_results_read.js`
- Modify: `ninety_five/static/index.html` (the `tipsResultsReader` block)
- Test: `tests/test_watch.py` (browser test, skipped without Playwright/Chrome)

**Interfaces:**
- Produces: `async function n95ReadTipsResults(say)` in `tips_results_read.js`: the reading loop of today's `tipsResultsReader` (heads, Måljagt skipped, panels opened, pool, prizes, matches with signs, crowd, trend, win), returning the `out` array; `say(text)` reports progress (the watcher passes a no-op). No comments or line-dependent syntax (it is inlined into the bookmark).
- `index.html` loads it with `<script src="/tips_results_read.js"></script>` before its own script; `tipsResultsReader` keeps the window, messages and sending, and gets the reading by inlining `n95ReadTipsResults.toString()` into the bookmark code.

- [ ] **Step 1: Write the failing test**

```python
pw = pytest.importorskip("playwright.sync_api")

def test_results_reader_on_the_saved_page(chrome_page):  # fixture: headless chrome page, skip if Chrome can't start
    chrome_page.set_content((DATA / "danskespil_tips_results.html").read_text())
    js = (STATIC / "tips_results_read.js").read_text()
    out = chrome_page.evaluate(f"async () => {{ {js}; return await n95ReadTipsResults(() => {{}}); }}")
    first = next(c for c in out if c["name"] == "Aftenens bedste kampe")
    assert first["game"] == "Tips 4" and first["pool"] == "14.965,00" and len(first["matches"]) == 4
    assert all(m["win"] >= 0 for m in first["matches"]) and tips_results.normalise(first) is not None
```

(Panels not opened in the saved page have no outcome rows; the reader's wait loop gives up after its 50 tries. Give `n95ReadTipsResults` an optional second argument `limit` (number of coupons, default all) and pass 3 in the test so it doesn't wait on the unopened panels.)

- [ ] **Step 2: Run it and see it fail**

Run: `.venv/bin/python -m pytest tests/test_watch.py -q`
Expected: FAIL, file not found

- [ ] **Step 3: Move the reading loop into `tips_results_read.js` and rebuild the bookmark from it**

- [ ] **Step 4: Check the bookmark by hand in the browser**: open the app, take the `href` of "→ ninety-five results", confirm it contains `n95ReadTipsResults` and still starts `javascript:`; run the suite.

Run: `.venv/bin/python -m pytest -q`
Expected: all pass

- [ ] **Step 5: Commit**

```bash
git add ninety_five/static/tips_results_read.js ninety_five/static/index.html tests/test_watch.py
git commit -m "Tips: the results page is read by one piece of code, used by the results bookmark and by the watcher"
```

---

### Task 6: The watcher reads pages in a browser

**Files:**
- Create: `ninety_five/watch.py`
- Test: `tests/test_watch.py` (append)

**Interfaces:**
- Consumes: the endpoints of Task 4, `tips_results_read.js` of Task 5.
- Produces:
  - `blocked(status: int | None, url: str, text: str) -> str | None`: `"HTTP 403"` / `"HTTP 429"`; `"bot check"` when the lowercased text contains any of `captcha`, `er du et menneske`, `are you a robot`, `unusual traffic`, `just a moment`, `access denied`; `"login wall"` when the final URL's path contains `log-ind` or `login`; else None. (The header's "Log ind" button is on every page: never match on it.)
  - `class Reader` (context manager): starts `sync_playwright()`, `chromium.launch_persistent_context(profile, channel="chrome", headless=True, locale="da-DK", timezone_id="Europe/Copenhagen")`; profile `NINETY_FIVE_WATCH_PROFILE` or `~/.local/share/ninety-five/chrome-profile`.
    - `consent(page) -> bool`: if "Accepter alle" is visible, click "Fravælg alle", then "Tillad valgte" if still visible; False when the dialog is still there.
    - `read_list() -> dict`: `{"cards": [{"href", "text"}]}` from `a[href*='/tips/kupon/']`.
    - `read_coupon(url) -> dict`: `{"text", "title", "crowd_on": bool}` after the "Andre tippere %" switch (see the trial notes: click "Kuponindstillinger", `el.click()` on the checkbox if unchecked, Escape).
    - `read_results() -> dict`: `{"coupons": [...]}` by evaluating `tips_results_read.js` (read from the package) with a no-op `say`.
    - Each read raises `Blocked(cause)` when `blocked(...)` or `consent` says so. Page load: `wait_until="networkidle"`, 60 s timeout; results evaluate 10 min timeout.
  - `class App`: `urllib.request` JSON client for `NINETY_FIVE_APP_URL`: `plan()`, `post(path, body)`.
  - `run_round(app: App, reader, sleep=time.sleep) -> None`: plan; for each item read and post to `/api/watch/list|coupon|results`; `sleep(PAUSE_SECONDS)` between items; heartbeat at the end. On `Blocked`: post `/api/watch/trouble` once and stop the round. A failed read that isn't a block (timeout, browser error) is logged and the round goes on.
  - `main(stop: threading.Event | None = None) -> None`: rounds every 60 s; the app not answering → log, wait 30 s, retry (nothing read meanwhile); a crashed browser is restarted at the next round.

- [ ] **Step 1: Write the failing tests**
  - `blocked` table test: (403, ..) → "HTTP 403"; (200, "https://danskespil.dk/tips", "…Log ind…Kampe…") → None; (200, ".../log-ind?return=/tips", "") → "login wall"; (200, url, "Just a moment...") → "bot check".
  - `run_round` with a fake app and a fake reader: plan of list + coupon + results → three posts in order, two sleeps of 5, one heartbeat; a reader raising `Blocked("bot check")` on the coupon → one trouble post `{"cause": "blocked", "detail": "bot check"}`, no results read, no heartbeat; a reader raising `TimeoutError` on the coupon → results still read; a paused plan → no reads, a heartbeat.
  - Browser test (skipped without Chrome): `read_coupon`'s switch logic against a small page built from the trial's markup (`<span>Kuponindstillinger</span>` that reveals `<label><span>Andre tippere %</span><label><input type=checkbox style="display:none"></label></label>`) ends with the box checked. Factor the switch into `switch_crowd_on(page) -> bool` so it can be run on `set_content` pages.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_watch.py -q`
Expected: FAIL on the missing module

- [ ] **Step 3: Implement `ninety_five/watch.py`**

Import Playwright inside `Reader.__enter__`, so the app and its tests don't need it.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass

- [ ] **Step 5: Commit**

```bash
git add ninety_five/watch.py tests/test_watch.py
git commit -m "Tips: the watcher reads Danske Spil's coupon list, coupon pages with the other tippers' shares, and the results page in a headless Chrome, one page at a time, and stops at the first sign of a block"
```

---

### Task 7: On the page: watcher and open coupons

**Files:**
- Modify: `ninety_five/static/index.html`

**Interfaces:**
- Consumes: `GET /api/watch`, `POST /api/watch/pause|resume`, `GET /api/tips/open/{id}`; the existing `tipsImport(coupon)` (what the bookmark's `r.tips` goes through) and the Alerts box from step 1.

- [ ] **Step 1: Watcher line** on the Tips tab next to the Alerts box: "Watcher: running · list read 14:32 · coupons 14:30 · results 07:31", or "paused: <reason>" with Resume, or "silent since HH:MM"; a Pause button when running. Paused kinds are named ("coupon pages paused: can't be read").
- [ ] **Step 2: Open coupons list**: today's and later coupons (name · game, closes as Danish time or "time not known", pool, "read HH:MM" or "not read yet"), soonest first, closed ones hidden. Picking one fetches `/api/tips/open/<id>` and calls `tipsImport`, as the bookmark does. Works at phone width (one column).
- [ ] **Step 3: `#tips-open=<id>`** in the URL (the alert link) opens the Tips tab and loads that coupon, next to the existing `#tips-coupon=` handling.
- [ ] **Step 4: Check in the browser**: start the app on a copy of the database with the saved list and coupon posted to `/api/watch/list` and `/api/watch/coupon` by `curl`; the list shows them; picking Mandagstips fills the Tips tab with 13 matches and crowd shares; Pause then Resume changes the line; check at 400 px width.
- [ ] **Step 5: Run the suite and commit**

```bash
.venv/bin/python -m pytest -q
git add ninety_five/static/index.html
git commit -m "Tips: the Tips tab shows whether the watcher is running, lets the user pause or resume it, and lists the open coupons it has read, each loaded into the coupon box with a click or from an alert"
```

---

### Task 8: Command, service, and a day of reading with sending off

**Files:**
- Modify: `ninety_five/cli.py`, `pyproject.toml`, `README.md`
- Create: `deploy/ninety-five-watch.service`, `docs/watcher.md`

- [ ] **Step 1: `ninety-five watch`** subcommand calling `watch.main()`; when Playwright is missing it prints "Install the watcher's extra: pip install -e '.[watch]'" and exits 1. `pyproject.toml`: `watch = ["playwright>=1.40"]`.
- [ ] **Step 2: Unit `deploy/ninety-five-watch.service`**, as `ninety-five.service`: `After=ninety-five.service`, `ExecStart=%h/code/ninety-five/.venv/bin/ninety-five watch`, `Restart=on-failure`, `RestartSec=30`, `PYTHONUNBUFFERED=1`.
- [ ] **Step 3: `docs/watcher.md`**: what it reads and how often (the paces), the trial's findings on robots.txt and the data feeds, how to pause, resume, stop, and what a block means; link from `README.md`.
- [ ] **Step 4: Run once by hand** (`.venv/bin/ninety-five watch` against the running app, one round, Ctrl-C), and compare the stored open coupons with danskespil.dk/tips.
- [ ] **Step 5: Ask the user, then install**: copy the unit to `~/.config/systemd/user/`, `systemctl --user daemon-reload`, `enable --now ninety-five-watch`, restart `ninety-five` (so it has the new endpoints). ntfy is not set up yet, so alerts are only stored: that is the spec's "a day with sending switched off".
- [ ] **Step 6: After a day, with the user**: open coupons read vs the site, a coupon's crowd shares vs the bookmark's on the same coupon, results settled played coupons, no trouble alerts, the log quiet (`journalctl --user -u ninety-five-watch`).
- [ ] **Step 7: Commit**

```bash
git add ninety_five/cli.py pyproject.toml README.md deploy/ninety-five-watch.service docs/watcher.md
git commit -m "Tips: the ninety-five watch command and its service, with a guide to what the watcher reads, how often, and how to pause or stop it"
```
