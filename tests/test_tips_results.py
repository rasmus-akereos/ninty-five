"""Tips results read from danskespil.dk/tips/resultater, and what they say
about each kind of coupon (tips_results.py). Numbers from the week of
24-30 November 2026."""

import pytest

from ninety_five import tips_results as tr
from ninety_five.history import HistoryStore


def coupon(name="Nattens kampe", game="Tips 5", date="man, 30 nov 2026, 00:25", pool="7.826,00",
           prizes=((5, 13, "602,00"),), matches=None):
    matches = matches or [
        {"home": "A", "away": "B", "signs": "1X2", "crowd": [62, 23, 15], "trend": [64, 21, 15], "win": 1},
        {"home": "C", "away": "D", "signs": "1X2", "crowd": [38, 33, 29], "trend": [40, 27, 33], "win": 0},
    ]
    return {"name": name, "game": game, "date": date, "pool": pool, "prizes": [list(p) for p in prizes],
            "matches": matches}


def test_a_result_is_read_into_numbers():
    r = tr.normalise(coupon())
    assert r["key"] == "Tips 5|Nattens kampe|2026-11-30T00:25"
    assert r["closes"] == "2026-11-30T00:25" and r["n"] == 2
    assert r["pool"] == 7826.0 and r["prizes"] == [[5, 13, 602.0]]
    assert r["matches"][0]["win"] == 1


def test_month_names_are_danish():
    assert tr.normalise(coupon(date="tor, 14 maj 2026, 18:40"))["closes"] == "2026-05-14T18:40"
    assert tr.normalise(coupon(date="lør, 3 okt 2026, 09:05"))["closes"] == "2026-10-03T09:05"


def test_unreadable_results_are_left_out():
    assert tr.normalise(coupon(date="sometime")) is None
    assert tr.normalise({**coupon(), "matches": []}) is None


def test_crowd_share_of_the_winning_row():
    r = tr.normalise(coupon())
    assert tr.crowd_share(r) == pytest.approx(0.23 * 0.38)


def test_a_cancelled_match_leaves_no_winning_row():
    m = coupon()["matches"]
    m[1] = {**m[1], "win": -1}
    assert tr.crowd_share(tr.normalise(coupon(matches=m))) is None


def test_a_guaranteed_pool_is_found_from_rounded_down_splits():
    # 30 x 333 = 9,990: 10,000 kr shared and rounded down; 12,597 is a real pool (80% of stakes).
    rs = [tr.normalise(coupon(game="Tips 4", name="La Liga", date=f"søn, {d} nov 2026, 13:55", pool=p,
                              prizes=[(4, w, x)]))
          for d, p, w, x in [(22, "9.990,00", 30, "333,00"), (23, "9.955,00", 110, "90,50"),
                             (29, "12.597,00", 102, "123,50")]]
    s = tr.summary(rs)[0]
    assert s["pool_guarantee"] == 10000 and s["sole_guarantee"] is None


def test_a_sole_winner_guarantee_is_found_from_single_winners():
    rs = [tr.normalise(coupon(game="Tips 6", name="Nattens kampe", date="lør, 28 nov 2026, 23:55", pool="10.000,00",
                              prizes=[(6, 1, "10.000,00")])),
          tr.normalise(coupon(game="Tips 6", name="Nattens kampe", date="ons, 25 nov 2026, 23:55", pool="4.930,00",
                              prizes=[(6, 34, "145,00")]))]
    s = tr.summary(rs)[0]
    assert s["sole_guarantee"] == 10000 and s["pool_guarantee"] is None


def test_rows_sold_is_winners_over_the_crowd_share_pooled_over_coupons():
    a = tr.normalise(coupon(prizes=[(2, 10, "1,00")]))
    b = tr.normalise(coupon(date="søn, 29 nov 2026, 00:25", prizes=[(2, 0, "0,00")]))
    q = 0.23 * 0.38
    s = tr.summary([a, b])[0]
    assert s["coupons"] == 2 and s["rows_sold"] == round(10 / (2 * q))
    assert s["turnover"] == pytest.approx(s["rows_sold"] * tr.STAKE)
    # Paid back: the pools against the estimated stakes.
    assert s["payback"] == pytest.approx(2 * 7826 / (2 * s["rows_sold"] * tr.STAKE), rel=1e-3)


def test_lookup_by_name_and_game():
    s = tr.summary([tr.normalise(coupon())])
    assert tr.lookup(s, "Nattens kampe", "Tips 5")["coupons"] == 1
    assert tr.lookup(s, "nattens kampe ", "tips 5")["coupons"] == 1
    assert tr.lookup(s, "NBA", "Tips 5") is None


def test_results_are_stored_once(tmp_path):
    h = HistoryStore(tmp_path / "h.sqlite")
    r = tr.normalise(coupon())
    assert h.save_tips_results([r], "2026-11-30T10:00") == 1
    assert h.save_tips_results([r], "2026-11-30T11:00") == 0
    assert [x["key"] for x in h.tips_results()] == [r["key"]]
    assert h.tips_results()[0]["matches"][0]["crowd"] == [62, 23, 15]


def test_questions_about_one_match_are_not_estimated():
    qs = [{"home": "Kampvinder (1=Real Madrid X=Uafgjort 2=Alaves)", "away": None, "signs": "1X2",
           "crowd": [88, 5, 7], "trend": [84, 9, 7], "win": 2},
          {"home": "1.halvleg (1=Real Madrid X=Uafgjort 2=Alaves)", "away": None, "signs": "1X2",
           "crowd": [63, 27, 10], "trend": [27, 45, 28], "win": 2}]
    s = tr.summary([tr.normalise(coupon(name="Real Madrid - Alaves", game="Tips 8", pool="10.480,00",
                                        prizes=[(2, 1, "10.000,00")], matches=qs))])[0]
    assert s["one_match"] and s["rows_sold"] is None and s["payback"] is None and s["sole_guarantee"] == 10000


def test_a_big_pool_is_not_taken_for_a_guarantee():
    rs = [tr.normalise(coupon(game="Tips 13", name="Lørdagstips", pool="547.636,00", prizes=[(2, 2, "123.275,50")]))]
    assert tr.summary(rs)[0]["pool_guarantee"] is None


def test_the_guarantee_is_read_from_what_the_winners_shared():
    # The page's pool total can disagree; 4 x 1,875 = 7,500 was the guaranteed pool.
    rs = [tr.normalise(coupon(pool="5.625,00", prizes=[(2, 4, "1.875,00")])),
          tr.normalise(coupon(date="søn, 29 nov 2026, 00:25", pool="7.826,00", prizes=[(2, 13, "602,00")]))]
    assert tr.summary(rs)[0]["pool_guarantee"] == 7500


def test_rows_sold_are_not_estimated_for_tips_13():
    m = coupon()["matches"] * 7  # 14 matches
    s = tr.summary([tr.normalise(coupon(game="Tips 13", name="Lørdagstips", prizes=[(13, 2, "1.000,00")],
                                        matches=m[:13]))])[0]
    assert s["rows_sold"] is None


def logged(coupon_signs, game="Tips 5", name="Nattens kampe", teams=(("A", "B"), ("C", "D")), id=1):
    return {"id": id, "game": game, "name": name, "coupon": coupon_signs, "received": None,
            "matches": [{"home": h, "away": a} for h, a in teams]}


def test_a_played_coupon_is_settled_from_the_results():
    r = tr.normalise(coupon(prizes=[(2, 13, "602,00")]))  # results X, 1
    assert tr.settlements([r], [logged(["X2", "1"])]) == [(1, ["X", "1"], 602.0)]
    assert tr.settlements([r], [logged(["1", "1"])]) == [(1, ["X", "1"], 0.0)]


def test_every_prize_group_a_coupon_reaches_is_paid():
    # Tips 8 style: 2 right pays 100, 1 right pays 10; rows X1 (2 right) and 21 (1 right) and X2 (1 right).
    r = tr.normalise(coupon(prizes=[(2, 1, "100,00"), (1, 50, "10,00")]))
    assert tr.settlements([r], [logged(["X2", "12"])]) == [(1, ["X", "1"], 100.0 + 10 + 10)]


def test_only_the_same_coupon_settles_it():
    r = tr.normalise(coupon())
    assert tr.settlements([r], [logged(["X", "1"], teams=(("A", "B"), ("E", "F")))]) == []
    assert tr.settlements([r], [logged(["X", "1"], game="Tips 6")]) == []
    assert tr.settlements([r], [{**logged(["X", "1"]), "received": 0.0}]) == []
    # Names match without regard to case and spaces.
    assert tr.settlements([r], [logged(["X", "1"], teams=(("a ", "B"), ("C", " d")))])[0][1] == ["X", "1"]


def test_a_match_without_a_result_waits():
    m = coupon()["matches"]
    m[1] = {**m[1], "win": -1}
    assert tr.settlements([tr.normalise(coupon(matches=m))], [logged(["X", "1"])]) == []
