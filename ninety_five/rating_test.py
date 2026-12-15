"""Walk-forward test of the rating models against Pinnacle's closing prices
(docs/superpowers/specs/2026-12-15-rating-models-test-design.md).

Each league's test season is predicted with settings calibrated only on
the league's (or, for Elo constants, the chain's) earlier seasons."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from . import model as dc_model
from . import rating_models as rm
from .rating_data import test_seasons
from .value import devig_power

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


# --------------------------------------------------------------- bet rule and measures

BAR, BAR_SHORT, SHORT_ODDS = 0.02, 0.03, 1.60
MIN_PICKS = 200
CUT = 0.98
BOOTSTRAP = 5_000


def pick(p: np.ndarray, soft: np.ndarray) -> int | None:
    """The outcome with the largest gap p − 1/odds, if it clears the note's
    bar (2 points, 3 below odds of 1.60); at most one per match."""
    p, soft = np.asarray(p, dtype=float), np.asarray(soft, dtype=float)
    if np.isnan(p).any() or np.isnan(soft).any():
        return None
    gap = p - 1 / soft
    ok = gap >= np.where(soft < SHORT_ODDS, BAR_SHORT, BAR) - 1e-12
    if not ok.any():
        return None
    return int(np.argmax(np.where(ok, gap, -np.inf)))


def against_close(fair: float, odds: float) -> float:
    """What a bet at `odds` was worth by Pinnacle's closing fair chance."""
    return fair * odds - 1


def _fair(pin: np.ndarray) -> np.ndarray:
    out = np.full(pin.shape, np.nan)
    for i, row in enumerate(pin):
        if not np.isnan(row).any():
            out[i] = devig_power(list(row))
    return out


def picks(pred: pd.DataFrame, cut: float = 1.0) -> pd.DataFrame:
    """One row per pick at the soft prices × cut, valued against Pinnacle's
    closing fair price. Only matches with the model's chances, soft and
    Pinnacle prices all present count."""
    p = pred[["p1", "px", "p2"]].to_numpy(dtype=float)
    soft = pred[["sh", "sd", "sa"]].to_numpy(dtype=float) * cut
    pin = pred[["ph", "pd_", "pa"]].to_numpy(dtype=float)
    usable = ~(np.isnan(p).any(axis=1) | np.isnan(soft).any(axis=1) | np.isnan(pin).any(axis=1))
    chosen = [(i, o) for i in np.flatnonzero(usable) if (o := pick(p[i], soft[i])) is not None]
    return value_picks(pred, np.array([i for i, _ in chosen], dtype=int),
                       np.array([o for _, o in chosen], dtype=int), cut)


def value_picks(pred: pd.DataFrame, rows: np.ndarray, outs: np.ndarray, cut: float = 1.0) -> pd.DataFrame:
    """The picks at positions `rows` (outcome `outs`: 0 home, 1 draw, 2 away)
    at the soft price × cut, valued against Pinnacle's closing fair price."""
    if len(rows) == 0:
        return pd.DataFrame(columns=[*pred.columns, "outcome", "odds", "fair_close", "value_close", "won", "profit"])
    soft = pred[["sh", "sd", "sa"]].to_numpy(dtype=float) * cut
    pin = pred[["ph", "pd_", "pa"]].to_numpy(dtype=float)
    fair = _fair(pin[rows])[np.arange(len(rows)), outs]
    odds = soft[rows, outs]
    result = rm.outcome_of(pred.iloc[rows])
    out = pred.iloc[rows].copy()
    out["outcome"], out["odds"], out["fair_close"] = outs, odds, fair
    out["value_close"] = against_close(fair, odds)
    out["won"] = result == outs
    out["profit"] = np.where(out["won"], odds - 1, -1.0)
    return out.reset_index(drop=True)


def _lower_bound(values: np.ndarray, seed: int) -> float:
    """95% one-sided bootstrap lower bound of the mean."""
    if len(values) == 0:
        return float("nan")
    rng = np.random.default_rng(seed)
    means = np.concatenate([values[rng.integers(0, len(values), (500, len(values)))].mean(axis=1)
                            for _ in range(BOOTSTRAP // 500)])
    return float(np.quantile(means, 0.05))


def _basis(src: pd.Series) -> str:
    """The soft price most picks were taken at, with its share when not all."""
    shares = src.dropna().value_counts(normalize=True)
    if shares.empty:
        return ""
    name = {"B365": "Bet365", "Avg": "market average"}.get(shares.index[0], str(shares.index[0]))
    return name if shares.iloc[0] == 1 else f"{name} ({shares.iloc[0]:.0%})"


def verdict(pk: pd.DataFrame, pk_cut: pd.DataFrame, seed: int = 0) -> dict:
    v = {"n": len(pk), "n_cut": len(pk_cut), "soft_basis": _basis(pk["soft_src"]) if len(pk) else ""}
    for suffix, f in (("", pk), ("_cut", pk_cut)):
        values = f["value_close"].to_numpy(dtype=float)
        v["mean_value" + suffix] = float(values.mean()) if len(values) else float("nan")
        v["lower_bound" + suffix] = _lower_bound(values, seed)
        v["profit" + suffix] = float(f["profit"].sum())
        v["roi" + suffix] = v["profit" + suffix] / len(f) if len(f) else float("nan")
    v["avg_odds"] = float(pk["odds"].mean()) if len(pk) else float("nan")
    v["hit_rate"] = float(pk["won"].mean()) if len(pk) else float("nan")
    holds = all(v["mean_value" + s] > 0 and v["lower_bound" + s] > 0 and v["profit" + s] > 0 for s in ("", "_cut"))
    v["status"] = "too few picks" if len(pk) < MIN_PICKS else "pass" if holds else "fail"
    return v


def accuracy(pred: pd.DataFrame) -> dict:
    """1X2 log loss of the model and of Pinnacle's closing fair prices, on
    the matches where both exist."""
    p = pred[["p1", "px", "p2"]].to_numpy(dtype=float)
    pin = pred[["ph", "pd_", "pa"]].to_numpy(dtype=float)
    ok = ~(np.isnan(p).any(axis=1) | np.isnan(pin).any(axis=1))
    if not ok.any():
        return {"n_scored": 0, "ll_model": float("nan"), "ll_pinnacle": float("nan")}
    outcome = rm.outcome_of(pred[ok])
    return {"n_scored": int(ok.sum()), "ll_model": rm.log_loss(p[ok], outcome),
            "ll_pinnacle": rm.log_loss(_fair(pin[ok]), outcome)}


# --------------------------------------------------------------- report

_ORDER = {"pass": 0, "fail": 1, "too few picks": 2}
_COLS = [("league", "League", "{}"), ("model", "Model", "{}"), ("status", "Verdict", "{}"),
         ("n", "Picks", "{:.0f}"), ("mean_value", "vs close", "{:+.1%}"), ("lower_bound", "low (95%)", "{:+.1%}"),
         ("profit", "Profit (u)", "{:+.1f}"), ("roi", "ROI", "{:+.1%}"),
         ("mean_value_cut", "vs close −2%", "{:+.1%}"), ("profit_cut", "Profit −2%", "{:+.1f}"),
         ("avg_odds", "Avg odds", "{:.2f}"), ("hit_rate", "Hit", "{:.0%}"),
         ("ll_model", "LL model", "{:.4f}"), ("ll_pinnacle", "LL Pinnacle", "{:.4f}"),
         ("soft_basis", "Soft price", "{}"), ("seasons", "Test seasons", "{}")]


def _cell(value, fmt) -> str:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return ""
    return fmt.format(value)


def report(results: pd.DataFrame) -> str:
    r = results.assign(_o=results["status"].map(_ORDER)).sort_values(["_o", "league", "model"])
    cols = [c for c in _COLS if c[0] in r.columns]
    n = len(r)
    passes = int((r["status"] == "pass").sum())
    lines = ["# Rating models against Pinnacle's closing prices", "",
             f"{n} league × model tests; {passes} passed. "
             f"At a 5% false-pass rate about {round(0.05 * n)} would pass by chance.", "",
             "Pass: at least 200 picks; value against Pinnacle's closing fair price above 0 with its 95% "
             "bootstrap lower bound above 0; profit above 0; and all of it again with the soft price cut 2%. "
             "A pass on market-average prices is a weaker stand-in for Danske Spil than one on Bet365.", "",
             "| " + " | ".join(c[1] for c in cols) + " |",
             "|" + "---|" * len(cols)]
    for _, row in r.iterrows():
        lines.append("| " + " | ".join(_cell(row[c[0]], c[2]) for c in cols) + " |")
    return "\n".join(lines) + "\n"


def run(data_dir: Path, out_dir: Path, today: str | None = None) -> Path:
    """The whole test: predictions, picks, verdicts; writes the report and
    every pick to `out_dir` and returns the report's path."""
    from .rating_data import load_matches
    m = load_matches(Path(data_dir))
    pred = predict_all(m)
    results, all_picks = [], []
    for (league, model), g in pred.groupby(["league", "model"], sort=True):
        pk, pk_cut = picks(g), picks(g, cut=CUT)
        all_picks.append(pk)
        results.append({"league": league, "model": model, **verdict(pk, pk_cut), **accuracy(g),
                        "seasons": ", ".join(sorted(g["season"].unique()))})
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    today = today or pd.Timestamp.today().strftime("%Y-%m-%d")
    path = out_dir / f"rating-test-{today}.md"
    table = pd.DataFrame(results)
    path.write_text(report(table))
    table.to_csv(out_dir / f"rating-test-{today}-results.csv", index=False)
    pd.concat(all_picks, ignore_index=True).to_csv(out_dir / f"rating-test-{today}-picks.csv", index=False)
    return path
