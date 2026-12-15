"""History of the fixture board: every match seen, snapshots of the model's
prices and both teams' form at each fetch, the Danske Spil odds typed in, and
the actual results. Lives in the same SQLite file as the bet log.

Comparing these over time answers whether the model or the bookmaker reads
matches better (see track.py)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pandas as pd

from .store import DB_PATH
from .value import drop_wide

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    key TEXT PRIMARY KEY,          -- fd:<football-data id> | espn:<ESPN event id> | fdcu:<div>:<date>:<home>:<away>
    dataset TEXT NOT NULL,
    match_id INTEGER,              -- football-data id (club matches only)
    competition TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT '',
    kickoff TEXT NOT NULL,         -- ISO UTC
    home TEXT NOT NULL,
    away TEXT NOT NULL,
    neutral INTEGER NOT NULL,
    status TEXT,                   -- set with the result (e.g. STATUS_CANCELED)
    home_goals INTEGER,            -- 90-minute score
    away_goals INTEGER,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_key TEXT NOT NULL REFERENCES matches(key),
    taken_at TEXT NOT NULL,
    model_as_of TEXT,
    xg TEXT NOT NULL,              -- JSON [home, away]
    data_matches TEXT NOT NULL,    -- JSON [home, away]
    leagues TEXT NOT NULL,         -- JSON [home, away]
    probabilities TEXT NOT NULL,   -- JSON {market: p}
    form TEXT NOT NULL             -- JSON {"home": [...], "away": [...]}
);
CREATE INDEX IF NOT EXISTS snapshots_match ON snapshots(match_key, id);
CREATE TABLE IF NOT EXISTS odds_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_key TEXT,                -- NULL for matches added by hand
    dataset TEXT NOT NULL,
    home TEXT NOT NULL,
    away TEXT NOT NULL,
    entered_at TEXT NOT NULL,
    market TEXT NOT NULL,
    odds REAL NOT NULL,
    p_model REAL,
    p_market REAL,
    p_blend REAL
);
CREATE INDEX IF NOT EXISTS odds_identity ON odds_entries(match_key, dataset, home, away, market, id);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS tuned (
    setting TEXT NOT NULL,         -- 'alpha' | 'half_life'
    scope TEXT NOT NULL,           -- 'all' | a competition (alpha); 'club' (half_life)
    value REAL NOT NULL,
    updated TEXT NOT NULL,
    PRIMARY KEY (setting, scope)
);
CREATE TABLE IF NOT EXISTS tuning_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    setting TEXT NOT NULL,
    scope TEXT NOT NULL,
    old REAL,
    new REAL,
    action TEXT NOT NULL,          -- 'changed' | 'kept' | 'reverted'
    n INTEGER,
    loss_old REAL,
    loss_new REAL,
    se REAL,
    note TEXT NOT NULL DEFAULT '',
    reverted_at TEXT
);
CREATE TABLE IF NOT EXISTS leases (
    name TEXT PRIMARY KEY,         -- e.g. 'refresh': one fetch at a time
    holder TEXT NOT NULL,
    taken_at TEXT NOT NULL         -- ISO UTC; older than the TTL = abandoned
);
CREATE TABLE IF NOT EXISTS fetch_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,            -- 'auto' (daily) | 'manual' (Refresh button)
    started TEXT NOT NULL,
    finished TEXT NOT NULL,
    matches INTEGER NOT NULL,
    warnings TEXT NOT NULL,        -- JSON list
    error TEXT                     -- NULL when the run succeeded
);
CREATE TABLE IF NOT EXISTS sharp_prices (  -- sharp bookmaker prices (sharp_odds.py)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_key TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    market TEXT NOT NULL,          -- 1 | X | 2 | Over 2.5 | ...
    odds REAL NOT NULL,
    book TEXT NOT NULL             -- pinnacle | betfair_ex_eu | matchbook
);
CREATE INDEX IF NOT EXISTS sharp_match ON sharp_prices(match_key, fetched_at);
CREATE TABLE IF NOT EXISTS us_games (  -- NFL / NBA games from The Odds API (us_sports.py)
    key TEXT PRIMARY KEY,          -- us:<Odds API event id>
    sport TEXT NOT NULL,           -- NFL | NBA
    kickoff TEXT NOT NULL,         -- ISO UTC
    home TEXT NOT NULL,
    away TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tips_coupons (  -- Tips coupons played (tips.py)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    game TEXT,                     -- Tips 5 | Tips 13 | ...
    name TEXT,                     -- the coupon's name on Danske Spil
    matches TEXT NOT NULL,         -- JSON: home, away, league, odds, crowd, p, p_source
    coupon TEXT NOT NULL,          -- JSON: signs per match, e.g. ["1", "X2"]
    settings TEXT NOT NULL,        -- JSON: pool, payout, stake, guarantee
    rows INTEGER NOT NULL,
    cost REAL NOT NULL,
    chance REAL NOT NULL,          -- chance of a row with every match right
    ev REAL NOT NULL,              -- expected amount back when played
    outcomes TEXT,                 -- JSON: the result per match, once settled
    received REAL,                 -- what Danske Spil paid (0 when lost)
    settled_at TEXT
);
CREATE TABLE IF NOT EXISTS tips_results (  -- finished Tips coupons from Danske Spil's results page (tips_results.py)
    key TEXT PRIMARY KEY,          -- <game>|<name>|<closes>
    name TEXT NOT NULL,
    game TEXT NOT NULL,
    closes TEXT NOT NULL,          -- when the coupon closed, Danish time
    n INTEGER NOT NULL,            -- matches on the coupon
    pool REAL,                     -- the pool paid out
    prizes TEXT NOT NULL,          -- JSON: [right, rows, prize] per prize group
    matches TEXT NOT NULL,         -- JSON: home, away, signs, crowd, trend, win (index, -1 none)
    imported_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (  -- alerts decided by the app (alerts.py)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,      -- what the alert is about, e.g. paid:<coupon id>; never stored twice
    kind TEXT NOT NULL,            -- hedge | worth_playing | new_coupons | all_right | paid | trouble | test
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    coupon_id INTEGER,             -- the played coupon it links to, if any
    priority INTEGER NOT NULL,     -- ntfy's 1-5, fixed when the alert was raised
    created_at TEXT NOT NULL,
    delivered_at TEXT,             -- when ntfy took it
    failed INTEGER NOT NULL DEFAULT 0,  -- 1: given up after an hour of trying
    last_error TEXT,               -- why the latest send failed
    open_id INTEGER                -- the open coupon (tips_open.id) it links to, if any
);
CREATE TABLE IF NOT EXISTS tips_open (  -- open Tips coupons read by the watcher (tips_watch.py)
    id INTEGER PRIMARY KEY,        -- Danske Spil's coupon id (/tips/kupon/<id>/...)
    url TEXT NOT NULL,
    game TEXT,
    name TEXT,
    pool REAL,                     -- the amount on the card
    sole_guarantee INTEGER NOT NULL DEFAULT 0,  -- 1: the card says "Garanti til enlig"
    closed INTEGER NOT NULL DEFAULT 0,          -- 1: the card says "Lukket"
    closes TEXT,                   -- UTC; NULL when the card's time couldn't be read
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    reading TEXT,                  -- JSON: the coupon page as tips.parse_page read it
    read_at TEXT
);
CREATE TABLE IF NOT EXISTS odds_api_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    sport TEXT NOT NULL,
    cost INTEGER NOT NULL,
    remaining INTEGER              -- credits left after the call
);
CREATE TABLE IF NOT EXISTS oddset_events (  -- board matches' Oddset pages, found by the watcher (oddset_watch.py)
    match_key TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    url TEXT NOT NULL,
    league TEXT,                   -- Oddset's league slug
    tied_at TEXT NOT NULL,
    read_at TEXT                   -- the watcher's last read of the match page
);
CREATE TABLE IF NOT EXISTS oddset_reads (   -- which of a match's daily reads are done
    match_key TEXT NOT NULL,
    slot TEXT NOT NULL,            -- morning | 3h | 1h
    day TEXT NOT NULL,             -- Danish date
    read_at TEXT NOT NULL,
    PRIMARY KEY (match_key, slot, day)
);
CREATE TABLE IF NOT EXISTS oddset_value (   -- Value alerts: an Oddset price above the stored Pinnacle price
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_key TEXT NOT NULL,
    market TEXT NOT NULL,
    odds REAL NOT NULL,
    ev REAL NOT NULL,
    basis TEXT NOT NULL,           -- sharp | implied
    p REAL NOT NULL,               -- the Pinnacle probability used
    sharp_at TEXT,                 -- when that Pinnacle price was fetched
    alerted_at TEXT NOT NULL,
    alert_key TEXT NOT NULL
);
"""


def _probs_json(probs: dict) -> str:
    return json.dumps({k: round(float(v), 4) for k, v in probs.items()}, sort_keys=True)


def _form_json(form: dict) -> str:
    return json.dumps(form, sort_keys=True)


class HistoryStore:
    def __init__(self, path: Path | str = DB_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)
            # Columns added after a table was first made.
            if "open_id" not in {r["name"] for r in c.execute("PRAGMA table_info(alerts)")}:
                c.execute("ALTER TABLE alerts ADD COLUMN open_id INTEGER")
            if "match_key" not in {r["name"] for r in c.execute("PRAGMA table_info(alerts)")}:
                c.execute("ALTER TABLE alerts ADD COLUMN match_key TEXT")  # the board match a Value alert is about
            if "source" not in {r["name"] for r in c.execute("PRAGMA table_info(odds_entries)")}:
                c.execute("ALTER TABLE odds_entries ADD COLUMN source TEXT")  # NULL typed or bookmark, "watcher"

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        """A connection for one `with` block: committed (or rolled back on
        error) and closed at the end. Python 3.14 leaves an unclosed
        connection open until the garbage collector runs."""
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------- board
    def save_board(self, rows: list[dict], fetched_at: str) -> int:
        """Upsert every match and snapshot the rated ones unless nothing
        changed since their previous snapshot. Returns snapshots written."""
        written = 0
        with self._conn() as c:
            for r in rows:
                if r["key"].startswith("fdcu:"):
                    r["key"] = self._stable_key(c, r)
                c.execute(
                    """INSERT INTO matches (key, dataset, match_id, competition, detail, stage, kickoff,
                                            home, away, neutral, first_seen, last_seen)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(key) DO UPDATE SET
                           dataset=excluded.dataset, match_id=excluded.match_id,
                           competition=excluded.competition, detail=excluded.detail, stage=excluded.stage,
                           kickoff=excluded.kickoff, home=excluded.home, away=excluded.away,
                           neutral=excluded.neutral, last_seen=excluded.last_seen,
                           -- listed again as upcoming: any earlier postponement no longer applies
                           status=NULL, home_goals=NULL, away_goals=NULL""",
                    (r["key"], r["dataset"], r.get("match_id"), r["competition"], r.get("detail", ""),
                     r.get("stage", ""), r["kickoff"], r["home"], r["away"], int(bool(r["neutral"])),
                     fetched_at, fetched_at),
                )
                if not r.get("rated"):
                    continue
                probs, form = _probs_json(r["probabilities"]), _form_json(r.get("form") or {"home": [], "away": []})
                prev = c.execute(
                    "SELECT probabilities, form FROM snapshots WHERE match_key = ? ORDER BY id DESC LIMIT 1",
                    (r["key"],),
                ).fetchone()
                if prev and prev["probabilities"] == probs and prev["form"] == form:
                    continue
                c.execute(
                    """INSERT INTO snapshots (match_key, taken_at, model_as_of, xg, data_matches, leagues,
                                              probabilities, form) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (r["key"], fetched_at, r.get("model_as_of"), json.dumps(r["xg"]),
                     json.dumps(r["data_matches"]), json.dumps(r.get("leagues", ["", ""])), probs, form),
                )
                written += 1
            c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('board_fetched_at', ?)", (fetched_at,))
        return written

    def set_validation(self, results: dict, as_of: str) -> None:
        """Merge per-league validation results ({label: {model, baseline, matches}})."""
        merged = self.validation()
        merged.update({k: {**v, "as_of": as_of} for k, v in results.items()})
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('validation', ?)", (json.dumps(merged),))

    def validation(self) -> dict:
        with self._conn() as c:
            row = c.execute("SELECT value FROM meta WHERE key = 'validation'").fetchone()
        return json.loads(row["value"]) if row else {}

    # ------------------------------------------------------ lease / runs
    @staticmethod
    def _iso(t: pd.Timestamp) -> str:
        return pd.Timestamp(t).tz_convert("UTC").isoformat(timespec="seconds")

    def take_lease(self, name: str, holder: str, now: pd.Timestamp,
                   ttl: pd.Timedelta = pd.Timedelta(minutes=30)) -> bool:
        """Take the named lease unless someone else holds a live one."""
        with self._conn() as c:
            c.execute(
                """INSERT INTO leases (name, holder, taken_at) VALUES (?, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET holder = excluded.holder, taken_at = excluded.taken_at
                   WHERE leases.taken_at < ? OR leases.holder = excluded.holder""",
                (name, holder, self._iso(now), self._iso(now - ttl)),
            )
            row = c.execute("SELECT holder FROM leases WHERE name = ?", (name,)).fetchone()
        return row["holder"] == holder

    def release_lease(self, name: str, holder: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM leases WHERE name = ? AND holder = ?", (name, holder))

    def record_run(self, kind: str, started: str, finished: str, matches: int,
                   warnings: list[str], error: str | None) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO fetch_runs (kind, started, finished, matches, warnings, error) "
                      "VALUES (?, ?, ?, ?, ?, ?)", (kind, started, finished, matches, json.dumps(warnings), error))

    def last_run(self, kind: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM fetch_runs WHERE kind = ? ORDER BY id DESC LIMIT 1", (kind,)).fetchone()
        if not row:
            return None
        out = dict(row)
        out["warnings"] = json.loads(out["warnings"])
        return out

    def last_success(self, kind: str | None = None) -> str | None:
        """Finish time of the latest successful run (of `kind`, or any)."""
        sql = "SELECT finished FROM fetch_runs WHERE error IS NULL"
        args: tuple = ()
        if kind:
            sql, args = sql + " AND kind = ?", (kind,)
        with self._conn() as c:
            row = c.execute(sql + " ORDER BY finished DESC LIMIT 1", args).fetchone()
        return row["finished"] if row else None

    @staticmethod
    def _stable_key(c: sqlite3.Connection, r: dict) -> str:
        """Lower-league keys carry the kick-off date (the files have no match
        id). When a match moves to another day, keep the key it was stored
        under: an unfinished row for the same division and teams within 30
        days is the same match."""
        div = r["key"].split(":")[1]
        ko = pd.Timestamp(r["kickoff"])
        for old in c.execute(
            "SELECT key, kickoff FROM matches WHERE key LIKE ? AND home = ? AND away = ? AND key != ? "
            "AND home_goals IS NULL AND status IS NULL",
            (f"fdcu:{div}:%", r["home"], r["away"], r["key"]),
        ):
            if abs(pd.Timestamp(old["kickoff"]) - ko) <= pd.Timedelta(days=30):
                return old["key"]
        return r["key"]

    def fetched_at(self) -> str | None:
        with self._conn() as c:
            row = c.execute("SELECT value FROM meta WHERE key = 'board_fetched_at'").fetchone()
        return row["value"] if row else None

    def board(self, days: int, now: pd.Timestamp | None = None) -> list[dict]:
        """Upcoming matches (now <= kick-off < start of today + days), each
        with its latest snapshot, in board-row shape."""
        now = now or pd.Timestamp.now(tz="UTC")
        end = now.normalize() + pd.Timedelta(days=days)
        with self._conn() as c:
            rows = c.execute(
                """SELECT m.*, s.model_as_of, s.xg, s.data_matches, s.leagues, s.probabilities, s.form,
                          s.id AS snapshot_id
                   FROM matches m
                   LEFT JOIN snapshots s ON s.id = (SELECT MAX(id) FROM snapshots WHERE match_key = m.key)
                   WHERE m.status IS NULL OR m.status NOT LIKE 'STATUS_CANCEL%'"""
            ).fetchall()
        out = []
        for r in rows:
            kickoff = pd.Timestamp(r["kickoff"])
            if not (now <= kickoff < end):
                continue
            row = {
                "key": r["key"], "dataset": r["dataset"], "match_id": r["match_id"], "kickoff": r["kickoff"],
                "competition": r["competition"], "detail": r["detail"], "stage": r["stage"],
                "home": r["home"], "away": r["away"], "neutral": bool(r["neutral"]),
                "rated": r["snapshot_id"] is not None,
            }
            if row["rated"]:
                row.update(
                    model_as_of=r["model_as_of"], xg=json.loads(r["xg"]), data_matches=json.loads(r["data_matches"]),
                    leagues=json.loads(r["leagues"]), probabilities=json.loads(r["probabilities"]),
                    form=json.loads(r["form"]),
                )
            out.append(row)
        return sorted(out, key=lambda x: pd.Timestamp(x["kickoff"]))

    # -------------------------------------------------------- typed odds
    @staticmethod
    def _identity(match_key: str | None, dataset: str, home: str, away: str) -> tuple[str, tuple]:
        """Board matches are identified by key; hand-added ones by teams."""
        if match_key:
            return "match_key = ?", (match_key,)
        return "match_key IS NULL AND dataset = ? AND home = ? AND away = ?", (dataset, home, away)

    def last_odds(self, match_key: str | None, dataset: str, home: str, away: str) -> dict[str, dict]:
        where, args = self._identity(match_key, dataset, home, away)
        with self._conn() as c:
            rows = c.execute(
                f"""SELECT market, odds, entered_at FROM odds_entries
                    WHERE id IN (SELECT MAX(id) FROM odds_entries WHERE {where} GROUP BY market)""",
                args,
            ).fetchall()
        return {r["market"]: {"odds": r["odds"], "entered_at": r["entered_at"]} for r in rows}

    def odds_at(self, match_key: str | None, dataset: str, home: str, away: str, at: pd.Timestamp) -> dict[str, float]:
        """{market: odds}: the last Danske Spil price typed for each market at or before `at`."""
        where, args = self._identity(match_key, dataset, home, away)
        with self._conn() as c:
            rows = c.execute(f"SELECT market, odds, entered_at FROM odds_entries WHERE {where} ORDER BY id", args).fetchall()
        out: dict[str, float] = {}
        for r in rows:
            if pd.Timestamp(r["entered_at"]) <= at:
                out[r["market"]] = r["odds"]
        return out

    def model_before(self, match_key: str | None, at: pd.Timestamp) -> dict[str, float]:
        """The board's model probabilities from the last snapshot at or before
        `at` (else the first one), {} for matches without snapshots."""
        if not match_key:
            return {}
        with self._conn() as c:
            rows = c.execute("SELECT taken_at, probabilities FROM snapshots WHERE match_key = ? ORDER BY id",
                             (match_key,)).fetchall()
        if not rows:
            return {}
        before = [r for r in rows if pd.Timestamp(r["taken_at"]) <= at]
        return json.loads((before[-1] if before else rows[0])["probabilities"])

    def record_odds(
        self, match_key: str | None, dataset: str, home: str, away: str, selections: list[dict], entered_at: str,
        source: str | None = None,
    ) -> int:
        """Store each typed price that is valid (> 1) and differs from the last
        stored price for this match and market. Returns rows written."""
        last = self.last_odds(match_key, dataset, home, away)
        written = 0
        with self._conn() as c:
            for s in selections:
                odds = s.get("odds")
                if odds is None or odds <= 1:
                    continue
                prev = last.get(s["market"])
                if prev and abs(prev["odds"] - odds) < 1e-9:
                    continue
                # A slower request typed earlier must not overwrite a newer price
                # (ISO UTC timestamps of the same format compare as strings).
                if prev and prev["entered_at"] > entered_at:
                    continue
                c.execute(
                    """INSERT INTO odds_entries (match_key, dataset, home, away, entered_at, market, odds,
                                                 p_model, p_market, p_blend, source)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (match_key or None, dataset, home, away, entered_at, s["market"], float(odds),
                     s.get("p_model"), s.get("p_market"), s.get("p_blend"), source),
                )
                written += 1
        return written

    # ------------------------------------------------------------ results
    def pending_results(self, now: pd.Timestamp, lookback_days: int = 14) -> list[dict]:
        """Matches that kicked off within the look-back window, have no result
        yet and weren't called off."""
        start = now - pd.Timedelta(days=lookback_days)
        with self._conn() as c:
            rows = c.execute(
                "SELECT key, dataset, kickoff FROM matches WHERE home_goals IS NULL AND status IS NULL"
            ).fetchall()
        out = [dict(r) for r in rows if start <= pd.Timestamp(r["kickoff"]) < now]
        return sorted(out, key=lambda r: pd.Timestamp(r["kickoff"]))

    def match(self, key: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM matches WHERE key = ?", (key,)).fetchone()
        return dict(row) if row else None

    def set_result(self, key: str, hg: int | None, ag: int | None, status: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE matches SET home_goals = ?, away_goals = ?, status = ? WHERE key = ?",
                      (hg, ag, status, key))

    def competitions(self) -> dict[str, str]:
        """match_key -> competition for every board match and NFL / NBA game seen."""
        with self._conn() as c:
            out = {r["key"]: r["sport"] for r in c.execute("SELECT key, sport FROM us_games")}
            out.update({r["key"]: r["competition"] for r in c.execute("SELECT key, competition FROM matches")})
            return out

    # ---------------------------------------------------- NFL / NBA games
    US_RECENT = pd.Timedelta(hours=4)  # games stay listed this long after the start

    def save_us_games(self, games: list[dict], seen_at: str) -> None:
        with self._conn() as c:
            c.executemany(
                """INSERT INTO us_games (key, sport, kickoff, home, away, last_seen) VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(key) DO UPDATE SET kickoff = excluded.kickoff, home = excluded.home,
                   away = excluded.away, last_seen = excluded.last_seen""",
                [(g["key"], g["sport"], g["kickoff"], g["home"], g["away"], seen_at) for g in games])

    def us_games(self, sport: str, now: pd.Timestamp) -> list[dict]:
        """A sport's games that start later or started within US_RECENT, soonest first."""
        with self._conn() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM us_games WHERE sport = ?", (sport,))]
        rows = [r for r in rows if pd.Timestamp(r["kickoff"]) >= now - self.US_RECENT]
        return sorted(rows, key=lambda r: pd.Timestamp(r["kickoff"]))

    def us_game(self, key: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM us_games WHERE key = ?", (key,)).fetchone()
        return dict(row) if row else None

    # ------------------------------------------------------ sharp prices
    def save_sharp(self, match_key: str, fetched_at: str, prices: dict[str, dict]) -> None:
        with self._conn() as c:
            c.executemany(
                "INSERT INTO sharp_prices (match_key, fetched_at, market, odds, book) VALUES (?, ?, ?, ?, ?)",
                [(match_key, fetched_at, m, p["odds"], p["book"]) for m, p in prices.items()])

    def sharp_for(self, match_key: str | None) -> dict | None:
        """The latest fetch's sharp prices for a match: {"fetched_at", "prices":
        {market: {"odds", "book"}}}, or None."""
        if not match_key:
            return None
        with self._conn() as c:
            last = c.execute("SELECT MAX(fetched_at) AS t FROM sharp_prices WHERE match_key = ?",
                             (match_key,)).fetchone()["t"]
            if last is None:
                return None
            rows = c.execute("SELECT market, odds, book FROM sharp_prices WHERE match_key = ? AND fetched_at = ?",
                             (match_key, last)).fetchall()
        return {"fetched_at": last,
                "prices": drop_wide({r["market"]: {"odds": r["odds"], "book": r["book"]} for r in rows})}

    def sharp_fetch_before(self, match_key: str | None, before: str) -> dict | None:
        """{"fetched_at", "odds": {market: odds}} of the last sharp fetch
        before `before` (ISO UTC), or None."""
        if not match_key:
            return None
        with self._conn() as c:
            last = c.execute("SELECT MAX(fetched_at) AS t FROM sharp_prices WHERE match_key = ? AND fetched_at < ?",
                             (match_key, before)).fetchone()["t"]
            if last is None:
                return None
            rows = c.execute("SELECT market, odds FROM sharp_prices WHERE match_key = ? AND fetched_at = ?",
                             (match_key, last)).fetchall()
        return {"fetched_at": last, "odds": drop_wide({r["market"]: r["odds"] for r in rows})}

    def sharp_fetch_after(self, match_key: str | None, after: str) -> dict | None:
        """{"fetched_at", "odds": {market: odds}} of the first sharp fetch
        after `after` (ISO UTC), or None."""
        if not match_key:
            return None
        with self._conn() as c:
            first = c.execute("SELECT MIN(fetched_at) AS t FROM sharp_prices WHERE match_key = ? AND fetched_at > ?",
                              (match_key, after)).fetchone()["t"]
            if first is None:
                return None
            rows = c.execute("SELECT market, odds FROM sharp_prices WHERE match_key = ? AND fetched_at = ?",
                             (match_key, first)).fetchall()
        return {"fetched_at": first, "odds": drop_wide({r["market"]: r["odds"] for r in rows})}

    # ------------------------------------------------------ Oddset watcher
    def save_oddset_events(self, rows: list[dict], at: str) -> int:
        """Store each board match's Oddset page; returns how many were new or changed."""
        changed = 0
        with self._conn() as c:
            for r in rows:
                old = c.execute("SELECT event_id, url FROM oddset_events WHERE match_key = ?", (r["match_key"],)).fetchone()
                if old and (old["event_id"], old["url"]) == (r["event_id"], r["url"]):
                    continue
                c.execute("""INSERT INTO oddset_events (match_key, event_id, url, league, tied_at) VALUES (?, ?, ?, ?, ?)
                             ON CONFLICT(match_key) DO UPDATE SET event_id = excluded.event_id, url = excluded.url,
                             league = excluded.league, tied_at = excluded.tied_at""",
                          (r["match_key"], r["event_id"], r["url"], r.get("league"), at))
                changed += 1
        return changed

    def oddset_events(self) -> dict[str, dict]:
        with self._conn() as c:
            return {r["match_key"]: dict(r) for r in c.execute("SELECT * FROM oddset_events")}

    def mark_oddset_read(self, match_key: str, slot: str, day: str, at: str, stored: bool = True) -> None:
        """A read of a match's slot is done; `stored`: its prices were stored,
        so the match card may say when it was read."""
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO oddset_reads (match_key, slot, day, read_at) VALUES (?, ?, ?, ?)",
                      (match_key, slot, day, at))
            if stored:
                c.execute("UPDATE oddset_events SET read_at = ? WHERE match_key = ?", (at, match_key))

    def oddset_slots_done(self, day: str) -> set[tuple[str, str]]:
        with self._conn() as c:
            return {(r["match_key"], r["slot"]) for r in c.execute("SELECT match_key, slot FROM oddset_reads WHERE day = ?", (day,))}

    def add_value(self, row: dict) -> None:
        with self._conn() as c:
            c.execute("""INSERT INTO oddset_value (match_key, market, odds, ev, basis, p, sharp_at, alerted_at, alert_key)
                         VALUES (:match_key, :market, :odds, :ev, :basis, :p, :sharp_at, :alerted_at, :alert_key)""", row)

    def last_value(self, match_key: str, market: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM oddset_value WHERE match_key = ? AND market = ? ORDER BY id DESC LIMIT 1",
                          (match_key, market)).fetchone()
        return dict(r) if r else None

    def values(self, since: str) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM oddset_value WHERE alerted_at >= ? ORDER BY id", (since,))]

    def sharp_before(self, match_key: str | None, before: str) -> dict[str, float]:
        """{market: odds} of the last sharp fetch before `before` (ISO UTC)."""
        got = self.sharp_fetch_before(match_key, before)
        return got["odds"] if got else {}

    PAIR_AFTER = pd.Timedelta(hours=24)

    def typed_vs_sharp(self) -> list[dict]:
        """Every typed Danske Spil price on a board match with sharp prices,
        paired with the last sharp fetch at or before it (else the first one
        within PAIR_AFTER after it): {match_key, competition, market, odds,
        entered_at, fetched_at, sharp: {market: odds}}."""
        with self._conn() as c:
            fetches: dict[str, dict[str, dict[str, float]]] = {}
            for r in c.execute("SELECT match_key, fetched_at, market, odds FROM sharp_prices"):
                fetches.setdefault(r["match_key"], {}).setdefault(r["fetched_at"], {})[r["market"]] = r["odds"]
            entries = c.execute(
                """SELECT o.match_key, o.market, o.odds, o.entered_at,
                          COALESCE(m.competition, u.sport, 'Other') AS competition
                   FROM odds_entries o LEFT JOIN matches m ON m.key = o.match_key
                   LEFT JOIN us_games u ON u.key = o.match_key
                   WHERE o.match_key IS NOT NULL ORDER BY o.id""").fetchall()
        out = []
        for e in entries:
            by_time = fetches.get(e["match_key"])
            if not by_time:
                continue
            t = pd.Timestamp(e["entered_at"])
            times = sorted(by_time, key=pd.Timestamp)
            before = [f for f in times if pd.Timestamp(f) <= t]
            after = [f for f in times if t < pd.Timestamp(f) <= t + self.PAIR_AFTER]
            pick = before[-1] if before else (after[0] if after else None)
            if pick is None:
                continue
            out.append({"match_key": e["match_key"], "competition": e["competition"], "market": e["market"],
                        "odds": e["odds"], "entered_at": e["entered_at"], "fetched_at": pick,
                        "sharp": drop_wide(by_time[pick])})
        return out

    # ------------------------------------------------------- Tips coupons
    TIPS_JSON = ("matches", "coupon", "settings", "outcomes")

    def _tips_row(self, r) -> dict:
        d = dict(r)
        for k in self.TIPS_JSON:
            d[k] = json.loads(d[k]) if d[k] is not None else None
        d["status"] = "open" if d["received"] is None else "won" if d["received"] > 0 else "lost"
        return d

    def log_tips(self, entry: dict, at: str) -> dict:
        with self._conn() as c:
            cur = c.execute(
                """INSERT INTO tips_coupons (created_at, game, name, matches, coupon, settings, rows, cost, chance, ev)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (at, entry.get("game"), entry.get("name"), json.dumps(entry["matches"]), json.dumps(entry["coupon"]),
                 json.dumps(entry.get("settings") or {}), entry["rows"], entry["cost"], entry["chance"], entry["ev"]))
            new_id = cur.lastrowid
        return self.tips_coupon(new_id)

    def tips_coupon(self, coupon_id: int) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM tips_coupons WHERE id = ?", (coupon_id,)).fetchone()
        return self._tips_row(r) if r else None

    def tips_coupons(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM tips_coupons ORDER BY id DESC").fetchall()
        return [self._tips_row(r) for r in rows]

    def settle_tips(self, coupon_id: int, outcomes: list[str], received: float, at: str) -> dict:
        with self._conn() as c:
            c.execute("UPDATE tips_coupons SET outcomes = ?, received = ?, settled_at = ? WHERE id = ?",
                      (json.dumps(outcomes), received, at, coupon_id))
        return self.tips_coupon(coupon_id)

    def delete_open_tips(self, coupon_id: int) -> bool:
        """Remove a coupon logged by mistake; settled coupons stay."""
        with self._conn() as c:
            return c.execute("DELETE FROM tips_coupons WHERE id = ? AND received IS NULL", (coupon_id,)).rowcount == 1

    def save_tips_results(self, results: list[dict], at: str) -> int:
        """Store finished coupons; ones already stored are kept. Returns how many were new."""
        with self._conn() as c:
            before = c.execute("SELECT COUNT(*) FROM tips_results").fetchone()[0]
            c.executemany(
                """INSERT OR IGNORE INTO tips_results (key, name, game, closes, n, pool, prizes, matches, imported_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(r["key"], r["name"], r["game"], r["closes"], r["n"], r["pool"], json.dumps(r["prizes"]),
                  json.dumps(r["matches"]), at) for r in results])
            return c.execute("SELECT COUNT(*) FROM tips_results").fetchone()[0] - before

    def tips_results(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM tips_results ORDER BY closes DESC").fetchall()
        return [{**dict(r), "prizes": json.loads(r["prizes"]), "matches": json.loads(r["matches"])} for r in rows]

    # ------------------------------------------------------------ alerts
    @staticmethod
    def _alert_row(r) -> dict:
        d = dict(r)
        d["state"] = "delivered" if d["delivered_at"] else "failed" if d["failed"] else "waiting"
        return d

    def add_alert(self, alert: dict, priority: int, at: str) -> int | None:
        """Store an alert; None when one with its key is already stored."""
        with self._conn() as c:
            cur = c.execute(
                """INSERT OR IGNORE INTO alerts (key, kind, title, body, coupon_id, open_id, match_key, priority, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (alert["key"], alert["kind"], alert["title"], alert["body"], alert.get("coupon_id"), alert.get("open_id"),
                 alert.get("match_key"), priority, at))
            return cur.lastrowid if cur.rowcount == 1 else None

    def alerts(self, limit: int = 30) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._alert_row(r) for r in rows]

    def undelivered_alerts(self) -> list[dict]:
        """Alerts still to send: not delivered and not given up, oldest first."""
        with self._conn() as c:
            rows = c.execute("SELECT * FROM alerts WHERE delivered_at IS NULL AND failed = 0 ORDER BY id").fetchall()
        return [self._alert_row(r) for r in rows]

    def mark_alert(self, alert_id: int, delivered_at: str | None = None, failed: bool = False,
                   error: str | None = None) -> None:
        with self._conn() as c:
            c.execute("""UPDATE alerts SET delivered_at = COALESCE(?, delivered_at), failed = ?,
                         last_error = ? WHERE id = ?""", (delivered_at, int(failed), error, alert_id))

    def alert_settings(self) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT value FROM meta WHERE key = 'alert_settings'").fetchone()
        return json.loads(r["value"]) if r else None

    def set_alert_settings(self, s: dict) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO meta (key, value) VALUES ('alert_settings', ?) "
                      "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (json.dumps(s),))

    # ------------------------------------------------------ open coupons
    @staticmethod
    def _open_row(r) -> dict:
        d = dict(r)
        d["sole_guarantee"], d["closed"] = bool(d["sole_guarantee"]), bool(d["closed"])
        d["reading"] = json.loads(d["reading"]) if d["reading"] else None
        return d

    def save_open_cards(self, cards: list[dict], now: str) -> list[int]:
        """Store the coupons on Danske Spil's list (tips_watch.parse_card);
        their readings stay. Returns the ids not stored before."""
        with self._conn() as c:
            known = {r["id"] for r in c.execute("SELECT id FROM tips_open")}
            c.executemany(
                """INSERT INTO tips_open (id, url, game, name, pool, sole_guarantee, closed, closes, first_seen, last_seen)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET url = excluded.url, game = excluded.game, name = excluded.name,
                     pool = excluded.pool, sole_guarantee = excluded.sole_guarantee, closed = excluded.closed,
                     closes = COALESCE(excluded.closes, tips_open.closes), last_seen = excluded.last_seen""",
                [(k["id"], k["url"], k["game"], k["name"], k["pool"], int(k["sole_guarantee"]), int(k["closed"]),
                  k["closes"], now, now) for k in cards])
        return [k["id"] for k in cards if k["id"] not in known]

    def save_open_reading(self, open_id: int, reading: dict | None, now: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE tips_open SET reading = ?, read_at = ? WHERE id = ?",
                      (json.dumps(reading) if reading is not None else None, now, open_id))

    def touch_open(self, open_id: int, now: str) -> None:
        """Mark an open coupon as read now, keeping its reading (a page that
        didn't load)."""
        with self._conn() as c:
            c.execute("UPDATE tips_open SET read_at = ? WHERE id = ?", (now, open_id))

    def open_coupon(self, open_id: int) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM tips_open WHERE id = ?", (open_id,)).fetchone()
        return self._open_row(r) if r else None

    def open_coupons(self, since: str) -> list[dict]:
        """Open coupons closing at or after `since`, or at a time not known;
        soonest first, unknown times last."""
        with self._conn() as c:
            rows = c.execute("SELECT * FROM tips_open WHERE closes IS NULL OR closes >= ? "
                             "ORDER BY closes IS NULL, closes, id", (since,)).fetchall()
        return [self._open_row(r) for r in rows]

    def watcher_state(self) -> dict:
        with self._conn() as c:
            r = c.execute("SELECT value FROM meta WHERE key = 'watcher'").fetchone()
        return json.loads(r["value"]) if r else {}

    def set_watcher_state(self, state: dict) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO meta (key, value) VALUES ('watcher', ?) "
                      "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (json.dumps(state),))

    def log_odds_api(self, at: str, sport: str, cost: int, remaining: int | None) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO odds_api_calls (at, sport, cost, remaining) VALUES (?, ?, ?, ?)",
                      (at, sport, cost, remaining))

    def odds_api_state(self, now: pd.Timestamp) -> dict:
        """Credits left (None before the first call; the counter resets on
        the 1st), credits spent today (UTC) and each league's last fetch."""
        month, day = now.strftime("%Y-%m"), now.strftime("%Y-%m-%d")
        with self._conn() as c:
            last = c.execute("SELECT at, remaining FROM odds_api_calls WHERE remaining IS NOT NULL "
                             "ORDER BY id DESC LIMIT 1").fetchone()
            spent = c.execute("SELECT COALESCE(SUM(cost), 0) AS s FROM odds_api_calls WHERE substr(at, 1, 10) = ?",
                              (day,)).fetchone()["s"]
            fetched = {r["sport"]: r["t"] for r in c.execute("SELECT sport, MAX(at) AS t FROM odds_api_calls GROUP BY sport")}
        remaining = last["remaining"] if last and last["at"][:7] == month else None
        return {"remaining": remaining, "spent_today": int(spent), "last_fetch": fetched}

    # ------------------------------------------------------------ tuning
    REVERT_BLOCK_DAYS = 30

    def tuned(self) -> dict[tuple[str, str], float]:
        with self._conn() as c:
            return {(r["setting"], r["scope"]): r["value"] for r in c.execute("SELECT * FROM tuned")}

    def set_tuned(self, setting: str, scope: str, value: float, at: str) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO tuned (setting, scope, value, updated) VALUES (?, ?, ?, ?) "
                      "ON CONFLICT(setting, scope) DO UPDATE SET value = excluded.value, updated = excluded.updated",
                      (setting, scope, value, at))

    _LOG_COLS = ("at", "setting", "scope", "old", "new", "action", "n", "loss_old", "loss_new", "se", "note")

    def log_tuning(self, entry: dict) -> int:
        vals = tuple(entry.get(k, "" if k == "note" else None) for k in self._LOG_COLS)
        with self._conn() as c:
            cur = c.execute(f"INSERT INTO tuning_log ({', '.join(self._LOG_COLS)}) VALUES "
                            f"({', '.join('?' * len(self._LOG_COLS))})", vals)
            return int(cur.lastrowid)

    def tuning_log(self, limit: int = 50) -> list[dict]:
        """Newest first; `revertable` marks the one change per setting that Revert may undo."""
        with self._conn() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM tuning_log ORDER BY id DESC LIMIT ?", (limit,))]
            for r in rows:
                r["revertable"] = r["action"] == "changed" and self._revert_problem(c, r) is None
        return rows

    def _revert_problem(self, c: sqlite3.Connection, row) -> str | None:
        """Why this log row can't be reverted, or None. Only the latest change of
        a setting, while it's still the value in use, can be undone: undoing an
        older one would bring back a value that was already replaced."""
        if row["action"] != "changed" or row["reverted_at"]:
            return "Only an applied change can be reverted, and only once"
        latest = c.execute("SELECT id FROM tuning_log WHERE setting = ? AND scope = ? AND action = 'changed' "
                           "ORDER BY id DESC LIMIT 1", (row["setting"], row["scope"])).fetchone()
        cur = c.execute("SELECT value FROM tuned WHERE setting = ? AND scope = ?", (row["setting"], row["scope"])).fetchone()
        if latest["id"] != row["id"] or cur is None or cur["value"] != row["new"]:
            return "Only the latest change, while it is still in use, can be reverted"
        return None

    def last_tuning(self, setting: str, scope: str, action: str | None = None) -> dict | None:
        sql, args = "SELECT * FROM tuning_log WHERE setting = ? AND scope = ?", [setting, scope]
        if action:
            sql += " AND action = ?"
            args.append(action)
        with self._conn() as c:
            row = c.execute(sql + " ORDER BY id DESC LIMIT 1", args).fetchone()
        return dict(row) if row else None

    def revert(self, log_id: int, now: str) -> dict:
        """Undo one 'changed' entry: the setting goes back to its old value and
        a 'reverted' entry is logged (which blocks re-tuning for 30 days)."""
        with self._conn() as c:
            row = c.execute("SELECT * FROM tuning_log WHERE id = ?", (log_id,)).fetchone()
            if row is None:
                raise ValueError("No such change")
            problem = self._revert_problem(c, row)
            if problem:
                raise ValueError(problem)
            c.execute("UPDATE tuning_log SET reverted_at = ? WHERE id = ?", (now, log_id))
            earlier = c.execute("SELECT 1 FROM tuning_log WHERE setting = ? AND scope = ? AND action = 'changed' "
                                "AND id < ?", (row["setting"], row["scope"], log_id)).fetchone()
            if earlier is None:  # its first change: go back to following the default / overall value
                c.execute("DELETE FROM tuned WHERE setting = ? AND scope = ?", (row["setting"], row["scope"]))
            else:
                c.execute("UPDATE tuned SET value = ?, updated = ? WHERE setting = ? AND scope = ?",
                          (row["old"], now, row["setting"], row["scope"]))
            cur = c.execute("INSERT INTO tuning_log (at, setting, scope, old, new, action, note) "
                            "VALUES (?, ?, ?, ?, ?, 'reverted', ?)",
                            (now, row["setting"], row["scope"], row["new"], row["old"], f"undid change #{log_id}"))
            new_id = cur.lastrowid
        with self._conn() as c:
            return dict(c.execute("SELECT * FROM tuning_log WHERE id = ?", (new_id,)).fetchone())

    def blocked(self, setting: str, scope: str, now: pd.Timestamp) -> bool:
        last = self.last_tuning(setting, scope, action="reverted")
        return bool(last) and now - pd.Timestamp(last["at"]) < pd.Timedelta(days=self.REVERT_BLOCK_DAYS)

    # ------------------------------------------------------- track record
    def finished(self, competition: str | None = None) -> list[dict]:
        """Matches with a result and a snapshot taken before kick-off, newest
        first, each with that last pre-kick-off snapshot's probabilities and
        the last typed price per market before kick-off."""
        sql = "SELECT * FROM matches WHERE home_goals IS NOT NULL"
        args: tuple = ()
        if competition:
            sql += " AND competition = ?"
            args = (competition,)
        out = []
        with self._conn() as c:
            for m in c.execute(sql, args).fetchall():
                kickoff = pd.Timestamp(m["kickoff"])
                snaps = c.execute(
                    "SELECT taken_at, probabilities, xg FROM snapshots WHERE match_key = ? ORDER BY id", (m["key"],)
                ).fetchall()
                before = [s for s in snaps if pd.Timestamp(s["taken_at"]) < kickoff]
                if not before:
                    continue
                odds: dict[str, float] = {}
                for e in c.execute(
                    "SELECT market, odds, entered_at FROM odds_entries WHERE match_key = ? ORDER BY id", (m["key"],)
                ):
                    if pd.Timestamp(e["entered_at"]) < kickoff:
                        odds[e["market"]] = e["odds"]
                out.append({
                    "key": m["key"], "dataset": m["dataset"], "competition": m["competition"],
                    "detail": m["detail"], "kickoff": m["kickoff"], "home": m["home"], "away": m["away"],
                    "hg": m["home_goals"], "ag": m["away_goals"],
                    "probabilities": json.loads(before[-1]["probabilities"]), "odds": odds,
                    "xg": json.loads(before[-1]["xg"]) if before[-1]["xg"] else None,
                })
        return sorted(out, key=lambda x: pd.Timestamp(x["kickoff"]), reverse=True)
