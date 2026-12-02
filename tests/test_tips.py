"""Tips: Danske Spil's pool coupons (excerpts of a real coupon page)."""

import math

import pytest

from ninety_five import tips

TITLE = "Spil Tips 13 eller Tips 12 -APP_POOLS_SEO_PAGE_TITLE_POOL"
# The page as Chrome's text reader saw it (odds on, "Andre tippere %" off).
PLAIN = """Tilbage

7.500 kr.
Spilstop om 2t 28m, 00:25
Nattens kampe
Tips 5
Matematisk
Enkelt
Vælg antal rækker
Lynspil
Kampe
1
x
2
1
Boca Juniors
Gimnasia Y Esgrima La Plata
1
1,36
X
4,75
2
8,00
2
Audax Italiano
CD Palestino
1
2,35
X
3,25
2
2,70
3
CD Everton Vina Del Mar
CD O Higgins
1
1,87
X
3,50
2
3,50
4
Nublense
Cobresal
1
1,61
X
3,85
2
4,50
5
Deportes Union La Calera
Universidad De Concepcion
1
1,83
X
3,50
2
3,75
Kuponindstillinger
Odds
Andre tippere %
Detaljeret visning
KØB KUPON
Ryd alt
Helgarderinger
0
Halvgarderinger
0
Sikre
0
Rækker
0
5 kr. Indsats per række
Køb
0 kr.
"""

CROWD = [(61, 24, 15), (42, 31, 27), (47, 30, 23), (58, 22, 20), (51, 29, 20)]
TREND = [(64, 21, 15), (40, 27, 33), (48, 25, 27), (54, 24, 22), (50, 26, 24)]


def _detailed(column_wise: bool) -> str:
    """The same page with "Andre tippere %" and "Detaljeret visning" on, the
    percentages either per column (as the phone shows them) or per row."""
    out = PLAIN.split("Kuponindstillinger")[0]
    for (c, t), last in zip(zip(CROWD, TREND), ("8,00", "2,70", "3,50", "4,50", "3,75")):
        if column_wise:  # "Andre tippere 60% / Tendens 64%" under each button
            pct = "\n".join(("Andre tippere\n" if j == 0 else "") + f"{a}%\n" + ("Tendens\n" if j == 0 else "") + f"{b}%"
                            for j, (a, b) in enumerate(zip(c, t)))
        else:
            pct = "Andre tippere\n" + "\n".join(f"{a}%" for a in c) + "\nTendens\n" + "\n".join(f"{b}%" for b in t)
        marker = f"2\n{last}\n"
        out = out.replace(marker, marker + pct + "\n2t 26m\nChile Primera Division\n", 1)
    return out + "Kuponindstillinger\n5 kr. Indsats per række\n"


def test_plain_coupon_page():
    c = tips.parse_page(PLAIN, TITLE)
    assert (c["name"], c["game"], c["pool"], c["stake"]) == ("Nattens kampe", "Tips 5", 7500, 5)
    assert [(m["home"], m["away"]) for m in c["matches"]][:2] == [("Boca Juniors", "Gimnasia Y Esgrima La Plata"),
                                                                  ("Audax Italiano", "CD Palestino")]
    assert len(c["matches"]) == 5
    assert c["matches"][0]["odds"] == [1.36, 4.75, 8.00]
    assert c["matches"][4]["odds"] == [1.83, 3.50, 3.75]
    assert c["matches"][0]["crowd"] is None


@pytest.mark.parametrize("column_wise", [True, False])
def test_other_tippers_and_trend_either_layout(column_wise):
    c = tips.parse_page(_detailed(column_wise), TITLE)
    assert [m["crowd"] for m in c["matches"]] == [list(x) for x in CROWD]
    assert [m["trend"] for m in c["matches"]] == [list(x) for x in TREND]
    assert c["matches"][1]["odds"] == [2.35, 3.25, 2.70]
    assert c["matches"][1]["league"] == "Chile Primera Division"


def test_two_way_coupon():
    text = ("10.000 kr.\nNBA natten\nTips 6\nKampe\n1\n2\n1\nBoston Celtics\nMiami Heat\n1\n1,40\n2\n2,90\n"
            "Andre tippere\n70%\n30%\n2\nDenver Nuggets\nHouston Rockets\n1\n1,95\n2\n1,85\nAndre tippere\n48%\n52%\n"
            "Kuponindstillinger\n")
    c = tips.parse_page(text, TITLE)
    assert [m["odds"] for m in c["matches"]] == [[1.40, 2.90], [1.95, 1.85]]
    assert [m["crowd"] for m in c["matches"]] == [[70, 30], [48, 52]]


def test_other_pages_are_not_coupons():
    assert tips.parse_page("Sportsgrene\n/\nFodbold\nKampvinder\n1\n2,70\nX\n3,40\n2\n2,60", "Lens - Marseille | Ligue 1 Odds") is None


# ------------------------------------------------------------------ maths
M = [{"home": h, "away": a, "odds": o, "crowd": list(c)} for (h, a), o, c in zip(
    [("Boca", "Gimnasia"), ("Audax", "Palestino"), ("Everton", "O'Higgins"), ("Nublense", "Cobresal"), ("La Calera", "UdeC")],
    [[1.36, 4.75, 8.00], [2.35, 3.25, 2.70], [1.87, 3.50, 3.50], [1.61, 3.85, 4.50], [1.83, 3.50, 3.75]], CROWD)]
CFG = {"payout": 0.5, "stake": 5}


def test_probabilities_and_ratios():
    a = tips.analyse(M, CFG)
    m = a["matches"][0]
    assert abs(sum(m["p"]) - 1) < 1e-9 and m["p"][0] > m["p"][1] > m["p"][2]
    assert m["p_source"] == "Danske Spil"
    assert m["ratio"] == pytest.approx([p / q for p, q in zip(m["p"], [0.61, 0.24, 0.15])])
    assert m["ratio"][0] > 1 > m["ratio"][2]  # the crowd overplays Gimnasia


def test_a_given_probability_wins_over_the_odds():
    a = tips.analyse([{**M[0], "p": [0.5, 0.3, 0.2], "p_source": "Pinnacle"}] + M[1:], CFG)
    assert a["matches"][0]["p"] == [0.5, 0.3, 0.2] and a["matches"][0]["p_source"] == "Pinnacle"


def test_coupon_value_without_a_pool_is_payout_times_p_over_q():
    a = tips.analyse(M, CFG, mine=["1", "2", "12", "X2", "2"])
    mine, ms = a["mine"], a["matches"]
    assert mine["rows"] == 4 and mine["cost"] == 20
    idx = [[0], [2], [0, 2], [1, 2], [2]]
    chance = math.prod(sum(m["p"][i] for i in ix) for m, ix in zip(ms, idx))
    assert mine["chance"] == pytest.approx(chance)
    value = 0.5 * 5 * math.prod(sum(m["ratio"][i] for i in ix) for m, ix in zip(ms, idx))
    assert mine["ev"] == pytest.approx(value)
    assert mine["profit"] == pytest.approx(value - 20)


def test_a_small_pool_pays_a_rare_row_close_to_the_whole_pool():
    # 7,500 kr at 50% payout: 3,000 rows sold. A row nobody else has wins
    # nearly all of it, not payout x stake x p/q (which would be far more).
    m = [{"home": "A", "away": "B", "odds": [2, 4, 4], "crowd": [100, 0, 0]}] * 3
    a = tips.analyse(m, {**CFG, "pool": 7500}, mine=["X"] * 3)
    p = a["matches"][0]["p"][1] ** 3
    assert a["rows_sold"] == 3000
    assert a["mine"]["ev"] == pytest.approx(7500 * p, rel=0.02)
    assert a["mine"]["ev"] < 0.5 * 5 * p / (0.5 / 101) ** 3


def test_suggestion_keeps_to_the_budget_and_takes_the_best_signs():
    a = tips.analyse(M, CFG, budget=20)
    s = a["suggestion"]
    assert s["cost"] <= 20
    for signs, m in zip(s["coupon"], a["matches"]):
        best = sorted(range(3), key=lambda i: -m["ratio"][i])[:len(signs)]
        assert sorted("1X2"[i] for i in best) == sorted(signs)
    bigger = tips.analyse(M, CFG, budget=200)["suggestion"]
    assert bigger["cost"] <= 200


def test_best_rows_are_ranked_by_value():
    a = tips.analyse(M, CFG)
    rows = a["best_rows"]
    assert [r["ev"] for r in rows] == sorted((r["ev"] for r in rows), reverse=True)
    # Without a pool a row's value multiplies over matches: the best row has each match's best sign.
    assert rows[0]["row"] == "".join("1X2"[max(range(3), key=m["ratio"].__getitem__)] for m in a["matches"])


def test_missing_other_tippers_is_an_error_message():
    a = tips.analyse([{**M[0], "crowd": None}] + M[1:], CFG)
    assert a["error"] and "Andre tippere" in a["error"]


# --------------------------------------------------------------- Pinnacle
class _History:
    def __init__(self):
        self.logged = []

    def board(self, days, now=None):
        return []

    def us_games(self, sport, now):
        return []

    def sharp_for(self, key):
        return None

    def odds_api_state(self, now):
        return {"remaining": 400, "spent_today": 0, "last_fetch": {}}

    def log_odds_api(self, at, sport, cost, remaining):
        self.logged.append((sport, cost, remaining))


CHILE_EVENT = {"home_team": "Audax Italiano", "away_team": "Palestino", "bookmakers": [
    {"key": "pinnacle", "markets": [{"key": "h2h", "outcomes": [
        {"name": "Audax Italiano", "price": 2.5}, {"name": "Draw", "price": 3.3}, {"name": "Palestino", "price": 2.9}]}]}]}


def test_pinnacle_fetch_costs_one_credit_per_league_once_an_hour(monkeypatch):
    from ninety_five import sharp_odds
    tips._events.clear()
    calls = []
    monkeypatch.setattr(sharp_odds, "api_key", lambda: "k")
    monkeypatch.setattr(sharp_odds, "_get", lambda path, params: calls.append((path, params["markets"])) or
                        ([CHILE_EVENT], {"remaining": "399", "last": "1"}))
    h = _History()
    matches = [{"home": "Audax Italiano", "away": "CD Palestino", "league": "Chile Primera Division", "odds": [2.35, 3.25, 2.7]},
               {"home": "Unknown FC", "away": "Other FC", "league": "Faroe Islands Premier", "odds": [2, 3.5, 3.5]}]
    first = tips.pinnacle(h, matches, fetch=False)
    assert first["cost"] == 1 and not first["matches"][0] and calls == []  # only says what it would cost
    r = tips.pinnacle(h, matches, fetch=True)
    p = r["matches"][0]["p"]
    assert abs(sum(p) - 1) < 1e-9 and p[0] > p[2] > p[1]
    assert calls == [("sports/soccer_chile_campeonato/odds", "h2h")]
    assert h.logged == [("tips:soccer_chile_campeonato", 1, 399)]  # not the football board's own league log
    assert any("Faroe Islands Premier" in m for m in r["messages"])
    tips.pinnacle(h, matches, fetch=True)
    assert len(calls) == 1  # reused within the hour
    tips._events.clear()


def test_a_guarantee_for_a_sole_winner_adds_to_rare_rows():
    m = [{"home": "A", "away": "B", "odds": [2, 4, 4], "crowd": [100, 0, 0]}] * 3
    base = tips.analyse(m, {**CFG, "pool": 7500}, mine=["X"] * 3)["mine"]["ev"]
    g = tips.analyse(m, {**CFG, "pool": 7500, "guarantee": 50000}, mine=["X"] * 3)
    p = g["matches"][0]["p"][1] ** 3
    lam = 3000 * (0.5 / 101) ** 3
    assert g["mine"]["ev"] == pytest.approx(base + p * math.exp(-lam) * (50000 - 7500))
    # a common row is nearly never alone: the guarantee hardly changes it
    common = tips.analyse(m, {**CFG, "pool": 7500, "guarantee": 50000}, mine=["1"] * 3)["mine"]["ev"]
    assert common == pytest.approx(tips.analyse(m, {**CFG, "pool": 7500}, mine=["1"] * 3)["mine"]["ev"])


def test_nba_coupon_with_a_draw_does_not_spend_a_credit_on_pinnacle(monkeypatch):
    from ninety_five import sharp_odds
    tips._events.clear()
    monkeypatch.setattr(sharp_odds, "api_key", lambda: "k")
    monkeypatch.setattr(sharp_odds, "_get", lambda path, params: (_ for _ in ()).throw(AssertionError("no fetch")))
    matches = [{"home": "New York Knicks", "away": "Atlanta Hawks", "league": "NBA", "odds": [1.52, 13.5, 2.9]}]
    r = tips.pinnacle(_History(), matches, fetch=True)
    assert r["cost"] == 0 and not r["matches"][0]
    assert any("overtime" in m for m in r["messages"])


NBA = [{"home": h, "away": "", "odds": list(o), "crowd": list(c)} for h, o, c in zip(
    ["Knicks", "Raptors", "Pistons", "Blazers", "Warriors", "Kings"],
    [(1.52, 13.5, 2.9), (2.23, 13, 1.81), (1.65, 13, 2.53), (1.21, 16, 5.25), (1.80, 12.5, 2.24), (4.0, 14.5, 1.32)],
    [(68, 7, 25), (35, 8, 57), (65, 6, 29), (88, 1, 11), (50, 9, 41), (22, 8, 70)])]


def test_suggestion_is_valued_exactly_in_a_small_pool():
    # A rare row can't win more than the whole pool, so the row with the
    # highest p/q isn't the best: the suggestion must beat every single row.
    a = tips.analyse(NBA, {**CFG, "pool": 7500}, budget=20)
    assert a["suggestion"]["profit"] >= a["best_rows"][0]["profit"] - 1e-9
    assert a["suggestion"]["cost"] <= 20


@pytest.mark.parametrize("n,share", [(2, 0.9), (3, 0.9), (5, 0.8), (6, 0.8), (7, 0.8), (8, 0.75 * 0.75),
                                     (12, 0.75 * 0.40), (13, 0.75 * 0.45), (19, 0.75 * 0.45), (20, 0.75 * 0.50)])
def test_payout_share_follows_danske_spils_rules(n, share):
    # Spilleregler for Tips §22: the return share, times the top prize group's share.
    assert tips.payout_share(n) == pytest.approx(share)


def test_without_a_payout_share_the_rules_decide_it():
    cfg = {k: v for k, v in CFG.items() if k != "payout"}
    a = tips.analyse(M, cfg, mine=["1", "2", "1", "2", "2"])
    assert a["payout"] == pytest.approx(0.8)  # Tips 5


def test_rows_sold_from_history_with_a_guaranteed_pool():
    # 1,000 rows sold at 5 kr: 80% is 4,000 kr, so the guaranteed 7,500 kr is the pool.
    a = tips.analyse(M, {"stake": 5, "pool": 7500, "rows_sold": 1000}, mine=["1", "2", "1", "2", "2"])
    assert a["rows_sold"] == 1000 and a["pool"] == 7500
    # 4,000 rows: 80% of 20,000 kr is 16,000 kr, more than the guarantee.
    b = tips.analyse(M, {"stake": 5, "pool": 7500, "rows_sold": 4000})
    assert b["pool"] == pytest.approx(16000)
    # Without a guarantee the pool is the payout share of the stakes.
    c = tips.analyse(M, {"stake": 5, "rows_sold": 1000})
    assert c["pool"] == pytest.approx(4000)


def test_a_sign_shown_as_0_percent_counts_as_half_a_percent():
    # Shown as 0% means under 0.5% of the rows, not one in a million.
    a = tips.analyse([{**M[0], "crowd": [0, 0, 100]}] + M[1:], CFG)
    q = a["matches"][0]["q"]
    assert q[0] == pytest.approx(0.5 / 101) and q[2] == pytest.approx(100 / 101)
    assert a["matches"][0]["ratio"][0] < 300


def test_shares_from_only_a_few_rows_are_flagged():
    early = [{**m, "crowd": [0, 0, 100]} for m in M[:3]] + M[3:]
    assert "few" in tips.analyse(early, CFG)["warning"]
    assert tips.analyse(M, CFG).get("warning") is None


# ------------------------------------------------------------------ hedging
def played(coupon, matches=None, settings=None):
    matches = matches or [
        {"home": "A", "away": "B", "odds": [2.0, 3.5, 4.0], "crowd": [50, 30, 20]},
        {"home": "C", "away": "D", "odds": [1.8, 3.6, 4.5], "crowd": [60, 25, 15]},
    ]
    return {"coupon": coupon, "matches": matches, "settings": settings or {"pool": 10000, "rows": 2000, "stake": 5}}


def test_a_coupon_with_a_wrong_result_is_not_hedged():
    h = tips.hedge(played(["1", "X"]), ["2", None])
    assert h["alive"] is False and "bets" not in h


def test_one_match_left_locks_the_same_amount_whatever_happens():
    h = tips.hedge(played(["1", "X"]), ["1", None])
    # The row 1-X: 50% x 25% of 2,000 rows have it; the pool is 10,000 kr.
    lam = 2000 * 0.5 * 0.25
    prize = 10000 * (1 - math.exp(-lam)) / lam
    assert h["alive"] and h["remaining"] == [1]
    win = next(s for s in h["scenarios"] if s["outcomes"] == ["X"])
    assert win["pays"] == pytest.approx(prize)
    bets = {tuple(b["outcomes"]): b for b in h["bets"]}
    assert set(bets) == {("1",), ("2",)}
    assert bets[("1",)]["stake"] == pytest.approx(prize / 1.8) and bets[("2",)]["stake"] == pytest.approx(prize / 4.5)
    # Every outcome ends at the same amount: the prize less the margin on the bets.
    assert h["locked"] == pytest.approx(prize * (1 - 1 / 1.8 - 1 / 4.5))
    assert all(s["hedged"] == pytest.approx(h["locked"]) for s in h["scenarios"])
    # Holding is worth the chance of X times the prize; the hedge costs a little of that.
    p = h["scenarios"][1]["p"]
    assert h["hold_ev"] == pytest.approx(p * prize) and h["hedged_ev"] < h["hold_ev"]


def test_two_matches_left_are_hedged_with_doubles():
    h = tips.hedge(played(["1", "X"]), [None, None])
    assert len(h["scenarios"]) == 9 and len(h["bets"]) == 8
    one_two = next(b for b in h["bets"] if b["outcomes"] == ["2", "1"])
    assert one_two["odds"] == pytest.approx(4.0 * 1.8)
    assert all(s["hedged"] == pytest.approx(h["locked"]) for s in h["scenarios"])


def test_with_two_signs_left_the_smaller_prize_is_locked():
    h = tips.hedge(played(["1", "1X"]), ["1", None])
    wins = [s for s in h["scenarios"] if s["pays"] > 0]
    assert len(wins) == 2 and len(h["bets"]) == 1
    assert h["locked"] == pytest.approx(min(s["pays"] for s in wins) * (1 - 1 / 4.5))
    big = max(wins, key=lambda s: s["pays"])
    assert big["hedged"] > h["locked"]


def test_new_odds_replace_the_ones_on_the_coupon():
    h = tips.hedge(played(["1", "X"]), ["1", None], odds=[None, [2.2, 3.4, 3.4]])
    bets = {tuple(b["outcomes"]): b for b in h["bets"]}
    assert bets[("1",)]["odds"] == 2.2
    assert sum(s["p"] for s in h["scenarios"]) == pytest.approx(1)


def test_a_finished_coupon_just_says_what_it_pays():
    h = tips.hedge(played(["1", "X"]), ["1", "X"])
    assert h["alive"] and h["remaining"] == [] and h["pays"] > 0 and "bets" not in h


def test_hedging_needs_odds_for_the_matches_left():
    m = [{"home": "A", "away": "B", "odds": [2.0, 3.5, 4.0], "crowd": [50, 30, 20]},
         {"home": "C", "away": "D", "odds": None, "crowd": [60, 25, 15]}]
    assert "odds" in tips.hedge(played(["1", "X"], matches=m), ["1", None])["error"]


def test_a_hedge_can_just_win_back_the_stake():
    c = {**played(["1", "X"], settings={"pool": 10000, "rows": 20, "stake": 5}), "cost": 20}  # a prize of about 3,700 kr
    full = tips.hedge(c, ["1", None])
    h = tips.hedge(c, ["1", None], back=20)
    S = 1 / 1.8 + 1 / 4.5
    # If the coupon loses, the bets pay back exactly its 20 kr: break even.
    assert h["staked"] == pytest.approx(20 * S / (1 - S))
    assert all(s["net"] == pytest.approx(0) for s in h["scenarios"] if s["pays"] == 0)
    win = next(s for s in h["scenarios"] if s["pays"] > 0)
    assert win["hedged"] == pytest.approx(win["pays"] - h["staked"]) and win["net"] == pytest.approx(win["hedged"] - 20)
    assert h["staked"] < full["staked"] and h["hedged_ev"] > full["hedged_ev"]
    # More back than a full lock can give is a full lock.
    assert tips.hedge(c, ["1", None], back=10**6)["staked"] == pytest.approx(full["staked"])


def test_start_times_come_from_the_fixture_list():
    board = [{"home": "Newcastle United", "away": "Manchester United", "kickoff": "2026-12-02T20:15:00+00:00"},
             {"home": "Liverpool", "away": "Sunderland", "kickoff": "2026-12-02T19:30:00+00:00"}]
    ms = [{"home": "Liverpool", "away": "Sunderland"}, {"home": "Newcastle", "away": "Manchester United"},
          {"home": "Kashiwa Reysol", "away": "Cong An Nhan Dan"}]
    assert tips.kickoffs(ms, board) == ["2026-12-02T19:30:00+00:00", "2026-12-02T20:15:00+00:00", None]
