"""Season files with their closing odds, for the rating-model test
(docs/superpowers/specs/2026-12-15-rating-models-test-design.md).

Reads the cached football-data CSVs in data/ as they are; never downloads."""
from __future__ import annotations

import logging
import re
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

CHAINS: dict[str, list[str]] = {
    "ENG": ["E0", "E1", "E2", "E3"],
    "ESP": ["SP1", "SP2"],
    "ITA": ["I1", "I2"],
    "GER": ["D1", "D2"],
    "FRA": ["F1", "F2"],
}
_CHAIN_OF = {lg: ch for ch, lgs in CHAINS.items() for lg in lgs}

COLUMNS = ["league", "chain", "tier", "season", "date", "home", "away", "hg", "ag",
           "ph", "pd_", "pa", "sh", "sd", "sa", "soft_src"]

# More prices, for the match-rules test: early (a day or two before
# kick-off) 1X2 at Bet365, Pinnacle, the best of ~40 books and their
# average; over/under 2.5 early and closing; Asian handicap at the closing line.
EXTRA = {
    "b_h": "B365H", "b_d": "B365D", "b_a": "B365A",
    "p_h": "PSH", "p_d": "PSD", "p_a": "PSA",
    "mx_h": "MaxH", "mx_d": "MaxD", "mx_a": "MaxA",
    "av_h": "AvgH", "av_d": "AvgD", "av_a": "AvgA",
    "o_b": "B365>2.5", "u_b": "B365<2.5", "o_p": "P>2.5", "u_p": "P<2.5",
    "oc_b": "B365C>2.5", "uc_b": "B365C<2.5", "oc_p": "PC>2.5", "uc_p": "PC<2.5",
    "ahc": "AHCh", "ahc_b_h": "B365CAHH", "ahc_b_a": "B365CAHA", "ahc_p_h": "PCAHH", "ahc_p_a": "PCAHA",
}
COLUMNS = COLUMNS + list(EXTRA) + ["time"]

_MAIN = re.compile(r"^([A-Z]+\d)_(\d{2})(\d{2})\.csv$")
_SINGLE = re.compile(r"^([A-Z]{3})\.csv$")


def chain_of(league: str) -> str:
    return _CHAIN_OF.get(league, league)


def _tier(league: str) -> int:
    ch = _CHAIN_OF.get(league)
    return CHAINS[ch].index(league) if ch else 0


def _num(df: pd.DataFrame, col: str) -> pd.Series:
    if col not in df.columns:
        return pd.Series(np.nan, index=df.index)
    return pd.to_numeric(df[col], errors="coerce")


def _season_of(value) -> str:
    s = str(value).strip()
    m = re.fullmatch(r"(\d{4})/(\d{4})", s)
    return f"{m.group(1)}-{m.group(2)[2:]}" if m else s


def _read(path: Path) -> pd.DataFrame | None:
    main, single = _MAIN.match(path.name), _SINGLE.match(path.name)
    if not (main or single):
        return None
    try:
        df = pd.read_csv(path, encoding="latin-1", on_bad_lines="skip", low_memory=False)
    except Exception as e:  # unreadable file: say so and go on
        log.warning("skipping %s: %s", path.name, e)
        return None
    df.columns = [str(c).replace("﻿", "").replace("ï»¿", "").strip() for c in df.columns]
    if main:
        league = main.group(1)
        season = pd.Series(f"20{main.group(2)}-{main.group(3)}", index=df.index)
        home, away, hg, ag = "HomeTeam", "AwayTeam", "FTHG", "FTAG"
    else:
        league = single.group(1)
        season = df["Season"].map(_season_of) if "Season" in df.columns else None
        home, away, hg, ag = "Home", "Away", "HG", "AG"
    if season is None or not {home, away, hg, ag, "Date"} <= set(df.columns):
        log.warning("skipping %s: columns not found", path.name)
        return None
    out = pd.DataFrame({
        "league": league, "chain": chain_of(league), "tier": _tier(league), "season": season,
        "date": pd.to_datetime(df["Date"], dayfirst=True, format="mixed", errors="coerce"),
        "home": df[home], "away": df[away], "hg": _num(df, hg), "ag": _num(df, ag),
        "ph": _num(df, "PSCH"), "pd_": _num(df, "PSCD"), "pa": _num(df, "PSCA"),
    })
    b365 = pd.concat([_num(df, c) for c in ("B365CH", "B365CD", "B365CA")], axis=1)
    avg = pd.concat([_num(df, c) for c in ("AvgCH", "AvgCD", "AvgCA")], axis=1)
    has_b, has_a = b365.notna().all(axis=1), avg.notna().all(axis=1)
    soft = np.where(has_b.to_numpy()[:, None], b365.to_numpy(), avg.to_numpy())
    out["sh"], out["sd"], out["sa"] = soft[:, 0], soft[:, 1], soft[:, 2]
    out["soft_src"] = np.where(has_b, "B365", np.where(has_a, "Avg", None))
    for name, col in EXTRA.items():
        out[name] = _num(df, col)
    out["time"] = df["Time"].astype(str).str.strip() if "Time" in df.columns else None
    out = out.dropna(subset=["home", "away", "hg", "ag", "date"])
    out["hg"] = out["hg"].astype(int)
    out["ag"] = out["ag"].astype(int)
    out["home"] = out["home"].astype(str).str.strip()
    out["away"] = out["away"].astype(str).str.strip()
    return out


def load_matches(data_dir: Path) -> pd.DataFrame:
    """Every finished match of every season file in `data_dir`, sorted by
    date (file order within a date), with Pinnacle and soft closing odds."""
    frames = [f for p in sorted(Path(data_dir).glob("*.csv")) if (f := _read(p)) is not None]
    if not frames:
        return pd.DataFrame(columns=COLUMNS)
    m = pd.concat(frames, ignore_index=True)
    m["soft_src"] = m["soft_src"].astype(object).where(m["soft_src"].notna(), None)
    return m.sort_values("date", kind="stable").reset_index(drop=True)[COLUMNS]


def test_seasons(m: pd.DataFrame) -> dict[str, list[str]]:
    """League -> seasons with Pinnacle closing prices that follow at least
    one earlier season of that league in the files; two for single-file
    leagues, whose ratings start cold with nothing above them (spec: 2014 on)."""
    out: dict[str, list[str]] = {}
    for league, g in m.groupby("league", sort=True):
        seasons = sorted(g["season"].unique())
        priced = set(g.loc[g["ph"].notna(), "season"])
        earlier = 2 if _SINGLE.match(f"{league}.csv") else 1
        tests = [s for s in seasons[earlier:] if s in priced]
        if tests:
            out[league] = tests
    return out


test_seasons.__test__ = False  # not a pytest test despite its name
