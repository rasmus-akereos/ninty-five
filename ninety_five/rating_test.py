"""Walk-forward test of the rating models against Pinnacle's closing prices
(docs/superpowers/specs/2026-12-15-rating-models-test-design.md).

Each league's test season is predicted with settings calibrated only on
the league's (or, for Elo constants, the chain's) earlier seasons."""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import model as dc_model
from . import rating_models as rm
from .rating_data import test_seasons

MODELS = ("elo", "form", "recent_goals", "board_goals")
KEEP = ["league", "season", "date", "home", "away", "hg", "ag",
        "ph", "pd_", "pa", "sh", "sd", "sa", "soft_src"]


class Context:
    """One data frame with the per-chain and per-league walks cached."""

    def __init__(self, m: pd.DataFrame):
        self.m = m
        self.outcome = rm.outcome_of(m)
        self._elo: dict = {}      # chain -> (row index, diffs per grid setting)
        self._form: dict = {}     # league -> form diffs
        self._goals: dict = {}    # league -> recent goal averages
        self._calib: dict = {}

    def rows(self, league: str) -> pd.Index:
        return self.m.index[self.m["league"] == league]

    def elo(self, chain: str):
        if chain not in self._elo:
            idx = self.m.index[self.m["chain"] == chain]
            sub = self.m.loc[idx]
            self._elo[chain] = (idx, np.vstack([rm.elo_diffs(sub, s) for s in rm.ELO_GRID]))
        return self._elo[chain]

    def form(self, league: str) -> pd.Series:
        if league not in self._form:
            idx = self.rows(league)
            self._form[league] = pd.Series(rm.form_diffs(self.m.loc[idx]), index=idx)
        return self._form[league]

    def goals(self, league: str) -> pd.DataFrame:
        if league not in self._goals:
            idx = self.rows(league)
            cols = rm.recent_goals(self.m.loc[idx])
            self._goals[league] = pd.DataFrame(dict(zip(("ah", "ch", "aa", "ca"), cols)), index=idx)
        return self._goals[league]


def _chain_of(ctx: Context, league: str) -> str:
    return ctx.m.loc[ctx.rows(league)[0], "chain"]


def calibrate(ctx: Context, league: str, season: str, model: str):
    """The frozen settings for a test season, from earlier seasons only."""
    key = (league, season, model)
    if key in ctx._calib:
        return ctx._calib[key]
    m = ctx.m
    cal = ctx.rows(league)
    cal = cal[m.loc[cal, "season"].to_numpy() < season]
    if model == "elo":
        chain = _chain_of(ctx, league)
        idx, diffs = ctx.elo(chain)
        early = (m.loc[idx, "season"].to_numpy() < season)
        out = ctx.outcome[idx][early]
        best, best_loss = 0, np.inf
        for g in range(len(rm.ELO_GRID)):
            x = diffs[g][early]
            loss = rm.log_loss(rm.ordered_logit_probs(x, rm.fit_ordered_logit(x, out)), out)
            if loss < best_loss:
                best, best_loss = g, loss
        pos = pd.Series(np.arange(len(idx)), index=idx)
        x = diffs[best][pos[cal].to_numpy()]
        result = (best, rm.ELO_GRID[best], rm.fit_ordered_logit(x, ctx.outcome[cal]))
    elif model == "form":
        result = rm.fit_buckets(ctx.form(league)[cal].to_numpy(), ctx.outcome[cal])
    elif model == "recent_goals":
        result = rm.fit_recent_goals(m.loc[cal])
    else:
        raise ValueError(f"no calibration for {model!r}")
    ctx._calib[key] = result
    return result


def _board_goals(ctx: Context, league: str, test: pd.Index) -> np.ndarray:
    """The board's Dixon-Coles, refitted each week (on the Monday) on the
    chain's matches before that Monday."""
    m = ctx.m
    chain = m.loc[ctx.rows(league), "chain"].iloc[0]
    data = m.loc[m["chain"] == chain, ["date", "home", "away", "hg", "ag", "league"]].rename(
        columns={"league": "competition"})
    data["neutral"] = False
    out = np.full((len(test), 3), np.nan)
    monday = (m.loc[test, "date"] - pd.to_timedelta(m.loc[test, "date"].dt.day_of_week, unit="D")).dt.normalize()
    for day in sorted(monday.unique()):
        train = data[data["date"] < day]
        if train.empty:
            continue
        fitted = dc_model.DixonColes(**dc_model.CLUB_PARAMS).fit(train, as_of=day)
        for pos in np.flatnonzero((monday == day).to_numpy()):
            r = m.loc[test[pos]]
            try:
                mk = dc_model.markets(fitted.score_matrix(r["home"], r["away"]))
            except KeyError:  # a team the fit has not seen
                continue
            out[pos] = (mk["1"], mk["X"], mk["2"])
    return out


def predict(m: pd.DataFrame, league: str, season: str, model: str, ctx: Context | None = None) -> pd.DataFrame:
    """The league's matches in a test season with the model's p1, px, p2
    (NaN where it has no prediction) and the odds columns."""
    ctx = ctx or Context(m)
    test = ctx.rows(league)
    test = test[ctx.m.loc[test, "season"].to_numpy() == season]
    if model == "elo":
        g, _, params = calibrate(ctx, league, season, model)
        idx, diffs = ctx.elo(_chain_of(ctx, league))
        pos = pd.Series(np.arange(len(idx)), index=idx)
        p = rm.ordered_logit_probs(diffs[g][pos[test].to_numpy()], params)
    elif model == "form":
        p = rm.bucket_probs(ctx.form(league)[test].to_numpy(), calibrate(ctx, league, season, model))
    elif model == "recent_goals":
        gl = ctx.goals(league).loc[test]
        p = rm.recent_goals_probs(gl["ah"], gl["ch"], gl["aa"], gl["ca"], calibrate(ctx, league, season, model))
    elif model == "board_goals":
        p = _board_goals(ctx, league, test)
    else:
        raise ValueError(f"unknown model {model!r}")
    out = ctx.m.loc[test, KEEP].copy()
    out["p1"], out["px"], out["p2"] = p[:, 0], p[:, 1], p[:, 2]
    return out


def predict_all(m: pd.DataFrame, models=MODELS) -> pd.DataFrame:
    ctx = Context(m)
    frames = []
    for league, seasons in test_seasons(m).items():
        for season in seasons:
            for model in models:
                f = predict(m, league, season, model, ctx)
                f["model"] = model
                frames.append(f)
    return pd.concat(frames, ignore_index=True)
