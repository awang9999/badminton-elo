import csv
from pathlib import Path

import pytest

from app.db import get_connection, init_db
from app.ingest import ingest_csv, normalize_name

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


def write_csv(tmp_path, rows, name="m.csv", header=None):
    p = tmp_path / name
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header or HEADER)
        w.writerows(rows)
    return p


def test_valid_sample(conn):
    rep = ingest_csv(conn, Path("data/sample.csv").resolve())
    assert rep.ok, rep.errors
    assert rep.rows_ingested == 6
    n_players = conn.execute("SELECT COUNT(*) FROM players").fetchone()[0]
    assert n_players == 6  # six distinct players, each at a single school
    assert rep.rows_read == 6


def test_normalize_name():
    assert normalize_name("  Asha   Verma ") == "asha verma"


def test_seed_column_parsed(tmp_path, conn):
    header = HEADER + ["seed"]
    p = write_csv(tmp_path, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1", "2"],
        ["2026-01-02", "boys_singles", "C", "", "S", "D", "", "S", "21-10", "21-10", "", "1", ""],
    ], header=header)
    ingest_csv(conn, p)
    seeds = [r["seed"] for r in conn.execute("SELECT seed FROM matches ORDER BY id")]
    assert seeds == [2, None]


def test_no_seed_column_is_null(tmp_path, conn):
    p = write_csv(tmp_path, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1"],
    ])
    ingest_csv(conn, p)
    seed = conn.execute("SELECT seed FROM matches").fetchone()["seed"]
    assert seed is None


def test_invalid_seed_rejected(tmp_path, conn):
    header = HEADER + ["seed"]
    p = write_csv(tmp_path, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1", "4"],
    ], header=header)
    rep = ingest_csv(conn, p)
    assert not rep.ok
    assert any("seed" in e for e in rep.errors)


def test_tier_column_parsed(tmp_path, conn):
    header = HEADER + ["tier"]
    p = write_csv(tmp_path, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1", "NorCal"],
        ["2026-01-02", "boys_singles", "C", "", "S", "D", "", "S", "21-10", "21-10", "", "1", ""],
    ], header=header)
    ingest_csv(conn, p)
    rows = conn.execute("SELECT seed, tier FROM matches ORDER BY id").fetchall()
    assert rows[0]["seed"] is None and rows[0]["tier"] == "norcal"
    assert rows[1]["tier"] is None


def test_invalid_tier_rejected(tmp_path, conn):
    header = HEADER + ["tier"]
    p = write_csv(tmp_path, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1", "wcal"],
    ], header=header)
    rep = ingest_csv(conn, p)
    assert not rep.ok
    assert any("tier" in e for e in rep.errors)


def test_match_stores_team_schools(tmp_path, conn):
    # The schools reported on the row are kept on the match itself, not just
    # on the player records.
    p = write_csv(tmp_path, [
        ["2026-01-01", "boys_singles", "A", "", "West", "B", "", "East",
         "21-10", "21-10", "", "1"],
    ])
    ingest_csv(conn, p)
    row = conn.execute(
        "SELECT team1_school, team2_school FROM matches").fetchone()
    assert row["team1_school"] == "West" and row["team2_school"] == "East"


def test_doubles_missing_player2_allowed(tmp_path, conn):
    # A doubles teammate whose name was never reported: stored as missing,
    # the match still counts.
    p = write_csv(tmp_path, [
        ["2026-01-01", "boys_doubles", "A", "B", "S", "C", "", "S", "21-10", "21-10", "", "1"],
    ])
    rep = ingest_csv(conn, p)
    assert rep.ok, rep.errors
    row = conn.execute("SELECT team1_p2, team2_p2 FROM matches").fetchone()
    assert row["team1_p2"] is not None and row["team2_p2"] is None


def test_seed_and_tier_mutually_exclusive(tmp_path, conn):
    header = HEADER + ["seed", "tier"]
    p = write_csv(tmp_path, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1", "1", "pals"],
    ], header=header)
    rep = ingest_csv(conn, p)
    assert not rep.ok
    assert any("not both" in e for e in rep.errors)


def test_missing_columns(tmp_path, conn):
    p = tmp_path / "bad.csv"
    p.write_text("date,category\n2026-01-01,singles\n")
    rep = ingest_csv(conn, p)
    assert not rep.ok
    assert any("missing columns" in e for e in rep.errors)


def test_invalid_rows_reported_and_good_rows_ingested(tmp_path, conn):
    p = write_csv(tmp_path, [
        # bad date
        ["2026-13-40", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1"],
        # bad category
        ["2026-01-01", "triples", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1"],
        # equal score
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-21", "21-10", "", "1"],
        # win by less than 2 below cap
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "22-21", "21-10", "", "1"],
        # 30-cap valid (30-29)
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "30-29", "21-15", "", "1"],
        # doubles missing second player — allowed now: stored as missing
        ["2026-01-01", "boys_doubles", "A", "", "S", "B", "C", "S", "21-10", "21-10", "", "1"],
        # valid row
        ["2026-01-02", "boys_singles", "A", "", "S", "B", "", "S", "21-15", "21-18", "", "2"],
    ])
    rep = ingest_csv(conn, p)
    assert not rep.ok
    assert rep.rows_ingested == 3  # the 30-29 row, the short doubles row, the final valid row
    assert len(rep.errors) == 4


def test_result_only_match(tmp_path, conn):
    # Scores not reported: a match with all game fields empty is allowed.
    p = write_csv(tmp_path, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "", "", "", "1"],
    ])
    rep = ingest_csv(conn, p)
    assert rep.ok, rep.errors
    assert rep.rows_ingested == 1
    row = conn.execute("SELECT g1, g2, g3, winning_team FROM matches").fetchone()
    assert row["g1"] is None and row["g2"] is None and row["g3"] is None
    assert row["winning_team"] == 1


def test_incomplete_scores_rejected(tmp_path, conn):
    # One game score present but not both: rejected.
    p = write_csv(tmp_path, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "", "", "1"],
    ])
    rep = ingest_csv(conn, p)
    assert not rep.ok
    assert any("incomplete scores" in e for e in rep.errors)


def test_idempotent_reingest(tmp_path, conn):
    p = write_csv(tmp_path, [
        ["2026-01-01", "boys_singles", "A", "", "S", "B", "", "S", "21-10", "21-10", "", "1"],
    ])
    ingest_csv(conn, p)
    ingest_csv(conn, p)
    n = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    assert n == 1


def test_player_identity_is_name_plus_school(tmp_path, conn):
    # Same name at two schools = two different players.
    p = write_csv(tmp_path, [
        ["2026-01-01", "boys_singles", "Justin Li", "", "Westmoor", "B", "", "S", "21-10", "21-10", "", "1"],
        ["2026-02-01", "boys_singles", "Justin Li", "", "South San Francisco", "B", "", "S", "21-10", "21-10", "", "1"],
    ])
    ingest_csv(conn, p)
    schools = [r["school"] for r in conn.execute(
        "SELECT school FROM players WHERE name_key = 'justin li' ORDER BY school")]
    assert schools == ["South San Francisco", "Westmoor"]

    # Same name at the same school, differing only in case/spacing = one player.
    p2 = write_csv(tmp_path, [
        ["2026-03-01", "boys_singles", "  justin   LI ", "", "westmoor", "B", "", "S", "21-10", "21-10", "", "1"],
    ], name="b.csv")
    ingest_csv(conn, p2)
    n = conn.execute(
        "SELECT COUNT(*) FROM players WHERE name_key = 'justin li' AND school_key = 'westmoor'"
    ).fetchone()[0]
    assert n == 1