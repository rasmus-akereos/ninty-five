# Oddset Watcher Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Tips watcher also reads big-league Oddset match pages for board matches, stores every price as if imported, and raises a Value alert when a price beats the stored Pinnacle price.

**Architecture:** A new app-side module `ninety_five/oddset_watch.py` holds the paces, link parsing, tying to board matches, judging and the value tally, sharing the watcher state and lock of `tips_watch.py`. `/api/watch/plan` returns the Tips items followed by the Oddset items; new `/api/watch/oddset/*` endpoints take the readings. The watcher (`watch.py`) gets two generic reader methods and dispatches the new kinds; it holds no logic.

**Tech Stack:** Python 3.14, FastAPI, SQLite (`history.py`), Playwright headless Chrome, plain JS page.

**Spec:** `docs/superpowers/specs/2026-12-14-oddset-watcher-design.md`

## Global Constraints

- Public pages only, never logged in, the installed Chrome headless, one page at a time, `PAUSE_SECONDS = 5` apart; stop at the first sign of a block (existing `watch.blocked`).
- Spend no Odds API credits: nothing here calls `sharp_odds` fetch functions. The daily fetch stays exactly as it is.
- The watcher holds no logic and never opens the database.
- Value = recommended by `value.evaluate` (EV ≥ `Settings.min_edge` = 0.03) **and** basis `"sharp"` or `"implied"`. Blend/model never count.
- Re-alert only when EV rises ≥ 0.03 above the last alerted EV for that match and market.
- Wanted leagues (board competition → Oddset league slugs): England → `england-premier-league`; Spain → `spanien-la-liga`; Italy → `italien-serie-a`; Germany → `tyskland-1-bundesliga`; France → `frankrig-ligue-1` / `ligue-1` (shortcut `/oddset/ligue-1`); Denmark 1 → `danmark-superligaen`; Champions League → `uefa-champions-league`; Europa League → `uefa-europa-league`. Conference League is not read.
- Tests: `/home/lunde/code/ninety-five/.venv/bin/python -m pytest -q` from the worktree `/home/lunde/code/ninety-five-oddset`. Offline (conftest).

## Review Focus

1. A board match that kicks off while its Oddset reads are queued: no read after kick-off, ever (test in Task 3).
2. Morning reads for 40 matches landing at once: at most `MATCHES_PER_ROUND = 6` match pages per plan (test in Task 3).
3. An Oddset match page whose title names other teams (redirect, wrong event) must not store prices on the board match (test in Task 3).
4. Resume after a block must not switch Oddset reading back on if the user switched it off (test in Task 3).
5. The model can't price a team (`evaluate_match` raises 404): the prices are still stored, nothing is judged, no crash (test in Task 4).

---

### Task 1: Storage

**Files:**
- Modify: `ninety_five/history.py`
- Test: `tests/test_history.py`

**Interfaces:**
- Produces:
  - Tables `oddset_events(match_key TEXT PRIMARY KEY, event_id TEXT, url TEXT, league TEXT, tied_at TEXT, read_at TEXT)`, `oddset_reads(match_key TEXT, slot TEXT, day TEXT, read_at TEXT, PRIMARY KEY(match_key, slot, day))`, `oddset_value(id INTEGER PRIMARY KEY, match_key TEXT, market TEXT, odds REAL, ev REAL, basis TEXT, p REAL, sharp_at TEXT, alerted_at TEXT, alert_key TEXT)`.
  - `odds_entries.source` column (NULL = typed/bookmark, `"watcher"`), added by the PRAGMA-check + ALTER pattern used for `alerts.open_id`.
  - `record_odds(..., entered_at: str, source: str | None = None) -> int`
  - `save_oddset_events(rows: list[dict], at: str) -> int` (rows `{match_key, event_id, url, league}`, upsert, keeps `read_at`; returns rows new or changed)
  - `oddset_events() -> dict[str, dict]` keyed by match_key
  - `mark_oddset_read(match_key: str, slot: str, day: str, at: str) -> None` (also sets `oddset_events.read_at`)
  - `oddset_slots_done(day: str) -> set[tuple[str, str]]` ((match_key, slot) read that local day)
  - `add_value(row: dict) -> None`, `last_value(match_key: str, market: str) -> dict | None`, `values(since: str) -> list[dict]`
  - `sharp_fetch_after(match_key: str, after: str) -> dict | None` → `{"fetched_at", "odds": {market: odds}}` of the first fetch strictly after `after`.

- [ ] **Step 1: Write the failing tests** in `tests/test_history.py`:

```python
def test_record_odds_marks_watcher_source(tmp_path):
    h = HistoryStore(tmp_path / "h.sqlite")
    h.record_odds("fd:1", "EUROPE", "A", "B", [{"market": "1", "odds": 2.0}], "2026-12-14T08:00:00+00:00", source="watcher")
    with h._conn() as c:
        assert c.execute("SELECT source FROM odds_entries").fetchone()["source"] == "watcher"

def test_oddset_events_upsert_keeps_read_at(tmp_path):
    h = HistoryStore(tmp_path / "h.sqlite")
    ev = {"match_key": "fd:1", "event_id": "10552396", "url": "https://danskespil.dk/oddset/sports/event/10552396/x", "league": "england-premier-league"}
    assert h.save_oddset_events([ev], "t1") == 1
    h.mark_oddset_read("fd:1", "morning", "2026-12-14", "2026-12-14T07:05:00+00:00")
    assert h.save_oddset_events([ev], "t2") == 0
    assert h.oddset_events()["fd:1"]["read_at"] == "2026-12-14T07:05:00+00:00"
    assert h.oddset_slots_done("2026-12-14") == {("fd:1", "morning")}

def test_sharp_fetch_after(tmp_path):
    h = HistoryStore(tmp_path / "h.sqlite")
    for t, o in (("2026-12-13T06:00:00+00:00", 2.0), ("2026-12-14T06:00:00+00:00", 2.2)):
        h.save_sharp("fd:1", t, {"1": {"odds": o, "book": "pinnacle"}})
    assert h.sharp_fetch_after("fd:1", "2026-12-13T06:00:00+00:00") == {"fetched_at": "2026-12-14T06:00:00+00:00", "odds": {"1": 2.2}}
    assert h.sharp_fetch_after("fd:1", "2026-12-14T06:00:00+00:00") is None

def test_value_rows(tmp_path):
    h = HistoryStore(tmp_path / "h.sqlite")
    h.add_value({"match_key": "fd:1", "market": "Over 2.5", "odds": 2.1, "ev": 0.04, "basis": "implied", "p": 0.495,
                 "sharp_at": "2026-12-14T06:10:00+00:00", "alerted_at": "2026-12-14T07:05:00+00:00", "alert_key": "value:fd:1:Over 2.5"})
    assert h.last_value("fd:1", "Over 2.5")["ev"] == 0.04
    assert len(h.values("2026-12-01T00:00:00+00:00")) == 1
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest -q tests/test_history.py` — Expected: the four new tests FAIL (unexpected keyword `source` / missing methods).
- [ ] **Step 3: Implement** the tables in the schema string, the `source` column migration, and the methods above in `history.py`.
- [ ] **Step 4: Run** the same command — Expected: PASS; then the full suite — Expected: all pass.
- [ ] **Step 5: Commit** `git commit -am "Oddset: storage for Oddset event links, reads, value alerts and the watcher's prices"`

---

### Task 2: Links and tying

**Files:**
- Create: `ninety_five/oddset_watch.py`
- Test: `tests/test_oddset_watch.py` (uses `tests/data/danskespil_oddset_competitions.json`, `..._premier_league.json`)

**Interfaces:**
- Produces in `oddset_watch.py`:
  - `BASE = "https://danskespil.dk"`, `COMPETITIONS_URL = BASE + "/oddset/sport/12/fodbold/matches"`
  - `WANTED: dict[str, dict]` board competition → `{"slugs": tuple[str, ...], "shortcut": str | None}` (values from Global Constraints; France shortcut `"/oddset/ligue-1"`)
  - `league_urls(hrefs: list[str]) -> dict[str, str]` board competition → absolute league page URL, from competition links (`/oddset/sports/competition/<id>/fodbold/<country>/<slug>/matches`, relative or absolute; deduped)
  - `event_links(links: list[dict], slugs: tuple[str, ...]) -> list[dict]` → `[{"event_id", "url", "league", "teams"}]` for `/oddset/sports/event/<id>/fodbold/<country>/<league>/<teams>` whose league segment is in `slugs`; query-string variants ignored; deduped by event_id; `teams` is the last segment.
  - `tie(teams: str, board: list[dict]) -> dict | None`: every split of `teams.split("-")` into home/away (words joined by spaces) through `import_odds.find_match`; exactly one distinct board match key over all splits, else None.

- [ ] **Step 1: Write the failing tests:**

```python
def test_league_urls_from_competitions_list():
    urls = oddset_watch.league_urls(json.loads((DATA / "danskespil_oddset_competitions.json").read_text()))
    assert urls["England"] == "https://danskespil.dk/oddset/sports/competition/14853/fodbold/england/england-premier-league/matches"
    assert set(urls) == {"England", "Spain", "Italy", "Germany", "Denmark 1", "Champions League", "Europa League"}

def test_event_links_premier_league():
    links = json.loads((DATA / "danskespil_oddset_premier_league.json").read_text())
    ev = oddset_watch.event_links(links, ("england-premier-league",))
    assert len(ev) == 21 and len({e["event_id"] for e in ev}) == 21
    assert ev[0] == {"event_id": "10552396", "league": "england-premier-league", "teams": "hull-tottenham",
                     "url": "https://danskespil.dk/oddset/sports/event/10552396/fodbold/england/england-premier-league/hull-tottenham"}
    assert all("?" not in e["url"] for e in ev)

def test_tie_tries_every_split():
    board = [{"key": "fd:1", "home": "Nottingham Forest", "away": "Everton", "kickoff": "2026-12-20T15:00:00+00:00"},
             {"key": "fd:2", "home": "Hull", "away": "Tottenham", "kickoff": "2026-12-20T17:30:00+00:00"}]
    assert oddset_watch.tie("nottingham-forest-everton", board)["key"] == "fd:1"
    assert oddset_watch.tie("hull-tottenham", board)["key"] == "fd:2"
    assert oddset_watch.tie("chelsea-aston-villa", board) is None
```

Note: `"Champions League"` maps from `uefa-champions-league` only; the `uefa-champions-league-k` link must not match it.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest -q tests/test_oddset_watch.py` — Expected: FAIL (no module).
- [ ] **Step 3: Implement** the four functions.
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** `"Oddset: wanted leagues found on the competitions list, match links on a league page, each tied to its board match"`

---

### Task 3: Reading list and readings (app side)

**Files:**
- Modify: `ninety_five/oddset_watch.py`, `ninety_five/tips_watch.py`, `ninety_five/app.py`
- Test: `tests/test_oddset_watch.py`, `tests/test_app.py`

**Interfaces:**
- Consumes: Task 1 history methods; Task 2 functions; `tips_watch.state/_locked/read_done/read_failed/PAUSE_SECONDS/TZ`.
- Produces:
  - `PACES = {"hours": ("06:30", "23:00"), "league_every_hours": 6, "days_ahead": 3, "morning_from": "07:00", "morning_latest": "09:00", "before": {"3h": 180, "1h": 60}, "window": 20}`; `MATCHES_PER_ROUND = 6`
  - Kinds `"competitions"`, `"league"`, `"match"` added to `tips_watch.KIND_NAMES` ("Oddset competitions", "Oddset league", "Oddset match") and to `state()`'s `fails` defaults; `state()` also defaults `oddset_off: False`, `oddset_leagues: {}` (competition → url), `oddset_untied: {}` (competition → count), `match_fails: {}`, `match_failing: []`. `resume()` keeps `oddset_off`, `oddset_leagues`, `oddset_untied`.
  - `reading_list(history, now) -> list[dict]` (Oddset items only; `[]` when paused or `oddset_off`):
    - `{"kind": "competitions", "url": COMPETITIONS_URL}` within hours, when never read today (local), or when a wanted competition with a board match in the next 3 days has no known URL and the last competitions read is ≥ 6 h old.
    - `{"kind": "league", "competition", "url"}` for each wanted competition with a board match in the next `days_ahead` days, within hours, last read of that league ≥ 6 h ago (stamp in `st["last"]["league:<competition>"]`). A competition not on the list but with a `shortcut` uses `BASE + shortcut`.
    - `{"kind": "match", "match_key", "url"}` for tied board matches (`oddset_events`) kicking off after `now`, within `days_ahead`, not skipped (`match_fails[key] >= 3`), whose slot is due and not done today: `"morning"` once local time ≥ 07:00 and (the match's latest sharp fetch is from today local, or local time ≥ 09:00); `"3h"`/`"1h"` when `now` is within ±20 min of kick-off − 180/60 min. Soonest kick-off first, at most `MATCHES_PER_ROUND`. Item carries `"slot"`.
  - `take_competitions(history, links: list[dict], now) -> dict`, `take_league(history, competition: str, links: list[dict], now) -> dict` (ties via `history.board(days=3)`, saves events, sets `oddset_untied[competition]`; no link at all counts as unreadable), `take_match(history, match_key, slot, text, title, now, price) -> dict` where `price(match: dict, odds: dict) -> list[dict] | None` is injected by the app (Task 4 uses its result); a page whose `import_odds.parse_page` gives no odds, or whose title's teams don't `find_match` to this `match_key`, is unreadable and stores nothing. Each marks the slot read even when unreadable (keeps its pace). Match fails follow `_coupon_done`'s rule: per match skip at 3, the kind pauses only after 3 different matches in a row.
  - `set_off(history, off: bool) -> None`
  - App: `GET /api/watch/plan` returns Tips items + `oddset_watch.reading_list`; `POST /api/watch/oddset/competitions {links}`, `/api/watch/oddset/league {competition, links}`, `/api/watch/oddset/match {match_key, slot, text, title}` (404 if not a tied event), `/api/watch/oddset/switch {off: bool}`; `/api/watch/failed` accepts `kind` in the new kinds plus optional `match_key`/`slot` (a failed match load marks its slot read); `/api/watch` adds `"oddset": {"off", "last", "tied_today", "wanted_today", "untied"}`.

- [ ] **Step 1: Write the failing tests** (board built with `history.save_board` rows in the `tests/test_history.py::_row` shape, competition `"England"`; `now` fixed as Danish-time Timestamps):

```python
def test_competitions_then_league_then_matches(tmp_path): ...
    # empty state at 07:30 local: first item kind "competitions"; after take_competitions(saved list):
    # a "league" item for England with the Premier League URL; after take_league(saved PL links) with a
    # board holding Hull–Tottenham kicking off tomorrow: a "match" item, slot "morning" (sharp fetched today)
def test_morning_waits_for_todays_pinnacle_until_nine(tmp_path): ...
    # sharp fetched yesterday: no match item at 08:00 local, one at 09:00
def test_three_and_one_hour_slots(tmp_path): ...
    # kickoff 17:30 local: "3h" due at 14:20–14:40, "1h" at 16:10–16:50 window edges, nothing at 15:30
def test_no_read_after_kickoff(tmp_path): ...            # Review Focus 1
def test_at_most_six_matches_per_round(tmp_path): ...     # Review Focus 2: 10 tied matches → 6 items, soonest first
def test_match_page_of_other_teams_stores_nothing(tmp_path): ...  # Review Focus 3: title "Chelsea - Aston Villa" for Hull–Tottenham's key → unreadable, no odds_entries row
def test_resume_keeps_oddset_off(tmp_path): ...           # Review Focus 4
def test_conference_league_never_read(tmp_path): ...
def test_one_odd_match_does_not_pause_the_rest(tmp_path): ...  # 3 fails on one match → that match skipped, kind not paused
```

Write each test body with the exact item dicts asserted (`{"kind": "match", "match_key": "fd:2", "slot": "morning", "url": <Hull–Tottenham URL>}`). In `tests/test_app.py`: `test_watch_plan_has_oddset_items`, `test_watch_oddset_match_404_for_untied_key`, `test_watch_oddset_switch_off_empties_oddset_items`.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest -q tests/test_oddset_watch.py tests/test_app.py` — Expected: new tests FAIL.
- [ ] **Step 3: Implement** the above. All state read-modify-writes use `tips_watch._locked`.
- [ ] **Step 4: Run** — Expected: PASS; full suite green.
- [ ] **Step 5: Commit** `"Oddset: the app tells the watcher which competitions, league and match pages to read and when, and takes what it read"`

---

### Task 4: Pricing, Value alert and the tally

**Files:**
- Modify: `ninety_five/oddset_watch.py`, `ninety_five/alerts.py`, `ninety_five/app.py`
- Test: `tests/test_oddset_watch.py`, `tests/test_alerts.py`, `tests/test_app.py`

**Interfaces:**
- Consumes: `take_match`'s `price` hook; `history.add_value/last_value/values/sharp_fetch_after/sharp_for`.
- Produces:
  - App: `_price_for_watcher(match: dict, odds: dict) -> list[dict] | None` calls `evaluate_match(EvaluateIn(dataset=match["dataset"], home=match["home"], away=match["away"], neutral=match["neutral"], odds=odds, match_key=match["key"]))` and returns its `selections`; records with `source="watcher"` (add an internal `source` parameter path to `evaluate_match`'s `record_odds` call, not a request field). On `HTTPException` 404 (model can't price): `history.record_odds(..., [{"market": m, "odds": o}], at, source="watcher")` and return None.
  - `oddset_watch.judge(history, match: dict, selections: list[dict], now) -> list[dict]`: picks = recommended and basis in ("sharp", "implied"); for each, `last_value`; alert when none or `ev >= last.ev + 0.03`; key `value:<key>:<market>` then `:2`, `:3`…; `history.add_value` with `p = p_sharp`, `sharp_at = history.sharp_for(key)["fetched_at"]`; raises `alerts.value_alert`. Returns the alerts raised.
  - `alerts.value_alert(match: dict, sel: dict, sharp_at: str, key: str) -> dict`: kind `"value"`, title `"Value: <home> – <away>"`, body exactly `"<home> – <away>: <label> at <odds:.2f>, about +<round(ev*100)>% (Pinnacle <HH:MM>). Starts <HH:MM>."` (Danish times) plus `" Goals line priced from Pinnacle's goal expectation."` when basis `"implied"`; `match_key` on the alert for the link. Labels: `"1"`→`"<home> to win"`, `"X"`→`"draw"`, `"2"`→`"<away> to win"`, `"Over n"`→`"over n goals"`, `"Under n"`→`"under n goals"`, `"BTTS Yes"`→`"both teams to score"`, `"BTTS No"`→`"not both teams to score"`, other markets as named.
  - `alerts.KINDS` gains `"value"` (on by default); `priority` gives `"value"` LOUD outside quiet hours, as `"hedge"`; `payload` click `#match=<match_key>` when the alert has one; `alerts` table gains `match_key` column (PRAGMA + ALTER), stored by `add_alert`.
  - `oddset_watch.tally(history, since: str) -> dict` → `{"alerts": n, "checked": n, "still_value": n, "median_age_hours": float | None, "rows": [...]}`: for each value row, the first sharp fetch after `sharp_at`; market probability from its de-margined prices (`market_probabilities`), else from `implied.grid` → `markets`; still value when `p * odds - 1 >= 0.03`. `GET /api/stats/value-alerts` returns `tally(history, <30 days ago>)`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_value_alert_text():
    a = alerts.value_alert({"key": "fd:2", "home": "Arsenal", "away": "Chelsea", "kickoff": "2026-12-19T16:30:00+00:00"},
                           {"market": "Over 2.5", "odds": 2.1, "ev": 0.04, "basis": "implied"}, "2026-12-19T06:10:00+00:00", "value:fd:2:Over 2.5")
    assert a["body"] == "Arsenal – Chelsea: over 2.5 goals at 2.10, about +4% (Pinnacle 07:10). Starts 17:30. Goals line priced from Pinnacle's goal expectation."
    assert a["kind"] == "value" and a["match_key"] == "fd:2"

def test_judge_alerts_once_and_again_after_three_points(tmp_path): ...
    # ev 0.04 sharp → 1 alert; same again → 0; ev 0.06 → 0; ev 0.07 → 1 with key suffix ":2"
def test_judge_ignores_blend_and_model_basis(tmp_path): ...
def test_judge_makes_no_odds_api_call(tmp_path, monkeypatch): ...  # monkeypatch sharp_odds fetch functions to raise
def test_tally_counts_still_value_and_not(tmp_path): ...  # one later fetch agreeing, one not, one with no later fetch
def test_value_alert_is_loud_outside_quiet_hours(): ...
def test_payload_links_to_match(): ...  # click == f"{public}/#match=fd:2"
def test_watch_oddset_match_stores_prices_as_watcher_and_alerts(...): ...  # test_app, with stored sharp prices making Over 2.5 value
def test_watch_oddset_match_unpriceable_team_still_stores(...): ...      # Review Focus 5
```

- [ ] **Step 2: Run** the three test files — Expected: new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — Expected: PASS; full suite green.
- [ ] **Step 5: Commit** `"Oddset: prices read by the watcher are judged against the stored Pinnacle price, a Value alert when one is worth betting, and a tally of whether Pinnacle still agreed later"`

---

### Task 5: The watcher reads the new pages

**Files:**
- Modify: `ninety_five/watch.py`
- Test: `tests/test_watch.py`

**Interfaces:**
- Consumes: plan items from Task 3; endpoints from Task 3.
- Produces: `Reader.read_links(url: str, selector: str) -> list[dict]` (`[{"href", "text"}]` of `a[href]` matching selector, after `_goto`); `Reader.read_match(url: str) -> dict` (`{"text", "title"}`). `_read` dispatch: `competitions` → `/api/watch/oddset/competitions {links}` with selector `a[href*='/competition/']`; `league` → `/api/watch/oddset/league {competition, links}` with selector `a[href*='/oddset/sports/event/']`; `match` → `/api/watch/oddset/match {match_key, slot, text, title}`. A failed load posts `/api/watch/failed` with `match_key` and `slot` for match items.

- [ ] **Step 1: Write the failing tests** with the existing fake reader/app pattern in `tests/test_watch.py`: `test_round_reads_oddset_items_and_hands_them_in` (asserts the three posts with the bodies above, 5 s sleeps between pages) and `test_failed_match_load_reports_match_key_and_slot`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest -q tests/test_watch.py` — Expected: FAIL (`unknown item competitions`).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — Expected: PASS; full suite green.
- [ ] **Step 5: Commit** `"Oddset: the watcher reads competitions, league and match pages when the app asks"`

---

### Task 6: On the page, and the guide

**Files:**
- Modify: `ninety_five/static/index.html`, `ninety_five/app.py` (`_stored_board`), `docs/watcher.md`
- Test: `tests/test_app.py`

**Interfaces:**
- Consumes: `/api/watch` `oddset` block, `/api/stats/value-alerts`, `history.oddset_events()`.
- Produces: `_stored_board` rows gain `oddset_read_at` (ISO or absent); page shows "Oddset read HH:MM" on a match card; the Watcher box gives "Oddset: last read HH:MM · pages found for X of Y big-league matches today" (+ "N not tied" when any) and an "Read Oddset" checkbox posting `/api/watch/oddset/switch`; the alert settings list gets a "Value" switch (label "Value bets on Oddset"); hash `#match=<key>` opens the Matches tab with that card open; Statistics gets a "Value alerts" section from `/api/stats/value-alerts` ("N alerts in 30 days; Pinnacle's next price still agreed on X of Y checked; the Pinnacle price was a median H h old").
- `docs/watcher.md`: what is read on Oddset, when, the switch, and that no credits are spent.

- [ ] **Step 1: Write the failing test** `test_board_rows_carry_oddset_read_at` in `tests/test_app.py`.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement** the field, the page parts and the guide section.
- [ ] **Step 4: Run** the full suite — Expected: green. Then check the page headless at 1200 and 400 px against a worktree app on :8765 (as for the Tips box): card label, Watcher line, checkbox, Value switch, `#match=` hash, Statistics section, no page errors.
- [ ] **Step 5: Commit** `"Oddset: the page shows when each match was read from Oddset, the watcher's Oddset reading with an on/off switch, the Value alert switch and the value tally"`

---

### Task 7: One real round

- [ ] **Step 1:** Start a worktree app on :8765 with a copy of `data/bets.sqlite` (never the live one), run `NINETY_FIVE_APP_URL=http://127.0.0.1:8765 ninety-five watch` from the worktree for a few rounds, then stop both by their saved PIDs.
- Expected: competitions read, wanted league pages read, matches tied (count logged), at least one match page stored with `source='watcher'`, no block, fails 0.
- [ ] **Step 2:** Ledger the counts. No deploy here: merging, pushing and restarting are the user's call at the finish.
