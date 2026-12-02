"""Tips: Danske Spil's pool coupons (Tips 13, Tips 12, Tips 5, NBA coupons).

Why
---
On Tips you play against the other tippers, not against Danske Spil: the
stakes, minus Danske Spil's share, form a pool that the coupons with every
match right share. So a row is worth what it wins times how often it wins,
and what it wins depends on how many others have the same row. A row is
worth about

    payout share x stake x p / q

where p is the chance the row comes in (Pinnacle's fair prices, or Danske
Spil's own odds without their margin) and q is the share of all rows sold
that are this row ("Andre tippere %", multiplied over the matches). A sign
the crowd underrates (p/q above 1) makes every row with it worth more.

The payout share is the share of all stakes that the rows with every match
right share: by Danske Spil's rules 80% on Tips 4-7, less on bigger coupons
where lower prize groups take part (payout_share).

With the pool and the payout share known, the number of rows sold follows
(pool / (payout share x stake)) and a row's value is worked out properly:
the expected share of the pool when the number of others with the row is
Poisson(rows sold x q). For rare rows in a small pool that is close to the
whole pool, less than the simple formula says.

A guarantee for a sole winner ("Garanti til enlige 6'ere") adds, for each
row, the chance of having it alone (e^-(rows sold x q)) times what the
guarantee pays above the pool.

Simplifications, stated on the page: only the top prize (every match right)
is counted, and the tippers' choices are taken as independent between
matches (so q of a row is the product of its signs' shares).
"""

from __future__ import annotations

import itertools
import math
import re
import time

from .import_odds import find_match
from .value import devig_power

SIGNS = {3: "1X2", 2: "12"}
MAX_ROWS = 50_000   # a coupon bigger than this isn't evaluated row by row
BEAM = 400          # partial rows kept while looking for the best rows

ODDS = re.compile(r"^\d+,\d{2}$")
PCT = re.compile(r"(\d{1,3}(?:[.,]\d+)?)\s*%")
POOL = re.compile(r"^(\d{1,3}(?:\.\d{3})*|\d+)\s*kr\.?$")
STAKE = re.compile(r"^(\d+)\s*kr\.?\s*Indsats per række", re.I)
GAME = re.compile(r"^Tips\s+\d+$", re.I)
COUNTDOWN = re.compile(r"^(\d+t(\s*\d+m)?|\d+m|\d{1,2}[:.]\d{2})$")
LABELS = {"1", "x", "2", "uafgjort", "andre tippere", "tendens"}
STOP = {"kuponindstillinger", "køb kupon"}


# ----------------------------------------------------------------- reading
def _is_name(line: str) -> bool:
    return (line.lower() not in LABELS and not ODDS.match(line) and not PCT.search(line)
            and not COUNTDOWN.match(line) and not line.isdigit())


def _split_pct(values: list[float], k: int) -> tuple[list | None, list | None]:
    """Other tippers' and trend percentages from a match's percentages, which
    come per row (all of one, then the other) or per column (alternating)."""
    if len(values) < k:
        return None, None
    if len(values) < 2 * k:
        return values[:k], None
    rows = (values[:k], values[k:2 * k])
    cols = (values[0:2 * k:2], values[1:2 * k:2])
    off = lambda pair: sum(abs(sum(x) - 100) for x in pair)
    return list(min((rows, cols), key=off))  # per row wins a tie


def _num(s: str) -> float | int:
    v = float(s.replace(",", "."))
    return int(v) if v.is_integer() else v


def parse_page(text: str, title: str = "") -> dict | None:
    """A Tips coupon page as the bookmark button sends it: {"name", "game",
    "pool", "stake", "matches": [{"home", "away", "league", "odds", "crowd",
    "trend"}]}, or None for any other page. crowd/trend are percentages
    (None when "Andre tippere %" is switched off)."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    lower = [l.lower() for l in lines]
    if "kampe" not in lower:
        return None
    game_at = next((i for i, l in enumerate(lines) if GAME.match(l)), None)
    if game_at is None and "tips" not in title.lower():
        return None
    start = lower.index("kampe") + 1
    # Match blocks: "<n>" then two team names, numbered from 1.
    heads, n = [], 1
    for i in range(start, len(lines) - 2):
        if lower[i] in STOP:
            break
        if lines[i] == str(n) and _is_name(lines[i + 1]) and _is_name(lines[i + 2]):
            heads.append(i)
            n += 1
    end = next((i for i in range(start, len(lines)) if lower[i] in STOP), len(lines))
    matches = []
    for h, nxt in zip(heads, heads[1:] + [end]):
        home, away, block = lines[h + 1], lines[h + 2], lines[h + 3:nxt]
        k = 3 if any(l.lower() in ("x", "uafgjort") for l in block) else 2
        odds = [_num(l) for l in block if ODDS.match(l)][:k]
        pct = [_num(v) for l in block for v in PCT.findall(l)]
        crowd, trend = _split_pct(pct, k)
        others = [l for l in block if _is_name(l) and l not in (home, away)]
        matches.append({"home": home, "away": away, "league": others[-1] if others else None,
                        "odds": odds if len(odds) == k else None, "crowd": crowd, "trend": trend})
    if not matches:
        return None
    pool = next((int(POOL.match(l).group(1).replace(".", "")) for l in lines[:game_at or start][-6:] if POOL.match(l)), None)
    stake = next((int(STAKE.match(l).group(1)) for l in lines if STAKE.match(l)), None)
    name = lines[game_at - 1] if game_at and not POOL.match(lines[game_at - 1]) else None
    return {"name": name, "game": lines[game_at] if game_at is not None else None,
            "pool": pool, "stake": stake, "matches": matches}


# ------------------------------------------------------------------- maths
def _probabilities(m: dict) -> tuple[list[float] | None, str | None]:
    p = m.get("p")
    if p and all(x is not None and x >= 0 for x in p) and sum(p) > 0:
        s = sum(p)
        return [x / s for x in p], m.get("p_source") or "given"
    odds = m.get("odds")
    if odds and all(o and o > 1 for o in odds):
        return [float(x) for x in devig_power([float(o) for o in odds])], "Danske Spil"
    return None, None


# Danske Spil's spilleregler for Tips (valid from 2026-11-27), §22: the share
# of the stakes paid back, and the top prize group's share of that, by the
# number of matches on the coupon.
_RETURN = [(3, 0.90, 1.0), (7, 0.80, 1.0), (11, 0.75, 0.75), (12, 0.75, 0.40), (19, 0.75, 0.45), (25, 0.75, 0.50)]


def payout_share(n_matches: int) -> float:
    """The share of all stakes that goes to the rows with every match right:
    90% on Tips 2-3, 80% on Tips 4-7 (one prize group), and on Tips 8 and up
    75% of which the top group gets 75%, 40%, 45% or 50%."""
    for upto, back, top in _RETURN:
        if n_matches <= upto:
            return back * top
    return _RETURN[-1][1] * _RETURN[-1][2]


def _pool(cfg: dict, n_matches: int) -> tuple:
    """(payout share, stake per row, pool, rows sold, sole-winner guarantee)
    from a coupon's settings."""
    payout = float(cfg.get("payout") or payout_share(n_matches))
    stake = float(cfg.get("stake") or 5)
    pool = float(cfg["pool"]) if cfg.get("pool") else None
    guarantee = float(cfg.get("guarantee") or 0)
    if cfg.get("rows_sold"):
        # Rows sold estimated from past results (tips_results.py): the pool is
        # the payout share of their stakes, or the guaranteed pool if that is more.
        rows_sold = int(cfg["rows_sold"])
        pool = max(pool or 0.0, payout * rows_sold * stake)
    else:
        rows_sold = round(pool / (payout * stake)) if pool else None
    return payout, stake, pool, rows_sold, guarantee


def _shares(crowd: list | None) -> list[float] | None:
    """The other tippers' share of each sign. A sign shown as 0% has under
    0.5% of the rows, not none (as in tips_results)."""
    if not crowd or sum(crowd) <= 0:
        return None
    floored = [max(c, 0.5) for c in crowd]
    return [c / sum(floored) for c in floored]


def _prize(qrow: float, pm: tuple) -> float:
    """What a row with every match right is paid on average, when a share
    qrow of all rows sold is the same row (the others with it, Poisson)."""
    payout, stake, pool, rows_sold, guarantee = pm
    if rows_sold:
        lam = rows_sold * qrow
        share = pool * ((1 - math.exp(-lam)) / lam if lam > 1e-9 else 1.0)
        # "Garanti til enlige": alone with the row, at least the guarantee.
        return share + math.exp(-lam) * max(0.0, guarantee - pool)
    return payout * stake / qrow


def analyse(matches: list[dict], cfg: dict, mine: list[str] | None = None, budget: float | None = None) -> dict:
    """Per sign: p, the other tippers' share q and p/q; the value of the
    coupon `mine` (one string of signs per match, e.g. ["1", "X2", "1X2"]);
    the best single rows; and with a budget (kr) the best coupon of sikre,
    halv- and helgarderinger within it."""
    pm = _pool(cfg, len(matches))
    payout, stake, pool, rows_sold, guarantee = pm
    out, problems = [], []
    for i, m in enumerate(matches, 1):
        p, source = _probabilities(m)
        crowd = m.get("crowd")
        label = f"match {i} ({m.get('home') or '?'} – {m.get('away') or '?'})"
        if p is None:
            problems.append(f"No odds or Pinnacle price for {label}.")
        if not crowd or len(crowd) not in SIGNS or sum(crowd) <= 0:
            problems.append(f"No 'Andre tippere' % for {label}.")
        elif p is not None and len(crowd) != len(p):
            problems.append(f"{label} has {len(p)} prices but {len(crowd)} percentages.")
        q = _shares(crowd)
        ratio = [a / b for a, b in zip(p, q)] if p and q and len(p) == len(q) else None
        out.append({**m, "p": p, "p_source": source, "q": q, "ratio": ratio,
                    "signs": SIGNS.get(len(p or crowd or []), "1X2")})
    result = {"matches": out, "rows_sold": rows_sold, "payout": payout, "stake": stake, "pool": pool,
              "guarantee": guarantee if pool else 0}
    # One sign at 100% in several matches: only a few rows have been played so far.
    if sum(1 for m in matches if m.get("crowd") and sum(m["crowd"]) > 0 and max(m["crowd"]) / sum(m["crowd"]) >= 0.99) >= 2:
        result["warning"] = ("The other tippers' shares come from only a few rows so far (several signs at 0% "
                             "and 100%), so p/q and the values mean little. Import the coupon again closer to closing.")
    if problems:
        return {**result, "error": " ".join(problems) +
                " Switch on 'Andre tippere %' on the coupon before importing, or type the numbers in."}

    def value(prow: float, qrow: float) -> float:
        return prow * _prize(qrow, pm)

    def evaluate(coupon: list[str]) -> dict:
        idx = []
        for signs, m in zip(coupon, out):
            ix = [m["signs"].index(s) for s in m["signs"] if s in signs.upper()]
            if not ix:
                return {"error": "Pick at least one sign in every match."}
            idx.append(ix)
        n = math.prod(len(ix) for ix in idx)
        if n > MAX_ROWS:
            return {"error": f"{n} rows is too many to work out."}
        chance = ev = ratio_sum = 0.0
        for combo in itertools.product(*idx):
            prow = math.prod(m["p"][j] for m, j in zip(out, combo))
            qrow = math.prod(m["q"][j] for m, j in zip(out, combo))
            chance += prow
            ev += value(prow, qrow)
            ratio_sum += prow / qrow
        cost = n * stake
        return {"coupon": ["".join(m["signs"][j] for j in ix) for m, ix in zip(out, idx)], "rows": n, "cost": cost,
                "chance": chance, "ev": ev, "profit": ev - cost, "ratio": ratio_sum / n}

    result["favourites"] = evaluate([m["signs"][max(range(len(m["p"])), key=m["p"].__getitem__)] for m in out])
    if mine:
        result["mine"] = evaluate(mine) if len(mine) == len(out) else {"error": "One choice per match."}
    result["best_rows"] = _best_rows(out, value, stake)
    if budget:
        result["suggestion"] = _suggest(out, evaluate, budget, stake, [r["row"] for r in result["best_rows"]])
    return result


def _best_rows(out: list[dict], value, stake: float, n: int = 8) -> list[dict]:
    beam = [(0.0, ())]
    for m in out:
        beam = sorted(((lr + math.log(r), combo + (j,)) for lr, combo in beam for j, r in enumerate(m["ratio"])),
                      reverse=True)[:BEAM]
    rows = []
    for _, combo in beam:
        prow = math.prod(m["p"][j] for m, j in zip(out, combo))
        qrow = math.prod(m["q"][j] for m, j in zip(out, combo))
        ev = value(prow, qrow)
        rows.append({"row": "".join(m["signs"][j] for m, j in zip(out, combo)), "chance": prow,
                     "ratio": prow / qrow, "ev": ev, "profit": ev - stake})
    return sorted(rows, key=lambda r: -r["ev"])[:n]


def _suggest(out: list[dict], evaluate, budget: float, stake: float, rows: list[str]) -> dict:
    """The coupon with the highest expected profit within the budget.
    Starting points: for every number of rows, the best 1, 2 or 3 signs per
    match by p/q (sizes chosen over all matches at once by the value without
    a pool, which multiplies over matches), and the best single rows. Each is
    then improved one match at a time, trying every set of signs there and
    valuing the coupon exactly (in a small pool a rare row can't win more
    than the pool, so p/q alone overrates it)."""
    max_rows = int(budget // stake)
    if max_rows < 1:
        return {"error": f"The budget is less than one row ({stake:g} kr)."}
    states: dict[int, tuple[float, list[str]]] = {1: (0.0, [])}
    for m in out:
        order = sorted(range(len(m["ratio"])), key=lambda j: -m["ratio"][j])
        nxt: dict[int, tuple[float, list[str]]] = {}
        for n, (score, picks) in states.items():
            for size in range(1, len(order) + 1):
                r = n * size
                if r > max_rows:
                    break
                top = sorted(order[:size])
                cand = (score + math.log(sum(m["ratio"][j] for j in top)),
                        picks + ["".join(m["signs"][j] for j in top)])
                if r not in nxt or cand[0] > nxt[r][0]:
                    nxt[r] = cand
        states = nxt
    starts = [picks for _, picks in states.values()] + [list(r) for r in rows]
    key = lambda e: (e["profit"], -e["rows"])
    best = None
    for picks in starts:
        cur = evaluate(picks)
        if "error" in cur:
            continue
        improved = True
        while improved:
            improved = False
            for i, m in enumerate(out):
                for size in range(1, len(m["signs"]) + 1):
                    for signs in itertools.combinations(m["signs"], size):
                        trial = cur["coupon"][:i] + ["".join(signs)] + cur["coupon"][i + 1:]
                        if trial == cur["coupon"] or math.prod(len(t) for t in trial) > max_rows:
                            continue
                        e = evaluate(trial)
                        if "error" not in e and key(e) > key(cur) + (1e-9, 0):
                            cur, improved = e, True
        if best is None or key(cur) > key(best):
            best = cur
    return best or {"error": "No coupon fits the budget."}


def kickoffs(matches: list[dict], board: list[dict]) -> list[str | None]:
    """Each coupon match's kick-off from the app's fixture list (the big
    leagues only), or None when the teams aren't on it."""
    out = []
    for m in matches:
        f = find_match(m.get("home") or "", m.get("away") or "", board) if m.get("away") else None
        out.append(f["kickoff"] if f else None)
    return out


MAX_LEFT = 3  # matches still to play that a hedge is worked out for


def hedge(coupon: dict, results: list[str | None], odds: list[list[float] | None] | None = None,
          back: float | None = None) -> dict:
    """Hedge a played coupon that is still alive with fixed-odds bets at
    Danske Spil on the matches left.

    `results` has the sign that came in for each finished match and None (or
    "") for a match still to play; `odds` can replace the coupon's odds for a
    match left (they move before kick-off). Each way the matches left can end
    pays the coupon either nothing or the prize for that row (from the pool,
    the rows sold and the other tippers' shares, as when it was valued). A
    single on each outcome of one match left, or a double/treble on each
    combination of several, that the coupon loses on is staked so that every
    way ends with the same amount: the smallest prize the coupon can still win
    less the bookmaker's margin on the bets. With `back` (kr) the bets are
    smaller: a lost coupon gets that much back (its cost to break even) and a
    win keeps the rest of the prize; it is never more than the full lock. Only
    the top prize (every match right) is counted. `net` counts the coupon's
    cost as well."""
    ms, picks = coupon["matches"], [s.upper() for s in coupon["coupon"]]
    results = [(r or "").strip().upper() or None for r in results]
    odds = odds or [None] * len(ms)
    pm = _pool({**coupon.get("settings", {}), "rows_sold": (coupon.get("settings") or {}).get("rows")}, len(ms))
    signs = [SIGNS.get(len(m.get("odds") or m.get("crowd") or []), "1X2") for m in ms]
    if any(r is not None and r not in picks[i] for i, r in enumerate(results)):
        return {"alive": False}
    q = [_shares(m.get("crowd")) for m in ms]
    if any(x is None for x in q):
        return {"alive": True, "error": "The coupon has no other tippers' shares to work out the prize from."}
    left = [i for i, r in enumerate(results) if r is None]
    qdone = math.prod(q[i][signs[i].index(results[i])] for i in range(len(ms)) if i not in left)
    if not left:
        return {"alive": True, "remaining": [], "pays": _prize(qdone, pm)}
    if len(left) > MAX_LEFT:
        return {"alive": True, "remaining": left,
                "error": f"{len(left)} matches left: a hedge is worked out with {MAX_LEFT} or fewer left."}
    prices, chances = {}, {}
    for i in left:
        o = odds[i] if odds[i] else ms[i].get("odds")
        if not o or len(o) != len(signs[i]) or not all(x and x > 1 for x in o):
            return {"alive": True, "remaining": left,
                    "error": f"No odds for match {i + 1} ({ms[i].get('home')} – {ms[i].get('away')})."}
        prices[i] = [float(x) for x in o]
        chances[i] = _probabilities({"odds": prices[i]} if odds[i] else ms[i])[0]
    scenarios = []
    for combo in itertools.product(*[range(len(signs[i])) for i in left]):
        outcomes = [signs[i][j] for i, j in zip(left, combo)]
        win = all(o in picks[i] for i, o in zip(left, outcomes))
        qrow = qdone * math.prod(q[i][j] for i, j in zip(left, combo))
        scenarios.append({"outcomes": outcomes, "p": math.prod(chances[i][j] for i, j in zip(left, combo)),
                          "odds": math.prod(prices[i][j] for i, j in zip(left, combo)),
                          "pays": _prize(qrow, pm) if win else 0.0})
    smallest = min(s["pays"] for s in scenarios if s["pays"] > 0)
    margin = sum(1 / s["odds"] for s in scenarios if s["pays"] == 0)
    full = smallest * (1 - margin)  # the most every way can end with
    target = full if back is None or margin >= 1 else min(float(back), full)
    # A lost coupon ends at target: each bet pays target plus all the bets.
    staked = target * margin / (1 - margin) if margin < 1 else smallest * margin
    bets = [{"outcomes": s["outcomes"], "odds": s["odds"], "stake": (target + staked) / s["odds"]}
            for s in scenarios if s["pays"] == 0]
    cost = float(coupon.get("cost") or 0)
    for s in scenarios:
        s["hedged"] = s["pays"] - staked + (target + staked if s["pays"] == 0 else 0.0)
        s["net"] = s["hedged"] - cost
    out = {"alive": True, "remaining": left, "scenarios": scenarios, "bets": bets, "staked": staked,
           "locked": min(s["hedged"] for s in scenarios), "full": full, "cost": cost,
           "hold_ev": sum(s["p"] * s["pays"] for s in scenarios),
           "hedged_ev": sum(s["p"] * s["hedged"] for s in scenarios)}
    if margin >= 1:
        out["error"] = "The odds on the outcomes left carry so much margin that no hedge locks in a profit."
    return out


def hit(coupon: list[str], outcomes: list[str]) -> bool:
    """Whether a row of the coupon has every match right."""
    return len(coupon) == len(outcomes) and all(o.upper() in signs.upper() for signs, o in zip(coupon, outcomes))


def summary(coupons: list[dict]) -> dict:
    """Played Tips coupons: staked, expected back and received so far."""
    settled = [c for c in coupons if c["received"] is not None]
    staked = sum(c["cost"] for c in settled)
    expected = sum(c["ev"] for c in settled)
    received = sum(c["received"] for c in settled)
    r = lambda x: round(x, 2)
    return {"coupons": len(coupons), "settled": len(settled), "staked": r(staked), "expected": r(expected),
            "received": r(received), "profit": r(received - staked), "expected_profit": r(expected - staked)}


# --------------------------------------------------------------- Pinnacle
# Danske Spil's league names (as on the coupon) -> The Odds API sport key.
# Extend when a coupon shows a league that isn't here.
LEAGUES = {
    "argentina primera division": "soccer_argentina_primera_division",
    "chile primera division": "soccer_chile_campeonato",
    "premier league": "soccer_epl",
    "england premier league": "soccer_epl",
    "championship": "soccer_efl_champ",
    "league one": "soccer_england_league1",
    "league two": "soccer_england_league2",
    "la liga": "soccer_spain_la_liga",
    "laliga": "soccer_spain_la_liga",
    "serie a": "soccer_italy_serie_a",
    "bundesliga": "soccer_germany_bundesliga",
    "2. bundesliga": "soccer_germany_bundesliga2",
    "ligue 1": "soccer_france_ligue_one",
    "eredivisie": "soccer_netherlands_eredivisie",
    "superliga": "soccer_denmark_superliga",
    "3f superliga": "soccer_denmark_superliga",
    "nba": "basketball_nba",
    "usa nba": "basketball_nba",
    "nhl": "icehockey_nhl",
}
CACHE_SECONDS = 3600   # a league fetched for Tips is reused for an hour
_events: dict[str, tuple[float, list]] = {}


def league_sport(league: str | None) -> str | None:
    if not league:
        return None
    key = re.sub(r"\s+", " ", league.strip().lower())
    return LEAGUES.get(key)


def _h2h(event: dict, k: int, books: tuple[str, ...]) -> list[float] | None:
    """[home, (draw,) away] from the first book in `books` quoting them all."""
    names = [event.get("home_team"), "Draw", event.get("away_team")] if k == 3 else [event.get("home_team"), event.get("away_team")]
    by_key = {b.get("key"): b for b in event.get("bookmakers", [])}
    for book in books:
        for market in by_key.get(book, {}).get("markets", []):
            if market.get("key") != "h2h":
                continue
            prices = {o.get("name"): o.get("price") for o in market.get("outcomes", [])}
            if all(prices.get(n) for n in names) and len(prices) == k:
                return [float(prices[n]) for n in names]
    return None


def _fit(m: dict, rows: list[dict]) -> tuple[dict | None, bool]:
    """The row for a coupon match (either team order): (row, swapped)."""
    row = find_match(m["home"], m["away"], rows)
    if row is not None:
        return row, False
    row = find_match(m["away"], m["home"], rows)
    return row, row is not None


def _fair(prices: list[float], swapped: bool) -> list[float]:
    p = [float(x) for x in devig_power(prices)]
    return p[::-1] if swapped else p


def pinnacle(history, matches: list[dict], fetch: bool = False, now=None) -> dict:
    """Pinnacle's fair probabilities for a coupon's matches. Free first: the
    prices already stored for board matches (football) and NBA games. With
    fetch=True, leagues still missing are fetched (1 credit per league, h2h
    only, each league at most once an hour). Returns {"matches": [{"p",
    "p_source"} or {}], "messages": [...], "cost": credits that a fetch of
    the missing leagues would take}."""
    import pandas as pd

    from . import sharp_odds

    now = now or pd.Timestamp.now(tz="UTC")
    found: list[dict] = [{} for _ in matches]
    messages: list[str] = []
    board = [r for r in history.board(days=10, now=now)]
    nba = history.us_games("NBA", now)
    for i, m in enumerate(matches):
        k = len(m.get("odds") or m.get("crowd") or [])
        rows = board if k == 3 else nba
        row, swapped = _fit(m, rows) if m.get("home") and m.get("away") else (None, False)
        sharp = history.sharp_for(row["key"]) if row else None
        if not sharp:
            continue
        pr = sharp["prices"]
        names = ["1", "X", "2"] if k == 3 else ["ML 1", "ML 2"]
        if all(n in pr for n in names):
            found[i] = {"p": _fair([pr[n]["odds"] for n in names], swapped),
                        "p_source": f"Pinnacle {pd.Timestamp(sharp['fetched_at']).tz_convert('Europe/Copenhagen'):%d/%m %H:%M}"}
    missing = {}
    for i, m in enumerate(matches):
        if found[i]:
            continue
        sport = league_sport(m.get("league"))
        k = len(m.get("odds") or m.get("crowd") or [])
        if sport and k == 3 and not sport.startswith("soccer_"):
            messages.append(f"{m['home']} – {m['away']}: Pinnacle's price includes overtime, the coupon's 1X2 is after "
                            "regulation time: Danske Spil's odds are used.")
        elif sport:
            missing.setdefault(sport, []).append(i)
        elif m.get("league"):
            messages.append(f"No Pinnacle source known for '{m['league']}': Danske Spil's odds are used.")
    cost = sum(1 for s in missing if not (s in _events and time.time() - _events[s][0] < CACHE_SECONDS))
    if fetch and missing:
        key = sharp_odds.api_key()
        state = history.odds_api_state(now)
        for sport, idx in missing.items():
            hit = _events.get(sport)
            if not (hit and time.time() - hit[0] < CACHE_SECONDS):
                if not key:
                    messages.append(f"No {sharp_odds.KEY_NAME} in .env")
                    break
                if state["remaining"] is not None and state["remaining"] - 1 < sharp_odds.RESERVE:
                    messages.append(f"Only {state['remaining']} credits left this month: kept for football.")
                    break
                try:
                    events, headers = sharp_odds._get(f"sports/{sport}/odds", {
                        "apiKey": key, "regions": "eu", "markets": "h2h", "oddsFormat": "decimal",
                        "bookmakers": ",".join(sharp_odds.BOOKS)})
                except Exception as exc:
                    messages.append(f"Pinnacle prices unavailable for {sport}: {type(exc).__name__}")
                    continue
                remaining = int(headers["remaining"]) if headers.get("remaining") is not None else None
                history.log_odds_api(now.isoformat(timespec="seconds"), f"tips:{sport}", int(headers.get("last") or 1), remaining)
                state["remaining"] = remaining if remaining is not None else state["remaining"]
                _events[sport] = (time.time(), events if isinstance(events, list) else [])
            rows = [{"home": e.get("home_team", ""), "away": e.get("away_team", ""), "event": e} for e in _events[sport][1]]
            for i in idx:
                m = matches[i]
                k = len(m.get("odds") or m.get("crowd") or [])
                row, swapped = _fit(m, rows)
                prices = _h2h(row["event"], k, sharp_odds.BOOKS) if row else None
                if prices:
                    found[i] = {"p": _fair(prices, swapped), "p_source": "Pinnacle (just fetched)"}
                else:
                    messages.append(f"No Pinnacle price found for {m['home']} – {m['away']}.")
        cost = 0
    return {"matches": found, "messages": messages, "cost": cost}
