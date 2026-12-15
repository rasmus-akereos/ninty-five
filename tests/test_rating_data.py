from pathlib import Path

import numpy as np
import pytest

from ninety_five import rating_data as rd

MAIN_HEAD = "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,FTR,PSCH,PSCD,PSCA,B365CH,B365CD,B365CA,AvgCH,AvgCD,AvgCA\n"


def _main(tmp_path, name, rows):
    # real files start with a UTF-8 byte-order mark, read back as latin-1
    (tmp_path / name).write_bytes(b"\xef\xbb\xbf" + (MAIN_HEAD + "".join(r + "\n" for r in rows)).encode())


def test_main_file_with_bom_and_season_from_name(tmp_path):
    _main(tmp_path, "E0_2324.csv", ["E0,12/08/2023,Arsenal,Forest,2,1,H,1.3,5.5,10,1.28,5.2,9.5,1.29,5.3,9.8"])
    m = rd.load_matches(tmp_path)
    r = m.iloc[0]
    assert (r.season, r.league, r.chain, r.tier, r.soft_src) == ("2023-24", "E0", "ENG", 0, "B365")
    assert (r.home, r.away, r.hg, r.ag) == ("Arsenal", "Forest", 2, 1)
    assert (r.ph, r.sh) == (1.3, 1.28)


def test_single_file_league_uses_average_when_bet365_missing(tmp_path):
    (tmp_path / "DNK.csv").write_text(
        "Country,League,Season,Date,Time,Home,Away,HG,AG,Res,PSCH,PSCD,PSCA,AvgCH,AvgCD,AvgCA,B365CH,B365CD,B365CA\n"
        "Denmark,Superliga,2014/2015,18/07/2014,18:00,FCK,Brondby,1,1,D,2.0,3.4,3.9,1.95,3.3,3.8,,,\n",
        encoding="latin-1")
    r = rd.load_matches(tmp_path).iloc[0]
    assert (r.season, r.soft_src, r.chain, r.league, r.tier) == ("2014-15", "Avg", "DNK", "DNK", 0)
    assert r.sh == 1.95


def test_rows_without_result_dropped(tmp_path):
    _main(tmp_path, "E0_2324.csv", ["E0,12/08/2023,A,B,2,1,H,2,3,4,2,3,4,2,3,4",
                                    "E0,13/08/2023,C,D,,,,2,3,4,2,3,4,2,3,4"])
    assert len(rd.load_matches(tmp_path)) == 1


def test_test_seasons_need_an_earlier_season_and_pinnacle(tmp_path):
    priced = "2,3,4,2,3,4,2,3,4"
    _main(tmp_path, "E2_2324.csv", [f"E2,12/08/2023,A,B,1,0,H,{priced}"])
    _main(tmp_path, "E2_2425.csv", [f"E2,12/08/2024,A,B,1,0,H,{priced}"])
    _main(tmp_path, "E2_2526.csv", [f"E2,12/08/2025,A,B,1,0,H,{priced}", "E2,12/09/2025,A,B,1,0,H,,,,2,3,4,2,3,4"])
    _main(tmp_path, "E2_2627.csv", ["E2,12/08/2026,A,B,1,0,H,,,,2,3,4,2,3,4"])
    assert rd.test_seasons(rd.load_matches(tmp_path)) == {"E2": ["2024-25", "2025-26"]}


def test_chain_of():
    assert rd.chain_of("E3") == "ENG" and rd.chain_of("SP2") == "ESP" and rd.chain_of("NOR") == "NOR"


@pytest.mark.skipif(not Path("data/E0_2425.csv").exists(), reason="no season files")
def test_real_files_load():
    m = rd.load_matches(Path("data"))
    assert m.league.nunique() == 27
    assert len(m) > 40_000
    e0 = m[(m.league == "E0") & (m.season == "2024-25")]
    assert len(e0) == 380 and e0.ph.notna().all()


def test_single_file_leagues_start_testing_after_two_seasons(tmp_path):
    head = "Country,League,Season,Date,Time,Home,Away,HG,AG,Res,PSCH,PSCD,PSCA,AvgCH,AvgCD,AvgCA\n"
    rows = "".join(f"Norway,Eliteserien,{y},01/05/{y},18:00,A,B,1,0,H,2,3,4,2,3,4\n" for y in (2012, 2013, 2014))
    (tmp_path / "NOR.csv").write_text(head + rows, encoding="latin-1")
    assert rd.test_seasons(rd.load_matches(tmp_path)) == {"NOR": ["2014"]}


def test_season_order_for_both_single_file_formats(tmp_path):
    head = "Country,League,Season,Date,Time,Home,Away,HG,AG,Res,PSCH,PSCD,PSCA,AvgCH,AvgCD,AvgCA\n"
    rows = "".join(f"Denmark,Superliga,{y}/{y + 1},01/09/{y},18:00,A,B,1,0,H,2,3,4,2,3,4\n" for y in (2012, 2013, 2014))
    (tmp_path / "DNK.csv").write_text(head + rows, encoding="latin-1")
    assert rd.test_seasons(rd.load_matches(tmp_path)) == {"DNK": ["2014-15"]}


def test_extra_prices_and_kickoff_time_loaded(tmp_path):
    head = ("Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,B365H,B365D,B365A,PSH,PSD,PSA,MaxH,MaxD,MaxA,AvgH,AvgD,AvgA,"
            "B365>2.5,B365<2.5,P>2.5,P<2.5,B365C>2.5,B365C<2.5,PC>2.5,PC<2.5,AHCh,B365CAHH,B365CAHA,PCAHH,PCAHA,"
            "PSCH,PSCD,PSCA,B365CH,B365CD,B365CA\n")
    row = "E0,12/08/2023,15:00,A,B,2,1,2.1,3.4,3.5,2.15,3.5,3.6,2.3,3.7,3.9,2.12,3.45,3.55,1.9,1.95,1.92,1.98,1.85,2.0,1.88,2.02,-0.25,1.95,1.9,1.97,1.93,2.0,3.5,3.8,1.95,3.4,3.7\n"
    (tmp_path / "E0_2324.csv").write_text(head + row, encoding="latin-1")
    r = rd.load_matches(tmp_path).iloc[0]
    assert (r.b_h, r.p_a, r.mx_d, r.av_h) == (2.1, 3.6, 3.7, 2.12)
    assert (r.o_b, r.u_p, r.oc_b, r.uc_p) == (1.9, 1.98, 1.85, 2.02)
    assert (r.ahc, r.ahc_b_h, r.ahc_p_a) == (-0.25, 1.95, 1.93)
    assert r.time == "15:00"


def test_single_file_leagues_have_no_early_prices(tmp_path):
    (tmp_path / "DNK.csv").write_text(
        "Country,League,Season,Date,Time,Home,Away,HG,AG,Res,PSCH,PSCD,PSCA,AvgCH,AvgCD,AvgCA\n"
        "Denmark,Superliga,2014/2015,18/07/2014,18:00,FCK,Brondby,1,1,D,2.0,3.4,3.9,1.95,3.3,3.8\n", encoding="latin-1")
    r = rd.load_matches(tmp_path).iloc[0]
    assert np.isnan(r.b_h) and np.isnan(r.oc_b) and np.isnan(r.ahc)
