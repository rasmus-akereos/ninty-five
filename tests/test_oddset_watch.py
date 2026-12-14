import json
from pathlib import Path

from ninety_five import oddset_watch

DATA = Path(__file__).parent / "data"


def test_league_urls_from_competitions_list():
    urls = oddset_watch.league_urls(json.loads((DATA / "danskespil_oddset_competitions.json").read_text()))
    assert urls["England"] == ("https://danskespil.dk/oddset/sports/competition/14853/fodbold/england/"
                               "england-premier-league/matches")
    assert urls["Champions League"].endswith("/23705/fodbold/europa/uefa-champions-league/matches")
    assert set(urls) == {"England", "Spain", "Italy", "Germany", "Denmark 1", "Champions League", "Europa League"}


def test_event_links_premier_league():
    links = json.loads((DATA / "danskespil_oddset_premier_league.json").read_text())
    ev = oddset_watch.event_links(links, ("england-premier-league",))
    assert len(ev) == 21 and len({e["event_id"] for e in ev}) == 21
    assert ev[0] == {"event_id": "10552396", "league": "england-premier-league", "teams": "hull-tottenham",
                     "url": "https://danskespil.dk/oddset/sports/event/10552396/fodbold/england/"
                            "england-premier-league/hull-tottenham"}
    assert all("?" not in e["url"] for e in ev)
    assert oddset_watch.event_links(links, ("spanien-la-liga",)) == [] or all(
        e["league"] == "spanien-la-liga" for e in oddset_watch.event_links(links, ("spanien-la-liga",)))


def test_tie_tries_every_split():
    board = [{"key": "fd:1", "home": "Nottingham Forest", "away": "Everton", "kickoff": "2026-12-20T15:00:00+00:00"},
             {"key": "fd:2", "home": "Hull", "away": "Tottenham", "kickoff": "2026-12-20T17:30:00+00:00"}]
    assert oddset_watch.tie("nottingham-forest-everton", board)["key"] == "fd:1"
    assert oddset_watch.tie("hull-tottenham", board)["key"] == "fd:2"
    assert oddset_watch.tie("chelsea-aston-villa", board) is None
