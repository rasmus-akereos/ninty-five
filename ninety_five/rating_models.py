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
