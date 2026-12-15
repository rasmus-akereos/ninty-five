# Oddset alerts on a fresh Pinnacle price — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Oddset Value alerts are raised only 3 h / 1 h before kick-off, and only when Danske Spil still beats a Pinnacle price under an hour old, fetched on demand from a share of the free credits held back from the morning refresh.

**Architecture:** `sharp_odds` gains a one-league fetch shared by the morning `update` and a new `confirm(history, match, now)` that makes sure a match has a fresh Pinnacle price within the day's allowance. `oddset_watch.take_match` gets that as an injected `refresh` callable (like `price`), calls it only for 3 h / 1 h reads with a would-alert selection, re-prices on a fresh fetch, and judges only on a fresh price. `judge` itself stays network-free.

**Tech Stack:** Python 3.14, FastAPI, SQLite (`HistoryStore`), pandas, pytest; vanilla JS in `ninety_five/static/index.html`.

**Spec:** `docs/superpowers/specs/2026-12-15-oddset-fresh-pinnacle-design.md`

## Global Constraints

- `CONFIRM_SHARE = 6` credits of each day's allowance are held back from the morning refresh; on-demand fetches may spend up to the full allowance.
- `CONFIRM_FRESH = 60 min`: a stored Pinnacle price this young needs no fetch.
- `HORIZON = 24 h` (was 48 h).
- Fresh fetch = same request as the morning one: `MARKETS="h2h,totals"`, `BOOKS`, `drop_wide` via `sharp_prices`, logged with `history.log_odds_api`.
- Only 3 h and 1 h reads can alert. Morning reads still store prices, never alert.
- Out of credits or fetch failed: no alert; counted as "not rechecked" for the day.
- Never raise out of a fetch: the watcher must keep reading.
- Tests: `.venv/bin/python -m pytest -q` (702 passing before this plan).

## Review Focus

- A match whose league fetch succeeds but which The Odds API doesn't list (names don't tie): must not be judged on the old price — `confirm` returns `"failed"`. Test in Task 1.
- Several matches of one league at the same kick-off: one fetch serves all (second `confirm` returns `"fresh"` with no call). Test in Task 1.
- The morning refresh after on-demand fetches the day before: the allowance still spreads what is left (no change needed; covered by existing allowance tests).
- A 1 h read after a 3 h alert on the same market: RAISE_STEP rule still holds (existing judge tests; `judge` unchanged).
- A page the model can't price (`price` returns None): no refresh call, no alert. Test in Task 2.

---

### Task 1: One-league fetch, budget split and `confirm` in `sharp_odds`

**Files:**
- Modify: `ninety_five/sharp_odds.py` (constants near line 88; `update` at 209)
- Test: `tests/test_sharp_odds.py`

**Interfaces:**
- Produces:
  - `CONFIRM_SHARE: int = 6`, `CONFIRM_FRESH: pd.Timedelta = 60 min`, `HORIZON = 24 h`
  - `fetch_league(history, sport: str, rows: list[dict], now: pd.Timestamp, key: str) -> int` — one request for `sport`, logs credits, stores prices per tied board row, returns the cost; raises on a failed request (callers catch).
  - `confirm(history, match: dict, now: pd.Timestamp) -> str` — one of `"fresh"` (stored price for this match fetched within `CONFIRM_FRESH`, no call), `"fetched"` (fetched now and the match got a price), `"no_credits"`, `"failed"` (no key, unknown league, request error, or the match not in the reply). Never raises.
- `update` keeps its signature; its budget becomes `allowance(...) - CONFIRM_SHARE` and its loop body calls `fetch_league`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_sharp_odds.py` (reuse `_row`, `_event`, `_fake_get`, `NOW`):

```python
def test_morning_refresh_leaves_the_confirm_share(tmp_path, monkeypatch):
    h = HistoryStore(tmp_path / "h.sqlite")
    h.log_odds_api("2026-11-07T07:00:00+00:00", "soccer_fa_cup", 0, 202)   # (202-10)/24 days = 8 a day
    calls = []
    monkeypatch.setattr(sharp_odds, "api_key", lambda: "k")
    monkeypatch.setattr(sharp_odds, "_get", _fake_get(calls))
    rows = [_row(), _row(key="fd:9", comp="Spain", kickoff="2026-11-07T19:00:00+00:00")]
    sharp_odds.update(h, rows, NOW)
    assert len(calls) == 1          # 8 - 6 held back = 2: one league only


def test_due_sports_soonest_first_within_horizon_and_gap():
    ...  # existing test; expectation becomes ["soccer_epl"]: Germany 2 at +28 h is beyond 24 h


def test_confirm_fetches_the_league_once_then_reuses_it(tmp_path, monkeypatch):
    h = HistoryStore(tmp_path / "h.sqlite")
    calls = []
    monkeypatch.setattr(sharp_odds, "api_key", lambda: "k")
    monkeypatch.setattr(sharp_odds, "_get", _fake_get(calls))
    h.save_board([_row()], "t")
    m = h.match("fd:1")
    assert sharp_odds.confirm(h, m, NOW) == "fetched"
    assert h.sharp_for("fd:1")["fetched_at"] == NOW.isoformat(timespec="seconds")
    assert sharp_odds.confirm(h, m, NOW + pd.Timedelta(minutes=59)) == "fresh"
    assert len(calls) == 1
    assert sharp_odds.confirm(h, m, NOW + pd.Timedelta(minutes=61)) == "fetched"
    assert len(calls) == 2


def test_confirm_respects_the_full_allowance(tmp_path, monkeypatch):
    h = HistoryStore(tmp_path / "h.sqlite")
    h.log_odds_api("2026-11-07T07:00:00+00:00", "soccer_fa_cup", 2, 202)   # (204-10)/24 = 8; 2 spent
    h.log_odds_api("2026-11-07T07:01:00+00:00", "soccer_efl_champ", 6, 196)    # 8 spent: nothing left
    calls = []
    monkeypatch.setattr(sharp_odds, "api_key", lambda: "k")
    monkeypatch.setattr(sharp_odds, "_get", _fake_get(calls))
    h.save_board([_row()], "t")
    assert sharp_odds.confirm(h, h.match("fd:1"), NOW) == "no_credits" and calls == []


def test_confirm_failed_when_the_match_is_not_in_the_reply(tmp_path, monkeypatch):
    h = HistoryStore(tmp_path / "h.sqlite")
    monkeypatch.setattr(sharp_odds, "api_key", lambda: "k")
    monkeypatch.setattr(sharp_odds, "_get", _fake_get([]))
    h.save_board([_row(key="fd:2", home="Arsenal FC", away="Chelsea FC")], "t")
    h.save_sharp("fd:2", "2026-11-07T06:00:00+00:00", {"1": {"odds": 2.0, "book": "pinnacle"}})
    assert sharp_odds.confirm(h, h.match("fd:2"), NOW) == "failed"


def test_confirm_never_raises(tmp_path, monkeypatch):
    h = HistoryStore(tmp_path / "h.sqlite")
    monkeypatch.setattr(sharp_odds, "api_key", lambda: "k")
    monkeypatch.setattr(sharp_odds, "_get", lambda *a: 1 / 0)
    h.save_board([_row()], "t")
    assert sharp_odds.confirm(h, h.match("fd:1"), NOW) == "failed"
    monkeypatch.setattr(sharp_odds, "api_key", lambda: None)
    assert sharp_odds.confirm(h, h.match("fd:1"), NOW) == "failed"
```

If `h.match` doesn't return a row usable by `sport_of`/`match_events` from `save_board`, build the board rows the way `tests/test_oddset_watch.py::_row` does.

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_sharp_odds.py -q`
Expected: FAIL — `confirm` not defined, `update` fetching both leagues, due_sports still including Germany 2.

- [ ] **Step 3: Implement**

In `ninety_five/sharp_odds.py`: the constants above; `fetch_league` from the body of `update`'s loop (request, `log_odds_api`, `save_sharp` per `match_events` pair, return cost); `update` budget `allowance(...) - CONFIRM_SHARE` and its loop calling `fetch_league` inside its existing try/except. `confirm`: sport from `sport_of(match)`; stored `history.sharp_for(match["key"])` younger than `CONFIRM_FRESH` → `"fresh"`; `spent_today + COST > allowance(...)` → `"no_credits"`; else `fetch_league(history, sport, history.board(days=2, now=now), now, key)` and return `"fetched"` if the match's stored price is now dated `now`, otherwise `"failed"`; any exception → `"failed"`. Update the module docstring's Budget section (24 h horizon, the confirm share).

- [ ] **Step 4: Run the tests**

Run: `.venv/bin/python -m pytest tests/test_sharp_odds.py -q` then `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add ninety_five/sharp_odds.py tests/test_sharp_odds.py
git commit -m "Pinnacle prices: the morning refresh covers 24 h and leaves 6 credits a day for fetching one league on demand before kick-off"
```

---

### Task 2: The watcher confirms before it alerts

**Files:**
- Modify: `ninety_five/oddset_watch.py` (`take_match`, `judge`, `view`), `ninety_five/tips_watch.py` (`state` default), `ninety_five/alerts.py` (`value_alert`), `ninety_five/app.py` (`watch_oddset_match`), `ninety_five/static/index.html` (`oddsetLine`)
- Test: `tests/test_oddset_watch.py`, `tests/test_alerts.py`, `tests/test_app.py`

**Interfaces:**
- Consumes: `sharp_odds.confirm(history, match, now) -> str` (Task 1).
- Produces:
  - `take_match(history, match_key, slot, text, title, now, price, refresh=None)` — `refresh(match, now) -> "fresh"|"fetched"|"no_credits"|"failed"`; `None` behaves as `"failed"`.
  - `_picks(selections) -> list[dict]` — the selections `judge` would alert on (recommended, basis in `VALUE_BASES`); `judge` uses it.
  - Watcher state key `"oddset_unconfirmed": {day: n}` (only today's day kept); `view(...)` adds `"unconfirmed_today": int`.
  - `alerts.value_alert(match, sel, sharp_at, key, now=None)` — with `now`, the Pinnacle part reads `(Pinnacle 07:10, 8 min old)`.

Behaviour of `take_match` once the page is ok and priced:
- `slot == "morning"` → no refresh, no judge.
- `slot in ("3h", "1h")` and `_picks(selections)` non-empty → `r = refresh(match, now)`; `"fetched"` → `selections = price(match, odds)` again; `"fresh"`/`"fetched"` → `judge`; otherwise count one for today in `oddset_unconfirmed`, no alert.
- `selections` None or no picks → no refresh call.

- [ ] **Step 1: Write the failing tests**

In `tests/test_oddset_watch.py`, using `_tied`, `_sel`, the Hull–Tottenham fixtures (`danskespil_oddset_match_hull_tottenham.*`) as the existing take_match tests do. Kick-off is `2026-12-20 17:30` local, so the 3 h read is at `14:30`:

```python
def _page():
    return ((DATA / "danskespil_oddset_match_hull_tottenham.txt").read_text(),
            (DATA / "danskespil_oddset_match_hull_tottenham.title").read_text())


def test_morning_read_never_alerts_or_fetches(h):
    now = local("2026-12-20 09:00")
    _tied(h, now)
    calls = []
    r = oddset_watch.take_match(h, "fd:2", "morning", *_page(), now, lambda m, o: [_sel()],
                                lambda m, t: calls.append(1) or "fetched")
    assert r["ok"] and r["alerts"] == [] and calls == []


def test_three_hour_read_alerts_on_a_fresh_price_after_repricing(h):
    now = local("2026-12-20 14:30")
    _tied(h, now)
    priced = []
    def price(m, o):
        priced.append(1)
        return [_sel(ev=0.05)]
    r = oddset_watch.take_match(h, "fd:2", "3h", *_page(), now, price, lambda m, t: "fetched")
    assert r["alerts"] == ["value:fd:2:1"] and len(priced) == 2


def test_fresh_stored_price_alerts_without_repricing(h):
    now = local("2026-12-20 14:30")
    _tied(h, now)
    priced = []
    r = oddset_watch.take_match(h, "fd:2", "3h", *_page(), now, lambda m, o: priced.append(1) or [_sel()],
                                lambda m, t: "fresh")
    assert r["alerts"] == ["value:fd:2:1"] and len(priced) == 1


@pytest.mark.parametrize("outcome", ["no_credits", "failed"])
def test_no_fresh_price_no_alert_and_counted(h, outcome):
    now = local("2026-12-20 14:30")
    _tied(h, now)
    r = oddset_watch.take_match(h, "fd:2", "3h", *_page(), now, lambda m, o: [_sel()], lambda m, t: outcome)
    assert r["alerts"] == [] and h.values("2026-12-01") == []
    assert oddset_watch.view(h, now)["unconfirmed_today"] == 1


def test_no_candidate_no_fetch(h):
    now = local("2026-12-20 14:30")
    _tied(h, now)
    calls = []
    for sels in (None, [_sel(rec=False)]):
        oddset_watch.take_match(h, "fd:2", "1h", *_page(), now, lambda m, o: sels,
                                lambda m, t: calls.append(1) or "fetched")
    assert calls == []
```

(`take_match` doesn't refuse a slot already read; the planner does, so calling it twice for "1h" is fine in a test.)

In `tests/test_alerts.py`:

```python
def test_value_alert_says_how_old_the_pinnacle_price_is():
    a = alerts.value_alert(ARS, {"market": "X", "odds": 3.5, "ev": 0.04, "basis": "sharp"},
                           "2026-12-19T06:10:00+00:00", "k", now=UTC("2026-12-19 06:18"))
    assert "(Pinnacle 07:10, 8 min old)" in a["body"]
```

In `tests/test_app.py::test_watch_oddset_readings_tie_and_take_a_match`, the expected `oddset` dict gains `"unconfirmed_today": 0`.

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_oddset_watch.py tests/test_alerts.py tests/test_app.py -q`
Expected: FAIL — `take_match` takes no `refresh`, morning read alerts, no `unconfirmed_today`, no age in the alert.

- [ ] **Step 3: Implement**

As in the Interfaces block. `judge` passes `now` to `value_alert`; `value_alert` adds `, {n} min old` with n = whole minutes between `sharp_at` and `now` (never negative). `tips_watch.state` default `"oddset_unconfirmed": {}`. `app.watch_oddset_match` passes `sharp_odds.confirm` as `refresh` (import `sharp_odds` is already in app.py). `oddsetLine` in `index.html` appends `` ` · ${o.unconfirmed_today} value price(s) not rechecked today (no fresh Pinnacle price)` `` when non-zero. Update `oddset_watch`'s module docstring and `judge`'s docstring (alerts only 3 h / 1 h, on a fresh price).

Existing tests that call `take_match` positionally keep working (`refresh` defaults to None). Existing tests that expect a morning read to alert, if any, change to a 3 h read with `refresh=lambda m, t: "fresh"`; record any such change as a ruling.

- [ ] **Step 4: Run the tests**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add ninety_five/oddset_watch.py ninety_five/tips_watch.py ninety_five/alerts.py ninety_five/app.py ninety_five/static/index.html tests/test_oddset_watch.py tests/test_alerts.py tests/test_app.py
git commit -m "Oddset alerts: only 3 h and 1 h before kick-off, and only on a Pinnacle price under an hour old, fetched for the league when needed"
```
