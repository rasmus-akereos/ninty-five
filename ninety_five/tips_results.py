"""Tips results: finished coupons from danskespil.dk/tips/resultater, and
what they say about each kind of coupon.

Why
---
The value of a Tips row depends on how many others play the coupon, and that
is never shown. The results are: per coupon the pool paid out, how many rows
had every match right, and the other tippers' share of each sign. The number
of rows sold follows (rows with every match right / the share of rows that
were the winning row, "Andre tippere" multiplied over the matches). Pooled
over many coupons of one kind ("Nattens kampe · Tips 5") that is a usable
estimate. With Danske Spil's 5 kr. per row it gives the stakes, and with the
pools paid out, how much each kind of coupon really pays back.

Two kinds of guarantee show up in the pools:
- a guaranteed pool (7,500 / 10,000 / 15,000 kr.) shared by every winner. A
  pool shared between several winners and rounded down to whole or half kroner
  lands just under a round number (30 x 333 = 9,990);
- a guarantee for a sole winner: one winner paid exactly a round amount.

The results come from the "→ ninety-five results" bookmark (index.html),
which opens every coupon on the results page and sends what it read here.
"""

from __future__ import annotations

import itertools
import math
import re
from collections import Counter, defaultdict

STAKE = 5.0  # kr. per row on Danske Spil's small Tips coupons (Tips 4-10)
MAX_MATCHES = 10  # rows sold are estimated up to Tips 10
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "maj", "jun", "jul", "aug", "sep", "okt", "nov", "dec"], 1)}
DATE = re.compile(r"(\d{1,2})\.?\s+([a-zæøå]{3})[a-zæøå]*\.?\s+(\d{4}),?\s+(\d{1,2})[:.](\d{2})", re.I)


def _kr(s) -> float | None:
    """'7.826,00' -> 7826.0"""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    s = str(s).replace("kr", "").replace(".", "").replace(",", ".").replace(" ", "").strip(" .")
    try:
        return float(s)
    except ValueError:
        return None


def _closes(date: str) -> str | None:
    m = DATE.search(date or "")
    if not m or m.group(2).lower() not in MONTHS:
        return None
    d, mon, y, hh, mm = int(m.group(1)), MONTHS[m.group(2).lower()], int(m.group(3)), int(m.group(4)), int(m.group(5))
    return f"{y:04d}-{mon:02d}-{d:02d}T{hh:02d}:{mm:02d}"


def normalise(c: dict) -> dict | None:
    """A coupon as the bookmark sends it -> a stored result, or None when it
    can't be read."""
    closes = _closes(c.get("date") or "")
    matches = []
    for m in c.get("matches") or []:
        crowd, trend = m.get("crowd") or [], m.get("trend") or []
        if not crowd:
            return None
        matches.append({"home": m.get("home"), "away": m.get("away"), "signs": m.get("signs") or "1X2",
                        "crowd": [float(x) if x is not None else None for x in crowd],
                        "trend": [float(x) if x is not None else None for x in trend],
                        "win": int(m["win"]) if m.get("win") is not None else -1})
    if not closes or not matches or not c.get("game"):
        return None
    name, game = (c.get("name") or "").strip(), c["game"].strip()
    prizes = [[int(p[0]), int(p[1]), _kr(p[2]) or 0.0] for p in c.get("prizes") or [] if len(p) >= 3]
    return {"key": f"{game}|{name}|{closes}", "name": name, "game": game, "closes": closes,
            "n": len(matches), "pool": _kr(c.get("pool")), "prizes": prizes, "matches": matches}


def crowd_share(r: dict) -> float | None:
    """The share of all rows that were the winning row (other tippers' share
    per match, multiplied), or None with a match without a result."""
    q = 1.0
    for m in r["matches"]:
        w, crowd = m["win"], m["crowd"]
        if w < 0 or w >= len(crowd) or any(x is None for x in crowd) or sum(crowd) <= 0:
            return None
        q *= max(crowd[w], 0.5) / sum(crowd)  # a sign shown as 0% was still played by a few
    return q


def _top(r: dict) -> list | None:
    """The prize group with every match right: [right, rows, prize]."""
    return max(r["prizes"], key=lambda p: p[0]) if r["prizes"] else None


def _round_above(pool: float) -> int | None:
    """The guaranteed amount a pool was split from, when it is one: shared
    between winners and rounded down, it is at most 1.5% under. The guarantees
    seen are multiples of 2,500 kr. from 7,500 up (7,500, 10,000, 15,000)."""
    g = math.ceil(pool / 2500) * 2500
    return g if 7500 <= g <= 25000 and g * 0.985 <= pool <= g else None


def summary(results: list[dict]) -> list[dict]:
    """Per kind of coupon (name and game): how many coupons, the estimated
    rows sold and stakes, any guaranteed pool or sole-winner guarantee, and
    the share of the stakes paid back."""
    groups = defaultdict(list)
    for r in results:
        groups[(r["name"], r["game"])].append(r)
    out = []
    for (name, game), rs in groups.items():
        winners, share, pools, used = 0, 0.0, [], 0
        shared, sole_g = [], Counter()
        for r in rs:
            top, q = _top(r), crowd_share(r)
            if top is None or q is None:
                continue
            used += 1
            winners += top[1]
            share += q
            pools.append(r["pool"] or 0.0)
            if top[1] >= 2:
                # What the winners shared (the page's pool total is not always it).
                shared.append(top[1] * top[2])
            if top[1] == 1 and top[2] >= 2500 and top[2] % 500 == 0:
                sole_g[int(top[2])] += 1
        # A guaranteed pool is never undercut, so the smallest pool shared by
        # several winners sits just under it (a pool from the stakes is above).
        pool_g = _round_above(min(shared)) if shared else None
        # Questions about one match (winner, 1st half, goals, cards) hang
        # together, so multiplying the tippers' shares says nothing about rows.
        one_match = " - " in name and all(not m.get("away") for r in rs for m in r["matches"])
        # On big coupons (Tips 12/13) a winning row is so rare that a handful of
        # winners says little, and the row price differs: not estimated.
        big = rs[0]["n"] > MAX_MATCHES
        rows = round(winners / share) if winners and share and not one_match and not big else None
        turnover = rows * STAKE if rows else None
        out.append({
            "name": name, "game": game, "n": rs[0]["n"], "one_match": one_match, "coupons": len(rs), "used": used, "winners": winners,
            "rows_sold": rows, "turnover": turnover,
            "pool_guarantee": pool_g,
            "sole_guarantee": sole_g.most_common(1)[0][0] if sole_g and not pool_g else None,
            "avg_pool": sum(pools) / len(pools) if pools else None,
            "payback": sum(pools) / (len(pools) * turnover) if turnover and pools else None,
            "first": min(r["closes"] for r in rs), "last": max(r["closes"] for r in rs),
        })
    out.sort(key=lambda s: (-(s["payback"] or 0), s["game"], s["name"]))
    return out


def lookup(types: list[dict], name: str | None, game: str | None) -> dict | None:
    """The summary for a coupon's kind, matched on name and game."""
    key = ((name or "").strip().lower(), (game or "").strip().lower())
    return next((s for s in types if (s["name"].lower(), s["game"].lower()) == key), None)


def calibration(results: list[dict]) -> dict:
    """How often a sign came in against the other tippers' share and Danske
    Spil's trend, in bands of 10%: {"crowd": [...], "trend": [...]}."""
    out = {}
    for field in ("crowd", "trend"):
        bands = defaultdict(lambda: [0, 0.0, 0])
        for r in results:
            for m in r["matches"]:
                vals = m[field]
                if m["win"] < 0 or not vals or any(v is None for v in vals) or sum(vals) <= 0:
                    continue
                for i, v in enumerate(vals):
                    p = v / sum(vals)
                    b = bands[min(int(p * 10), 9)]
                    b[0] += 1
                    b[1] += p
                    b[2] += i == m["win"]
        out[field] = [{"band": f"{k * 10}-{k * 10 + 10}%", "signs": n, "said": s / n, "came": w / n}
                      for k, (n, s, w) in sorted(bands.items())]
    return out


def _norm(s: str | None) -> str:
    return " ".join((s or "").lower().split())


def _same_coupon(r: dict, c: dict) -> bool:
    if _norm(r["game"]) != _norm(c.get("game")) or _norm(r["name"]) != _norm(c.get("name")):
        return False
    ms = c.get("matches") or []
    return len(ms) == len(r["matches"]) and all(
        _norm(a["home"]) == _norm(b.get("home")) and _norm(a["away"]) == _norm(b.get("away"))
        for a, b in zip(r["matches"], ms))


def settlements(results: list[dict], coupons: list[dict]) -> list[tuple[int, list[str], float]]:
    """Played coupons (open ones) that the results settle: (coupon id, the
    sign that came in per match, what Danske Spil paid). The payout is each
    row's prize group (rows with every match right, and on bigger coupons one
    or two wrong) at the prize per row on the results page. A coupon waits
    while a match on it has no result."""
    out = []
    for c in coupons:
        if c.get("received") is not None:
            continue
        r = next((r for r in results if _same_coupon(r, c)), None)
        if r is None or any(m["win"] < 0 or m["win"] >= len(m["signs"]) for m in r["matches"]):
            continue
        outcomes = [m["signs"][m["win"]] for m in r["matches"]]
        prize = {p[0]: p[2] for p in r["prizes"]}
        paid = 0.0
        for row in itertools.product(*[list(s.upper()) for s in c["coupon"]]):
            paid += prize.get(sum(a == b for a, b in zip(row, outcomes)), 0.0)
        out.append((c["id"], outcomes, round(paid, 2)))
    return out
