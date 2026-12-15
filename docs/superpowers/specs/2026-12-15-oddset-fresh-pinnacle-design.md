# Oddset alerts on a fresh Pinnacle price — short design

## Why
The rules test (2026-12-15) showed that a soft price beating Pinnacle's *early*
price was worth −0.5% against the close, while beating Pinnacle's *closing*
price was worth +7.4% (+5.5% ROI). Oddset Value alerts today compare Danske
Spil's price with Pinnacle's price from the morning refresh, up to ~10 hours
old. They should rest on a Pinnacle price from shortly before kick-off.

## Goals / non-goals
- Goal: a Value alert is raised only when Danske Spil still beats a Pinnacle
  price fetched within the last hour, 3 h or 1 h before kick-off.
- Goal: stay on the free 500-credit plan.
- Non-goal: fresh prices for every match (that is the paid-plan option, left
  for later if the daily cap is hit often).
- Anti-goal: the morning refresh or the board breaking for lack of credits.

## Approaches (user picked 1)
1. **Share the free credits** — hold back part of each day's allowance for
   fetches before kick-off, triggered only by a Danske Spil price that already
   looks generous. Free; caps confirmations at a few leagues a day.
2. Paid Odds API plan — fetch every big-league match ~1 h before. More alerts,
   monthly fee.
3. 1X2-only fresh fetches at 1 credit — twice the checks, but over/under alerts
   can't be confirmed.

## Design
- **Budget.** `CONFIRM_SHARE = 6` credits of each day's allowance are held back
  from the morning refresh (it may spend at most `allowance − 6`); fetches before
  kick-off may spend up to the full allowance. What isn't used rolls into the
  next days' allowance by itself (the allowance is recomputed from what's left).
- **Morning refresh covers 24 h, not 48 h** (`HORIZON`), so the share comes
  from the furthest-off leagues.
- **Morning Oddset reads no longer alert.** Prices are still read and stored;
  the board shows them as before. Only the 3 h and 1 h reads can alert.
- **3 h / 1 h read.** The page is priced as now. If any selection would alert
  (recommended, basis sharp or implied, ≥ 3% edge) and the stored Pinnacle
  price for the match is older than `CONFIRM_FRESH = 60 min`, fetch that
  league's Pinnacle prices once (h2h + totals, 2 credits, same books and
  margin cap as the morning fetch), store them, price the page again, and
  judge on the new prices. One fetch serves every match in that league, so a
  15:00 Premier League round costs 2 credits once.
- **Out of credits, or the fetch fails:** no alert. The price stays on the
  board as today. The watcher line shows how many were skipped for credits
  today, so a frequent cap is visible (the case for a paid plan).
- **The alert** says how old the Pinnacle price is ("Pinnacle 8 min ago").
- `tally` (the value-alerts stats) is unchanged; its median Pinnacle age
  should fall from hours to under one.

## Builder's calls
- Where the fetch-one-league helper lives (likely `sharp_odds.fetch_league`,
  shared with `update`), and avoiding a duplicate odds record when the page is
  priced twice.
- Tests: the budget split, the 60-minute reuse, morning reads not alerting,
  a confirmed and an unconfirmed candidate, out-of-credits.
