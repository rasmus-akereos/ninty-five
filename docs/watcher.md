# The Tips watcher

`ninety-five watch` reads Danske Spil's Tips pages by itself and hands them to
the app, so open coupons, their odds and the other tippers' shares, and the
results land in the database without the bookmarks. The app stores them,
settles played coupons from the results, and raises alerts (Alerts box on the
Tips tab; on the phone once ntfy is set up, see [notifications.md](notifications.md)).
Design: `docs/superpowers/specs/2026-12-07-tips-watcher-design.md`.

It runs as its own service next to the app. Stopping it, or it crashing, never
touches the board.

## What it reads, and how often

One page at a time, 5 seconds apart, in the installed Chrome (headless, its
own profile, never logged in). The app decides what is due (`tips_watch.PACES`):

| Page | When |
|---|---|
| danskespil.dk/tips (the coupon list) | every 30 min, 07:00–23:30 Danish time |
| a coupon's page, with "Andre tippere %" switched on | every 60 min; every 15 min in its last 3 hours |
| danskespil.dk/tips/resultater (the newest 60 coupons) | at 07:30 and 16:00, and every 30 min from 2 to 8 hours after a played coupon closed, until it is settled |

It loads only those pages. The pages' own scripts fetch their data as they do
for any visitor: from `danskespil.dk/dli/scapi/…` (robots.txt disallows
`/*api*` for robots) and `content.sb.danskespil.dk/content-service/…` (no
robots.txt). The watcher never calls those itself. Checked in a headless trial
on 2026-12-14: every page answered normally, with no bot check.

## Alerts it leads to

- **New coupons**: coupons seen for the first time, in one alert per reading
  (none for the very first reading).
- **Worth playing**: an open coupon in its last 3 hours whose best coupon
  within the budget (20 kr) is worth at least 10% more than it costs, judged
  with stored Pinnacle prices or Danske Spil's odds without margin (no Odds
  API credits are spent).
- **Coupon paid**: as before, now from results read by the watcher.
- **Watcher trouble**: blocked, a kind of page that can't be read three times
  in a row, or no sign of life for 20 minutes during the day.

## When it stops

- **A block** (HTTP 403/429, a captcha or bot check, a login wall, a cookie
  dialog that won't close): all reading of Danske Spil stops at once and a
  trouble alert is sent. It doesn't retry by itself. Look at the site, then
  press **Resume** next to "Watcher" on the Tips tab.
- **Pages that don't load** (time-outs, connection resets: what a block
  often looks like) three times in a row: all reading stops, as for a block.
  A page that failed keeps its pace, so it is never retried every minute.
- **A kind of page that can't be read** three times in a row (Danske Spil
  changed the page): that kind is paused, the others go on. Resume after
  the reader is fixed.
- **Pause** on the Tips tab stops reading for as long as you like.
- **Danske Spil's maintenance notice** ("Oddset og Tips opdateres"): nothing
  is read for 30 minutes, then reading starts again by itself; the Watcher
  line says until when. It is not a block or a failure: nothing is counted,
  paused or alerted, and no Resume is needed.

## Oddset: big-league prices

The watcher also reads Danske Spil's regular odds (Oddset) for board matches
in the Premier League, La Liga, Serie A, Bundesliga, Ligue 1, the Superliga,
the Champions League and the Europa League (`oddset_watch.WANTED`). The
Conference League isn't read: The Odds API has no Pinnacle prices for it.

| Page | When |
|---|---|
| The football competitions list | once a day between 06:30 and 23:00, and again (at most every 6 h) when a wanted league has no known page |
| A wanted league's page | every 6 h between 06:30 and 23:00, while the board has a match of it in the next 3 days |
| A board match's page | three times: a morning read once that day's Pinnacle prices are in (from 07:00, at the latest 09:00), then about 3 h and about 1 h before kick-off (±20 min). Never after kick-off, at most 6 match pages a round |

Each match on a league page is tied to its board match by the teams in its
address. A match page whose title names other teams stores nothing. Every
price read is stored as if imported with the bookmark (marked as the
watcher's), so the board, the evaluation and Statistics → "Where Danske Spil
is soft" fill up by themselves; the match card says "Oddset read HH:MM".

**Value alerts.** After each match page, its prices are judged against the
Pinnacle prices the daily fetch already stored, with the board's own bet rule
(3% better than Pinnacle's fair price, sharp or implied basis only). A market
worth betting raises one Value alert, loud outside quiet hours, and another
only if it later becomes worth 3 points more. The text gives how old the
Pinnacle price is. **No Odds API credits are spent.** Statistics → "Value
alerts" counts how often Pinnacle's next price still agreed: the case for or
against paying for fresher prices.

**Switching it off.** "Read Oddset" in the Watcher box turns the Oddset
reading off without stopping Tips; Resume doesn't turn it back on. The Value
alerts have their own switch in the alert settings. Blocks and unreadable
pages are handled as for Tips; one odd match page doesn't stop the rest, three
different ones in a row do.

## Running it

```bash
.venv/bin/pip install -e '.[watch]'      # Playwright; it drives /usr/bin/google-chrome, no browser download
.venv/bin/ninety-five watch              # by hand, Ctrl-C to stop

cp deploy/ninety-five-watch.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now ninety-five-watch
journalctl --user -u ninety-five-watch -f
systemctl --user stop ninety-five-watch  # or disable, to keep it off
```

Settings: `NINETY_FIVE_APP_URL` (default `http://127.0.0.1:8000`) and
`NINETY_FIVE_WATCH_PROFILE` (default `~/.local/share/ninety-five/chrome-profile`).
