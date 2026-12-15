"""Simple match-picking rules tested against Pinnacle's closing prices
(docs/superpowers/specs/2026-12-15-match-rules-test-design.md).

A rule needs no model: it picks one outcome per match (or none) from the
prices and from earlier matches only. Picks are valued and judged as in
the rating-model test."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .rating_data import load_matches, test_seasons
from .rating_test import CUT, value_picks, verdict
from .rating_models import outcome_of
from .value import devig_power

NONE = -1


def features(m: pd.DataFrame) -> pd.DataFrame:
    """Per match, from earlier matches only: each side's goal difference in
    its previous league match and days since it, whether it was promoted
    and is in its first 6 matches of the season, and the league's goals per
    match in its previous season."""
    chain, tier, season = m["chain"].to_numpy(), m["tier"].to_numpy(), m["season"].to_numpy()
    home, away = m["home"].to_numpy(), m["away"].to_numpy()
    hg, ag = m["hg"].to_numpy(), m["ag"].to_numpy()
    date = m["date"].to_numpy()
    last: dict = {}        # (chain, team) -> (date, goal difference)
    seasons: dict = {}     # (chain, team) -> {season: tier}
    played: dict = {}      # (chain, team, season) -> matches so far
    out = {k: np.full(len(m), np.nan) for k in ("prev_gd_home", "prev_gd_away", "rest_home", "rest_away")}
    promoted = {"promoted_home": np.zeros(len(m), bool), "promoted_away": np.zeros(len(m), bool)}
    pending: list = []
    current = None
    for i in range(len(m)):
        if date[i] != current:
            for key, d, gd in pending:
                last[key] = (d, gd)
            pending, current = [], date[i]
        for side, team, gd in (("home", home[i], hg[i] - ag[i]), ("away", away[i], ag[i] - hg[i])):
            key = (chain[i], team)
            if key in last:
                d, prev = last[key]
                out[f"prev_gd_{side}"][i] = prev
                out[f"rest_{side}"][i] = (date[i] - d) / np.timedelta64(1, "D")
            hist = seasons.setdefault(key, {})
            earlier = [s for s in hist if s < season[i]]
            n = played.get((*key, season[i]), 0)
            if earlier and hist[max(earlier)] > tier[i] and n < 6:
                promoted[f"promoted_{side}"][i] = True
            hist[season[i]] = tier[i]
            played[(*key, season[i])] = n + 1
            pending.append((key, date[i], gd))
    f = pd.DataFrame({**out, **promoted}, index=m.index)
    goals = (m["hg"] + m["ag"]).groupby([m["league"], m["season"]]).mean()
    prev = {}
    for league in m["league"].unique():
        g = goals[league].sort_index()
        prev.update({(league, s): g.iloc[k - 1] if k else np.nan for k, s in enumerate(g.index)})
    f["league_prev_goals"] = [prev[(lg, s)] for lg, s in zip(m["league"], m["season"])]
    return f


def _either(home_ok: np.ndarray, away_ok: np.ndarray, home_pick: int, away_pick: int) -> np.ndarray:
    """A pick when exactly one side qualifies; none when both do."""
    out = np.full(len(home_ok), NONE)
    out[home_ok & ~away_ok] = home_pick
    out[away_ok & ~home_ok] = away_pick
    return out


def _fav(limit: float):
    def rule(m, f):
        soft = m[["sh", "sd", "sa"]].to_numpy(dtype=float)
        fav = np.where(soft[:, 0] <= soft[:, 2], 0, 2)
        price = soft[np.arange(len(m)), fav]
        return np.where(price <= limit, fav, NONE)
    return rule


def _even_draw(low_scoring: bool):
    def rule(m, f):
        h, a = m["sh"].to_numpy(dtype=float), m["sa"].to_numpy(dtype=float)
        ok = np.maximum(h, a) / np.minimum(h, a) <= 1.25
        if low_scoring:
            ok &= f["league_prev_goals"].to_numpy() < 2.5
        return np.where(ok, 1, NONE)
    return rule


RULES = {
    "fav_130": _fav(1.30),
    "fav_160": _fav(1.60),
    "after_heavy_loss": lambda m, f: _either(f["prev_gd_home"].to_numpy() <= -3, f["prev_gd_away"].to_numpy() <= -3, 0, 2),
    "against_big_win": lambda m, f: _either(f["prev_gd_home"].to_numpy() >= 3, f["prev_gd_away"].to_numpy() >= 3, 2, 0),
    "against_promoted": lambda m, f: _either(f["promoted_home"].to_numpy(), f["promoted_away"].to_numpy(), 2, 0),
    "even_draw": _even_draw(False),
    "even_draw_low": _even_draw(True),
    "home_dog": lambda m, f: np.where(m["sh"].to_numpy(dtype=float) > m["sa"].to_numpy(dtype=float), 0, NONE),
    "home_midweek": lambda m, f: np.where(m["date"].dt.day_of_week.isin([1, 2, 3]).to_numpy(), 0, NONE),
    "home_weekend": lambda m, f: np.where(m["date"].dt.day_of_week.isin([5, 6]).to_numpy(), 0, NONE),
    "rested": lambda m, f: _either((f["rest_home"].to_numpy() >= 6) & (f["rest_away"].to_numpy() <= 3),
                                   (f["rest_away"].to_numpy() >= 6) & (f["rest_home"].to_numpy() <= 3), 0, 2),
}


# ------------------------------------------------------------ part 2: prices, goals, handicap

def X12(prefix: str) -> list[str]:
    return [f"{prefix}_h", f"{prefix}_d", f"{prefix}_a"]


X12_CLOSE = ["ph", "pd_", "pa"]
X12_SOFT = ["sh", "sd", "sa"]
GOALS_EARLY_B, GOALS_EARLY_P = ["o_b", "u_b"], ["o_p", "u_p"]
GOALS_CLOSE_B, GOALS_CLOSE_P = ["oc_b", "uc_b"], ["oc_p", "uc_p"]


def _devig(prices: np.ndarray) -> np.ndarray:
    """Row-wise de-margined chances (NaN rows stay NaN)."""
    out = np.full(prices.shape, np.nan)
    for i, row in enumerate(prices):
        if not np.isnan(row).any() and (row > 1).all():
            out[i] = devig_power(list(row))
    return out


def wins_1x2(m: pd.DataFrame) -> np.ndarray:
    o = outcome_of(m)
    return np.column_stack([o == 0, o == 1, o == 2])


def wins_goals(m: pd.DataFrame) -> np.ndarray:
    total = (m["hg"] + m["ag"]).to_numpy()
    return np.column_stack([total > 2.5, total < 2.5])


def ah_profit(margin: np.ndarray, line: np.ndarray, odds: np.ndarray) -> np.ndarray:
    """Profit per unit on a handicap bet: `margin` = the side's goals minus
    the other's, `line` = the side's handicap. Quarter lines settle half on
    each neighbouring line; a push returns the stake."""
    quarter = np.abs(np.round(line * 4)) % 2 == 1
    halves = [np.where(quarter, line - 0.25, line), np.where(quarter, line + 0.25, line)]
    out = np.zeros(len(margin))
    for half in halves:
        r = margin + half
        out += np.where(r > 0, odds - 1, np.where(r == 0, 0.0, -1.0)) / 2
    return out


def _frame(m, rows, odds, fair, profit, src) -> pd.DataFrame:
    out = m.iloc[rows][["league", "season", "date", "home", "away", "hg", "ag"]].reset_index(drop=True)
    out["odds"], out["fair_close"] = odds, fair
    out["value_close"] = fair * odds - 1
    out["profit"] = profit
    out["won"] = profit > 0
    out["soft_src"] = src if isinstance(src, str) else np.asarray(src)[rows]
    return out


def price_rule(m: pd.DataFrame, take: list[str], ref: list[str], close: list[str], wins: np.ndarray,
               edge: float = 0.03, cut: float = 1.0, src="B365") -> pd.DataFrame:
    """The outcome whose `take` price (× cut) beats the de-margined `ref`
    price by `edge` or more (the largest such), valued at the close."""
    t = m[take].to_numpy(dtype=float) * cut
    gap = _devig(m[ref].to_numpy(dtype=float)) * t - 1
    fair_c = _devig(m[close].to_numpy(dtype=float))
    ok = ~np.isnan(gap).any(axis=1) & ~np.isnan(fair_c).any(axis=1)
    best = np.argmax(np.where(np.isnan(gap), -np.inf, gap), axis=1)
    rows = np.flatnonzero(ok & (gap[np.arange(len(m)), best] >= edge))
    outs = best[rows]
    odds = t[rows, outs]
    profit = np.where(wins[rows, outs], odds - 1, -1.0)
    return _frame(m, rows, odds, fair_c[rows, outs], profit, src)


def fixed_rule(m: pd.DataFrame, outs: np.ndarray, take: list[str], close: list[str], wins: np.ndarray,
               cut: float = 1.0, src="B365") -> pd.DataFrame:
    """A rule's chosen outcome (−1 for none) at the `take` price, valued at the close."""
    t = m[take].to_numpy(dtype=float) * cut
    fair_c = _devig(m[close].to_numpy(dtype=float))
    idx = np.clip(outs, 0, None)
    have = ~np.isnan(fair_c).any(axis=1) & ~np.isnan(t[np.arange(len(m)), idx])
    rows = np.flatnonzero((outs != NONE) & have)
    o = outs[rows]
    odds = t[rows, o]
    profit = np.where(wins[rows, o], odds - 1, -1.0)
    return _frame(m, rows, odds, fair_c[rows, o], profit, src)


def ah_rule(m: pd.DataFrame, favourite: bool, cut: float = 1.0, min_line: float = 1.0) -> pd.DataFrame:
    """Back the favourite (or the underdog) on the closing handicap line when
    it is `min_line` goals or more, at Bet365's closing handicap price."""
    line = m["ahc"].to_numpy(dtype=float)
    home_fav = line < 0
    side_home = home_fav if favourite else ~home_fav
    take = np.column_stack([m["ahc_b_h"], m["ahc_b_a"]]).astype(float) * cut
    fair_c = _devig(np.column_stack([m["ahc_p_h"], m["ahc_p_a"]]).astype(float))
    ok = (np.abs(line) >= min_line) & ~np.isnan(take).any(axis=1) & ~np.isnan(fair_c).any(axis=1)
    rows = np.flatnonzero(ok)
    k = np.where(side_home[rows], 0, 1)
    odds = take[rows, k]
    d = (m["hg"] - m["ag"]).to_numpy()[rows]
    margin = np.where(k == 0, d, -d)
    side_line = np.where(k == 0, line[rows], -line[rows])
    return _frame(m, rows, odds, fair_c[rows, k], ah_profit(margin, side_line, odds), "B365")


def dead_flags(m: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Per match, whether the home / away team has nothing to play for:
    6 or fewer league matches left this season, more than 3 points per
    remaining match clear of the bottom 3, and as far behind 6th place.
    Standings use only earlier dates. A proxy: leagues' real places differ."""
    key = list(zip(m["league"], m["season"]))
    total: dict = {}
    for k, h, a in zip(key, m["home"], m["away"]):
        total[(k, h)] = total.get((k, h), 0) + 1
        total[(k, a)] = total.get((k, a), 0) + 1
    teams: dict = {}
    for (k, t) in total:
        teams.setdefault(k, []).append(t)
    pts: dict = {}
    played: dict = {}
    dead_h, dead_a = np.zeros(len(m), bool), np.zeros(len(m), bool)
    date = m["date"].to_numpy()
    hg, ag = m["hg"].to_numpy(), m["ag"].to_numpy()
    home, away = m["home"].to_numpy(), m["away"].to_numpy()
    pending, current = [], None
    for i in range(len(m)):
        if date[i] != current:
            for k, t, p in pending:
                pts[(k, t)] = pts.get((k, t), 0) + p
                played[(k, t)] = played.get((k, t), 0) + 1
            pending, current = [], date[i]
        k = key[i]
        table = sorted((pts.get((k, t), 0) for t in teams[k]), reverse=True)
        n = len(table)
        for side, t, out in (("h", home[i], dead_h), ("a", away[i], dead_a)):
            left = total[(k, t)] - played.get((k, t), 0)
            if n < 8 or left > 6:
                continue
            mine = pts.get((k, t), 0)
            reach = 3 * left
            if mine - table[n - 3] > reach and table[5] - mine > reach:
                out[i] = True
        ph = 3 if hg[i] > ag[i] else 1 if hg[i] == ag[i] else 0
        pa = 3 if ag[i] > hg[i] else 1 if hg[i] == ag[i] else 0
        pending += [(k, home[i], ph), (k, away[i], pa)]
    return dead_h, dead_a


def move_diagnostic(m: pd.DataFrame, step: float = 0.03) -> dict:
    """When Pinnacle's fair chance for an outcome rose by `step` or more
    from early to close: how much of the move Bet365 followed, and what
    Bet365's early price on that side was worth against the close."""
    b365 = (m["soft_src"] == "B365").to_numpy()
    pe, pc = _devig(m[X12("p")].to_numpy(dtype=float)), _devig(m[X12_CLOSE].to_numpy(dtype=float))
    be, bc = _devig(m[X12("b")].to_numpy(dtype=float)), _devig(m[X12_SOFT].to_numpy(dtype=float))
    move = pc - pe
    ok = (move >= step) & b365[:, None] & ~np.isnan(be) & ~np.isnan(bc)
    if not ok.any():
        return {"n": 0}
    followed = (bc - be)[ok] / move[ok]
    early_odds = m[X12("b")].to_numpy(dtype=float)[ok]
    return {"n": int(ok.sum()), "followed": float(np.median(followed)),
            "value_close": float((pc[ok] * early_odds - 1).mean())}


def rule_picks(m: pd.DataFrame, outs: np.ndarray, cut: float = 1.0) -> pd.DataFrame:
    """The rule's picks (outs: outcome per row, −1 for none) where soft and
    Pinnacle prices are both present, valued against the close."""
    have = m[["sh", "sd", "sa", "ph", "pd_", "pa"]].notna().all(axis=1).to_numpy()
    rows = np.flatnonzero((outs != NONE) & have)
    frame = m.reset_index(drop=True)
    return value_picks(frame, rows, outs[rows].astype(int), cut)


_ORDER = {"pass": 0, "fail": 1, "too few picks": 2}
_COLS = [("rule", "Rule", "{}"), ("league", "League", "{}"), ("status", "Verdict", "{}"), ("n", "Picks", "{:.0f}"),
         ("mean_value", "vs close", "{:+.1%}"), ("lower_bound", "low (95%)", "{:+.1%}"),
         ("profit", "Profit (u)", "{:+.1f}"), ("roi", "ROI", "{:+.1%}"),
         ("mean_value_cut", "vs close −2%", "{:+.1%}"), ("roi_cut", "ROI −2%", "{:+.1%}"),
         ("avg_odds", "Avg odds", "{:.2f}"), ("hit_rate", "Hit", "{:.0%}"), ("soft_basis", "Soft price", "{}")]


def _cell(v, fmt):
    return "" if v is None or (isinstance(v, float) and np.isnan(v)) else fmt.format(v)


def _table(r: pd.DataFrame) -> list[str]:
    cols = [c for c in _COLS if c[0] in r.columns]
    lines = ["| " + " | ".join(c[1] for c in cols) + " |", "|" + "---|" * len(cols)]
    for _, row in r.iterrows():
        lines.append("| " + " | ".join(_cell(row[c[0]], c[2]) for c in cols) + " |")
    return lines


def report(results: pd.DataFrame) -> str:
    r = results.assign(_o=results["status"].map(_ORDER)).sort_values(["_o", "rule", "league"])
    n, passes = len(r), int((r["status"] == "pass").sum())
    pooled, per = r[r["league"] == "all"], r[r["league"] != "all"]
    return "\n".join(
        ["# Match-picking rules against Pinnacle's closing prices", "",
         f"{n} rule × league tests (pooled included); {passes} passed. "
         f"At a 5% false-pass rate about {round(0.05 * n)} would pass by chance.", "",
         "Pass: at least 200 picks; value against Pinnacle's closing fair price above 0 with its 95% bootstrap "
         "lower bound above 0; profit above 0; and all of it again with the soft price cut 2%.", "",
         "## Each rule over all leagues (pooled)", "", *_table(pooled), "",
         "## By league", "", *_table(per)]) + "\n"


def strategies(mt: pd.DataFrame, ft: pd.DataFrame) -> dict:
    """Name -> function(cut) giving that rule's picks on the test seasons."""
    w1, wg = wins_1x2(mt), wins_goals(mt)
    dh, da = ft["dead_home"].to_numpy(), ft["dead_away"].to_numpy()
    low = ft["league_prev_goals"].to_numpy() < 2.5
    out = {name: (lambda cut, r=rule: rule_picks(mt, np.asarray(r(mt, ft)), cut)) for name, rule in RULES.items()}
    out.update({
        "board_early": lambda cut: price_rule(mt, X12("b"), X12("p"), X12_CLOSE, w1, cut=cut),
        "board_early_goals": lambda cut: price_rule(mt, GOALS_EARLY_B, GOALS_EARLY_P, GOALS_CLOSE_P, wg, cut=cut),
        "best_early": lambda cut: price_rule(mt, X12("mx"), X12("p"), X12_CLOSE, w1, cut=cut, src="best price"),
        "consensus_early": lambda cut: price_rule(mt, X12("b"), X12("av"), X12_CLOSE, w1, cut=cut),
        "board_close": lambda cut: price_rule(mt, X12_SOFT, X12_CLOSE, X12_CLOSE, w1, cut=cut, src=mt["soft_src"]),
        "under_25": lambda cut: fixed_rule(mt, np.ones(len(mt), int), GOALS_CLOSE_B, GOALS_CLOSE_P, wg, cut),
        "under_25_low": lambda cut: fixed_rule(mt, np.where(low, 1, NONE), GOALS_CLOSE_B, GOALS_CLOSE_P, wg, cut),
        "ah_fav": lambda cut: ah_rule(mt, True, cut),
        "ah_dog": lambda cut: ah_rule(mt, False, cut),
        "dead_rubber": lambda cut: rule_picks(mt, _either(dh, da, 2, 0), cut),
    })
    return out


def run(data_dir: Path, out_dir: Path, today: str | None = None) -> Path:
    m = load_matches(Path(data_dir))
    f = features(m)
    f["dead_home"], f["dead_away"] = dead_flags(m)
    tests = test_seasons(m)
    in_test = np.array([s in tests.get(lg, ()) for lg, s in zip(m["league"], m["season"])])
    mt, ft = m[in_test].reset_index(drop=True), f[in_test].reset_index(drop=True)
    results, all_picks = [], []
    for name, make in strategies(mt, ft).items():
        pk, pk_cut = make(1.0), make(CUT)
        pk["rule"] = name
        all_picks.append(pk)
        results.append({"rule": name, "league": "all", **verdict(pk, pk_cut)})
        for league in sorted(set(pk["league"])):
            results.append({"rule": name, "league": league,
                            **verdict(pk[pk["league"] == league], pk_cut[pk_cut["league"] == league])})
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    today = today or pd.Timestamp.today().strftime("%Y-%m-%d")
    path = out_dir / f"rules-test-{today}.md"
    table = pd.DataFrame(results)
    d = move_diagnostic(mt)
    text = report(table)
    if d.get("n"):
        text += (f"\n## When Pinnacle moves\n\n{d['n']} outcomes whose Pinnacle fair chance rose 3+ points from early "
                 f"to close. Bet365 followed a median {d['followed']:.0%} of the move. Bet365's early price on that "
                 f"side was worth {d['value_close']:+.1%} against the close: an upper bound, since it assumes the "
                 f"move was known.\n")
    path.write_text(text)
    table.to_csv(out_dir / f"rules-test-{today}-results.csv", index=False)
    pd.concat(all_picks, ignore_index=True).to_csv(out_dir / f"rules-test-{today}-picks.csv", index=False)
    return path
