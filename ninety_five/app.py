"""FastAPI web app: enter Danske Spil odds, get model prices and value bets."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import (alerts, fixtures, implied, import_odds, scheduler, service, sharp_odds, stats, oddset_watch, tips, tips_results, tips_watch, track, tuning,
               uefa, us_sports, validate)
from .model import COMBO_SEP, DixonColes, combo_probability, markets, overlap
from .history import HistoryStore
from .store import BetStore, DuplicateBet
from .value import Settings, evaluate, market_probabilities, overround

STATIC = Path(__file__).resolve().parent / "static"

store = BetStore()
history = HistoryStore()


@asynccontextmanager
async def lifespan(_app):
    try:  # a tuned club half-life survives restarts
        tuning.apply_stored(history)
    except Exception as exc:
        log.warning("could not apply tuned settings: %s", exc)
    # The daily fetch (07:00 Copenhagen time, with catch-up on start).
    scheduler.start(history, store)
    # Alerts that couldn't be sent at once are retried every five minutes.
    alerts.start(history)
    yield


app = FastAPI(title="ninety-five", lifespan=lifespan)
log = logging.getLogger("ninety_five")


def get_model(dataset: str, refresh: bool = False) -> DixonColes:
    try:
        return service.get_model(dataset, refresh=refresh)
    except fixtures.ApiKeyMissing as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # network / unknown league
        raise HTTPException(502, f"Could not load data for {dataset}: {exc}") from exc


# ----------------------------------------------------------------- schemas
class SettingsIn(BaseModel):  # the model weight alpha is the server's (tuning.py)
    kelly_fraction: float = Field(0.25, ge=0, le=1)
    max_stake_pct: float = Field(0.03, ge=0, le=1)
    min_edge: float = 0.03
    bankroll: float = Field(1000.0, gt=0)
    match_limit_pct: float = Field(0.05, ge=0, le=1)
    gap_warn: float = Field(0.15, ge=0, le=1)


class EvaluateIn(BaseModel):
    dataset: str = "INTL"
    home: str
    away: str
    neutral: bool = False
    odds: dict[str, float] = {}
    settings: SettingsIn = SettingsIn()
    match_key: str | None = None  # board match the odds belong to (fd:/espn:)


class BetIn(BaseModel):
    dataset: str
    home: str
    away: str
    market: str
    odds: float = Field(gt=1)
    stake: float = Field(gt=0)
    p_model: float | None = None
    p_blend: float | None = None
    ev: float | None = None
    match_id: int | None = None
    kickoff: str | None = None
    match_key: str | None = None


class SettleIn(BaseModel):
    home_goals: int | None = None
    away_goals: int | None = None
    closing_odds: float | None = None
    void: bool = False
    cash_out: float | None = Field(None, ge=0)  # Take Profit: amount paid out


# ------------------------------------------------------------------ routes
@app.get("/")
def index() -> FileResponse:
    # Always revalidate, so an updated page is picked up on the next load.
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/datasets")
def datasets() -> dict[str, str]:
    return service.datasets()


STALE_AFTER = pd.Timedelta(hours=6)


def _credits() -> dict:
    """The Odds API's state for the board: whether a key is set, credits left
    and today's allowance."""
    if not sharp_odds.api_key():
        return {"enabled": False}
    now = pd.Timestamp.now(tz="UTC")
    try:
        st = history.odds_api_state(now)
    except Exception as exc:
        log.warning("could not read odds api state: %s", exc)
        return {"enabled": True}
    return {"enabled": True, "remaining": st["remaining"], "spent_today": st["spent_today"],
            "allowance": sharp_odds.allowance(st["remaining"], st["spent_today"], now)}


def _stored_board(days: int, min_edge: float) -> dict:
    fetched = history.fetched_at()
    stale = fetched is None or pd.Timestamp.now(tz="UTC") - pd.Timestamp(fetched) > STALE_AFTER
    checks = history.validation()
    rows = []
    oddset = history.oddset_events()
    for r in service.with_min_odds(history.board(days), min_edge):
        note = validate.unproven(r, checks)
        r = {**r, "unproven": note} if note else r
        if (oddset.get(r["key"]) or {}).get("read_at"):
            r = {**r, "oddset_read_at": oddset[r["key"]]["read_at"]}
        if uefa.EUROPEAN_ONLY in (r.get("leagues") or []):  # the stored board keeps leagues, not the flag
            r = {**r, "european_only": True}
        rows.append(r)
    return {
        "fixtures": rows,
        "sharp": _credits(),
        "fetched_at": fetched,
        "stale": stale,
        "last_auto": history.last_run("auto"),
    }


@app.get("/api/fixtures")
def fixture_board(days: int = 7, min_edge: float = 0.08) -> dict:
    """The stored board: upcoming matches from the last fetch with their latest
    model prices and form. Never contacts the fixture sources."""
    return _stored_board(days, min_edge)


@app.post("/api/fixtures/refresh")
def refresh_fixture_board(days: int = 7, min_edge: float = 0.08) -> dict:
    """Fetch fresh fixtures, store a snapshot of every match, fetch results and
    settle finished bets, then return the stored board."""
    try:
        out = service.run_refresh(history, store, days, kind="manual")
    except fixtures.ApiKeyMissing as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"Could not fetch fixtures: {exc}") from exc
    if out is None:
        return {**_stored_board(days, min_edge), "warnings": ["Refresh already running"], "auto_settled": []}
    return {**_stored_board(days, min_edge), "warnings": out["warnings"], "auto_settled": out["auto_settled"]}


class ImportIn(BaseModel):
    text: str = Field(max_length=200_000)
    title: str = ""


@app.post("/api/import-odds")
def import_page_odds(req: ImportIn) -> dict:
    """Odds read from a Danske Spil match page by the bookmark button, matched
    to a stored board match (match_key None if no single match fits)."""
    try:
        import_odds.keep_page(req.text, req.title)
    except OSError as exc:  # keeping the page is a convenience, never a failure
        log.warning("could not keep imported page: %s", exc)
    coupon = tips.parse_page(req.text, req.title)
    if coupon:  # a Tips coupon: the Tips tab
        return {"home": None, "away": None, "odds": {}, "match_key": None, "us": None, "tips": coupon}
    us = import_odds.parse_us_page(req.text, req.title)
    if us["sport"]:  # NFL / NBA / college football: a game on the US tab
        game, odds = import_odds.find_us_game(us, history.us_games(us["sport"], pd.Timestamp.now(tz="UTC")))
        return {"home": us["home"], "away": us["away"], "odds": odds if game else us["odds"], "match_key": None,
                "us": {"sport": us["sport"], "key": game["key"] if game else None}}
    parsed = import_odds.parse_page(req.text, req.title)
    match = None
    if parsed["home"] and parsed["away"]:
        match = import_odds.find_match(parsed["home"], parsed["away"], history.board(days=30))
    return {**parsed, "match_key": match["key"] if match else None, "us": None}


class TipsMatch(BaseModel):
    home: str = ""
    away: str = ""
    league: str | None = None
    odds: list[float] | None = None
    crowd: list[float] | None = None
    trend: list[float] | None = None
    p: list[float] | None = None
    p_source: str | None = None


class TipsAnalyseIn(BaseModel):
    matches: list[TipsMatch] = Field(max_length=30)
    payout: float | None = Field(None, gt=0, le=1)
    stake: float = Field(5, gt=0)
    pool: float | None = Field(None, ge=0)
    guarantee: float | None = Field(None, ge=0)
    rows_sold: int | None = Field(None, gt=0, le=10_000_000)
    budget: float | None = Field(None, ge=0, le=100_000)
    mine: list[str] | None = None


class TipsResultsIn(BaseModel):
    coupons: list[dict] = Field(max_length=5000)


def import_tips_results(coupons: list) -> dict:
    """Finished coupons from Danske Spil's results page (the results bookmark
    or the watcher): stored, and the played coupons they decide settled."""
    rows = [tips_results.normalise(c) if isinstance(c, dict) else None for c in coupons]
    good = [r for r in rows if r]
    now = pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds")
    added = history.save_tips_results(good, now)
    # Played coupons these results decide are settled with them.
    settled = tips_results.settlements(history.tips_results(), history.tips_coupons())
    raised = 0
    for coupon_id, outcomes, paid in settled:
        coupon = history.settle_tips(coupon_id, outcomes, paid, now)
        # A coupon that paid is worth telling the user about (alerts.py).
        if alerts.raise_alert(history, alerts.paid_alert(coupon, outcomes, paid), pd.Timestamp(now)) is not None:
            raised += 1
    return {"added": added, "skipped": len(rows) - len(good), "total": len(history.tips_results()),
            "settled": len(settled), "alerts": raised}


@app.post("/api/tips/results")
def tips_results_import(req: TipsResultsIn) -> dict:
    """Finished coupons from Danske Spil's results page (the results bookmark)."""
    return import_tips_results(req.coupons)


@app.get("/api/tips/results")
def tips_results_summary() -> dict:
    """Per kind of coupon: rows sold, guarantees and how much it paid back;
    and how often signs came in against the tippers' share and the trend."""
    rs = history.tips_results()
    return {"coupons": len(rs), "first": rs[-1]["closes"] if rs else None, "last": rs[0]["closes"] if rs else None,
            "types": tips_results.summary(rs), "calibration": tips_results.calibration(rs)}


@app.post("/api/tips/analyse")
def tips_analyse(req: TipsAnalyseIn) -> dict:
    """A Tips coupon's signs judged against the other tippers (tips.py)."""
    return tips.analyse([m.model_dump() for m in req.matches], {"payout": req.payout, "stake": req.stake, "pool": req.pool,
                                                           "guarantee": req.guarantee, "rows_sold": req.rows_sold},
                        mine=req.mine, budget=req.budget)


class TipsPinnacleIn(BaseModel):
    matches: list[TipsMatch] = Field(max_length=30)
    fetch: bool = False


@app.post("/api/tips/pinnacle")
def tips_pinnacle(req: TipsPinnacleIn) -> dict:
    """Pinnacle's fair probabilities for a coupon: stored prices for free; with
    fetch, the leagues still missing (1 credit each)."""
    r = tips.pinnacle(history, [m.model_dump() for m in req.matches], fetch=req.fetch)
    return {**r, "credits": _credits()}


class TipsPlayedIn(BaseModel):
    game: str | None = None
    name: str | None = None
    matches: list[TipsMatch] = Field(max_length=30)
    coupon: list[str] = Field(max_length=30)
    rows: int = Field(gt=0)
    cost: float = Field(gt=0)
    chance: float = Field(ge=0, le=1)
    ev: float = Field(ge=0)
    settings: dict = {}


@app.post("/api/tips/coupons")
def tips_log(req: TipsPlayedIn) -> dict:
    """Log a Tips coupon as played, with what it was worth when played."""
    if len(req.coupon) != len(req.matches) or not all(req.coupon):
        raise HTTPException(400, "One or more signs for every match")
    return history.log_tips(req.model_dump(), pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"))


@app.get("/api/tips/coupons")
def tips_list() -> dict:
    coupons = history.tips_coupons()
    return {"coupons": coupons, "summary": tips.summary(coupons)}


class TipsSettleIn(BaseModel):
    outcomes: list[str] = Field(max_length=30)
    received: float | None = Field(None, ge=0)


@app.post("/api/tips/coupons/{coupon_id}/settle")
def tips_settle(coupon_id: int, req: TipsSettleIn) -> dict:
    """The results per match; a coupon with every match right needs the
    amount Danske Spil paid."""
    c = history.tips_coupon(coupon_id)
    if c is None:
        raise HTTPException(404, "No such coupon")
    outcomes = [o.strip().upper() for o in req.outcomes]
    if len(outcomes) != len(c["coupon"]) or any(o not in ("1", "X", "2") for o in outcomes):
        raise HTTPException(400, "One result (1, X or 2) for every match")
    won = tips.hit(c["coupon"], outcomes)
    if won and not req.received:
        raise HTTPException(400, "Every match right: enter the amount Danske Spil paid")
    return history.settle_tips(coupon_id, outcomes, req.received if won else 0.0,
                               pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"))


class TipsHedgeIn(BaseModel):
    results: list[str | None] = Field(max_length=30)
    odds: list[list[float] | None] | None = Field(None, max_length=30)
    back: float | None = Field(None, ge=0)  # kr. back if the coupon loses; None locks in the most


@app.post("/api/tips/coupons/{coupon_id}/hedge")
def tips_hedge(coupon_id: int, req: TipsHedgeIn) -> dict:
    """Bets on the matches left that lock in an amount on a coupon still
    alive: the result so far per match ("" for a match still to play)."""
    c = history.tips_coupon(coupon_id)
    if c is None:
        raise HTTPException(404, "No such coupon")
    n = len(c["coupon"])
    if len(req.results) != n or (req.odds is not None and len(req.odds) != n):
        raise HTTPException(400, "One entry for every match")
    if any(r and r.strip().upper() not in ("1", "X", "2") for r in req.results):
        raise HTTPException(400, "Results are 1, X or 2, or empty for a match still to play")
    out = tips.hedge(c, req.results, req.odds, req.back)
    # Fixtures from a little before the coupon was logged, so an older
    # meeting of the same teams isn't taken.
    since = pd.Timestamp(c["created_at"]) - pd.Timedelta(hours=3)
    out["kickoffs"] = tips.kickoffs(c["matches"], history.board(10, now=since))
    return out


@app.delete("/api/tips/coupons/{coupon_id}")
def tips_delete(coupon_id: int) -> dict:
    """Remove a coupon logged by mistake (open coupons only)."""
    if history.tips_coupon(coupon_id) is None:
        raise HTTPException(404, "No such coupon")
    if not history.delete_open_tips(coupon_id):
        raise HTTPException(409, "A settled coupon stays in the log")
    return {"deleted": coupon_id}


# ------------------------------------------------------------------ alerts
def _alert_settings() -> dict:
    return alerts.settings(history.alert_settings())


@app.get("/api/alerts")
def alerts_list() -> dict:
    """The latest alerts, their settings, and whether they can be sent."""
    cfg = alerts.config()
    return {"alerts": history.alerts(), "settings": _alert_settings(),
            "delivery": {"configured": cfg["server"] is not None, "problem": cfg["problem"]}}


@app.put("/api/alerts/settings")
def alerts_settings(patch: dict) -> dict:
    """Change some alert settings; the others stay."""
    try:
        good = alerts.checked(patch)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    stored = history.alert_settings() or {}
    merged = {**stored, **good}
    if "kinds" in good:
        merged["kinds"] = {**(stored.get("kinds") or {}), **good["kinds"]}
    history.set_alert_settings(merged)
    return _alert_settings()


@app.post("/api/alerts/test")
def alerts_test() -> dict:
    """Send a test alert, to see that the phone and the laptop are reached."""
    now = pd.Timestamp.now(tz="UTC")
    new_id = alerts.raise_alert(history, alerts.test_alert(now), now)
    row = next((a for a in history.alerts() if a["id"] == new_id), None)
    if row is None:  # two presses within the same second
        raise HTTPException(409, "A test alert was sent a moment ago")
    return {"alert": row}


# ------------------------------------------------------------- the watcher
# `ninety-five watch` (watch.py) reads Danske Spil's pages and hands them in
# here; tips_watch.py decides what they mean. An odd reading must never break
# the watcher's round, so these answer 200 with ok: false instead of raising.
def _watch(kind: str, fn, *args) -> dict:
    try:
        return fn(*args)
    except HTTPException:
        raise
    except Exception as exc:
        log.warning("watcher reading not taken: %s", exc, exc_info=True)
        try:  # stamped and counted, so it isn't read again every round
            tips_watch.read_done(history, kind, False, _now())
        except Exception as again:
            log.warning("could not count the reading: %s", again)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


class WatchCard(BaseModel):
    href: str | None = None
    text: str = Field("", max_length=2000)


class WatchListIn(BaseModel):
    cards: list[WatchCard] = Field(max_length=200)


class WatchCouponIn(BaseModel):
    id: int
    text: str = Field(max_length=60_000)
    title: str = Field("", max_length=500)


class WatchFailedIn(BaseModel):
    kind: str = Field(pattern="^(list|coupon|results|competitions|league|match)$")
    id: int | None = None
    match_key: str | None = Field(None, max_length=100)
    slot: str | None = Field(None, pattern="^(morning|3h|1h)$")
    competition: str | None = Field(None, max_length=100)
    error: str = Field("", max_length=500)


class WatchTroubleIn(BaseModel):
    cause: str = Field(pattern="^blocked$")
    detail: str = Field(max_length=200)


def _now() -> pd.Timestamp:
    return pd.Timestamp.now(tz="UTC")


@app.get("/api/watch/plan")
def watch_plan() -> dict:
    """What the watcher should read now: the Tips pages (tips_watch.PACES),
    then the Oddset pages (oddset_watch.PACES)."""
    now = _now()
    plan = tips_watch.reading_list(history, now)
    return {**plan, "items": plan["items"] + oddset_watch.reading_list(history, now)}


@app.post("/api/watch/list")
def watch_list(req: WatchListIn) -> dict:
    return _watch("list", tips_watch.take_list, history, [c.model_dump() for c in req.cards], _now())


@app.post("/api/watch/coupon")
def watch_coupon(req: WatchCouponIn) -> dict:
    if history.open_coupon(req.id) is None:
        raise HTTPException(404, "Not a coupon on the list")
    return _watch("coupon", tips_watch.take_coupon, history, req.id, req.text, req.title, _now())


@app.post("/api/watch/results")
def watch_results(req: TipsResultsIn) -> dict:
    def take() -> dict:
        r = import_tips_results(req.coupons)
        tips_watch.results_done(history, len(req.coupons), _now())
        return r
    return _watch("results", take)


@app.post("/api/watch/failed")
def watch_failed(req: WatchFailedIn) -> dict:
    """A page the watcher couldn't load, or a reading this app refused."""
    log.warning("watcher could not read %s %s: %s", req.kind, req.id or "", req.error)
    if req.kind in oddset_watch.KINDS:
        oddset_watch.read_failed(history, req.kind, req.match_key, req.slot, req.competition, _now())
    else:
        tips_watch.read_failed(history, req.kind, req.id, _now())
    return {"ok": True}


class WatchLinksIn(BaseModel):
    links: list[dict] = Field(max_length=2000)


class WatchLeagueIn(WatchLinksIn):
    competition: str = Field(max_length=100)


class WatchMatchIn(BaseModel):
    match_key: str = Field(max_length=100)
    slot: str = Field(pattern="^(morning|3h|1h)$")
    text: str = Field(max_length=100_000)
    title: str = Field("", max_length=500)


class WatchSwitchIn(BaseModel):
    off: bool


@app.post("/api/watch/oddset/competitions")
def watch_oddset_competitions(req: WatchLinksIn) -> dict:
    return _watch("competitions", oddset_watch.take_competitions, history, req.links, _now())


@app.post("/api/watch/oddset/league")
def watch_oddset_league(req: WatchLeagueIn) -> dict:
    if req.competition not in oddset_watch.WANTED:
        raise HTTPException(404, "Not a league the watcher reads")
    return _watch("league", oddset_watch.take_league, history, req.competition, req.links, _now())


def _price_for_watcher(match: dict, odds: dict) -> list[dict] | None:
    """The watcher's prices, evaluated and stored as the bookmark import's
    are. A match the model can't price: the prices are stored, not judged."""
    req = EvaluateIn(dataset=match["dataset"], home=match["home"], away=match["away"], neutral=bool(match["neutral"]),
                     odds=odds, match_key=match["key"])
    try:
        return _evaluate(req, source="watcher")["selections"]
    except HTTPException as exc:  # 404: a team the model doesn't know; others: the data couldn't be loaded
        log.warning("%s – %s can't be priced (%s): Oddset prices stored, not judged", match["home"], match["away"], exc.detail)
        history.record_odds(match["key"], match["dataset"], match["home"], match["away"],
                            [{"market": m, "odds": o} for m, o in odds.items()], _now().isoformat(timespec="milliseconds"),
                            source="watcher")
        return None


@app.post("/api/watch/oddset/match")
def watch_oddset_match(req: WatchMatchIn) -> dict:
    if req.match_key not in history.oddset_events():
        raise HTTPException(404, "No Oddset page known for this match")
    r = _watch("match", oddset_watch.take_match, history, req.match_key, req.slot, req.text, req.title, _now(),
               _price_for_watcher, lambda m, t: sharp_odds.confirm(history, m, t))
    return {k: v for k, v in r.items() if k != "selections"}


@app.get("/api/stats/value-alerts")
def value_alert_stats() -> dict:
    """Value alerts of the last 30 days, and whether Pinnacle's next price
    still agreed (oddset_watch.tally)."""
    return oddset_watch.tally(history, (_now() - pd.Timedelta(days=30)).isoformat(timespec="seconds"))


@app.post("/api/watch/oddset/switch")
def watch_oddset_switch(req: WatchSwitchIn) -> dict:
    oddset_watch.set_off(history, req.off)
    return _watch_view()


class WatchMaintenanceIn(BaseModel):
    detail: str = Field("", max_length=300)


@app.post("/api/watch/maintenance")
def watch_maintenance(req: WatchMaintenanceIn) -> dict:
    """Danske Spil shows its maintenance notice: reading waits a while."""
    tips_watch.maintenance(history, req.detail, _now())
    return {"ok": True}


@app.post("/api/watch/heartbeat")
def watch_heartbeat() -> dict:
    tips_watch.heartbeat(history, _now())
    return {"ok": True}


@app.post("/api/watch/trouble")
def watch_trouble(req: WatchTroubleIn) -> dict:
    tips_watch.blocked(history, req.detail, _now())
    return {"ok": True}


def _watch_view() -> dict:
    today = _now().tz_convert(tips_watch.TZ).normalize().tz_convert("UTC").isoformat(timespec="seconds")
    open_ = [{**{k: v for k, v in o.items() if k != "reading"}, "read": bool(o["reading"])}
             for o in tips_watch.live_open(history, _now(), today)]
    return {"state": tips_watch.state(history), "open": open_, "oddset": oddset_watch.view(history, _now())}


@app.get("/api/watch")
def watch_view() -> dict:
    """The watcher's state and today's and later open coupons, for the page."""
    return _watch_view()


@app.post("/api/watch/pause")
def watch_pause() -> dict:
    tips_watch.pause(history, "paused in the app")
    return _watch_view()


@app.post("/api/watch/resume")
def watch_resume() -> dict:
    tips_watch.resume(history)
    return _watch_view()


@app.get("/api/tips/open/{open_id}")
def tips_open(open_id: int) -> dict:
    """An open coupon as the watcher last read it, in the shape the bookmark
    import gives, so the Tips tab loads it the same way."""
    row = history.open_coupon(open_id)
    if row is None or not row["reading"]:
        raise HTTPException(404, "That coupon hasn't been read yet")
    return {"tips": row["reading"], "read_at": row["read_at"], "url": row["url"]}


@app.get("/tips_results_read.js")
def tips_results_reader() -> FileResponse:
    """The results-page reader, shared by the results bookmark and the watcher."""
    return FileResponse(STATIC / "tips_results_read.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.get("/api/track-record")
def track_record(competition: str | None = None) -> dict:
    """Model vs Danske Spil vs result on finished board matches."""
    matches = history.finished(competition or None)
    bets_by_key: dict[str, list[str]] = {}
    for b in store.list():
        if b.get("match_key"):
            bets_by_key.setdefault(b["match_key"], []).append(f"{b['market']} @ {b['odds']:.2f}")
    recent = []
    for m in matches[:50]:
        market = market_probabilities({k: v for k, v in m["odds"].items() if k in ("1", "X", "2")})
        recent.append({
            "kickoff": m["kickoff"], "competition": m["competition"], "detail": m["detail"],
            "home": m["home"], "away": m["away"], "result": f"{m['hg']}-{m['ag']}",
            "model": {k: m["probabilities"].get(k) for k in ("1", "X", "2")},
            "market": {k: market[k] for k in ("1", "X", "2")} if "1" in market else None,
            "bets": bets_by_key.get(m["key"], []),
        })
    return {"summary": track.summary(matches), "matches": recent}


@app.get("/api/stats/betting")
def stats_betting() -> dict:
    bets = store.list()
    return stats.betting(bets, history.competitions(), _sharp_at_kickoff(bets))


def _utc(t) -> pd.Timestamp:
    t = pd.Timestamp(t)
    return t.tz_convert("UTC") if t.tzinfo else t.tz_localize("UTC")


def _fair(match_key: str | None, prices: dict[str, float]) -> dict[str, float]:
    """Pinnacle's de-margined probabilities: two-way markets for NFL / NBA
    games, football's markets otherwise."""
    if match_key and match_key.startswith("us:"):
        return us_sports.fair(prices)
    return market_probabilities(prices)


def _kickoff(match_key: str | None) -> str | None:
    if not match_key:
        return None
    m = history.us_game(match_key) if match_key.startswith("us:") else history.match(match_key)
    return (m or {}).get("kickoff")


def _sharp_at_kickoff(bets: list[dict]) -> dict[int, float]:
    """bet id -> Pinnacle's fair probability for its market, from the last
    fetch before kick-off (the latest so far for matches not yet started)."""
    out: dict[int, float] = {}
    for b in bets:
        if not b.get("match_key"):  # sharp prices are stored per board match
            continue
        kickoff = b.get("kickoff") or _kickoff(b["match_key"])
        if not kickoff:
            continue
        prices = history.sharp_before(b["match_key"], _utc(kickoff).isoformat(timespec="seconds"))  # fetched_at is ISO UTC
        p = _fair(b["match_key"], prices).get(b["market"])
        if p is not None:
            out[b["id"]] = p
    return out


@app.get("/api/stats/soft")
def stats_soft() -> dict:
    """Typed Danske Spil prices against Pinnacle's fair prices, by league and market."""
    fits: dict[tuple, dict] = {}  # one implied-goals fit per sharp fetch
    rows = []
    last: dict[tuple, dict] = {}  # only the last typed price per match and market (slips get corrected)
    for p in history.typed_vs_sharp():
        last[(p["match_key"], p["market"])] = p
    for p in last.values():
        ident = (p["match_key"], p["fetched_at"])
        if ident not in fits:
            direct = _fair(p["match_key"], p["sharp"])
            try:
                fitted = None if p["match_key"].startswith("us:") else implied.grid(p["sharp"])
            except Exception:
                fitted = None
            fits[ident] = {"direct": direct, "implied": markets(fitted[1]) if fitted else {}}
        f = fits[ident]
        prob, basis = f["direct"].get(p["market"]), "sharp"
        if prob is None:
            prob, basis = f["implied"].get(p["market"]), "implied"
        if prob is None:
            continue
        m = (history.us_game(p["match_key"]) if p["match_key"].startswith("us:") else history.match(p["match_key"])) or {}
        rows.append({"competition": p["competition"], "market": p["market"], "odds": p["odds"],
                     "gap": float(p["odds"] * prob - 1), "basis": basis, "fair": float(1 / prob),
                     "match": f"{m.get('home', '')} – {m.get('away', '')}", "kickoff": m.get("kickoff")})
    return stats.soft_prices(rows)


@app.get("/api/stats/model")
def stats_model() -> dict:
    return stats.model_insight(history.finished())


@app.get("/api/tuning")
def tuning_overview() -> dict:
    return tuning.overview(history)


@app.post("/api/tuning/{log_id}/revert")
def revert_tuning(log_id: int) -> dict:
    try:
        row = history.revert(log_id, pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if row["setting"] == "half_life":
        service.set_club_half_life(row["new"])
    return row


@app.get("/api/teams")
def teams(dataset: str = "INTL") -> dict:
    m = get_model(dataset)
    return {"teams": m.teams, "as_of": str(m.as_of.date())}


@app.post("/api/refresh")
def refresh(dataset: str = "INTL") -> dict:
    m = get_model(dataset, refresh=True)
    return {"teams": len(m.teams), "as_of": str(m.as_of.date())}


@app.get("/api/ratings")
def ratings(dataset: str = "INTL", top: int = 50) -> list[dict]:
    return get_model(dataset).ratings().head(top).round(3).to_dict(orient="records")


def _staked_on(req: EvaluateIn) -> float:
    """Kroner in open bets on this match (by board key, else by team names)."""
    try:
        bets = store.list()
    except Exception as exc:  # the bet log must never break pricing
        log.warning("could not read bets: %s", exc)
        return 0.0
    def same(b):
        if req.match_key and b.get("match_key"):
            return b["match_key"] == req.match_key
        return (b["dataset"], b["home"], b["away"]) == (req.dataset, req.home, req.away)
    return float(sum(b["stake"] for b in bets if b["status"] == "open" and same(b)))


@app.post("/api/evaluate")
def evaluate_match(req: EvaluateIn) -> dict:
    return _evaluate(req)


def _evaluate(req: EvaluateIn, source: str | None = None) -> dict:
    """`source`: who the prices come from, stored with them ("watcher"; None
    for typed or bookmark-imported prices)."""
    # Stamp typed odds on arrival: requests can finish out of order while the
    # model is (re)fitting, and the newest typed price must win.
    received = pd.Timestamp.now(tz="UTC").isoformat(timespec="milliseconds")
    m = get_model(req.dataset)
    try:
        lh, la = m.expected_goals(req.home, req.away, req.neutral)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    sm = m.score_matrix(req.home, req.away, req.neutral)
    probs = markets(sm)
    odds = {k: v for k, v in req.odds.items() if v and v > 1}
    competition = None
    if req.match_key:
        try:
            competition = (history.match(req.match_key) or {}).get("competition")
        except Exception as exc:  # history must never break pricing
            log.warning("could not look up match: %s", exc)
    try:
        alpha, alpha_scope = tuning.alpha_for(history.tuned(), competition)
    except Exception as exc:
        log.warning("could not read tuned settings: %s", exc)
        alpha, alpha_scope = tuning.ALPHA_DEFAULT, "default"
    sharp, sharp_probs, fitted = _sharp_context(req.match_key)
    implied_probs = markets(fitted[1]) if fitted else {}
    already = _staked_on(req)
    st = Settings(alpha=alpha, **req.settings.model_dump())
    weak = bool(sharp) and not implied.has_goal_line({m: p["odds"] for m, p in sharp["prices"].items()})
    selections = evaluate(probs, odds, st, already_staked=already, sharp=sharp_probs, implied=implied_probs,
                          goals_from_1x2=weak)
    # Previous visit's prices are shown as hints, so read them before storing.
    last_odds: dict = {}
    try:
        last_odds = history.last_odds(req.match_key, req.dataset, req.home, req.away)
        history.record_odds(req.match_key, req.dataset, req.home, req.away, [s.to_dict() for s in selections], received,
                            source=source)
    except Exception as exc:  # history must never break pricing
        log.warning("could not record odds: %s", exc)

    flat = [(int(i), int(j), float(sm[i, j])) for i, j in np.ndindex(sm.shape)]
    top_scores = sorted(flat, key=lambda t: -t[2])[:8]
    margins = {}
    if all(k in odds for k in ("1", "X", "2")):
        margins["1X2"] = overround([odds["1"], odds["X"], odds["2"]])
    if all(k in odds for k in ("Over 2.5", "Under 2.5")):
        margins["O/U 2.5"] = overround([odds["Over 2.5"], odds["Under 2.5"]])
    return {
        "home": req.home,
        "away": req.away,
        "xg": [lh, la],
        "data_matches": [m.n_matches.get(req.home, 0), m.n_matches.get(req.away, 0)],
        "model_as_of": str(m.as_of.date()),
        "match_exposure": {"staked": already, "limit": round(st.match_limit_pct * st.bankroll, 2)},
        "probabilities": probs,
        "fair_odds": {k: (1 / v if v > 0 else None) for k, v in probs.items()},
        "top_scores": [{"score": f"{i}-{j}", "p": p} for i, j, p in top_scores],
        "margins": margins,
        "selections": [s.to_dict() for s in selections],
        "last_odds": last_odds,
        "alpha": {"value": alpha, "scope": alpha_scope},
        "sharp": None if not sharp else {
            "fetched_at": sharp["fetched_at"],
            "books": sorted({sharp_odds.BOOK_NAMES.get(p["book"], p["book"]) for p in sharp["prices"].values()}),
            "odds": {m: p["odds"] for m, p in sharp["prices"].items()},
            "probabilities": sharp_probs,
            "implied": None if not fitted else {"xg": list(fitted[0]), "probabilities": implied_probs},
            "goals_from_1x2": weak,
        },
        "overlap": _overlap(fitted[1] if fitted else sm, selections),
    }


def _overlap(grid, selections) -> dict | None:
    """Several suggested bets on one match that mostly win and lose together."""
    bets = [s.market for s in selections if s.recommended and s.stake > 0]
    if len(bets) < 2:
        return None
    try:
        return overlap(grid, bets)
    except ValueError:  # a market the score grid can't settle
        return None


def _sharp_context(match_key: str | None):
    """(stored sharp prices or None, their de-margined probabilities, the
    implied (goals, score grid) or None). Never raises."""
    try:
        sharp = history.sharp_for(match_key)
    except Exception as exc:  # history must never break pricing
        log.warning("could not read sharp prices: %s", exc)
        return None, {}, None
    if not sharp:
        return None, {}, None
    prices = {m: p["odds"] for m, p in sharp["prices"].items()}
    try:
        fitted = implied.grid(prices)
    except Exception as exc:
        log.warning("could not fit implied goals: %s", exc)
        fitted = None
    return sharp, market_probabilities(prices), fitted


class ComboIn(BaseModel):
    dataset: str = "INTL"
    home: str
    away: str
    neutral: bool = False
    legs: list[str] = Field(min_length=2, max_length=6)
    odds: float = Field(gt=1)
    settings: SettingsIn = SettingsIn()
    match_key: str | None = None


@app.post("/api/combo")
def price_combo(req: ComboIn) -> dict:
    """A Bet Builder bet (several legs on one match, all must win): its fair
    chance from the score grid implied by Pinnacle's prices when stored, else
    from the model, and the usual edge and stake."""
    if len(set(req.legs)) < 2:
        raise HTTPException(400, "Pick at least two different legs")
    m = get_model(req.dataset)
    try:
        model_grid = m.score_matrix(req.home, req.away, req.neutral)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    try:
        p_model = combo_probability(model_grid, req.legs)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    sharp, _, fitted = _sharp_context(req.match_key)
    p_fair = combo_probability(fitted[1], req.legs) if fitted else None
    weak = bool(sharp) and not implied.has_goal_line({m: p["odds"] for m, p in sharp["prices"].items()})
    if (p_fair if p_fair is not None else p_model) <= 1e-9:
        raise HTTPException(400, "These legs can't all win together")
    name = COMBO_SEP.join(req.legs)
    competition = (history.match(req.match_key) or {}).get("competition") if req.match_key else None
    try:
        alpha, _ = tuning.alpha_for(history.tuned(), competition)
    except Exception:
        alpha = tuning.ALPHA_DEFAULT
    st = Settings(alpha=alpha, **req.settings.model_dump())
    (sel,) = evaluate({name: p_model}, {name: req.odds}, st, already_staked=_staked_on(req),
                      implied=None if p_fair is None else {name: p_fair}, goals_from_1x2=weak)
    singles = markets(fitted[1]) if fitted else markets(model_grid)
    return {
        "selection": sel.to_dict(),
        "independent": float(np.prod([singles[leg] for leg in req.legs])),
        "fetched_at": sharp["fetched_at"] if sharp else None,
    }


# ------------------------------------------------------------- NFL / NBA
def _us_sport(sport: str) -> str:
    if sport not in us_sports.SPORTS:
        raise HTTPException(400, f"Unknown sport {sport!r}: {', '.join(us_sports.SPORTS)}")
    return sport


def _us_games(sport: str, message: str | None = None) -> dict:
    now = pd.Timestamp.now(tz="UTC")
    games = []
    for g in history.us_games(sport, now):
        sharp = history.sharp_for(g["key"])
        prices = {m: p["odds"] for m, p in sharp["prices"].items()} if sharp else {}
        games.append({**g, "fetched_at": sharp["fetched_at"] if sharp else None, "prices": prices,
                      "fair": us_sports.fair(prices)})
    last = history.odds_api_state(now)["last_fetch"].get(us_sports.SPORTS[sport])
    return {"sport": sport, "games": games, "last_fetch": last, "cost": us_sports.COST,
            "credits": _credits(), "message": message}


@app.get("/api/us/games")
def us_games(sport: str) -> dict:
    return _us_games(_us_sport(sport))


@app.post("/api/us/fetch/{sport}")
def us_fetch(sport: str) -> dict:
    r = us_sports.fetch(history, _us_sport(sport))
    return _us_games(sport, r["message"])


class UsEvaluateIn(BaseModel):
    key: str
    odds: dict[str, float] = {}
    settings: SettingsIn = SettingsIn()


@app.post("/api/us/evaluate")
def us_evaluate(req: UsEvaluateIn) -> dict:
    """Typed Danske Spil prices for an NFL / NBA game against Pinnacle's fair
    prices. Only markets Pinnacle quotes on the same line are judged."""
    received = pd.Timestamp.now(tz="UTC").isoformat(timespec="milliseconds")
    game = history.us_game(req.key)
    if game is None:
        raise HTTPException(404, "No such game")
    sharp = history.sharp_for(req.key)
    prices = {m: p["odds"] for m, p in sharp["prices"].items()} if sharp else {}
    fair = us_sports.fair(prices)
    odds = {m: o for m, o in req.odds.items() if o and o > 1}
    st = Settings(**req.settings.model_dump())
    already = _staked_on(EvaluateIn(dataset=game["sport"], home=game["home"], away=game["away"], match_key=req.key))
    selections = evaluate(fair, {m: o for m, o in odds.items() if m in fair}, st, already_staked=already, sharp=fair)
    try:
        history.record_odds(req.key, game["sport"], game["home"], game["away"], [s.to_dict() for s in selections], received)
    except Exception as exc:  # history must never break pricing
        log.warning("could not record odds: %s", exc)
    return {
        "game": game,
        "selections": [s.to_dict() for s in selections],
        "unmatched": sorted(m for m in odds if m not in fair),
        "match_exposure": {"staked": already, "limit": round(st.match_limit_pct * st.bankroll, 2)},
        "sharp": None if not sharp else {"fetched_at": sharp["fetched_at"], "odds": prices, "probabilities": fair,
                                         "books": sorted({sharp_odds.BOOK_NAMES.get(p["book"], p["book"])
                                                          for p in sharp["prices"].values()})},
    }


@app.get("/api/bets")
def list_bets() -> dict:
    return {"bets": store.list(), "summary": store.summary()}


@app.post("/api/bets")
def add_bet(bet: BetIn) -> dict:
    try:
        return {"id": store.add(bet.model_dump())}
    except DuplicateBet as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/bets/{bet_id}/detail")
def bet_detail(bet_id: int) -> dict:
    """What the bet looked like: the Danske Spil prices typed when it was
    logged, the model's probabilities, and Pinnacle's price when it was logged
    and at kick-off, each with how much better the bet's odds were ("vs")."""
    bet = store.get(bet_id)
    if bet is None:
        raise HTTPException(404, "No such bet")
    logged = _utc(bet["created"]) + pd.Timedelta(minutes=1)  # odds are stored just before the bet
    key = bet.get("match_key")
    kickoff = bet.get("kickoff") or _kickoff(key)

    def pinnacle(before: pd.Timestamp) -> dict | None:
        got = history.sharp_fetch_before(key, before.isoformat(timespec="seconds"))
        if not got:
            return None
        probs = _fair(key, got["odds"])
        p = probs.get(bet["market"])
        return {**got, "probabilities": probs, "vs": None if p is None else bet["odds"] * p - 1}

    at_kickoff = pinnacle(_utc(kickoff)) if kickoff else None
    return {
        "bet": bet,
        "kickoff": kickoff,
        "danske_spil": history.odds_at(key, bet["dataset"], bet["home"], bet["away"], logged),
        "model": history.model_before(key, logged),
        "pinnacle_logged": pinnacle(logged),
        "pinnacle_kickoff": at_kickoff,
    }


@app.post("/api/bets/{bet_id}/settle")
def settle_bet(bet_id: int, req: SettleIn) -> dict:
    scored = req.home_goals is not None and req.away_goals is not None
    if not (scored or req.void or req.cash_out is not None or req.closing_odds is not None):
        raise HTTPException(400, "Nothing to settle: give a score, void, a Take Profit amount or closing odds")
    try:
        return store.settle(bet_id, **req.model_dump())
    except KeyError as exc:
        raise HTTPException(404, "Bet not found") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/bets/{bet_id}")
def delete_bet(bet_id: int) -> dict:
    store.delete(bet_id)
    return {"ok": True}
