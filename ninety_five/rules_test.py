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
    "rested": lambda m, f: _either((f["rest_home"].to_numpy() >= 6) & (f["rest_away"].to_numpy() <= 3),
                                   (f["rest_away"].to_numpy() >= 6) & (f["rest_home"].to_numpy() <= 3), 0, 2),
}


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


def run(data_dir: Path, out_dir: Path, today: str | None = None) -> Path:
    m = load_matches(Path(data_dir))
    f = features(m)
    tests = test_seasons(m)
    in_test = np.array([s in tests.get(lg, ()) for lg, s in zip(m["league"], m["season"])])
    mt, ft = m[in_test].reset_index(drop=True), f[in_test].reset_index(drop=True)
    results, all_picks = [], []
    for name, rule in RULES.items():
        outs = np.asarray(rule(mt, ft))
        pk, pk_cut = rule_picks(mt, outs), rule_picks(mt, outs, CUT)
        pk["rule"] = name
        all_picks.append(pk)
        results.append({"rule": name, "league": "all", **verdict(pk, pk_cut)})
        for league in sorted(mt["league"].unique()):
            mask = (mt["league"] == league).to_numpy()
            sub_outs = np.where(mask, outs, NONE)
            results.append({"rule": name, "league": league,
                            **verdict(rule_picks(mt, sub_outs), rule_picks(mt, sub_outs, CUT))})
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    today = today or pd.Timestamp.today().strftime("%Y-%m-%d")
    path = out_dir / f"rules-test-{today}.md"
    table = pd.DataFrame(results)
    path.write_text(report(table))
    table.to_csv(out_dir / f"rules-test-{today}-results.csv", index=False)
    pd.concat(all_picks, ignore_index=True).to_csv(out_dir / f"rules-test-{today}-picks.csv", index=False)
    return path
