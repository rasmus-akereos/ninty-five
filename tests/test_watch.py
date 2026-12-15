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


# ------------------------------------------------------------ block signs
from ninety_five import watch  # noqa: E402


@pytest.mark.parametrize("status, url, text, want", [
    (403, "https://danskespil.dk/tips", "", "HTTP 403"),
    (429, "https://danskespil.dk/tips", "", "HTTP 429"),
    (200, "https://danskespil.dk/tips", "Spil med omtanke\nLog ind\nMenu\nKampe", None),
    (200, "https://danskespil.dk/log-ind?return=/tips", "", "login wall"),
    (200, "https://danskespil.dk/tips", "Just a moment...", "bot check"),
    (200, "https://danskespil.dk/tips", "Bekræft at du er et menneske: CAPTCHA", "bot check"),
    (None, "https://danskespil.dk/tips", "Kampe", None)])
def test_block_signs(status, url, text, want):
    assert watch.blocked(status, url, text) == want


# ------------------------------------------------------------------ rounds
class FakeApp:
    def __init__(self, plan, fail_on=()):
        self._plan, self.posts, self.fail_on = plan, [], set(fail_on)

    def plan(self):
        return self._plan

    def post(self, path, body):
        if path in self.fail_on:
            raise watch.AppDown(f"{path}: connection refused")
        self.posts.append((path, body))
        return {"ok": True}


class FakeReader:
    def __init__(self, fail=None):
        self.read, self.fail = [], fail or {}

    def _go(self, kind, value):
        self.read.append(kind)
        if kind in self.fail:
            raise self.fail[kind]
        return value

    def read_list(self):
        return self._go("list", {"cards": [{"href": "/tips/kupon/1/x/y", "text": "Tips 4"}]})

    def read_coupon(self, url):
        return self._go("coupon", {"text": "Kampe", "title": "t", "crowd_on": True})

    def read_results(self):
        return self._go("results", {"coupons": []})


PLAN = {"paused": False, "pause_seconds": 5, "items": [
    {"kind": "list", "url": "https://danskespil.dk/tips"},
    {"kind": "coupon", "id": 7, "url": "https://danskespil.dk/tips/kupon/7/x/y"},
    {"kind": "results", "url": "https://danskespil.dk/tips/resultater"}]}


def test_a_round_reads_each_item_and_hands_it_in():
    app, reader, sleeps = FakeApp(PLAN), FakeReader(), []
    watch.run_round(app, reader, sleep=sleeps.append)
    assert [p for p, _ in app.posts] == ["/api/watch/list", "/api/watch/coupon", "/api/watch/results", "/api/watch/heartbeat"]
    assert app.posts[1][1] == {"id": 7, "text": "Kampe", "title": "t"}
    assert sleeps == [5, 5]


def test_a_block_is_reported_once_and_ends_the_round():
    app, reader = FakeApp(PLAN), FakeReader(fail={"coupon": watch.Blocked("bot check")})
    watch.run_round(app, reader, sleep=lambda s: None)
    assert [p for p, _ in app.posts] == ["/api/watch/list", "/api/watch/trouble"]
    assert app.posts[1][1] == {"cause": "blocked", "detail": "bot check"}
    assert reader.read == ["list", "coupon"]


def test_a_page_that_fails_to_load_doesnt_stop_the_round():
    app, reader = FakeApp(PLAN), FakeReader(fail={"coupon": TimeoutError("60 s")})
    watch.run_round(app, reader, sleep=lambda s: None)
    assert [p for p, _ in app.posts] == ["/api/watch/list", "/api/watch/failed", "/api/watch/results", "/api/watch/heartbeat"]


def test_a_paused_plan_reads_nothing_but_beats():
    app, reader = FakeApp({"paused": True, "pause_seconds": 5, "items": []}), FakeReader()
    watch.run_round(app, reader, sleep=lambda s: None)
    assert reader.read == [] and [p for p, _ in app.posts] == ["/api/watch/heartbeat"]


def test_a_block_the_app_cant_take_is_kept_for_later():
    app, reader = FakeApp(PLAN, fail_on={"/api/watch/trouble"}), FakeReader(fail={"list": watch.Blocked("HTTP 403")})
    with pytest.raises(watch.AppDown) as e:
        watch.run_round(app, reader, sleep=lambda s: None)
    assert e.value.trouble == {"cause": "blocked", "detail": "HTTP 403"} and reader.read == ["list"]


def test_main_hands_in_a_kept_block_before_reading_again(monkeypatch):
    import threading

    stop = threading.Event()
    rounds = []

    class App(FakeApp):
        calls = 0

        def post(self, path, body):
            App.calls += 1
            if path == "/api/watch/trouble" and App.calls == 1:
                raise watch.AppDown("down")
            return super().post(path, body)

    app = App({"paused": True, "pause_seconds": 5, "items": []})

    def run_round(a, r, sleep=None):
        rounds.append([p for p, _ in a.posts])
        if len(rounds) == 1:
            raise watch.AppDown("down", trouble={"cause": "blocked", "detail": "bot check"})
        stop.set()

    monkeypatch.setattr(watch, "run_round", run_round)
    watch.main(stop=stop, app=app, reader=FakeReader(), wait=lambda s: None)
    assert app.posts[0] == ("/api/watch/trouble", {"cause": "blocked", "detail": "bot check"})
    assert rounds[1] == ["/api/watch/trouble"]  # handed in before the next round read anything


# ---------------------------------------------------------- crowd switch
SETTINGS_PAGE = """<main><button id="s">Kuponindstillinger</button>
<div id="panel" hidden><label class="row"><span class="label">Andre tippere %</span>
<label class="sw"><input type="checkbox" style="display:none"><span class="knob"></span></label></label></div>
<script>document.getElementById('s').onclick = () => { document.getElementById('panel').hidden = false; };</script></main>"""


def test_the_crowd_switch_is_turned_on(chrome_page):
    chrome_page.set_content(SETTINGS_PAGE)
    assert watch.switch_crowd_on(chrome_page) is True
    assert chrome_page.locator("input[type=checkbox]").is_checked()
    assert watch.switch_crowd_on(chrome_page) is True  # already on: stays on


def test_no_switch_on_the_page(chrome_page):
    chrome_page.set_content("<main>Kampe</main>")
    assert watch.switch_crowd_on(chrome_page) is False


# ----------------------------------------------------------------- command
def test_the_watch_command_runs_the_watcher(monkeypatch):
    import sys

    from ninety_five import cli

    called = []
    monkeypatch.setattr(sys, "argv", ["ninety-five", "watch"])
    monkeypatch.setattr(watch, "main", lambda: called.append(True))
    monkeypatch.setattr(cli, "_playwright_installed", lambda: True)
    cli.main()
    assert called == [True]


def test_the_watch_command_says_how_to_install_playwright(monkeypatch, capsys):
    import sys

    from ninety_five import cli

    monkeypatch.setattr(sys, "argv", ["ninety-five", "watch"])
    monkeypatch.setattr(cli, "_playwright_installed", lambda: False)
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 1 and "pip install -e '.[watch]'" in capsys.readouterr().err


def test_a_page_that_fails_to_load_is_reported():
    app, reader = FakeApp(PLAN), FakeReader(fail={"coupon": TimeoutError("60 s")})
    watch.run_round(app, reader, sleep=lambda s: None)
    assert ("/api/watch/failed", {"kind": "coupon", "id": 7, "error": "TimeoutError: 60 s"}) in app.posts


def test_a_reading_the_app_refuses_is_reported():
    class Refusing(FakeApp):
        def post(self, path, body):
            super().post(path, body)
            return {"ok": False, "error": "HTTP 422"} if path == "/api/watch/results" else {"ok": True}

    app = Refusing(PLAN)
    watch.run_round(app, FakeReader(), sleep=lambda s: None)
    assert ("/api/watch/failed", {"kind": "results", "id": None, "error": "HTTP 422"}) in app.posts


def test_results_are_read_up_to_the_plans_limit():
    seen = []

    class R(FakeReader):
        def read_results(self, limit=None):
            seen.append(limit)
            return {"coupons": []}

    plan = {"paused": False, "pause_seconds": 5, "items": [{"kind": "results", "url": "u", "limit": 60}]}
    watch.run_round(FakeApp(plan), R(), sleep=lambda s: None)
    assert seen == [60]


# ------------------------------------------------------------------ Oddset
class OddsetReader(FakeReader):
    def read_links(self, url, selector):
        self.selectors = getattr(self, "selectors", []) + [selector]
        return self._go("links", [{"href": "/oddset/x", "text": ""}])

    def read_match(self, url):
        return self._go("match", {"text": "Kampvinder", "title": "Hull - Tottenham | x"})


ODDSET_PLAN = {"paused": False, "pause_seconds": 5, "items": [
    {"kind": "competitions", "url": "https://danskespil.dk/oddset/sport/12/fodbold/matches"},
    {"kind": "league", "competition": "England", "url": "https://danskespil.dk/oddset/sports/competition/14853/x/matches"},
    {"kind": "match", "match_key": "fd:2", "slot": "morning", "url": "https://danskespil.dk/oddset/sports/event/1/x"}]}


def test_round_reads_oddset_items_and_hands_them_in():
    app, reader, sleeps = FakeApp(ODDSET_PLAN), OddsetReader(), []
    watch.run_round(app, reader, sleep=sleeps.append)
    assert app.posts[:3] == [
        ("/api/watch/oddset/competitions", {"links": [{"href": "/oddset/x", "text": ""}]}),
        ("/api/watch/oddset/league", {"competition": "England", "links": [{"href": "/oddset/x", "text": ""}]}),
        ("/api/watch/oddset/match", {"match_key": "fd:2", "slot": "morning", "text": "Kampvinder",
                                     "title": "Hull - Tottenham | x"})]
    assert reader.selectors == ["a[href*='/competition/']", "a[href*='/oddset/sports/event/']"]
    assert sleeps == [5, 5]


def test_failed_oddset_loads_report_what_they_were():
    app, reader = FakeApp(ODDSET_PLAN), OddsetReader(fail={"match": TimeoutError("60 s"), "links": TimeoutError("x")})
    watch.run_round(app, reader, sleep=lambda s: None)
    failed = [b for p, b in app.posts if p == "/api/watch/failed"]
    assert [(b["kind"], b.get("competition"), b.get("match_key"), b.get("slot")) for b in failed] == [
        ("competitions", None, None, None), ("league", "England", None, None), ("match", None, "fd:2", "morning")]


def test_read_match_waits_for_the_odds_to_draw():
    class Page:
        def __init__(self): self.n = 0
        def title(self): return "Hull - Tottenham | x"
        def wait_for_timeout(self, ms): self.n += 1
    class R(watch.Reader):
        def __init__(self): self.page = Page()
        def _goto(self, url): return self.page
        def _text(self, page): return "Kampvinder\n1\n4,00" if page.n >= 2 else "Fodbold"
    r = R().read_match("u")
    assert r["text"].startswith("Kampvinder")


def test_read_links_waits_for_the_links_to_draw():
    class Page:
        def __init__(self): self.waited = None
        def wait_for_selector(self, selector, state, timeout):
            self.waited = (selector, state, timeout)
            raise TimeoutError("none drawn")  # a page with no such links still answers, with none
        def eval_on_selector_all(self, selector, js): return []
    class R(watch.Reader):
        def __init__(self): self.page = Page()
        def _goto(self, url): return self.page
    r = R()
    assert r.read_links("u", "a[href*='/oddset/sports/event/']") == []
    assert r.page.waited == ("a[href*='/oddset/sports/event/']", "attached", watch.ODDS_WAIT_MS)


# ------------------------------------------------------------------ maintenance
NOTICE = ("Oddset og Tips opdateres\nVi opdaterer vores systemer hos Oddset og Tips og forventer at være tilbage kl. 05:00.\n"
          "I mellemtiden henviser vi til Dantoto.dk")


def test_the_maintenance_notice_is_told():
    assert watch.maintenance("Kampe\n1\nx\n2\n" + NOTICE) == "Oddset og Tips opdateres: forventer at være tilbage kl. 05:00"
    assert watch.maintenance("Kampe\nManchester City\nBradford City FC") is None
    assert watch.blocked(200, "https://danskespil.dk/tips/kupon/1/x/y", NOTICE) is None  # not a block


def test_maintenance_ends_the_round_without_counting_a_failure():
    app, reader = FakeApp(PLAN), FakeReader(fail={"coupon": watch.Maintenance("Oddset og Tips opdateres")})
    watch.run_round(app, reader, sleep=lambda s: None)
    assert [p for p, _ in app.posts] == ["/api/watch/list", "/api/watch/maintenance", "/api/watch/heartbeat"]
    assert app.posts[1][1] == {"detail": "Oddset og Tips opdateres"}
    assert reader.read == ["list", "coupon"]
