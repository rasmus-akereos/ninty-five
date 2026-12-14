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
