import csv

import pytest
from fastapi.testclient import TestClient

import app.db as db_module
from app.ingest import (
    detect_kind,
    ingest_auto,
    ingest_meets_csv,
    ingest_placings_csv,
)
from app.main import app as fastapi_app

MEET_HEADER = ["date", "venue", "school_a", "school_b", "score_a", "score_b", "winner", "note"]
PLACING_HEADER = ["date", "category", "school", "player1", "player2", "placement"]
MATCH_HEADER = [
    "date", "category",
    "team1_player1", "team1_player2", "team1_school",
    "team2_player1", "team2_player2", "team2_school",
    "game1", "game2", "game3", "winning_team",
]


@pytest.fixture
def conn(tmp_path):
    c = db_module.get_connection(tmp_path / "test.db")
    db_module.init_db(c)
    yield c
    c.close()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "routes.db")
    with TestClient(fastapi_app) as c:
        yield c


def write_csv(tmp_path, header, rows, name="x.csv"):
    p = tmp_path / name
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return p


def test_detect_kind():
    assert detect_kind(MEET_HEADER) == "meets"
    assert detect_kind(PLACING_HEADER) == "placings"
    assert detect_kind(MATCH_HEADER) == "matches"
    assert detect_kind(["date", "venue", "school_a", "school_b"]) == "meets"


def test_ingest_auto_dispatch(tmp_path, conn):
    p = write_csv(tmp_path, MEET_HEADER, [
        ["2026-03-17", "Westmoor", "Westmoor", "Aragon", "16", "14", "Westmoor", ""],
    ])
    rep = ingest_auto(conn, p)
    assert rep.kind == "meets"
    assert rep.ok and rep.rows_ingested == 1


def test_meets_ingest_and_idempotent(tmp_path, conn):
    p = write_csv(tmp_path, MEET_HEADER, [
        ["2026-03-17", "Westmoor", "Westmoor", "Aragon", "16", "14", "Westmoor", ""],
        ["2026-03-17", "Mills", "San Mateo", "Mills", "19", "11", "San Mateo", "rescheduled"],
    ], name="meets.csv")
    rep = ingest_meets_csv(conn, p)
    assert rep.ok, rep.errors
    assert rep.rows_ingested == 2
    # Re-ingesting the same file replaces, not duplicates.
    ingest_meets_csv(conn, p)
    n = conn.execute("SELECT COUNT(*) FROM meets").fetchone()[0]
    assert n == 2


def test_meets_validation(tmp_path, conn):
    p = write_csv(tmp_path, MEET_HEADER, [
        # bad date
        ["2026-13-40", "", "A", "B", "", "", "", ""],
        # winner not one of the schools
        ["2026-03-17", "", "A", "B", "5", "3", "C", ""],
        # non-numeric score
        ["2026-03-17", "", "A", "B", "five", "3", "", ""],
        # missing school_b
        ["2026-03-17", "", "A", "", "", "", "", ""],
        # valid row with no scores (allowed)
        ["2026-03-17", "", "A", "B", "", "", "", ""],
    ], name="meets.csv")
    rep = ingest_meets_csv(conn, p)
    assert not rep.ok
    assert rep.rows_ingested == 1  # only the last row
    assert len(rep.errors) == 4


def test_placings_ingest_singles_and_doubles(tmp_path, conn):
    p = write_csv(tmp_path, PLACING_HEADER, [
        ["2026-05-16", "boys_singles", "Milpitas", "Nidhal Kadamba", "", "1"],
        ["2026-05-16", "boys_doubles", "Gunn", "Arden Lee", "Stanley Xing", "1"],
    ], name="placings.csv")
    rep = ingest_placings_csv(conn, p)
    assert rep.ok, rep.errors
    assert rep.rows_ingested == 2
    assert rep.players_created == 3  # 1 singles + 2 doubles
    n = conn.execute("SELECT COUNT(*) FROM placings").fetchone()[0]
    assert n == 2
    # Doubles placing links both players.
    names = set()
    for r in conn.execute(
            """SELECT p1.name, p2.name FROM placings pl
               JOIN players p1 ON p1.id = pl.player1_id
               JOIN players p2 ON p2.id = pl.player2_id"""):
        names.update([r[0], r[1]])
    assert names == {"Arden Lee", "Stanley Xing"}


def test_placings_validation(tmp_path, conn):
    p = write_csv(tmp_path, PLACING_HEADER, [
        # doubles missing player2
        ["2026-05-16", "girls_doubles", "S", "A", "", "1"],
        # singles with player2
        ["2026-05-16", "boys_singles", "S", "A", "B", "2"],
        # bad placement
        ["2026-05-16", "boys_singles", "S", "A", "", "0"],
        # bad category
        ["2026-05-16", "triples", "S", "A", "", "1"],
        # valid
        ["2026-05-16", "girls_singles", "S", "A", "", "3"],
    ], name="placings.csv")
    rep = ingest_placings_csv(conn, p)
    assert not rep.ok
    assert rep.rows_ingested == 1
    assert len(rep.errors) == 4


def test_placings_duplicate_warning(tmp_path, conn):
    p1 = write_csv(tmp_path, PLACING_HEADER, [
        ["2026-05-16", "girls_singles", "C", "Bianca Iong", "", "1"],
    ], name="a.csv")
    rep1 = ingest_placings_csv(conn, p1)
    assert rep1.warnings == []
    p2 = write_csv(tmp_path, PLACING_HEADER, [
        ["2026-05-17", "girls_singles", "C", "Bianca Long", "", "2"],
    ], name="b.csv")
    rep2 = ingest_placings_csv(conn, p2)
    assert any("Bianca Iong" in w for w in rep2.warnings)


def test_ingest_auto_detects_placings(tmp_path, conn):
    p = write_csv(tmp_path, PLACING_HEADER, [
        ["2026-05-16", "boys_singles", "Milpitas", "Nidhal Kadamba", "", "1"],
    ])
    rep = ingest_auto(conn, p)
    assert rep.kind == "placings"
    assert rep.ok


def test_upload_autodetects_meets(client, tmp_path):
    content = (
        "date,venue,school_a,school_b,score_a,score_b,winner,note\n"
        "2026-03-17,Westmoor,Westmoor,Aragon,16,14,Westmoor,\n"
    )
    r = client.post("/ingest", files={"file": ("meets.csv", content, "text/csv")})
    assert r.status_code == 200
    assert "1 of 1 meets" in r.text
    page = client.get("/meets")
    assert page.status_code == 200
    assert "Westmoor" in page.text
    assert "16–14" in page.text


def test_player_page_shows_placings(client):
    content = (
        "date,category,school,player1,player2,placement\n"
        "2026-05-16,boys_singles,Burlingame,Alvin Ho,,6\n"
    )
    r = client.post("/ingest", files={"file": ("placings.csv", content, "text/csv")})
    assert r.status_code == 200
    assert "1 of 1 placings" in r.text
    # Find Alvin Ho's id and check his player page.
    conn = db_module.get_connection()
    pid = conn.execute("SELECT id FROM players WHERE name_key = 'alvin ho'").fetchone()["id"]
    conn.close()
    page = client.get(f"/players/{pid}")
    assert page.status_code == 200
    assert "Tournament placings" in page.text
    assert "6th" in page.text


def test_meets_empty_state(client):
    page = client.get("/meets")
    assert page.status_code == 200
    # Sample startup data has no meets.
    assert "No meets recorded yet" in page.text


def test_schools_page(client):
    # Startup ingests sample.csv (North/South players with ratings).
    content = (
        "date,venue,school_a,school_b,score_a,score_b,winner,note\n"
        "2026-01-20,,North,South,20,10,North,\n"
        "2026-01-21,,North,South,,,\n"  # no winner -> must not count
    )
    r = client.post("/ingest", files={"file": ("meets.csv", content, "text/csv")})
    assert r.status_code == 200

    page = client.get("/schools")
    assert page.status_code == 200
    assert "North" in page.text and "South" in page.text
    # North won one meet, lost none; the winner-less meet is ignored.
    assert "1–0" in page.text
    assert "0–1" in page.text

    # Avg composite + top player agree with values computed from the DB.
    from app.ratings import composite_rating, get_ratings_by_player
    conn = db_module.get_connection()
    ratings = get_ratings_by_player(conn)
    players = conn.execute("SELECT id, name, school FROM players").fetchall()
    conn.close()
    north_comps = [c for p in players if p["school"] == "North"
                   if (c := composite_rating(ratings.get(p["id"], {}))) is not None]
    assert north_comps
    assert str(round(sum(north_comps) / len(north_comps), 1)) in page.text
    top_north = max((p for p in players if p["school"] == "North"),
                    key=lambda p: composite_rating(ratings.get(p["id"], {})) or -1)
    assert top_north["name"] in page.text