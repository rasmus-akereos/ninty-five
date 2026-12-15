"""Team-strength models for the rating-model test: Elo, the inbox note's
form score, and recent goals (docs/superpowers/specs/2026-12-15-rating-models-test-design.md).

Every function walks a frame from rating_data.load_matches in date order
and returns, per row, a value computed only from matches on earlier dates."""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.stats import poisson

# A tier's teams start this far below the tier above when the tier first
# appears in the files (leagues never meet across tiers, so only promoted
# and relegated teams carry a rating from one tier to another).
TIER_GAP = 150.0
BASE = 1500.0


@dataclass(frozen=True)
class EloSettings:
    k: float = 20.0
    home: float = 60.0
    regress: float = 1 / 3
    newcomer: float = -50.0


ELO_GRID = [EloSettings(k, h, r, n) for k, h, r, n in itertools.product(
    (10.0, 20.0, 30.0, 40.0), (30.0, 60.0, 90.0), (0.0, 1 / 3, 2 / 3), (0.0, -50.0, -100.0))]


def outcome_of(m: pd.DataFrame) -> np.ndarray:
    hg, ag = m["hg"].to_numpy(), m["ag"].to_numpy()
    return np.where(hg > ag, 0, np.where(hg == ag, 1, 2))


def log_loss(p: np.ndarray, outcome: np.ndarray) -> float:
    picked = p[np.arange(len(outcome)), outcome]
    return float(-np.log(np.clip(picked, 1e-12, None)).mean())


def elo_update(r_home: float, r_away: float, hg: int, ag: int, s: EloSettings) -> tuple[float, float]:
    diff = r_home + s.home - r_away
    exp = 1 / (1 + 10 ** (-diff / 400))
    score = 1.0 if hg > ag else 0.5 if hg == ag else 0.0
    delta = s.k * (math.log(abs(hg - ag) + 1) + 1) * (score - exp)
    return r_home + delta, r_away - delta


def elo_diffs(m: pd.DataFrame, s: EloSettings) -> np.ndarray:
    """Per row: home rating + home advantage − away rating, before the match.
    Ratings are kept per (chain, team); a date's results are applied only
    after every match on that date has been predicted."""
    chain = m["chain"].to_numpy()
    tier = m["tier"].to_numpy()
    season = m["season"].to_numpy()
    date = m["date"].to_numpy()
    home, away = m["home"].to_numpy(), m["away"].to_numpy()
    hg, ag = m["hg"].to_numpy(), m["ag"].to_numpy()

    rating: dict = {}        # (chain, team) -> rating
    team_tier: dict = {}     # (chain, team) -> (chain, tier) it last played in
    team_season: dict = {}   # (chain, team) -> season it last played
    tsum: dict = {}          # (chain, tier) -> sum of its teams' ratings
    tcount: dict = {}        # (chain, tier) -> number of teams
    first_season: dict = {}  # (chain, tier) -> first season seen
    season_mean: dict = {}   # (chain, tier, season) -> tier mean at the season's start

    def mean(ct):
        return tsum[ct] / tcount[ct] if tcount.get(ct) else None

    def set_rating(key, value):
        ct = team_tier[key]
        tsum[ct] += value - rating[key]
        rating[key] = value

    def prepare(key, ct, ssn):
        """The team's rating going into a match in tier `ct`, season `ssn`."""
        if key not in rating:
            base = BASE - TIER_GAP * ct[1]
            if first_season[ct] != ssn and tcount.get(ct):
                base = mean(ct) + s.newcomer
            rating[key] = base
            team_tier[key] = ct
            tsum[ct] = tsum.get(ct, 0.0) + base
            tcount[ct] = tcount.get(ct, 0) + 1
        elif team_season[key] != ssn:
            old = team_tier[key]
            target = season_mean.setdefault((*old, ssn), mean(old))
            set_rating(key, rating[key] + s.regress * (target - rating[key]))
        if team_tier[key] != ct:  # promoted or relegated
            old = team_tier[key]
            tsum[old] -= rating[key]
            tcount[old] -= 1
            team_tier[key] = ct
            tsum[ct] = tsum.get(ct, 0.0) + rating[key]
            tcount[ct] = tcount.get(ct, 0) + 1
        team_season[key] = ssn
        return rating[key]

    out = np.empty(len(m))
    pending: list = []
    current = None
    for i in range(len(m)):
        if date[i] != current:
            for hk, ak, h, a in pending:
                nh, na = elo_update(rating[hk], rating[ak], h, a, s)
                set_rating(hk, nh)
                set_rating(ak, na)
            pending = []
            current = date[i]
        ct = (chain[i], int(tier[i]))
        first_season.setdefault(ct, season[i])
        hk, ak = (chain[i], home[i]), (chain[i], away[i])
        out[i] = prepare(hk, ct, season[i]) + s.home - prepare(ak, ct, season[i])
        pending.append((hk, ak, int(hg[i]), int(ag[i])))
    return out


def _cum(params: np.ndarray, x: np.ndarray):
    b, c1, d = params
    c2 = c1 + math.exp(d)
    z = b * x / 100.0
    p_away = 1 / (1 + np.exp(-(c1 - z)))
    p_not_home = 1 / (1 + np.exp(-(c2 - z)))
    return p_away, p_not_home


def fit_ordered_logit(x: np.ndarray, outcome: np.ndarray) -> tuple[float, float, float]:
    """Slope and two cut-points (stored as cut1, log gap) for
    P(away) = σ(c1 − b·x/100), P(away or draw) = σ(c2 − b·x/100)."""
    x = np.asarray(x, dtype=float)

    def nll(params):
        return log_loss(ordered_logit_probs(x, params), outcome)

    res = minimize(nll, np.array([0.5, -0.5, 0.0]), method="Nelder-Mead",
                   options={"xatol": 1e-5, "fatol": 1e-8, "maxiter": 2000})
    return tuple(float(v) for v in res.x)


def ordered_logit_probs(x: np.ndarray, params) -> np.ndarray:
    p_away, p_not_home = _cum(np.asarray(params, dtype=float), np.asarray(x, dtype=float))
    p = np.column_stack([1 - p_not_home, p_not_home - p_away, p_away])
    p = np.clip(p, 1e-9, None)
    return p / p.sum(axis=1, keepdims=True)


def _by_date(m: pd.DataFrame):
    """Yield (row indexes) per date, in order."""
    date = m["date"].to_numpy()
    start = 0
    for i in range(1, len(m) + 1):
        if i == len(m) or date[i] != date[start]:
            yield range(start, i)
            start = i


OPP_WINDOW = 10  # matches behind an opponent's points per game in the form weight


def form_scores(m: pd.DataFrame, n: int = 5) -> tuple[np.ndarray, np.ndarray]:
    """Home and away form before each match (note §6): the mean, over the
    team's last `n` matches in the league, of points × the opponent's points
    per game then (its last OPP_WINDOW league matches) ÷ the league's mean.
    NaN for a team with fewer than `n` earlier league matches."""
    from collections import deque
    league = m["league"].to_numpy()
    home, away = m["home"].to_numpy(), m["away"].to_numpy()
    hg, ag = m["hg"].to_numpy(), m["ag"].to_numpy()
    form: dict = {}   # (league, team) -> deque of weighted points
    pts: dict = {}    # (league, team) -> deque of points, for ppg
    tot: dict = {}    # league -> [points, team-games]
    out_h, out_a = np.full(len(m), np.nan), np.full(len(m), np.nan)

    def score(key):
        d = form.get(key)
        return sum(d) / n if d is not None and len(d) == n else np.nan

    def weight(lg, opp):
        d = pts.get((lg, opp))
        t = tot.get(lg)
        if not d or not t or t[0] == 0:
            return 1.0
        return (sum(d) / len(d)) / (t[0] / t[1])

    for rows in _by_date(m):
        updates = []
        for i in rows:
            hk, ak = (league[i], home[i]), (league[i], away[i])
            out_h[i], out_a[i] = score(hk), score(ak)
            ph = 3 if hg[i] > ag[i] else 1 if hg[i] == ag[i] else 0
            pa = 3 if ag[i] > hg[i] else 1 if hg[i] == ag[i] else 0
            updates.append((hk, ph, weight(league[i], away[i])))
            updates.append((ak, pa, weight(league[i], home[i])))
        for key, p, w in updates:
            form.setdefault(key, deque(maxlen=n)).append(p * w)
            pts.setdefault(key, deque(maxlen=OPP_WINDOW)).append(p)
            t = tot.setdefault(key[0], [0, 0])
            t[0] += p
            t[1] += 1
    return out_h, out_a


def form_diffs(m: pd.DataFrame, n: int = 5) -> np.ndarray:
    h, a = form_scores(m, n)
    return h - a


def fit_buckets(x: np.ndarray, outcome: np.ndarray, n: int = 6) -> tuple[np.ndarray, np.ndarray]:
    """Equal-count buckets of x; per bucket the H/D/A frequencies (+1 each)."""
    keep = ~np.isnan(x)
    x, outcome = x[keep], outcome[keep]
    edges = np.quantile(x, np.linspace(0, 1, n + 1)[1:-1])
    idx = np.searchsorted(edges, x, side="right")
    counts = np.ones((n, 3))
    np.add.at(counts, (idx, outcome), 1)
    return edges, counts / counts.sum(axis=1, keepdims=True)


def bucket_probs(x: np.ndarray, fitted) -> np.ndarray:
    edges, probs = fitted
    x = np.asarray(x, dtype=float)
    out = probs[np.searchsorted(edges, np.nan_to_num(x), side="right")].copy()
    out[np.isnan(x)] = np.nan
    return out


def recent_goals(m: pd.DataFrame, n: int = 6):
    """Home scored, home conceded, away scored, away conceded per match over
    each team's last `n` league matches before the match (NaN if fewer)."""
    from collections import deque
    league = m["league"].to_numpy()
    home, away = m["home"].to_numpy(), m["away"].to_numpy()
    hg, ag = m["hg"].to_numpy(), m["ag"].to_numpy()
    hist: dict = {}
    out = np.full((4, len(m)), np.nan)

    def avg(key):
        d = hist.get(key)
        if d is None or len(d) < n:
            return np.nan, np.nan
        return sum(s for s, _ in d) / n, sum(c for _, c in d) / n

    for rows in _by_date(m):
        updates = []
        for i in rows:
            hk, ak = (league[i], home[i]), (league[i], away[i])
            out[0, i], out[1, i] = avg(hk)
            out[2, i], out[3, i] = avg(ak)
            updates += [(hk, hg[i], ag[i]), (ak, ag[i], hg[i])]
        for key, s, c in updates:
            hist.setdefault(key, deque(maxlen=n)).append((int(s), int(c)))
    return out[0], out[1], out[2], out[3]


def fit_recent_goals(m_cal: pd.DataFrame) -> tuple[float, float]:
    """League goals per team per match, and the home factor sqrt(hg / ag)."""
    mh, ma = float(m_cal["hg"].mean()), float(m_cal["ag"].mean())
    return (mh + ma) / 2, math.sqrt(mh / ma)


_GOALS = np.arange(11)


def recent_goals_probs(att_h, con_h, att_a, con_a, fitted) -> np.ndarray:
    avg, hf = fitted
    lh = np.asarray(att_h, dtype=float) * np.asarray(con_a, dtype=float) / avg * hf
    la = np.asarray(att_a, dtype=float) * np.asarray(con_h, dtype=float) / avg / hf
    ph = poisson.pmf(_GOALS[None, :], np.clip(lh, 1e-6, None)[:, None])
    pa = poisson.pmf(_GOALS[None, :], np.clip(la, 1e-6, None)[:, None])
    grid = ph[:, :, None] * pa[:, None, :]
    lower = np.tril(np.ones((11, 11)), -1).astype(bool)
    out = np.column_stack([grid[:, lower].sum(axis=1), np.trace(grid, axis1=1, axis2=2),
                           grid[:, lower.T].sum(axis=1)])
    out = out / out.sum(axis=1, keepdims=True)
    out[np.isnan(lh) | np.isnan(la)] = np.nan
    return out
