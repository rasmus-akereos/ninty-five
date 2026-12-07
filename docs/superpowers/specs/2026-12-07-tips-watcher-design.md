# Tips watcher: the app gathers Tips data by itself and tells the user when there is something to do

## Why

The Tips work depends on data the user fetches by hand today: a bookmark on
each coupon page, a bookmark on the results page, results typed into the
Hedge box, odds typed in for the matches left. Things then get missed:

- A played coupon that is still alive with one or two matches left can be
  hedged, but only if the user happens to look at the right moment.
- Coupons are only worth judging in the last hours before they close (the
  other tippers' shares mean little before that), which is rarely when the
  user is at the PC.
- Results were never imported, so played coupons stayed unsettled and
  "expected profit" showed nothing (reported 2026-12-01).

The user wants the app to gather the data itself and send a notification to
the phone and the laptop when there is something to do. The user still makes
and places every bet.

## Goals

1. **A watcher** reads, without the user doing anything:
   - the open Tips coupons on danskespil.dk/tips: matches, Danske Spil's
     odds, the other tippers' shares, the pool, when the coupon closes;
   - finished coupons on danskespil.dk/tips/resultater (what the results
     bookmark reads today);
   - Oddset's 1X2 odds for the football matches still to play on played
     coupons that are alive;
   - live scores and final results for the matches on played coupons.
2. **The app decides** from that data when there is something to do, and
   sends an alert:
   - **Hedge**: a played coupon is alive with one to three matches left and
     a hedge is worth looking at.
   - **Worth playing**: an open coupon, close to closing, whose best
     suggestion within the user's budget has a positive expected profit.
   - **New coupons**: coupons seen for the first time.
   - **Coupon decided**: a played coupon has every match right, and again
     when the results show what it paid. A lost coupon sends nothing.
   - **Watcher trouble**: the watcher is blocked, can no longer read a page,
     or has gone silent.
3. **Alerts reach the phone (Pixel) and the laptop (Windows)** through ntfy
   running on vonNeumann, inside the tailnet only.
4. **An alert hints at the suggestion**: what it is about and the kind of
   action, with a link that opens the app at the right coupon. The bets,
   stakes and odds stay in the app.
5. **Played coupons settle themselves** once the results page has them
   (the existing settlement on results import, now fed automatically).
6. **Placed hedges are logged**, each bet with its stake and the odds it was
   placed at. Later hedge suggestions, the locked amount and hedge alerts
   count the bets already placed, and a coupon's profit includes its hedges.
7. **A fault in the watcher never affects the board**: it is a separate
   service that can hang, crash, be stopped or be switched off without the
   morning session noticing.

## Non-goals

- Oddset singles judged against Pinnacle ("top bets of the day"). Agreed as
  a later project on top of this watcher.
- Placing bets, logging in to Danske Spil, or reading anything behind the
  login. The user places every bet.
- Hedging with live (in-play) odds. Only pre-match odds are read.
- Hedge odds for coupons on other sports (NBA, NHL). Their coupons are read,
  judged and settled like the others; a hedge alert for them says the odds
  have to be typed in.
- Spending The Odds API credits automatically. Automatic judging uses the
  Pinnacle prices already stored, else Danske Spil's odds without margin, as
  the Tips tab does before "fetch Pinnacle" is pressed.
- Removing the bookmarks. They stay as the fallback when the watcher is off.

## Anti-goals

- Anything that hides what the watcher is: no stealth plug-ins, no rotating
  addresses, no solving of captchas or bot checks, no faked logins. If
  Danske Spil blocks or challenges it, it stops and the user is told.
- Hammering the site. One page at a time, at the paces below.
- Alert noise. An alert that fires for the same thing twice, or a dozen
  "new coupon" alerts a day, would make the user switch the whole thing off.
- Betting text leaving the user's machines. No public push service.

## Decided by the user

- The app may read Danske Spil's public pages by itself (2026-12-02; this
  replaces the earlier bookmark-only rule), including Oddset football odds
  so hedges are priced at real odds.
- Limits: public pages only, never logged in, through a real browser rather
  than calls to Danske Spil's data feeds, stop and tell the user if blocked,
  the user places every bet.
- An alert carries a hint at the suggestion, not just "something to do"
  (2026-12-07).
- ntfy, on the user's own machines (2026-12-07).
- A placed hedge is logged with the price it was placed at (2026-12-07).
- The watcher is a separate service next to the app (2026-12-07).
- "Bet found" means a Tips coupon worth playing; Oddset singles come later
  (2026-12-07).
- Paces accepted without correction: coupons, shares and results a few times
  an hour; Oddset odds for matches on open played coupons; live scores every
  one to two minutes during matches.

## Approaches

1. **A separate watcher service (chosen).** `ninety-five watch` runs as its
   own systemd user service. It drives a headless Chrome, reads the pages,
   polls scores, and hands everything to the app over HTTP on 127.0.0.1. The
   app stores it, decides, and sends alerts. A stuck browser or a changed
   page can't touch the board; the watcher restarts or is switched off on
   its own. Costs one more service.
2. **Everything inside the app.** The existing daily-fetch thread gets the
   reading, the score polling and the alerts. Fewer parts, but a browser and
   a minute-by-minute poll share a process with the board the user relies on
   every morning. Not chosen for that reason.
3. **A browser add-on in the user's own Chrome.** Dropped: it only works
   while that browser is open, which is exactly when the user doesn't need
   an alert.

## How it fits together

```
 vonNeumann
 ┌──────────────────────┐   HTTP 127.0.0.1:8000   ┌──────────────────────────┐
 │ ninety-five watch    │ ──────────────────────▶ │ ninety-five serve (app)  │
 │  headless Chrome     │   what to read next ◀── │  stores what was read    │
 │  → danskespil.dk     │                         │  decides: alert or not   │
 │  → ESPN scoreboards  │                         │  page: alerts, settings  │
 └──────────────────────┘                         └────────────┬─────────────┘
                                                               │ HTTP 127.0.0.1:2586
                                                         ┌─────▼─────┐  tailscale serve
                                                         │   ntfy    │ ───────────────▶ phone app, laptop browser
                                                         └───────────┘   (tailnet only)
```

- **The watcher knows how to read; the app knows what matters.** The watcher
  holds no betting logic and never opens the database. It asks the app what
  to read next, reads it, and posts what it read. All rules, storage and
  alert text live in the app, where they are tested like the rest.
- **The watcher reuses the readers that exist.** A coupon page's visible
  text goes through `tips.parse_page`; the results page is read with the
  same steps as `tipsResultsReader` in `index.html` and normalised by
  `tips_results.normalise`. The settlement on results import
  (`tips_results.settlements`) is used unchanged.

## The watcher

- Command `ninety-five watch`, systemd user unit
  `deploy/ninety-five-watch.service` (restart on failure, after the app).
  Switched off with `systemctl --user stop/disable`, or paused from the app.
- Drives the Chrome already installed (`/usr/bin/google-chrome`) headless,
  with its ordinary identity, one page at a time, a few seconds between
  pages. A fresh browser profile with no Danske Spil login, kept only for
  the cookie-consent choice.
- Each round: ask the app for the reading list, read each item, post the
  result, report a heartbeat. The reading list says per item what to read
  and how old the last reading is; the paces are the app's.
- **Paces** (the app's defaults, in one place so they are easy to change):

  | What | When | How often |
  |---|---|---|
  | List of open coupons | 07:00–23:30 | every 30 min |
  | An open coupon's page | more than 3 hours before it closes | every 60 min |
  | An open coupon's page | last 3 hours before it closes | every 15 min |
  | Results page | always | 07:30 and 16:00, and 30 min after the last match of a played coupon ends, then every 30 min until that coupon is settled (at most 6 hours) |
  | Oddset odds, a match left on a played, alive coupon | from 4 or fewer matches left until that match kicks off | every 15 min |
  | Scores (ESPN, not Danske Spil) | while a match on a played, alive coupon is in play | every 90 s |

- **When reading goes wrong:**
  - A page that loads but no longer reads (parse gives nothing, where it
    should): three rounds in a row for the same kind of page, then that kind
    is paused and a "watcher trouble" alert is sent. Other kinds go on.
  - A block: HTTP 403/429, a captcha or bot check, a login wall, or the
    consent dialog not accepting. The watcher stops reading Danske Spil at
    once, entirely, and a "watcher trouble" alert is sent. It does not
    retry by itself. The user resumes it from the app.
  - The app not answering: wait and retry; nothing is read meanwhile.
- **Scores** come from ESPN's scoreboards, which the app already uses for
  fixtures. A coupon match is tied to an ESPN event by league and team
  names. A match that can't be tied (league not known, names don't fit) is
  followed by its result on Danske Spil's results page only; the first time
  this happens for a played coupon the user is told once, in the app, not as
  an alert.

## The app

### Stored (new tables in the history database)

- **Open coupons**: one row per coupon (game, name, closing time), with the
  latest reading (matches, odds, shares, pool, stake) and when it was first
  and last seen.
- **Coupon match state**, for played coupons: per match the ESPN event it is
  tied to, kick-off, status (not started / in play / finished), score, the
  sign that came in, and the latest Oddset odds with their time.
- **Hedge bets**: per played coupon, each bet placed: when, the outcome per
  match it covers (a single, double or treble on the matches left), the odds
  it was placed at, the stake, and once the matches are finished whether it
  won and what it paid.
- **Alerts**: every alert sent, with a key that identifies what it is about,
  so nothing is sent twice, and so the page can list them.
- **Watcher state**: last heartbeat, last successful reading per kind of
  page, paused or not and why.
- **Alert settings**: the values under "Alert rules" below.

### Endpoints for the watcher (127.0.0.1 only, like the rest)

- reading list (get);
- open coupon readings (post: page text and title, parsed by the app);
- results (the existing `POST /api/tips/results`);
- odds for a coupon match (post), scores and status (post);
- heartbeat and trouble reports (post).

### Placed hedges

- In the Hedge box every suggested bet has a **Log** button. It opens with
  the suggested stake and the odds used for the suggestion; the user corrects
  both to what was actually placed (the price often moves between the
  suggestion and the bet) and saves. A bet placed on the user's own
  initiative, including one at live odds, can be logged the same way by
  picking the outcomes. A logged bet can be corrected or removed while its
  matches are unfinished.
- `tips.hedge` takes the placed bets into account: for every way the
  matches left can end, what the placed bets pay is added and their stakes
  are subtracted, before anything new is suggested. New bets are suggested
  only for what is still uncovered, and "locked", "holding is worth" and the
  hedge's cost in margin are shown with the placed bets counted. A placed bet
  whose matches are partly finished counts as lost if one of them went
  against it, else at its odds on the matches left.
- A hedge bet settles itself from the match results the app has (scores in
  build step 3, the results page otherwise): won at stake times odds, or
  lost. The user can correct the amount.
- In the played-coupons summary the hedges get their own line (staked,
  back), and profit is shown both for the coupons alone and with the hedges.
  "Expected profit" stays what the coupons were worth when played; hedges
  don't change it.

### Alert rules

Each rule is checked whenever data it depends on arrives. Every alert has a
key; an alert with a key already sent is not sent again.

| Alert | Sent when | Once per | Hint in the alert |
|---|---|---|---|
| Hedge | A played coupon is alive, 1–3 matches are left, none of them has kicked off, Oddset odds are known for all of them, and, with the hedge bets already placed counted, some way the matches left can end still leaves the user below the coupon's cost while a further hedge would lift it | coupon and set of finished matches (so again when the next match finishes, the coupon is still alive and it isn't covered yet) | "11 of 13 right, 2 left. A double covers the loss; locking in keeps about 400 kr." |
| Hedge, odds missing | As above, but odds are missing or a match left has kicked off | same | "Alive with 1 left, already in play. Check the live odds." |
| Worth playing | An open coupon closes within 3 hours, its shares don't carry the "few rows so far" warning, and the suggestion within the budget has an expected profit of at least the minimum | coupon | "Aftentips Tips 6 closes 18:30. A 15 kr coupon looks worth about +6 kr." |
| New coupons | Coupons seen for the first time; all found in the same reading go in one alert | reading | "3 new coupons: Aftentips Tips 4, 6 and 8, closing 18:30." |
| Every match right | The last match of a played coupon finishes (scores, build step 3) and every match is right | coupon | "Formiddagstips Tips 4: all 4 right. The amount follows with the results." |
| Coupon paid | A played coupon is settled from the results with anything paid, in any prize group (on Tips 8 and up also with one or two wrong) | coupon | "Formiddagstips Tips 4: all 4 right. Paid 1,240 kr." |
| Watcher trouble | Blocked; a kind of page unreadable three rounds running; no heartbeat for 20 min while reading is due and the watcher isn't paused | blocked and unreadable: cause, per day. Silent: once per silence, not again until a heartbeat has been seen | "Reading Danske Spil stopped: bot check. Resume in the app when you've looked." |

Amounts in hints are rounded and described ("about"); the exact bets,
stakes and odds are only in the app.

Settings, changeable on the page, with defaults:

- Budget for "worth playing": 20 kr (the user's played coupons cost 15–20 kr).
- Minimum expected profit for "worth playing": above 0 kr and at least 10%
  of the coupon's cost.
- Hours before closing in which a coupon is judged: 3.
- Each kind of alert on or off; "New coupons" additionally per kind of
  coupon (name and game), all on to start with.
- Quiet hours 23:00–07:00: alerts are still sent, at ntfy's lowest priority
  (no sound, no vibration). Watcher trouble and "coupon paid" always
  arrive quietly.
- Hedge alerts go at ntfy's high priority outside quiet hours; the rest at
  the default.

A coupon lost (a finished match outside its signs, or settled with nothing
paid) sends nothing; it shows in the app.

The rules are checked when data arrives. Silence is the one thing no data
announces, so the app also checks the watcher's heartbeat on a timer of its
own, every five minutes. Pause in the app is the normal way to switch the
watcher off for a while; a watcher stopped with `systemctl` instead gives
one "silent" alert and no more.

### Sending

- The app posts to ntfy at `NINETY_FIVE_NTFY_URL` (in `.env`, e.g.
  `http://127.0.0.1:2586/ninety-five`) with title, text, priority and a
  click link built from `NINETY_FIVE_PUBLIC_URL` (the app's tailnet
  address) that opens the Tips tab at the coupon.
- Without `NINETY_FIVE_NTFY_URL` no alert is sent; alerts are still decided,
  stored and listed on the page. This is also how build step 1 is tested.
- A failed send is retried at the next rule check for up to an hour, then
  marked as not delivered on the page.

### On the page (Tips tab)

- **Alerts**: the latest alerts with time, and whether they were delivered.
- **Watcher**: running / paused / silent, when each kind of page was last
  read, a Pause and a Resume button, and the alert settings.
- **Open coupons**: a list from the watcher's readings (name, game, closes,
  pool); picking one loads it into the Tips tab as the bookmark does today.
- **Hedge box** on a played coupon: results so far, kick-offs and Oddset
  odds for the matches left are filled in from the watcher, each marked with
  when it was read; the user can still overwrite them.

```
 Alerts                                         Watcher: running · coupons read 14:32
 14:35  Hedge · Aftentips Tips 6: 5 of 6 right, 1 left. A single covers the loss.   Open
 12:10  Worth playing · Eftermiddagstips Tips 4 closes 14:00, about +4 kr           Open
 07:31  3 new coupons: Formiddagstips Tips 4, 5 · Eftermiddagstips Tips 4
```

## ntfy

- The ntfy server runs on vonNeumann as a service, listening on 127.0.0.1
  only, published inside the tailnet with `tailscale serve` on its own HTTPS
  port next to the app. Never `tailscale funnel`.
- Phone: the ntfy app from the Play Store, subscribed to the topic on the
  tailnet address (instant delivery, which keeps a connection open; no
  Google push is involved for a self-hosted server).
- Laptop (already on the tailnet): the ntfy web page at the tailnet address,
  kept open as a pinned tab with browser notifications allowed. Alerts
  arrive while that tab is open. Web push, which would alert with the tab
  closed, stays off: it sends each alert, encrypted, through the browser
  maker's push service.
- No ntfy accounts: only the user's own devices can reach the tailnet
  address.

## Done by the user (Claude can't install or sign in for them)

- Install the ntfy app on the phone and subscribe; open the web page on the
  laptop and allow notifications. A short guide goes in
  `docs/notifications.md`.
- Look at the site and press Resume when the watcher has stopped on a block.

## Outside the repo (ask the user before each)

- Installing the ntfy server and its service on vonNeumann.
- `tailscale serve` for ntfy's port.
- Installing the browser-driving library and the watcher's systemd unit.
- Adding the two addresses to `.env`.

## Designer's calls (the user can overturn)

- The rules and defaults in "Alert rules": thresholds, grouping of new
  coupons, quiet hours, priorities, nothing sent for a lost coupon, two
  alerts for a win (every match right, then the amount), and a silent
  watcher reported once per silence.
- The paces in the table, within what the user agreed (a few times an hour;
  90 s for scores).
- The watcher holds no logic and talks to the app only over HTTP.
- Playwright driving the installed Chrome, as an optional dependency
  (`pip install -e .[watch]`), so the app itself needs nothing new.
- The laptop is alerted through a pinned tab, not web push (the user didn't
  choose; this keeps alerts on the user's machines). The builder checks
  ntfy's documentation on this in step 1 and says so if it works differently.
- Hedge bets are logged from the Hedge box with stake and odds corrected by
  the user, settle themselves, and are shown as their own line next to the
  coupons' profit.
- No automatic spending of Odds API credits.
- Football only for automatic hedge odds.
- A block stops all reading of Danske Spil until the user resumes it; an
  unreadable page pauses only that kind of page.
- The page's own scripts fetch the coupon data from addresses that
  Danske Spil's robots.txt disallows for robots, as they do for any visitor;
  the watcher only loads the allowed pages (/tips, /tips/resultater and the
  public match pages) in a browser and reads what is shown. Not confirmed
  which addresses the scripts call; the builder confirms it in step 2 and
  tells the user what was found before the watcher is left running.

## Build order

Each step is useful by itself and gets its own plan.

1. **Alerts from what the app already knows.** ntfy set up; alert storage,
   settings, sending and the Alerts list on the page; the "coupon paid"
   rule (results imported with the bookmark) and a test alert button. Proves
   delivery to phone and laptop end to end.
2. **The watcher reads Tips.** `ninety-five watch`, the reading list, open
   coupons and results; the "new coupons", "worth playing" and "watcher
   trouble" rules; the open-coupons list; played coupons settle themselves.
3. **Hedge by itself.** Logging placed hedge bets and counting them in the
   hedge sums (useful with the Hedge box as it is, so it comes first);
   scores from ESPN, Oddset odds for the matches left, the hedge rules, the
   Hedge box filled in.

## Verification

- Hedge sums with placed bets: unit tests that a coupon hedged in full
  suggests nothing more, that a part hedge suggests only the rest, and that
  every way the matches can end adds up (coupon prize, placed bets, stakes).
- Rules: unit tests on stored readings (alive/dead, matches left, kicked
  off, odds missing, thresholds, quiet hours) and that no key is sent twice.
- Readers: tests on saved pages (`tests/data/`), as for the bookmark import;
  the watcher's block detection on saved examples of a 403, a consent wall
  and an empty page.
- Sending: against a local ntfy in step 1; by hand once on the phone and the
  laptop.
- The watcher run for a day with sending switched off, its readings compared
  with the bookmark's on the same coupons, before alerts are switched on.
- Stopping the watcher service mid-read leaves the app and the board working.

## Left to the builder

- Table and endpoint names, the shape of the reading list.
- How the browser is started and kept (one long-lived browser or one per
  round), time-outs, and the pause between pages (a few seconds).
- How a coupon match is tied to an ESPN event (the league map can follow
  `tips.LEAGUES`), and how an Oddset match page is found from a coupon match.
- The exact wording of alerts, within the hints above.
- Where on the Tips tab the new boxes sit, on PC and phone.
