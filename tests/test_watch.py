"""The watcher: reading Danske Spil's pages in a browser (watch.py).

Browser tests load pages saved from a headless trial run (tests/data) with
set_content: nothing is fetched. They are skipped without Playwright or Chrome.
"""

from pathlib import Path

import pytest

from ninety_five import tips_results

DATA = Path(__file__).parent / "data"
STATIC = Path(__file__).parent.parent / "ninety_five" / "static"


@pytest.fixture(scope="module")
def chrome_page():
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        pw = sync_api.sync_playwright().start()
    except Exception as exc:  # pragma: no cover - environment without a driver
        pytest.skip(f"Playwright can't start: {exc}")
    try:
        browser = pw.chromium.launch(channel="chrome", headless=True)
    except Exception as exc:  # pragma: no cover - no Chrome installed
        pw.stop()
        pytest.skip(f"Chrome can't start: {exc}")
    page = browser.new_page()
    yield page
    browser.close()
    pw.stop()


def test_results_reader_on_the_saved_page(chrome_page):
    chrome_page.set_content((DATA / "danskespil_tips_results.html").read_text())
    js = (STATIC / "tips_results_read.js").read_text()
    out = chrome_page.evaluate(f"async () => {{ {js}; return await n95ReadTipsResults(() => {{}}, 3); }}")
    assert [c["name"] for c in out] == ["NHL", "NBA + Argentina", "Aftenens bedste kampe"]
    best = out[2]
    assert best["game"] == "Tips 4" and best["pool"] == "14.965,00" and len(best["matches"]) == 4
    assert all(m["win"] >= 0 for m in best["matches"]) and all(len(m["crowd"]) == 3 for m in best["matches"])
    assert tips_results.normalise(best) is not None
