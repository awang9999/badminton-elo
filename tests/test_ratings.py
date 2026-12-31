import csv
from pathlib import Path

import pytest

from app.db import get_connection, init_db
from app.ingest import ingest_csv
from app.ratings import (
    COMPOSITE_WEIGHTS,
    START_RATING,
    composite_rating,
    expected_score,
    get_ratings_by_player,
    get_wl_records,
    recompute_all,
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


def test_singles_hand_computed(tmp_path, conn):
    # Equal ratings: winner gains K*0.5 = 16, loser loses 16.
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1"],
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
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1"],
        ["2026-01-02", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1"],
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
        ["2026-01-01", "boys_doubles", "A", "B", "S", "C", "D", "S", "21-10", "21-10", "", "1"],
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
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1"],
        ["2026-01-02", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1"],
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
    expected = (1600 * 0.2 + 1400 * 0.15) / 0.35
    assert comp == pytest.approx(expected)
    assert composite_rating({}) is None


def test_wl_records(tmp_path, conn):
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1"],
        ["2026-01-02", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "2"],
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