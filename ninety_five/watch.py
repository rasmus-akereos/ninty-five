"""`ninety-five watch`: reads Danske Spil's Tips pages by itself and hands
them to the app (docs/superpowers/specs/2026-12-07-tips-watcher-design.md).

The watcher only reads: it holds no betting logic and never opens the
database. Each round it asks the app what to read (GET /api/watch/plan),
reads each page in the installed Chrome, headless, one page at a time, posts
what it read, and reports a heartbeat. tips_watch.py, in the app, decides
what the pages mean.

It reads public pages only, never logged in, through a real browser with its
ordinary identity. At the first sign of a block (HTTP 403/429, a bot check, a
login wall, a consent dialog that won't close) it reports it and the app
stops all reading until the user resumes it: nothing here works around it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger("ninety_five.watch")

APP_URL = "NINETY_FIVE_APP_URL"
PROFILE = "NINETY_FIVE_WATCH_PROFILE"
ROUND_SECONDS = 60          # how often the app is asked what to read
APP_DOWN_WAIT = 30          # the app not answering: wait this long, read nothing
PAGE_TIMEOUT = 60_000       # ms to load a page
ODDS_WAIT_MS = 10_000      # ms to wait for an Oddset page to draw its odds or links
ODDS_DRAWN = re.compile(r"Kampvinder[\s\S]*?\d+,\d{2}")  # the 1X2 market with a price under it
LIST_URL = "https://danskespil.dk/tips"
RESULTS_URL = "https://danskespil.dk/tips/resultater"
READER_JS = Path(__file__).resolve().parent / "static" / "tips_results_read.js"
_BOT_SIGNS = ("captcha", "er du et menneske", "are you a robot", "unusual traffic", "just a moment", "access denied")


class Blocked(Exception):
    """Danske Spil blocked or challenged the watcher."""

    def __init__(self, cause: str):
        super().__init__(cause)
        self.cause = cause


class Maintenance(Exception):
    """Danske Spil shows its maintenance notice: nothing can be read for now."""


_MAINTENANCE = "Oddset og Tips opdateres"
_BACK = re.compile(r"forventer at være tilbage(?: kl\. ?\d{1,2}[:.]\d{2})?")


def maintenance(text: str) -> str | None:
    """The maintenance notice on a loaded page, with when it says the site is
    back, or None."""
    if _MAINTENANCE.lower() not in (text or "").lower():
        return None
    back = _BACK.search(text)
    return _MAINTENANCE + (f": {back.group(0)}" if back else "")


def _no_notice(text: str) -> None:
    notice = maintenance(text)
    if notice:
        raise Maintenance(notice)


class AppDown(Exception):
    """The app didn't answer. `trouble` is a block still to hand in."""

    def __init__(self, message: str, trouble: dict | None = None):
        super().__init__(message)
        self.trouble = trouble


def blocked(status: int | None, url: str, text: str) -> str | None:
    """What a loaded page says about being blocked, or None. The header's
    "Log ind" button is on every page, so a login wall is told by the
    address only."""
    if status in (403, 429):
        return f"HTTP {status}"
    lower = (text or "").lower()
    if any(sign in lower for sign in _BOT_SIGNS):
        return "bot check"
    path = urllib.parse.urlparse(url or "").path.lower()
    if "log-ind" in path or "login" in path:
        return "login wall"
    return None


def switch_crowd_on(page) -> bool:
    """Turn on "Andre tippere %" under Kuponindstillinger (off again on every
    page load). Its checkbox is hidden behind a styled switch, so it is
    clicked from the page itself. False when the switch isn't there."""
    settings = page.get_by_text("Kuponindstillinger")
    if not settings.count():
        return False
    settings.first.click()
    page.wait_for_timeout(800)
    boxes = page.locator("label:has(span:text-is('Andre tippere %')) input[type=checkbox]")
    box = boxes.first
    if not boxes.count():
        page.keyboard.press("Escape")
        return False
    if not box.is_checked():
        box.evaluate("e => e.click()")
        page.wait_for_timeout(1000)
    on = box.is_checked()
    page.keyboard.press("Escape")
    page.wait_for_timeout(500)
    return on


class Reader:
    """Reads pages in the installed Chrome, headless, with a profile of its
    own (no Danske Spil login; it keeps only the cookie-consent choice). The
    browser starts at the first read and is restarted after a failure."""

    def __init__(self, profile: str | None = None):
        self.profile = Path(profile or os.environ.get(PROFILE) or Path.home() / ".local/share/ninety-five/chrome-profile")
        self._pw = self._ctx = None

    def _page(self):
        if self._ctx is None:
            from playwright.sync_api import sync_playwright  # only the watcher needs Playwright

            self.profile.mkdir(parents=True, exist_ok=True)
            self._pw = sync_playwright().start()
            self._ctx = self._pw.chromium.launch_persistent_context(
                str(self.profile), channel="chrome", headless=True, locale="da-DK", timezone_id="Europe/Copenhagen")
        return self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()

    def close(self) -> None:
        for closing in (self._ctx, self._pw):
            try:
                if closing is not None:
                    closing.close() if closing is self._ctx else closing.stop()
            except Exception as exc:
                log.debug("closing the browser: %s", exc)
        self._pw = self._ctx = None

    @staticmethod
    def _consent(page) -> bool:
        """Decline every optional cookie; False when the dialog stays."""
        accept = page.get_by_role("button", name="Accepter alle")
        if not accept.count() or not accept.first.is_visible():
            return True
        for name in ("Fravælg alle", "Tillad valgte"):
            b = page.get_by_role("button", name=name)
            if accept.count() and accept.first.is_visible() and b.count():
                b.first.click()
                page.wait_for_timeout(800)
        return not (accept.count() and accept.first.is_visible())

    def _goto(self, url: str):
        page = self._page()
        resp = page.goto(url, wait_until="networkidle", timeout=PAGE_TIMEOUT)
        body = page.query_selector("body")
        text = body.inner_text() if body else ""
        cause = blocked(resp.status if resp else None, page.url, text)
        if cause:
            raise Blocked(cause)
        _no_notice(text)  # the notice can cover the cookie dialog...
        if not self._consent(page):
            raise Blocked("the cookie dialog won't close")
        page.wait_for_timeout(1500)
        body = page.query_selector("body")
        _no_notice(body.inner_text() if body else "")  # ...or be drawn after it
        return page

    @staticmethod
    def _text(page) -> str:
        main = page.query_selector("main") or page.query_selector("body")
        return main.inner_text() if main else ""

    def read_list(self) -> dict:
        page = self._goto(LIST_URL)
        cards = page.eval_on_selector_all(
            "a[href*='/tips/kupon/']", "as => as.map(a => ({href: a.getAttribute('href'), text: a.innerText}))")
        return {"cards": cards}

    def read_coupon(self, url: str) -> dict:
        page = self._goto(url)
        on = switch_crowd_on(page)
        return {"text": self._text(page), "title": page.title(), "crowd_on": on}

    def read_results(self, limit: int | None = None) -> dict:
        """The newest `limit` coupons on the results page (all without one):
        each is a panel the page fetches when opened."""
        page = self._goto(RESULTS_URL)
        js = READER_JS.read_text()
        return {"coupons": page.evaluate(
            f"async (limit) => {{ {js}; return await n95ReadTipsResults(() => {{}}, limit); }}", limit or 0)}


    def read_links(self, url: str, selector: str) -> list[dict]:
        """The links on a page (Oddset's competitions list or a league page).
        They are drawn after the page has loaded: wait for them, up to
        ODDS_WAIT_MS; a page that has none still answers, with none."""
        page = self._goto(url)
        try:
            page.wait_for_selector(selector, state="attached", timeout=ODDS_WAIT_MS)
        except Exception:  # Playwright's TimeoutError: none drawn
            pass
        return page.eval_on_selector_all(selector, "as => as.map(a => ({href: a.getAttribute('href'), text: a.innerText}))")

    def read_match(self, url: str) -> dict:
        """An Oddset match page, as the bookmark import reads it. The odds are
        drawn after the page has loaded: wait for them, up to ODDS_WAIT_MS."""
        page = self._goto(url)
        text = self._text(page)
        for _ in range(ODDS_WAIT_MS // 500):
            if ODDS_DRAWN.search(text):
                break
            page.wait_for_timeout(500)
            text = self._text(page)
        return {"text": text, "title": page.title()}


class App:
    """The app, over HTTP on this machine."""

    def __init__(self, base: str | None = None):
        self.base = (base or os.environ.get(APP_URL) or "http://127.0.0.1:8000").rstrip("/")

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as exc:
            if exc.code >= 500:
                raise AppDown(f"{path}: HTTP {exc.code}") from exc
            log.warning("the app refused %s: HTTP %s", path, exc.code)
            return {"ok": False, "error": f"HTTP {exc.code}"}
        except (urllib.error.URLError, OSError) as exc:
            raise AppDown(f"{path}: {exc}") from exc

    def plan(self) -> dict:
        return self._call("GET", "/api/watch/plan")

    def post(self, path: str, body: dict) -> dict:
        return self._call("POST", path, body)


def _read(reader, item: dict) -> tuple[str, dict]:
    if item["kind"] == "list":
        return "/api/watch/list", reader.read_list()
    if item["kind"] == "coupon":
        r = reader.read_coupon(item["url"])
        if not r.get("crowd_on"):
            log.warning("'Andre tippere %%' could not be switched on for coupon %s", item["id"])
        return "/api/watch/coupon", {"id": item["id"], "text": r["text"], "title": r["title"]}
    if item["kind"] == "results":
        return "/api/watch/results", reader.read_results(item["limit"]) if item.get("limit") else reader.read_results()
    if item["kind"] == "competitions":
        return "/api/watch/oddset/competitions", {"links": reader.read_links(item["url"], "a[href*='/competition/']")}
    if item["kind"] == "league":
        links = reader.read_links(item["url"], "a[href*='/oddset/sports/event/']")
        return "/api/watch/oddset/league", {"competition": item["competition"], "links": links}
    if item["kind"] == "match":
        r = reader.read_match(item["url"])
        return "/api/watch/oddset/match", {"match_key": item["match_key"], "slot": item["slot"],
                                           "text": r["text"], "title": r["title"]}
    raise ValueError(f"unknown item {item['kind']}")


def _what(item: dict) -> dict:
    """Which page a failure was about, as the app's /api/watch/failed takes it."""
    keys = ("competition", "match_key", "slot")
    return {"kind": item["kind"], "id": item.get("id"), **{k: item[k] for k in keys if item.get(k) is not None}}


def run_round(app, reader, sleep=time.sleep) -> None:
    """One round: read what the app asks for, one page at a time, and hand
    each page in. A block ends the round and is handed in once."""
    plan = app.plan()
    for i, item in enumerate(plan.get("items") or []):
        if i:
            sleep(plan.get("pause_seconds") or 5)
        try:
            path, body = _read(reader, item)
        except Maintenance as m:  # not a block and not a failure: the app waits and asks again later
            log.warning("Danske Spil is under maintenance (%s): reading again in a while", m)
            app.post("/api/watch/maintenance", {"detail": str(m)})
            break
        except Blocked as b:
            trouble = {"cause": "blocked", "detail": b.cause}
            log.warning("Danske Spil blocked the watcher (%s): reading stops until resumed in the app", b.cause)
            try:
                app.post("/api/watch/trouble", trouble)
            except AppDown as exc:
                raise AppDown(str(exc), trouble=trouble) from exc
            return
        except Exception as exc:  # a page that didn't load: the app keeps its pace and counts it
            log.warning("could not read %s %s: %s", item["kind"], item.get("url"), exc)
            if hasattr(reader, "close"):
                reader.close()  # a fresh browser next time
            app.post("/api/watch/failed", {**_what(item), "error": f"{type(exc).__name__}: {exc}"})
            continue
        answer = app.post(path, body)
        if str(answer.get("error") or "").startswith("HTTP "):  # refused before the app could count it
            app.post("/api/watch/failed", {**_what(item), "error": answer["error"]})
    app.post("/api/watch/heartbeat", {})


def main(stop: threading.Event | None = None, app=None, reader=None, wait=None) -> None:
    """Rounds until stopped. The app not answering: wait and try again,
    reading nothing meanwhile; a block not yet handed in goes first."""
    stop = stop or threading.Event()
    app, reader = app or App(), reader or Reader()
    wait = wait or stop.wait
    pending: dict | None = None
    try:
        while not stop.is_set():
            try:
                if pending:
                    app.post("/api/watch/trouble", pending)
                    pending = None
                run_round(app, reader)
            except AppDown as exc:
                pending = exc.trouble or pending
                log.warning("the app isn't answering (%s): trying again in %s s", exc, APP_DOWN_WAIT)
                wait(APP_DOWN_WAIT)
                continue
            except Exception as exc:
                log.exception("watcher round failed: %s", exc)
                if hasattr(reader, "close"):
                    reader.close()
            wait(ROUND_SECONDS)
    finally:
        if hasattr(reader, "close"):
            reader.close()
