# Ninety-five — Betting strategy note

*14 Dec 2026*

Confidence tags: **[Certain]** hard evidence or arithmetic · **[Likely]** strong inference · **[Guessing]** filling gaps.

---

## 1. Bottom line

- [Likely] Predicting matches better than the market from public data (Elo, recent form) will not reliably beat the bookmaker's margin.
- [Likely] For a retail bettor the edge comes from **market structure**: price differences between bookmakers, niche markets and information timing.
- **Recommendation:** turn the odds engine into a **value scanner**. The form score becomes a secondary filter, not the source of edge.

---

## 2. How bookmakers price

- [Likely] Sharp books (Pinnacle, Asian books, Betfair exchange) open from their own models (Poisson / Dixon-Coles, expected goals (xG), team news), then let sharp money move the line.
- [Likely] Soft books (Bet365, Danish operators) mostly copy sharp prices and add a bigger margin.
- [Likely] Elo-type ratings are an input to opening models, never the whole model. The closing price already contains Elo plus everything else.
- [Likely] Academic tests show closing odds predict results better than Elo-based models.

---

## 3. Margin maths

**Method**

1. Implied probability = 1 / decimal odds
2. Margin (overround) = Σ implied probabilities − 1
3. Fair probability = implied ÷ (1 + margin) (proportional method)
4. Expected value (EV) per unit stake = p × odds − 1, where p is *your* probability
5. You profit only if **p > 1/odds**. The bookmaker's implied probability, margin included, is the hurdle, not the fair probability.

**Worked example** (illustrative odds: home 2.10 / draw 3.40 / away 3.60)

| | Odds | Implied |
|---|---|---|
| Home | 2.10 | 47.6% |
| Draw | 3.40 | 29.4% |
| Away | 3.60 | 27.8% |
| **Sum** | | **104.8%**, so margin 4.8% |

- Fair home probability = 47.6 / 1.048 = 45.4%
- To profit backing home you need p > 47.6%, i.e. beat the market's fair view by 2.2 percentage points
- At p = 50%: EV = 0.50 × 2.10 − 1 = **+5%**

---

## 4. Short-priced favourites are not "safer money"

**Example:** 1.07 vs 10.3 (two-way)

- Implied: 93.46% + 9.71% = 103.17%, so margin 3.17%
- Fair favourite probability = 93.46 / 1.0317 = **90.6%**
- Break-even win rate = **93.46%**
- Payoff: a win pays +0.07 and a loss costs −1, so one upset wipes out ~14 wins
- EV if the bookmaker's fair view is right: 0.906 × 1.07 − 1 = **−3.1% per bet**

**What is true**

- [Certain] Variance per bet is lower. Standard deviation per unit is ≈ 0.27 at 1.07 vs ≈ 1.09 at 2.20.
- [Likely] Favourite–longshot bias: more of the margin sits on the longshot, so the favourite's true probability may be 92–93%. That narrows the gap but rarely closes it.

**The risk**

- A 2–3 point error on a ~93% event flips you from profit to loss.
- Detecting it takes n = 4 × p(1−p) / Δ² = 4 × 0.085 / 0.029² ≈ **400 bets**.
- It's the same profile as selling deep out-of-the-money options: a smooth equity curve, then a bad week.
- **Rule:** on short prices, demand a *bigger* buffer over 1/odds, not a smaller one.

---

## 5. Where edge can come from (best first)

1. **Value betting off sharp prices** [Likely: most reliable retail edge]
   - De-margin the Pinnacle or Betfair price to get a fair p; bet at a soft book when EV = fair p × soft odds − 1 > ~2%.
   - Example: sharp 2.00 / 3.60 / 4.00 sum to 102.8% implied, so fair home = 48.65%. A soft book at 2.15 gives EV = 0.4865 × 2.15 − 1 = **+4.6%**.
   - [Certain] Catch: soft books limit or close winning accounts, so the edge only works at small stakes.
2. **Price-making on an exchange.** Post offers on Betfair and earn the spread minus 2–5% commission. The risk is adverse selection: your orders get hit mainly when someone knows more than you.
3. **Niche markets.** Lower leagues, women's football, corners, cards and player props. [Likely] Priced with less care, so a simple form model has a chance there. Low limits.
4. **Information timing.** Lineups about 1 hour before kick-off; early weekend lines go up on Monday before the market sharpens.
5. **Promotions and matched betting.** [Certain] Near risk-free but small and finite.

---

## 6. Using form without "calculating odds"

Form alone gives a pick, not a probability, so you can't tell whether a bet clears the margin. Calibrate it instead:

1. **Form score:** points per game over each team's last 5 matches, each result weighted by opponent strength (league position or the opponent's own points per game).
2. **Form difference** = home form − away form + fixed home bonus.
3. **Calibration:** using several past seasons, group matches into 5–7 buckets by form difference; the home/draw/away frequencies in each bucket are your probabilities.
4. **Bet rule:** bet only if p > 1/odds + buffer (~2 points; larger on short prices).

[Likely] Expect this to have edge mainly in niche markets, not top leagues.

---

## 7. Measurement

- **Closing line value (CLV):** log the odds you took against the closing odds. Consistently beating the closing price is the earliest evidence of edge, long before profit and loss is statistically meaningful.
- Log for every bet: date, market, odds taken, closing odds, model p, fair p, EV, stake, result.
- Review after 100+ bets; judge on CLV first, profit second.

---

## 8. Proposed changes to Ninety-five

1. Pull sharp (Pinnacle / Betfair) and soft prices for the target markets.
2. De-margin the sharp prices to get fair p.
3. Flag bets with EV > 2% at soft books.
4. Use the calibrated form score as a secondary filter, especially in niche markets.
5. Add the bet log and CLV tracking from section 7.

**Open:** the code location (local folder / repo) is still needed to implement this.
