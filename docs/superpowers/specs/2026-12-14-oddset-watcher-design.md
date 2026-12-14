# Oddset watcher: big-league prices read by themselves, a notification when one is worth betting

## Why

The edge the app has found is market structure, not prediction: Danske Spil
(a soft book) now and then prices above Pinnacle's fair price (the November
backtest; `docs/inbox/ninety-five-betting-strategy.md` §5.1). Today that is
only checked for the matches the user imports by hand. From 3 Nov to 11 Dec
the user logged 4,456 prices on 406 matches. Of the 1,834 compared with
Pinnacle, Danske Spil averaged 7% below fair and only about 3% were above
fair at all. Value is rare, so it is found by reading many prices, and it
moves, so it has to reach the user when it appears.

The user wants **a notification that we should bet**, wherever they are. The
user still places every bet.

## Goals

1. The watcher (`ninety-five watch`, `docs/watcher.md`) also reads Oddset
   match pages for board matches in the big leagues, by itself.
2. Every price read is stored as if the user had imported it (the
   `odds_entries` history), so the board, the bet evaluation and Statistics →
   "Where Danske Spil is soft" fill up by themselves.
3. When a price clears the board's bet rule against the Pinnacle price
   already stored, the app sends a **Value** alert: which match, which
   market, the odds, about how much it is worth, how old the Pinnacle price
   is, and when the match starts. It links into the app at that match.
4. The page shows when each match was last read from Oddset.
5. Each Value alert is checked afterwards against the next Pinnacle price
   fetched for that match: did Pinnacle still agree? That tally is the case
   for (or against) paying for fresher Pinnacle prices later.

## Non-goals

- The form model from the strategy note. It is a separate project (B) that
  comes after this one. Its picks never notify until a walk-forward test
  shows they beat Pinnacle's closing prices (decided 2026-12-14).
- Hedge odds for played Tips coupons (watcher build step 3). The reader
  built here will serve it later.
- Leagues outside the list below, other sports, live (in-play) odds.
- Placing bets, logging in, or reading anything behind the login.
- Installing ntfy. Until it is installed, alerts are stored and listed in the
  app only (docs/notifications.md).

## Anti-goals

- **Noise.** One notification per price, never repeated for the same thing.
  (Stale comparisons can give false alarms; the user accepted that for now,
  and goal 5 measures how often it happens.)
- **Hammering the site.** Pages are read one at a time, 5 s apart, at the
  paces below, in the same browser and round as the Tips reading.
- **Working around a block.** All the watcher's existing rules apply
  unchanged: stop at the first sign of a block, three failed loads stop
  everything, the user resumes.

## Decided by the user (2026-12-14)

- Notify when there is a bet worth placing.
- Big leagues, every market the app prices (option 1). Not every board
  match, not 1X2-only list pages.
- Model picks: none until tested.
- Compare with the Pinnacle prices already stored by the daily fetch; spend
  no Odds API credits. "Then we can make a case for getting more real-time
  information loaded after." (Data shown to the user: of 670 matches fetched
  twice, ~40 h apart, the largest change in a fair 1X2 probability was 4.2%
  at the median and 3%+ for 63% of matches.)
- Built as an extension of the existing watcher (approach 1 below), A before B.

## What the trial run found (2026-12-14, headless Chrome, as for Tips)

- Every page answered 200 with no bot check.
- `https://danskespil.dk/oddset/sport/12/fodbold/matches` lists the football
  competitions as links
  `/oddset/sports/competition/<id>/fodbold/<country>/<slug>/matches`. That
  day it held 39, including:

  | League | Slug |
  |---|---|
  | Premier League | `england-premier-league` (14853) |
  | La Liga | `spanien-la-liga` (16752) |
  | Serie A | `italien-serie-a` (17167) |
  | Bundesliga | `tyskland-1-bundesliga` (14971) |
  | Superliga | `danmark-superligaen` (23746) |
  | Champions League | `uefa-champions-league` (23705) |
  | Europa League | `uefa-europa-league` (23723) |

  Ligue 1 was not listed (the front page has a `/oddset/ligue-1` shortcut).
  The Conference League is listed (`uefa-conference-league`, 23724) but left
  out: The Odds API has no Pinnacle prices for it, so it could never alert
  or add to the soft table (designer's call).
- A competition page links each match as
  `/oddset/sports/event/<id>/fodbold/<country>/<league>/<home>-<away>` (also
  `?marketType=builder` variants, to be ignored). The link texts are mostly
  empty, so the teams come from the slug.
- Tying a match to the board: try every split of the slug into home and away
  with `import_odds.find_match`. Premier League: all 11 matches in the board's
  window were tied, none ambiguous. The other 10 were later rounds, not on the
  board yet.
- A match page's visible text through the existing
  `import_odds.parse_page(text, title)` gave 15 markets for Hull – Tottenham
  (1X2, BTTS, goal lines 0.5–3.5+). The title is
  "Hull - Tottenham | England Premier League Odds | Spil på kampen her".
- Saved in the scratchpad for test fixtures: the competitions list, the
  Premier League page's event links, one match page's text and title.

## Approaches

1. **Extend the existing watcher (chosen).** The reading list gets new item
   kinds; the watcher reads them with the same browser and rules; the app
   ties, stores and judges. One service, one pace, one place for block
   handling.
2. A second watcher service for Oddset. Not chosen: it doubles the browser,
   heartbeat and block handling, and two services reading the same site
   separately could together exceed either one's pace.
3. Reading inside the app's daily fetch. Not chosen: a browser inside the
   board app, which the watcher design ruled out.

## How it works

### What is read, and when (the app's paces, next to `tips_watch.PACES`)

| Item | When | How often |
|---|---|---|
| Competitions list (`/oddset/sport/12/fodbold/matches`) | 06:30–23:00 | once a day, and again when a wanted league has no known page |
| A wanted league's page | 06:30–23:00 | every 6 h while the board has a match of that league in the next 3 days |
| A board match's Oddset page | | morning read: once after the day's Pinnacle fetch (or from 07:00 if none); then about 3 h and about 1 h before kick-off (each once, in a window of ±20 min) |

- Wanted leagues are matched by slug, as listed above, plus Ligue 1
  (designer's call: The Odds API covers it). A wanted league not on the
  competitions list is tried at its front-page shortcut (`/oddset/ligue-1`
  for Ligue 1; the shortcut's page is untested) and otherwise skipped
  quietly until it returns.
- Only board matches kicking off in the next 3 days are read, and none after
  kick-off.
- Busy Saturday: about 40 matches × 3 reads, plus a few league pages, so
  about 130 page loads, on top of Tips.

### Storing what was read

- League pages: each event link tied to a board match (stored: board match
  key → Oddset event id and URL). Untied links are kept per league, so the
  page can say how many weren't tied.
- Match pages: `import_odds.parse_page`, then stored in `odds_entries` the
  same way an import from the bookmark is evaluated and stored, with the
  source marked as the watcher. A match page whose title doesn't name its
  board match's teams (`find_match` fails) is not stored and counts as
  unreadable.

### Value, then the alert

1. After each match page is stored, the prices are judged with the board's
   own evaluation (`value.evaluate` with the stored sharp and implied
   probabilities, as `/api/evaluate` does). A market is value when it is
   recommended (EV ≥ `Settings.min_edge`, 3%) with basis "sharp" or
   "implied". Model or blend bases never count. No Odds API call is made.
2. **Alert** `value`, key `value:<match key>:<market>`. Once per market and
   match, and again only if the EV later rises by at least 3 more points
   (new key suffix). Text, rounded, a hint only:
   "Arsenal – Chelsea: over 2.5 goals at 2.10, about +4% (Pinnacle 07:10).
   Starts 17:30." (+ "goals line priced from Pinnacle's goal expectation"
   when the basis is implied.) Link: the app at that match on the Matches tab.
   - Priority: as `hedge` (loud outside quiet hours). The odds may move.
   - Its own on/off switch in the alert settings, on by default.
3. **Afterwards** (goal 5): each Value alert is stored with the Pinnacle
   probability it used and that price's time. When a newer Pinnacle price for
   the match arrives (the daily fetch), the app records whether the market
   would still have been value against it. Statistics shows the tally: value
   alerts, how many Pinnacle still agreed with, and how old the Pinnacle price
   was. Not a notification.

### On the page

- Each board match shows "Oddset read HH:MM" when the watcher read it.
- The Watcher line also gives the last Oddset reading, and how many of
  today's big-league board matches have an Oddset page found.

## Constraints

- All of `docs/watcher.md`'s rules hold for the new pages: public pages only,
  never logged in, the installed Chrome headless, one page at a time, 5 s
  apart, stop and tell at a block.
- Unreadable: three Oddset pages of one kind in a row unreadable pauses that
  kind (as for Tips). Three different matches in a row, so one odd match
  page doesn't stop the rest.
- The watcher still holds no logic and never opens the database.
- No new Odds API spending: the daily fetch stays exactly as it is.
- The Oddset reading can be switched off on its own (a setting), without
  stopping Tips.

## Left to the builder

- Table and endpoint names; how event ids and readings are stored.
- How the morning read is spread (so 40 matches don't all land in one round).
- How `odds_entries` rows from the watcher are told apart from the user's.
- Where "Oddset read HH:MM" sits on the Matches tab, PC and phone.
- Wording of alerts within the hint above.

## Verification

- Unit tests on saved pages (scratchpad → `tests/data/`): competitions list
  → wanted league URLs; Premier League page → event links → tied board
  matches (all 11, none ambiguous, builder variants ignored); match page →
  15 markets stored.
- Paces: league pages, morning, 3 h and 1 h reads, nothing after kick-off,
  nothing for leagues not wanted or matches over 3 days out.
- Value: a recommended sharp- or implied-based market alerts once, with the
  Pinnacle price's age in the text; a blend or model basis never alerts; a
  rise of 3+ points alerts again; no Odds API call is ever made.
- Afterwards: a newer Pinnacle price that still agrees, and one that doesn't,
  are counted right in the tally.
- One real round against the site, then the service restarted.
