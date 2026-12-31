import csv

import pytest
from fastapi.testclient import TestClient

import app.db as db_module
from app.ingest import ingest_csv, ingest_row
from app.players import MergeError, find_player_by_name, merge_players, merge_preview
from app.ratings import get_ratings_by_player, recompute_all

HEADER = [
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


def write_and_ingest(tmp_path, conn, rows, name="m.csv"):
    p = tmp_path / name
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(rows)
    return ingest_csv(conn, p)


def test_merge_moves_matches_and_recomputes(tmp_path, conn):
    # "Bianca Iong" and "Bianca Long" are the same person, split across two files.
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "girls_singles", "Bianca Iong", "", "C", "Other Guy", "", "S", "21-13", "21-14", "", "1"],
    ], name="a.csv")
    write_and_ingest(tmp_path, conn, [
        ["2026-01-02", "girls_singles", "Bianca Long", "", "C", "Third Guy", "", "S", "21-13", "21-14", "", "1"],
    ], name="b.csv")
    recompute_all(conn)

    iong = find_player_by_name(conn, "Bianca Iong")
    long = find_player_by_name(conn, "Bianca Long")
    assert iong and long and iong["id"] != long["id"]

    result = merge_players(conn, long["id"], iong["id"])
    recompute_all(conn)

    assert result["matches_moved"] == 1
    assert find_player_by_name(conn, "Bianca Long") is None
    # The merged player now has two matches and a higher rating from winning both.
    n = conn.execute(
        """SELECT COUNT(*) FROM matches
           WHERE team1_p1 = ? OR team1_p2 = ? OR team2_p1 = ? OR team2_p2 = ?""",
        (iong["id"],) * 4,
    ).fetchone()[0]
    assert n == 2
    ratings = get_ratings_by_player(conn)[iong["id"]]
    # Won both: first win +16, second win slightly less (opp now rated above 1500 baseline).
    assert 1500 + 16 < ratings["girls_singles"] < 1500 + 32
    # No orphan history rows for the deleted player.
    orphan = conn.execute(
        "SELECT COUNT(*) FROM rating_history WHERE player_id = ?", (long["id"],)
    ).fetchone()[0]
    assert orphan == 0


def test_merge_degenerate_detection(tmp_path, conn):
    # Same person listed on opposing teams in one match -> degenerate after merge.
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "girls_singles", "Bianca Iong", "", "C", "Bianca Long", "", "C", "21-13", "21-14", "", "1"],
    ])
    recompute_all(conn)
    iong = find_player_by_name(conn, "Bianca Iong")
    long = find_player_by_name(conn, "Bianca Long")

    preview = merge_preview(conn, long["id"], iong["id"])
    assert len(preview["degenerate"]) == 1
    assert preview["degenerate"][0]["date"] == "2026-01-01"

    # After merge the self-play match is skipped by the engine, not crashed on.
    merge_players(conn, long["id"], iong["id"])
    summary = recompute_all(conn)
    assert summary["skipped_degenerate"] == 1


def test_merge_validation(tmp_path, conn):
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "girls_singles", "A", "", "S", "B", "", "S", "21-13", "21-14", "", "1"],
    ])
    a = find_player_by_name(conn, "A")
    with pytest.raises(MergeError):
        merge_players(conn, a["id"], a["id"])
    with pytest.raises(MergeError):
        merge_preview(conn, a["id"], 99999)


def test_duplicate_warning_on_ingest(tmp_path, conn):
    report = write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "girls_singles", "Bianca Iong", "", "C", "X", "", "S", "21-13", "21-14", "", "1"],
    ])
    assert report.ok
    assert report.warnings == []  # first sighting: nothing to compare against
    report2 = write_and_ingest(tmp_path, conn, [
        ["2026-01-02", "girls_singles", "Bianca Long", "", "C", "Y", "", "S", "21-13", "21-14", "", "1"],
    ], name="b.csv")
    assert any("Bianca Iong" in w and "Bianca Long" in w for w in report2.warnings)


def test_no_warning_for_clearly_different_names(tmp_path, conn):
    write_and_ingest(tmp_path, conn, [
        ["2026-01-01", "girls_singles", "Bianca Iong", "", "C", "X", "", "S", "21-13", "21-14", "", "1"],
    ])
    report = write_and_ingest(tmp_path, conn, [
        ["2026-01-02", "girls_singles", "Totally Different", "", "C", "Y", "", "S", "21-13", "21-14", "", "1"],
    ], name="b.csv")
    assert report.warnings == []


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app.main import app as fastapi_app
    monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "routes.db")
    with TestClient(fastapi_app) as c:
        yield c


def test_merge_route_flow(client):
    # Seed two variant-name players through the manual form.
    base = {
        "date": "2026-03-01", "category": "girls_singles",
        "team1_player1": "", "team1_player2": "",
        "team2_player1": "Somebody", "team2_player2": "",
        "team1_school": "C", "team2_school": "S",
        "game1": "21-13", "game2": "21-14", "game3": "", "winning_team": "1",
    }
    client.post("/ingest/match", data={**base, "team1_player1": "Bianca Iong"})
    client.post("/ingest/match", data={**base, "date": "2026-03-02",
                                       "team1_player1": "Bianca Long"})
    conn = db_module.get_connection()
    iong = find_player_by_name(conn, "Bianca Iong")
    long = find_player_by_name(conn, "Bianca Long")
    conn.close()

    # Merge page renders with source info.
    r = client.get(f"/players/{long['id']}/merge")
    assert r.status_code == 200
    assert "Bianca Long" in r.text

    # Preview by name resolves the target.
    r = client.get(f"/players/{long['id']}/merge", params={"target": "Bianca Iong"})
    assert r.status_code == 200
    assert "Preview" in r.text or "merge into" in r.text.lower()
    assert "Bianca Iong" in r.text

    # Unknown target shows an error, not a crash.
    r = client.get(f"/players/{long['id']}/merge", params={"target": "Nobody Here"})
    assert "No player found" in r.text

    # Confirm the merge; redirect lands on the target's page with a banner.
    r = client.post(f"/players/{long['id']}/merge", data={"target": "Bianca Iong"})
    assert r.status_code == 200
    assert "Merged 'Bianca Long'" in r.text

    # Source is gone.
    r = client.get(f"/players/{long['id']}")
    assert "Player not found" in r.text