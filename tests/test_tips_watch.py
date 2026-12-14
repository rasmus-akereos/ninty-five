"""The watcher's app side: Danske Spil's coupon list, what to read next, and what readings mean."""

import json
from pathlib import Path

import pandas as pd
import pytest

from ninety_five import tips_watch

DATA = Path(__file__).parent / "data"
NOW = pd.Timestamp("2026-12-14 06:00", tz="UTC")  # Monday 07:00 in Copenhagen


def _list() -> list[dict]:
    return json.loads((DATA / "danskespil_tips_list.json").read_text())


def test_cards_from_the_saved_list():
    cards = [tips_watch.parse_card(c["href"], c["text"], NOW) for c in _list()]
    assert cards[0] == {"id": 1020794, "url": "https://danskespil.dk/tips/kupon/1020794/tf13/mandagstips", "game": "Tips 13",
                        "name": "Mandagstips", "pool": 150000.0, "sole_guarantee": True, "closed": False,
                        "closes": "2026-12-14T16:55:00+00:00"}
    nhl = next(c for c in cards if c["name"] == "NHL")
    assert nhl["closed"] and nhl["closes"] is None and nhl["pool"] == 7500.0 and not nhl["sole_guarantee"]
    assert next(c for c in cards if c["name"] == "NBA + Argentina")["game"] == "Tips 4"
    assert next(c for c in cards if c["name"] == "Julekalender")["closes"] == "2026-12-14T17:25:00+00:00"


@pytest.mark.parametrize("text, want", [
    ("I dag 17:55", "2026-12-14T16:55:00+00:00"),
    ("i dag 07:30", "2026-12-14T06:30:00+00:00"),
    ("I morgen 12:55", "2026-12-15T11:55:00+00:00"),
    ("tir. 18:25", "2026-12-15T17:25:00+00:00"),
    ("man 18:25", "2026-12-14T17:25:00+00:00"),
    ("ons 16. dec. 18:25", "2026-12-16T17:25:00+00:00"),
    ("2. jan 14:55", "2027-01-02T13:55:00+00:00"),
    ("Spilstop om 2t 28m, 09:25", "2026-12-14T08:25:00+00:00"),
    ("Spilstop om 2t 28m, 00:25", "2026-12-14T23:25:00+00:00"),
    ("Lukket", None), ("snart", None), ("", None), ("I dag 25:99", None)])
def test_closing_times(text, want):
    got = tips_watch.parse_closes(text, NOW)
    assert (got.isoformat() if got is not None else None) == want


def test_not_a_coupon_card():
    assert tips_watch.parse_card("/tips/alt-om-tips", "Alt om Tips\nTips 4", NOW) is None
    assert tips_watch.parse_card("/tips/kupon/1/tf04/x", "7.500 kr.\nLukket", NOW) is None
    assert tips_watch.parse_card(None, "Tips 4", NOW) is None


def test_card_with_an_unknown_time_is_kept():
    c = tips_watch.parse_card("https://danskespil.dk/tips/kupon/7/tf04/x", "7.500 kr.\nsnart\nX\nTips 4", NOW)
    assert c["id"] == 7 and c["closes"] is None and not c["closed"] and c["name"] == "X"
