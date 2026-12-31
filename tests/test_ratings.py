import csv
from pathlib import Path

import pytest

from app.db import get_connection, init_db
from app.ingest import ingest_csv
from app.ratings import (
    START_RATING,
    composite_rating,
    dominance_factor,
    expected_score,
    get_ratings_by_player,
    get_wl_records,
    recompute_all,
    seed_weight,
)

HEADER = [
    "date", "category",
    "team1_player1", "team1_player2", "team1_school",
    "team2_player1", "team2_player2", "team2_school",
    "game1", "game2", "game3", "winning_team",
]


@pytest.fixture
def conn(tmp_path):
    c = get_connection(tmp_path / "test.db")
    init_db(c)
    yield c
    c.close()


def write_and_ingest(tmp_path, conn, rows):
    p = tmp_path / "m.csv"
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(rows)
    return ingest_csv(conn, p)


def test_expected_score_symmetry():
    assert expected_score(1500, 1500) == 0.5
    assert expected_score(1600, 1400) > 0.5
    assert abs(expected_score(1500, 1500) + expected_score(1500, 1500) - 1.0) < 1e-9


def test_seed_weighting(tmp_path, conn):
    # Lineup seed scales the rating delta: 1st full, 2nd 2/3, 3rd 1/3.
    header = HEADER + ["seed"]
    p = tmp_path / "seeded.csv"
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for i, (winner, loser, seed) in enumerate([
            ("A", "B", "1"), ("C", "D", "2"), ("E", "F", "3"), ("G", "H", ""),
        ]):
            w.writerow([f"2026-01-0{i + 1}", "boys_singles", winner, "", "S",
                        loser, "", "S", "21-13", "21-14", "", "1", seed])
    ingest_csv(conn, p)
    recompute_all(conn)
    ratings = get_ratings_by_player(conn)
    # Players are created in row order (A=1..H=8); each match is against an
    # equal-rated opponent, so the winner gains K * W * 0.5.
    assert ratings[1]["boys_singles"] == pytest.approx(1500 + 32 * 1.0 * 0.5)
    assert ratings[2]["boys_singles"] == pytest.approx(1500 - 32 * 1.0 * 0.5)
    assert ratings[3]["boys_singles"] == pytest.approx(1500 + 32 * (2 / 3) * 0.5)
    assert ratings[4]["boys_singles"] == pytest.approx(1500 - 32 * (2 / 3) * 0.5)
    assert ratings[5]["boys_singles"] == pytest.approx(1500 + 32 * (1 / 3) * 0.5)
    assert ratings[6]["boys_singles"] == pytest.approx(1500 - 32 * (1 / 3) * 0.5)
    # Empty seed = unknown lineup = full weight.
    assert ratings[7]["boys_singles"] == pytest.approx(1516.0)
    assert ratings[8]["boys_singles"] == pytest.approx(1484.0)


def test_seed_weighting_doubles(tmp_path, conn):
    header = HEADER + ["seed"]
    p = tmp_path / "seeded_d.csv"
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerow(["2026-01-01", "boys_doubles", "A", "B", "S", "C", "D", "S",
                    "21-13", "21-14", "", "1", "2"])
    ingest_csv(conn, p)
    recompute_all(conn)
    ratings = get_ratings_by_player(conn)
    delta = 32 * (2 / 3) * 0.5
    assert ratings[1]["boys_doubles"] == pytest.approx(1500 + delta)
    assert ratings[2]["boys_doubles"] == pytest.approx(1500 + delta)
    assert ratings[3]["boys_doubles"] == pytest.approx(1500 - delta)
    assert ratings[4]["boys_doubles"] == pytest.approx(1500 - delta)


def test_two_against_one_doubles(tmp_path, conn):
    # Short-handed doubles team: the side of one is represented by that
    # player's rating alone; both opponents update against the pair average.
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "boys_doubles", "A", "B", "S", "C", "", "S", "21-13", "21-14", "", "1"],
    ])
    recompute_all(conn)
    ratings = get_ratings_by_player(conn)
    delta = 32 * 0.5  # equal ratings, no seed -> full weight
    assert ratings[1]["boys_doubles"] == pytest.approx(1500 + delta)
    assert ratings[2]["boys_doubles"] == pytest.approx(1500 + delta)
    assert ratings[3]["boys_doubles"] == pytest.approx(1500 - delta)
    wl = get_wl_records(conn)
    assert wl[1]["boys_doubles"] == (1, 0)
    assert wl[2]["boys_doubles"] == (1, 0)
    assert wl[3]["boys_doubles"] == (0, 1)


def test_seed_weight_helper():
    assert seed_weight(1) == 1.0
    assert seed_weight(2) == pytest.approx(2 / 3)
    assert seed_weight(3) == pytest.approx(1 / 3)
    assert seed_weight(None) == 1.0


def _tier_ratings(tmp_path, conn, rows):
    p = tmp_path / "tier.csv"
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER + ["seed", "tier"])
        w.writerows(rows)
    ingest_csv(conn, p)
    recompute_all(conn)
    return {r["name"]: r["rating"] for r in conn.execute(
        "SELECT p.name, r.rating FROM ratings r JOIN players p ON p.id = r.player_id")}


def test_tier_match_asymmetric_weights(tmp_path, conn):
    # CCS invitational (level 2, x1.2/x0.8) at equal ratings: the win is
    # amplified (1.2 × 16 = 19.2) and the loss dampened (0.8 × 16 = 12.8).
    got = _tier_ratings(tmp_path, conn, [
        ["2026-01-01", "boys_singles", "A Win", "", "X",
         "B Loss", "", "X", "21-13", "21-14", "", "1", "", "ccs"],
    ])
    assert got["A Win"] == pytest.approx(1519.2)
    assert got["B Loss"] == pytest.approx(1487.2)


def test_tier_weights_scale_with_level(tmp_path, conn):
    # NorCal > CCS > PALs > league: each level shifts win +0.1 / loss -0.1.
    # At equal ratings (E = 0.5, base move 16):
    #   PALs (1.1/0.9):   win +17.6, loss -14.4
    #   NorCal (1.3/0.7): win +20.8, loss -11.2
    got = _tier_ratings(tmp_path, conn, [
        ["2026-01-01", "boys_singles", "P Win", "", "X",
         "Q Loss", "", "X", "21-13", "21-14", "", "1", "", "pals"],
        ["2026-01-02", "boys_singles", "R Win", "", "X",
         "S Loss", "", "X", "21-13", "21-14", "", "1", "", "norcal"],
    ])
    assert got["P Win"] == pytest.approx(1517.6)
    assert got["Q Loss"] == pytest.approx(1485.6)
    assert got["R Win"] == pytest.approx(1520.8)
    assert got["S Loss"] == pytest.approx(1488.8)


def test_untiered_matches_stay_symmetric(tmp_path, conn):
    # No seed, no tier: full weight both sides — winner +16, loser −16.
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "boys_singles", "C One", "", "X", "D One", "", "X",
         "21-13", "21-14", "", "1"],
    ])
    recompute_all(conn)
    got = {r["name"]: r["rating"] for r in conn.execute(
        "SELECT p.name, r.rating FROM ratings r JOIN players p ON p.id = r.player_id")}
    assert got["C One"] == pytest.approx(1516.0)
    assert got["D One"] == pytest.approx(1484.0)


def test_singles_hand_computed(tmp_path, conn):
    # Equal ratings: winner gains K*0.5 = 16, loser loses 16.
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-13", "21-14", "", "1"],
    ])
    recompute_all(conn)
    ratings = get_ratings_by_player(conn)
    a = [r for pid, r in ratings.items() if pid == 1][0]["boys_singles"]
    b = [r for pid, r in ratings.items() if pid == 2][0]["boys_singles"]
    assert a == pytest.approx(1516.0)
    assert b == pytest.approx(1484.0)


def test_singles_upset_bigger_gain(tmp_path, conn):
    # A wins twice. First win: +16 (even). Second win vs higher-rated B: smaller gain.
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-13", "21-14", "", "1"],
        ["2026-01-02", "boys_singles", "A", "", "S", "B", "", "S", "21-13", "21-14", "", "1"],
    ])
    recompute_all(conn)
    ratings = get_ratings_by_player(conn)
    a_rating = next(r["boys_singles"] for pid, r in ratings.items() if pid == 1)
    b_rating = next(r["boys_singles"] for pid, r in ratings.items() if pid == 2)
    assert a_rating > 1500 + 16          # won both
    assert a_rating < 1500 + 32          # second gain smaller than first (opp rated up)
    assert a_rating > b_rating


def test_doubles_symmetry(tmp_path, conn):
    # Both teams start at 1500: winners +16 each, losers -16 each.
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "boys_doubles", "A", "B", "S", "C", "D", "S", "21-13", "21-14", "", "1"],
    ])
    recompute_all(conn)
    ratings = get_ratings_by_player(conn)
    by_name = {}
    for pid, cats in ratings.items():
        by_name[pid] = cats["boys_doubles"]
    assert by_name[1] == pytest.approx(1516.0)  # A
    assert by_name[2] == pytest.approx(1516.0)  # B
    assert by_name[3] == pytest.approx(1484.0)  # C
    assert by_name[4] == pytest.approx(1484.0)  # D


def test_history_snapshots(tmp_path, conn):
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-13", "21-14", "", "1"],
        ["2026-01-02", "boys_singles", "A", "", "S", "B", "", "S", "21-13", "21-14", "", "1"],
    ])
    recompute_all(conn)
    rows = conn.execute(
        "SELECT category, rating FROM rating_history WHERE player_id = 1 ORDER BY date"
    ).fetchall()
    assert len(rows) == 2
    assert rows[0]["rating"] < rows[1]["rating"]  # won both


def test_composite_renormalization():
    # Only singles played -> composite equals singles rating (weight 1.0 after renorm).
    assert composite_rating({"boys_singles": 1600.0}) == pytest.approx(1600.0)
    # Two categories: weighted by renormalized weights.
    comp = composite_rating({"boys_singles": 1600.0, "boys_doubles": 1400.0})
    expected = (1600 * 0.4 + 1400 * 0.3) / 0.7  # boys' 40:30 weights, renormalized
    assert comp == pytest.approx(expected)
    assert composite_rating({}) is None


def test_composite_gender_eligibility():
    # Boys: BS/BD/MX at 40:30:30 — the full weight budget across eligible events.
    comp = composite_rating({"boys_singles": 1600.0, "boys_doubles": 1500.0,
                             "mixed_doubles": 1550.0})
    assert comp == pytest.approx(0.4 * 1600 + 0.3 * 1500 + 0.3 * 1550)
    # Girls mirror with their own events.
    comp = composite_rating({"girls_singles": 1600.0, "girls_doubles": 1500.0,
                             "mixed_doubles": 1550.0})
    assert comp == pytest.approx(0.4 * 1600 + 0.3 * 1500 + 0.3 * 1550)
    # MX-only player: composite is the MX rating.
    assert composite_rating({"mixed_doubles": 1520.0}) == pytest.approx(1520.0)
    # Data with both boys' and girls' events falls back to blending all present.
    comp = composite_rating({"boys_singles": 1500.0, "girls_singles": 1600.0})
    assert comp == pytest.approx(1550.0)  # equal weights -> plain average


def test_wl_records(tmp_path, conn):
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-13", "21-14", "", "1"],
        ["2026-01-02", "boys_singles", "A", "", "S", "B", "", "S", "21-13", "21-14", "", "2"],
    ])
    wl = get_wl_records(conn)
    assert wl[1]["boys_singles"] == (1, 1)
    assert wl[2]["boys_singles"] == (1, 1)


def test_sample_csv_deterministic(tmp_path, conn):
    rep = ingest_csv(conn, Path("data/sample.csv").resolve())
    assert rep.ok, rep.errors
    recompute_all(conn)
    r1 = get_ratings_by_player(conn)
    recompute_all(conn)
    r2 = get_ratings_by_player(conn)
    assert r1 == r2
    # Every rating starts from START_RATING baseline and stays sane.
    for cats in r1.values():
        for rating in cats.values():
            assert 1300 < rating < 1700

def test_dominance_factor_unit():
    # Result-only / missing scores: face value.
    assert dominance_factor([]) == 1.0
    # Median season margin (+15): factor 1.0.
    assert dominance_factor(["21-13", "21-14"]) == pytest.approx(1.0)
    # Blowout (+32): 1 + (32-15)/40 = 1.425.
    assert dominance_factor(["21-5", "21-5"]) == pytest.approx(1.425)
    # Ceiling clamp: 21-0, 21-0 -> +42 -> 1.675 -> 1.5.
    assert dominance_factor(["21-0", "21-0"]) == pytest.approx(1.5)
    # Nail-biter 2-1 (+2): 0.675.
    assert dominance_factor(["21-19", "19-21", "21-19"]) == pytest.approx(0.675)
    # Floor clamp: winner outscored overall (-2): 0.575 -> 0.6.
    assert dominance_factor(["21-19", "15-21", "21-19"]) == pytest.approx(0.6)


def test_dominance_moves_ratings(tmp_path, conn):
    # Two matches at equal ratings: the blowout moves both sides further.
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S",
         "21-5", "21-5", "", "1"],
        ["2026-01-02", "boys_singles", "C", "", "S", "D", "", "S",
         "21-19", "19-21", "21-19", "1"],
    ])
    recompute_all(conn)
    got = {r["name"]: r["rating"] for r in conn.execute(
        "SELECT p.name, r.rating FROM ratings r JOIN players p ON p.id = r.player_id")}
    # Blowout: factor 1.425 -> winner +22.8, loser -22.8.
    assert got["A"] == pytest.approx(1522.8)
    assert got["B"] == pytest.approx(1477.2)
    # Nail-biter: factor 0.675 -> winner +10.8, loser -10.8.
    assert got["C"] == pytest.approx(1510.8)
    assert got["D"] == pytest.approx(1489.2)
    assert got["A"] - 1500 > got["C"] - 1500  # decisive wins move more


def test_result_only_match_moves_base(tmp_path, conn):
    # No scores reported (walkover/retirement): factor 1.0, base deltas.
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "", "", "", "1"],
    ])
    recompute_all(conn)
    got = {r["name"]: r["rating"] for r in conn.execute(
        "SELECT p.name, r.rating FROM ratings r JOIN players p ON p.id = r.player_id")}
    assert got["A"] == pytest.approx(1516.0)
    assert got["B"] == pytest.approx(1484.0)
