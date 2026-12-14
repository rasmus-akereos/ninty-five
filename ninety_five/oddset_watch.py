"""The watcher's Oddset reading, app side: which big-league match pages to
read and when, tying them to board matches, and judging the prices read
against the stored Pinnacle prices (docs/superpowers/specs/2026-12-14-oddset-watcher-design.md).

The watcher process (watch.py) only reads the pages this module asks for;
the state lives with the Tips reading's (tips_watch.state), under its lock."""
from __future__ import annotations

import re

from . import import_odds

BASE = "https://danskespil.dk"
COMPETITIONS_URL = BASE + "/oddset/sport/12/fodbold/matches"

# Board competition -> the Oddset league slugs it goes by, and a shortcut page
# to try when the competitions list doesn't have it. The Conference League is
# left out: The Odds API has no Pinnacle prices for it.
WANTED: dict[str, dict] = {
    "England": {"slugs": ("england-premier-league",), "shortcut": None},
    "Spain": {"slugs": ("spanien-la-liga",), "shortcut": None},
    "Italy": {"slugs": ("italien-serie-a",), "shortcut": None},
    "Germany": {"slugs": ("tyskland-1-bundesliga",), "shortcut": None},
    "France": {"slugs": ("frankrig-ligue-1", "ligue-1"), "shortcut": "/oddset/ligue-1"},
    "Denmark 1": {"slugs": ("danmark-superligaen",), "shortcut": None},
    "Champions League": {"slugs": ("uefa-champions-league",), "shortcut": None},
    "Europa League": {"slugs": ("uefa-europa-league",), "shortcut": None},
}

_COMPETITION = re.compile(r"^(?:https://danskespil\.dk)?(/oddset/sports/competition/\d+/fodbold/[^/]+/([^/?#]+)/matches)")
_EVENT = re.compile(r"^(?:https://danskespil\.dk)?(/oddset/sports/event/(\d+)/fodbold/[^/]+/([^/?#]+)/([^/?#]+))/?(?:[?#].*)?$")


def league_urls(hrefs: list[str]) -> dict[str, str]:
    """Board competition -> its league page, from the competitions list's links."""
    by_slug = {}
    for h in hrefs:
        m = _COMPETITION.match(h or "")
        if m:
            by_slug.setdefault(m.group(2), BASE + m.group(1))
    out = {}
    for comp, w in WANTED.items():
        for slug in w["slugs"]:
            if slug in by_slug:
                out[comp] = by_slug[slug]
                break
    return out


def event_links(links: list[dict], slugs: tuple[str, ...]) -> list[dict]:
    """The match pages of one league on its league page, once each."""
    out, seen = [], set()
    for link in links:
        m = _EVENT.match(link.get("href") or "")
        if not m or m.group(3) not in slugs or "?" in (link.get("href") or "") or m.group(2) in seen:
            continue
        seen.add(m.group(2))
        out.append({"event_id": m.group(2), "url": BASE + m.group(1), "league": m.group(3), "teams": m.group(4)})
    return out


def tie(teams: str, board: list[dict]) -> dict | None:
    """The board match an Oddset address ("<home>-<away>") is for: every split
    of its words into home and away is tried; only one board match may fit."""
    words = [w for w in teams.split("-") if w]
    found = {}
    for i in range(1, len(words)):
        m = import_odds.find_match(" ".join(words[:i]), " ".join(words[i:]), board)
        if m:
            found[m["key"]] = m
    return next(iter(found.values())) if len(found) == 1 else None
