import csv

import pytest
from fastapi.testclient import TestClient

import app.db as db_module
from app.ingest import ingest_csv
from app.main import app
from app.ratings import expected_score, get_ratings_by_player, recompute_all

COMPARE_HEADER = [
    "date", "category",
    "team1_player1", "team1_player2", "team1_school",
    "team2_player1", "team2_player2", "team2_school",
    "game1", "game2", "game3", "winning_team",
]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "test.db")
    with TestClient(app) as c:
        yield c


def test_healthz(client):
    data = client.get("/healthz").json()
    assert data["status"] == "ok"
    assert data["matches"] >= 0
    assert "last_match_date" in data
    assert "schema_version" in data
    assert "commit" in data


def test_leaderboard_renders(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Asha Verma" in r.text
    assert "Leaderboard" in r.text


def test_leaderboard_category_and_school_filter(client):
    r = client.get("/?category=girls_singles&school=North")
    assert r.status_code == 200
    assert "Asha Verma" in r.text
    # Bea is South school; filtered out
    assert "Bea Okafor" not in r.text


def test_leaderboard_composite_shows_aggregated_wl(client):
    # Asha Verma: 2-0 in girls_singles + 2-0 in mixed_doubles -> 4-0 overall.
    r = client.get("/?category=composite")
    assert r.status_code == 200
    assert "4–0" in r.text        # her aggregate across categories
    assert "2–0" not in r.text    # per-category records don't leak in
    # Event tabs keep the per-category record instead.
    r2 = client.get("/?category=girls_singles")
    assert "2–0" in r2.text       # Asha's girls_singles record
    assert "4–0" not in r2.text


def test_site_auth_disabled_by_default(client):
    # No HS_AUTH_* env vars -> the site runs open (local dev / tests).
    r = client.get("/")
    assert r.status_code == 200


def test_site_auth_login_flow(client, monkeypatch):
    monkeypatch.setenv("HS_AUTH_USER", "coach")
    monkeypatch.setenv("HS_AUTH_PASS", "s3cret-pass")
    monkeypatch.setenv("HS_SECRET", "test-secret")
    # Unauthenticated -> redirect to login, remembering the target.
    r = client.get("/movers", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/login?next=")
    # HTMX requests get 401 + HX-Redirect instead of a 303.
    r = client.get("/movers", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 401
    assert "HX-Redirect" in r.headers
    # Login page renders.
    r = client.get("/login")
    assert "Sign in" in r.text
    # Wrong password -> re-render with error, no session.
    r = client.post("/login", data={"username": "coach", "password": "nope",
                                    "next": "/movers"}, follow_redirects=False)
    assert r.status_code == 200
    assert "Incorrect username or password" in r.text
    # Correct credentials -> cookie + redirect to the remembered target.
    r = client.post("/login", data={"username": "coach", "password": "s3cret-pass",
                                    "next": "/movers"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/movers"
    # The session cookie grants access.
    assert client.get("/movers").status_code == 200
    # Logout clears it.
    r = client.get("/logout", follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/movers", follow_redirects=False)
    assert r.status_code == 303


def test_login_rate_limit(client, monkeypatch):
    from app import auth as auth_module
    monkeypatch.setenv("HS_AUTH_USER", "coach")
    monkeypatch.setenv("HS_AUTH_PASS", "s3cret-pass")
    monkeypatch.setenv("HS_SECRET", "test-secret")
    monkeypatch.setattr(auth_module, "MAX_FAILURES", 3)
    monkeypatch.setattr(auth_module, "LOCK_WINDOW", 0.3)
    auth_module._failures.clear()
    for _ in range(3):
        client.post("/login", data={"username": "coach", "password": "wrong"})
    # Locked out: even the correct password is refused while the window holds.
    r = client.post("/login", data={"username": "coach", "password": "s3cret-pass"})
    assert "Too many failed attempts" in r.text
    import time
    time.sleep(0.35)
    # Window expired -> login works again.
    r = client.post("/login", data={"username": "coach", "password": "s3cret-pass"},
                    follow_redirects=False)
    assert r.status_code == 303


def test_meet_edit(client):
    client.post("/meets", data={
        "date": "2026-08-10", "venue": "", "school_a": "North", "school_b": "South",
        "score_a": "", "score_b": "", "winner": "", "note": "",
    }, follow_redirects=True)
    conn = db_module.get_connection()
    mid = conn.execute("SELECT id FROM meets WHERE date='2026-08-10'").fetchone()["id"]
    conn.close()
    r = client.get(f"/meets/{mid}/edit")
    assert "Edit meet" in r.text
    r = client.post(f"/meets/{mid}/edit", data={
        "date": "2026-08-10", "venue": "Carlmont HS", "school_a": "North",
        "school_b": "South", "score_a": "7", "score_b": "5", "winner": "North",
        "note": "updated",
    }, follow_redirects=False)
    assert r.status_code == 303 and "?saved=1" in r.headers["location"]
    r = client.get(f"/meets/{mid}?saved=1")
    assert "Meet updated." in r.text
    assert "Carlmont HS" in r.text
    assert "7–5" in r.text
    assert "/meets/" + str(mid) + "/edit" in r.text  # edit link on detail page
    # Invalid winner -> error re-render, meet unchanged.
    r = client.post(f"/meets/{mid}/edit", data={
        "date": "2026-08-10", "venue": "", "school_a": "North", "school_b": "South",
        "score_a": "", "score_b": "", "winner": "East", "note": "",
    })
    assert "is not one of the two schools" in r.text
    r = client.get(f"/meets/{mid}")
    assert "Carlmont HS" in r.text  # still there


def test_meet_linking(client):
    # Match ingested AFTER the meet exists -> linked at insert.
    client.post("/meets", data={
        "date": "2026-09-20", "venue": "", "school_a": "North", "school_b": "South",
        "score_a": "", "score_b": "", "winner": "", "note": "",
    }, follow_redirects=True)
    client.post("/ingest/match", data={
        "date": "2026-09-20", "category": "girls_singles",
        "team1_player1": "Link One", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Link Two", "team2_player2": "", "team2_school": "South",
        "game1": "21-10", "game2": "21-12", "game3": "", "winning_team": "1",
    })
    conn = db_module.get_connection()
    mid = conn.execute("SELECT id FROM meets WHERE date='2026-09-20'").fetchone()["id"]
    m = conn.execute("SELECT meet_id FROM matches WHERE date='2026-09-20'").fetchone()
    assert m["meet_id"] == mid
    conn.close()

    # Match created BEFORE the meet -> linked when the meet is recorded.
    client.post("/ingest/match", data={
        "date": "2026-09-21", "category": "boys_singles",
        "team1_player1": "Link Three", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Link Four", "team2_player2": "", "team2_school": "South",
        "game1": "21-10", "game2": "21-12", "game3": "", "winning_team": "1",
    })
    conn = db_module.get_connection()
    m2 = conn.execute("SELECT meet_id FROM matches WHERE date='2026-09-21'").fetchone()
    assert m2["meet_id"] is None  # no meet yet
    conn.close()
    client.post("/meets", data={
        "date": "2026-09-21", "venue": "", "school_a": "North", "school_b": "South",
        "score_a": "", "score_b": "", "winner": "", "note": "",
    }, follow_redirects=True)
    conn = db_module.get_connection()
    m2 = conn.execute("SELECT meet_id FROM matches WHERE date='2026-09-21'").fetchone()
    assert m2["meet_id"] is not None
    conn.close()


def test_meet_id_migration_backfill():
    import sqlite3
    from app.db import init_db
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    # Legacy-era schema: matches without meet_id.
    conn.executescript("""
        CREATE TABLE players (id INTEGER PRIMARY KEY, name TEXT NOT NULL,
            school TEXT NOT NULL, name_key TEXT NOT NULL, school_key TEXT NOT NULL,
            grad_year INTEGER, UNIQUE (name_key, school_key));
        CREATE TABLE matches (id INTEGER PRIMARY KEY, date TEXT NOT NULL,
            category TEXT NOT NULL, team1_p1 INTEGER, team1_p2 INTEGER,
            team2_p1 INTEGER, team2_p2 INTEGER, team1_school TEXT,
            team2_school TEXT, g1 TEXT, g2 TEXT, g3 TEXT,
            winning_team INTEGER, seed INTEGER, tier TEXT, source_file TEXT,
            CHECK (seed IS NULL OR tier IS NULL));
        CREATE TABLE meets (id INTEGER PRIMARY KEY, date TEXT NOT NULL,
            venue TEXT, school_a TEXT NOT NULL, school_b TEXT NOT NULL,
            score_a INTEGER, score_b INTEGER, winner TEXT, note TEXT,
            source_file TEXT);
        CREATE TABLE placings (id INTEGER PRIMARY KEY, date TEXT NOT NULL,
            category TEXT NOT NULL, school TEXT, player1_id INTEGER,
            player2_id INTEGER, placement INTEGER, source_file TEXT);
        CREATE TABLE ratings (player_id INTEGER, category TEXT NOT NULL,
            rating REAL, PRIMARY KEY (player_id, category));
        CREATE TABLE rating_history (player_id INTEGER, category TEXT NOT NULL,
            match_id INTEGER, date TEXT NOT NULL, rating REAL);
        INSERT INTO meets (date, school_a, school_b)
            VALUES ('2026-05-01', 'North', 'South');
        INSERT INTO matches (date, category, team1_p1, team2_p1,
            team1_school, team2_school, g1, g2, winning_team)
        VALUES ('2026-05-01', 'girls_singles', 1, 2, 'North', 'South',
            '21-10', '21-12', 1);
    """)
    conn.commit()
    init_db(conn)  # runs migrations 1-3; 3 adds meet_id and backfills
    m = conn.execute("SELECT meet_id FROM matches").fetchone()
    assert m["meet_id"] == 1
    conn.close()


def test_match_edit_relinks_meet(client):
    # Two meets, same schools, different dates.
    for d in ("2026-09-22", "2026-09-23"):
        client.post("/meets", data={
            "date": d, "venue": "", "school_a": "North", "school_b": "South",
            "score_a": "", "score_b": "", "winner": "", "note": "",
        }, follow_redirects=True)
    client.post("/ingest/match", data={
        "date": "2026-09-22", "category": "girls_singles",
        "team1_player1": "Relink One", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Relink Two", "team2_player2": "", "team2_school": "South",
        "game1": "21-10", "game2": "21-12", "game3": "", "winning_team": "1",
    })
    conn = db_module.get_connection()
    mid = conn.execute("SELECT id FROM matches WHERE date='2026-09-22'").fetchone()["id"]
    meet22 = conn.execute(
        "SELECT id FROM meets WHERE date='2026-09-22'").fetchone()["id"]
    meet23 = conn.execute(
        "SELECT id FROM meets WHERE date='2026-09-23'").fetchone()["id"]
    got = conn.execute("SELECT meet_id FROM matches WHERE id=?",
                       (mid,)).fetchone()[0]
    assert got == meet22
    conn.close()
    # Move the match to the other date -> the link follows.
    r = client.post(f"/matches/{mid}/edit", data={
        "date": "2026-09-23", "category": "girls_singles",
        "game1": "21-10", "game2": "21-12", "game3": "",
        "winning_team": "1", "context": "",
    }, follow_redirects=False)
    assert r.status_code == 303
    conn = db_module.get_connection()
    got = conn.execute("SELECT meet_id FROM matches WHERE id=?",
                       (mid,)).fetchone()[0]
    assert got == meet23
    conn.close()


def test_meet_edit_warns_linked(client):
    client.post("/meets", data={
        "date": "2026-09-24", "venue": "", "school_a": "North", "school_b": "South",
        "score_a": "", "score_b": "", "winner": "", "note": "",
    }, follow_redirects=True)
    client.post("/ingest/match", data={
        "date": "2026-09-24", "category": "girls_singles",
        "team1_player1": "Warn One", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Warn Two", "team2_player2": "", "team2_school": "South",
        "game1": "21-10", "game2": "21-12", "game3": "", "winning_team": "1",
    })
    conn = db_module.get_connection()
    mid = conn.execute("SELECT id FROM meets WHERE date='2026-09-24'").fetchone()["id"]
    conn.close()
    r = client.post(f"/meets/{mid}/edit", data={
        "date": "2026-09-25", "venue": "", "school_a": "North", "school_b": "South",
        "score_a": "", "score_b": "", "winner": "", "note": "",
    }, follow_redirects=False)
    assert r.status_code == 303
    assert "warn=linked" in r.headers["location"]
    assert "linked=1" in r.headers["location"]


def test_json_api(client):
    r = client.get("/api/leaderboard")
    assert r.status_code == 200
    data = r.json()
    assert data["category"] == "composite"
    assert data["rows"]  # sample data has rated players
    pid = data["rows"][0]["id"]
    r = client.get(f"/api/players/{pid}")
    assert r.status_code == 200
    body = r.json()
    assert "name" in body["player"] and "ratings" in body
    assert client.get("/api/players/999999").status_code == 404
    r = client.get("/api/matches", params={"limit": 5})
    assert len(r.json()["matches"]) <= 5
    assert isinstance(r.json()["matches"], list)
    r = client.get("/api/meets")
    assert isinstance(r.json()["meets"], list)
    r = client.get("/api/movers", params={"category": "girls_singles"})
    body = r.json()
    assert "gainers" in body and "decliners" in body


def test_manual_entry_dedup(client):
    # Identical match submitted twice -> saved once.
    data = {
        "date": "2026-09-26", "category": "girls_singles",
        "team1_player1": "Dup One", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Dup Two", "team2_player2": "", "team2_school": "South",
        "game1": "21-10", "game2": "21-12", "game3": "", "winning_team": "1",
    }
    r1 = client.post("/ingest/match", data=data)
    assert "Match saved." in r1.text
    r2 = client.post("/ingest/match", data=data)
    assert "already existed" in r2.text
    conn = db_module.get_connection()
    n = conn.execute("SELECT COUNT(*) FROM matches WHERE date='2026-09-26'").fetchone()[0]
    assert n == 1
    conn.close()

    # Identical meet submitted twice -> one meet record.
    meet_data = {"date": "2026-09-26", "venue": "", "school_a": "North",
                 "school_b": "South", "score_a": "", "score_b": "",
                 "winner": "", "note": ""}
    client.post("/meets", data=meet_data, follow_redirects=True)
    client.post("/meets", data=meet_data, follow_redirects=True)
    conn = db_module.get_connection()
    n = conn.execute("SELECT COUNT(*) FROM meets WHERE date='2026-09-26'").fetchone()[0]
    assert n == 1
    conn.close()

    # Identical placing submitted twice -> one row.
    pl = {"date": "2026-09-26", "category": "girls_singles", "school": "North",
          "player1": "Dup One", "player2": "", "placement": "1"}
    client.post("/ingest/placing", data=pl)
    client.post("/ingest/placing", data=pl)
    conn = db_module.get_connection()
    n = conn.execute(
        "SELECT COUNT(*) FROM placings WHERE date='2026-09-26'").fetchone()[0]
    assert n == 1
    conn.close()

    # Batch with a duplicate row: saved once, duplicate noted, no failure.
    r = client.post("/ingest/matches", json={
        "date": "2026-09-27",
        "rows": [
            {"row": 1, "category": "boys_singles", "team1_player1": "Batch Dup",
             "team1_school": "North", "team2_player1": "Batch Other",
             "team2_school": "South", "game1": "21-8", "game2": "21-9",
             "winning_team": "1"},
            {"row": 2, "category": "boys_singles", "team1_player1": "Batch Dup",
             "team1_school": "North", "team2_player1": "Batch Other",
             "team2_school": "South", "game1": "21-8", "game2": "21-9",
             "winning_team": "1"},
        ],
    })
    assert "Saved 1 of 2 matches." in r.text
    assert "identical row(s) already existed" in r.text


def test_admin_data_browser(client):
    # The fixture DB has sample data ingested at startup.
    r = client.get("/admin/data")
    assert r.status_code == 200
    assert "matches" in r.text and "rating_history" in r.text
    r = client.get("/admin/data/players")
    assert r.status_code == 200
    assert "name" in r.text  # column header
    r = client.get("/admin/export", params={"table": "players", "format": "csv"})
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    assert r.text.splitlines()[0] == "id,name,school,name_key,school_key,grad_year"
    r = client.get("/admin/export", params={"table": "players", "format": "json"})
    assert r.headers["content-type"].startswith("application/json")
    assert '"name"' in r.text
    r = client.get("/admin/export", params={"format": "sql"})
    assert "CREATE TABLE" in r.text
    r = client.get("/admin/data/nosuchtable")
    assert "Unknown table" in r.text
    r = client.get("/admin/export", params={"table": "nosuch", "format": "csv"})
    assert r.status_code == 404


def test_match_edit_and_delete(client):
    # Create a match.
    client.post("/ingest/match", data={
        "date": "2026-09-10", "category": "girls_singles",
        "team1_player1": "Edit One", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Edit Two", "team2_player2": "", "team2_school": "South",
        "game1": "21-10", "game2": "21-12", "game3": "", "winning_team": "1",
    })
    conn = db_module.get_connection()
    mid = conn.execute("SELECT id FROM matches WHERE date='2026-09-10'").fetchone()["id"]
    p2 = conn.execute("SELECT id FROM players WHERE name='Edit Two'").fetchone()["id"]
    conn.close()
    # Edit page is prefilled.
    r = client.get(f"/matches/{mid}/edit")
    assert r.status_code == 200
    assert "2026-09-10" in r.text and "Edit One" in r.text
    # Fix the winner + seed context; ratings recompute from the corrected row.
    r = client.post(f"/matches/{mid}/edit", data={
        "date": "2026-09-10", "category": "girls_singles",
        "game1": "21-10", "game2": "21-12", "game3": "",
        "winning_team": "2", "context": "1",
    }, follow_redirects=False)
    assert r.status_code == 303 and "?saved=1" in r.headers["location"]
    conn = db_module.get_connection()
    m = conn.execute("SELECT * FROM matches WHERE id=?", (mid,)).fetchone()
    assert m["winning_team"] == 2 and m["seed"] == 1 and m["tier"] is None
    ratings = get_ratings_by_player(conn)
    assert ratings[p2]["girls_singles"] > 1500  # Edit Two won after the flip
    conn.close()
    # Invalid edit -> error re-render, row unchanged.
    r = client.post(f"/matches/{mid}/edit", data={
        "date": "nope", "category": "girls_singles",
        "game1": "21-10", "game2": "21-12", "game3": "",
        "winning_team": "2", "context": "",
    })
    assert "invalid date" in r.text
    # Delete removes it.
    r = client.post(f"/matches/{mid}/delete", follow_redirects=False)
    assert r.status_code == 303
    conn = db_module.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM matches WHERE id=?",
                        (mid,)).fetchone()[0] == 0
    conn.close()


def test_movers_active_filter(client):
    client.post("/ingest/match", data={
        "date": "2026-09-05", "category": "girls_singles",
        "team1_player1": "Mover Grad", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Mover Current", "team2_player2": "", "team2_school": "South",
        "game1": "21-10", "game2": "21-12", "game3": "", "winning_team": "1",
    })
    conn = db_module.get_connection()
    g = conn.execute("SELECT id FROM players WHERE name='Mover Grad'").fetchone()["id"]
    c = conn.execute("SELECT id FROM players WHERE name='Mover Current'").fetchone()["id"]
    conn.execute("UPDATE players SET grad_year = 2000 WHERE id = ?", (g,))
    conn.execute("UPDATE players SET grad_year = 2099 WHERE id = ?", (c,))
    conn.commit()
    conn.close()
    # Default (active-only): the graduate's gain is hidden.
    r = client.get("/movers?category=girls_singles")
    assert "Mover Grad" not in r.text
    assert "Mover Current" in r.text
    # Include inactive players: both appear.
    r = client.get("/movers?category=girls_singles&show_all=1")
    assert "Mover Grad" in r.text and "Mover Current" in r.text


def test_player_edit_and_active_filter(client):
    # Two new rated players via the single-match endpoint.
    client.post("/ingest/match", data={
        "date": "2026-09-01", "category": "girls_singles",
        "team1_player1": "Grad Veteran", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Current Star", "team2_player2": "", "team2_school": "South",
        "game1": "21-10", "game2": "21-12", "game3": "", "winning_team": "1",
    })
    conn = db_module.get_connection()
    vet = conn.execute("SELECT id FROM players WHERE name='Grad Veteran'").fetchone()["id"]
    cur = conn.execute("SELECT id FROM players WHERE name='Current Star'").fetchone()["id"]
    conn.execute("UPDATE players SET grad_year = 2000 WHERE id = ?", (vet,))
    conn.execute("UPDATE players SET grad_year = 2099 WHERE id = ?", (cur,))
    conn.commit()
    conn.close()
    # Default view is active-only: the graduate is hidden, the current student shown.
    r = client.get("/?category=girls_singles")
    assert "Grad Veteran" not in r.text
    assert "Current Star" in r.text
    # "Include inactive players" brings the graduate back.
    r = client.get("/?category=girls_singles&show_all=1")
    assert "Grad Veteran" in r.text and "Current Star" in r.text
    # Edit page: change name + grad year.
    r = client.get(f"/players/{cur}/edit")
    assert "Edit player" in r.text and 'name="grad_year"' in r.text
    r = client.post(f"/players/{cur}/edit", data={
        "name": "Current Star Renamed", "school": "South", "grad_year": "2030",
    }, follow_redirects=False)
    assert r.status_code == 303 and "?saved=1" in r.headers["location"]
    r = client.get(f"/players/{cur}?saved=1")
    assert "Current Star Renamed" in r.text
    assert "Class of 2030" in r.text
    assert "Player updated." in r.text
    # Invalid grad year -> error, player unchanged.
    r = client.post(f"/players/{cur}/edit", data={
        "name": "Current Star Renamed", "school": "South", "grad_year": "abc",
    })
    assert "is not a number" in r.text


def test_active_cutoff_years():
    import datetime
    from app.constants import active_cutoff_year
    assert active_cutoff_year(datetime.date(2026, 12, 15)) == 2027
    assert active_cutoff_year(datetime.date(2027, 3, 1)) == 2027
    assert active_cutoff_year(datetime.date(2027, 7, 1)) == 2028


def test_grad_year_migration():
    import sqlite3
    from app.db import init_db
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE players (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, school TEXT NOT NULL,
        name_key TEXT NOT NULL, school_key TEXT NOT NULL,
        UNIQUE (name_key, school_key))""")
    conn.commit()
    init_db(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(players)")}
    assert "grad_year" in cols


def test_migration_versioning_and_wal(tmp_path):
    from app.db import CURRENT_VERSION, get_connection, init_db
    conn = get_connection(tmp_path / "mig.db")
    init_db(conn)
    version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    assert version == CURRENT_VERSION
    init_db(conn)  # idempotent
    version2 = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    assert version2 == CURRENT_VERSION
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode == "wal"
    conn.close()


def test_ingest_page_batch_grids(client):
    r = client.get("/ingest")
    assert r.status_code == 200
    assert 'id="matchBatchForm"' in r.text
    assert 'id="matchGridBody"' in r.text
    assert 'id="placingBatchForm"' in r.text
    assert 'id="pasteInput"' in r.text
    # Wide layout + abbreviated category labels.
    assert 'class="wide"' in r.text
    assert '>BS</option>' in r.text


def test_ingest_matches_batch(client):
    r = client.post("/ingest/matches", json={
        "date": "2026-08-01",
        "rows": [
            {"row": 1, "category": "girls_singles", "team1_player1": "Asha Verma",
             "team1_player2": "", "team1_school": "North", "team2_player1": "Bea Okafor",
             "team2_player2": "", "team2_school": "South", "game1": "21-13",
             "game2": "21-14", "game3": "", "winning_team": "1", "context": ""},
            {"row": 2, "category": "boys_singles", "team1_player1": "Cal Reyes",
             "team1_player2": "", "team1_school": "North", "team2_player1": "",
             "team2_player2": "", "team2_school": "South", "game1": "21-15",
             "game2": "21-17", "game3": "", "winning_team": "1", "context": ""},
            {"row": 3, "category": "girls_singles", "team1_player1": "Dana Ito",
             "team1_player2": "", "team1_school": "North", "team2_player1": "Elan Rao",
             "team2_player2": "", "team2_school": "South", "game1": "",
             "game2": "", "game3": "", "winning_team": "2", "context": ""},
        ],
    })
    assert "Saved 2 of 3 matches." in r.text
    assert "Row 2: player names are required" in r.text
    # Result-only row 3 saved without scores; rows 1+3 have no meet on the date.
    assert "No meet recorded for Row 1 (North vs South); Row 3 (North vs South)" in r.text


def test_ingest_matches_batch_meet_note(client):
    client.post("/meets", data={
        "date": "2026-08-02", "venue": "", "school_a": "North", "school_b": "South",
        "score_a": "", "score_b": "", "winner": "North", "note": "",
    }, follow_redirects=True)
    r = client.post("/ingest/matches", json={
        "date": "2026-08-02",
        "rows": [
            {"row": 1, "category": "girls_singles", "team1_player1": "Asha Verma",
             "team1_player2": "", "team1_school": "North", "team2_player1": "Bea Okafor",
             "team2_player2": "", "team2_school": "South", "game1": "21-13",
             "game2": "21-14", "game3": "", "winning_team": "1", "context": ""},
            {"row": 2, "category": "mixed_doubles", "team1_player1": "Asha Verma",
             "team1_player2": "Cal Reyes", "team1_school": "North",
             "team2_player1": "Bea Okafor", "team2_player2": "Dee Lin",
             "team2_school": "South", "game1": "21-18", "game2": "19-21",
             "game3": "21-17", "winning_team": "1", "context": "pals"},
        ],
    })
    assert "Saved 2 of 2 matches." in r.text
    # Only the league row counts toward meet linkage; the PALs row is excluded.
    assert "All 1 saved league match(es) linked to recorded meets." in r.text


def test_ingest_placings_batch(client):
    r = client.post("/ingest/placings", json={
        "date": "2026-08-03",
        "rows": [
            {"row": 1, "category": "girls_singles", "school": "North",
             "player1": "Asha Verma", "player2": "", "placement": "1"},
            {"row": 2, "category": "girls_doubles", "school": "North",
             "player1": "Asha Verma", "player2": "", "placement": "1"},
        ],
    })
    assert "Saved 1 of 2 placings." in r.text
    assert "Row 2: girls_doubles requires player2" in r.text


def test_ingest_page_meets_card(client):
    r = client.get("/ingest")
    assert 'id="meetBatchForm"' in r.text
    assert 'id="meetGridBody"' in r.text


def test_ingest_meets_batch(client):
    r = client.post("/ingest/meets", json={
        "date": "2026-08-04",
        "rows": [
            {"row": 1, "venue": "North HS", "school_a": "North", "school_b": "South",
             "score_a": "6", "score_b": "4", "winner": "North", "note": ""},
            {"row": 2, "venue": "", "school_a": "North", "school_b": "South",
             "score_a": "", "score_b": "", "winner": "East", "note": ""},
        ],
    })
    assert "Saved 1 of 2 meets." in r.text
    # Winner must be one of the two schools (Jinja escapes the quotes).
    assert "is not one of the two schools" in r.text
    # The saved meet shows on the meets page.
    page = client.get("/meets")
    assert "6–4" in page.text


def test_ingest_batch_bad_date(client):
    # (Jinja escapes the quotes in the message, so assert on the quote-free part.)
    r = client.post("/ingest/matches", json={"date": "nope", "rows": []})
    assert "is invalid (expected YYYY-MM-DD)" in r.text
    r = client.post("/ingest/placings", json={"date": "", "rows": []})
    assert "is invalid (expected YYYY-MM-DD)" in r.text


def test_ingest_match_meet_linking(client):
    # League matches report which meet they belong to.
    client.post("/meets", data={
        "date": "2026-07-01", "venue": "", "school_a": "North", "school_b": "South",
        "score_a": "", "score_b": "", "winner": "North", "note": "",
    }, follow_redirects=True)
    r = client.post("/ingest/match", data={
        "date": "2026-07-01", "category": "girls_singles",
        "team1_player1": "Asha Verma", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Bea Okafor", "team2_player2": "", "team2_school": "South",
        "game1": "21-13", "game2": "21-14", "game3": "", "winning_team": "1",
    })
    assert "Linked to meet: North vs South" in r.text
    # No meet recorded for the date -> nudge to record one.
    r = client.post("/ingest/match", data={
        "date": "2026-07-09", "category": "girls_singles",
        "team1_player1": "Asha Verma", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Bea Okafor", "team2_player2": "", "team2_school": "South",
        "game1": "21-13", "game2": "21-14", "game3": "", "winning_team": "1",
    })
    assert "No meet recorded" in r.text
    # Tier matches are invitationals — no league-meet note.
    r = client.post("/ingest/match", data={
        "date": "2026-07-10", "category": "girls_singles",
        "team1_player1": "Asha Verma", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Bea Okafor", "team2_player2": "", "team2_school": "South",
        "game1": "21-13", "game2": "21-14", "game3": "", "winning_team": "1",
        "context": "pals",
    })
    assert "Linked to meet" not in r.text
    assert "No meet recorded" not in r.text


def test_ingest_match_result_only(client):
    # All game fields empty -> result-only match saves without scores.
    r = client.post("/ingest/match", data={
        "date": "2026-07-11", "category": "girls_singles",
        "team1_player1": "Asha Verma", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Bea Okafor", "team2_player2": "", "team2_school": "South",
        "game1": "", "game2": "", "game3": "", "winning_team": "1",
    })
    assert "Match saved." in r.text


def test_ingest_placing_form(client):
    r = client.post("/ingest/placing", data={
        "date": "2026-07-03", "category": "girls_singles", "school": "North",
        "player1": "Asha Verma", "player2": "", "placement": "1",
    })
    assert "Placing recorded." in r.text
    # Doubles placings require the teammate.
    r = client.post("/ingest/placing", data={
        "date": "2026-07-03", "category": "girls_doubles", "school": "North",
        "player1": "Asha Verma", "player2": "", "placement": "1",
    })
    assert "requires player2" in r.text
    # The valid placing shows on the player page.
    conn = db_module.get_connection()
    asha = conn.execute("SELECT id FROM players WHERE name='Asha Verma'").fetchone()["id"]
    conn.close()
    r = client.get(f"/players/{asha}")
    assert "Tournament placings (1)" in r.text


def test_meet_hint_endpoint(client):
    client.post("/meets", data={
        "date": "2026-07-01", "venue": "", "school_a": "North", "school_b": "South",
        "score_a": "", "score_b": "", "winner": "North", "note": "",
    }, follow_redirects=True)
    r = client.get("/ingest/meet-hint", params={
        "date": "2026-07-01", "school_a": "North", "school_b": "South"})
    assert "Meet: North vs South" in r.text
    r = client.get("/ingest/meet-hint", params={
        "date": "2026-07-02", "school_a": "North", "school_b": "South"})
    assert "No meet recorded" in r.text
    # Tier context: no league-meet hint.
    r = client.get("/ingest/meet-hint", params={
        "date": "2026-07-01", "school_a": "North", "school_b": "South",
        "context": "pals"})
    assert r.text == ""


def test_player_page_match_source(client):
    # League match inside a recorded meet -> meet identity; tier match -> tier name.
    r = client.post("/meets", data={
        "date": "2026-07-01", "venue": "", "school_a": "North", "school_b": "South",
        "score_a": "", "score_b": "", "winner": "North", "note": "",
    }, follow_redirects=True)
    assert "Meet recorded" in r.text
    client.post("/ingest/match", data={
        "date": "2026-07-01", "category": "girls_singles",
        "team1_player1": "Asha Verma", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Bea Okafor", "team2_player2": "", "team2_school": "South",
        "game1": "21-13", "game2": "21-14", "game3": "", "winning_team": "1",
    })
    client.post("/ingest/match", data={
        "date": "2026-07-02", "category": "girls_singles",
        "team1_player1": "Asha Verma", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Bea Okafor", "team2_player2": "", "team2_school": "South",
        "game1": "21-13", "game2": "21-14", "game3": "", "winning_team": "1",
        "context": "pals",
    })
    conn = db_module.get_connection()
    asha = conn.execute("SELECT id FROM players WHERE name='Asha Verma'").fetchone()["id"]
    conn.close()
    r = client.get(f"/players/{asha}")
    assert "Meet: North vs South" in r.text
    assert "PALs" in r.text


def test_player_page_placing_source(client):
    # A placing's tournament source = the tier of matches played that date.
    client.post("/ingest/match", data={
        "date": "2026-07-03", "category": "girls_singles",
        "team1_player1": "Asha Verma", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Bea Okafor", "team2_player2": "", "team2_school": "South",
        "game1": "21-13", "game2": "21-14", "game3": "", "winning_team": "1",
        "context": "ccs",
    })
    csv_content = ("date,category,school,player1,player2,placement\n"
                   "2026-07-03,girls_singles,North,Asha Verma,,1\n")
    client.post("/ingest", files={"file": ("pl.csv", csv_content, "text/csv")})
    conn = db_module.get_connection()
    asha = conn.execute("SELECT id FROM players WHERE name='Asha Verma'").fetchone()["id"]
    conn.close()
    r = client.get(f"/players/{asha}")
    assert "Tournament placings (1)" in r.text
    assert "CCS" in r.text


def test_player_page_scores_from_viewed_perspective(client):
    # Bea Okafor wins 2-1; stored match-winner perspective: 21-19, 15-21, 21-13
    r = client.post("/ingest/match", data={
        "date": "2026-06-01", "category": "girls_singles",
        "team1_player1": "Asha Verma", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Bea Okafor", "team2_player2": "", "team2_school": "South",
        "game1": "21-19", "game2": "15-21", "game3": "21-13", "winning_team": "2",
    })
    assert "Match saved" in r.text
    conn = db_module.get_connection()
    asha = conn.execute("SELECT id FROM players WHERE name='Asha Verma'").fetchone()["id"]
    bea = conn.execute("SELECT id FROM players WHERE name='Bea Okafor'").fetchone()["id"]
    conn.close()
    # Asha lost: her page shows HER score first per game: 19-21, 21-15, 13-21
    r = client.get(f"/players/{asha}")
    assert "19-21, 21-15, 13-21" in r.text
    # Bea won: her page shows her score first (same as stored): 21-19, 15-21, 21-13
    r = client.get(f"/players/{bea}")
    assert "21-19, 15-21, 21-13" in r.text


def test_search(client):
    r = client.get("/players/search?q=asha")
    assert r.status_code == 200
    assert "Asha Verma" in r.text
    r = client.get("/players/search?q=zzz")
    assert "No matches" in r.text


def test_player_page(client):
    conn = db_module.get_connection()
    row = conn.execute("SELECT id FROM players WHERE name_key = 'asha verma'").fetchone()
    conn.close()
    r = client.get(f"/players/{row['id']}")
    assert r.status_code == 200
    assert "Asha Verma" in r.text
    assert "historyChart" in r.text


def test_player_not_found(client):
    r = client.get("/players/9999")
    assert r.status_code == 200  # renders error template
    assert "Player not found" in r.text


def test_compare(client):
    conn = db_module.get_connection()
    ids = {r["name_key"]: r["id"] for r in conn.execute("SELECT id, name_key FROM players")}
    conn.close()
    r = client.get(f"/compare?a={ids['asha verma']}&b={ids['bea okafor']}")
    assert r.status_code == 200
    assert "Asha Verma" in r.text
    assert "compareChart" in r.text


def test_ingest_upload_valid(client, tmp_path):
    csv_content = (
        "date,category,team1_player1,team1_player2,team1_school,"
        "team2_player1,team2_player2,team2_school,game1,game2,game3,winning_team\n"
        "2026-02-01,girls_singles,Zed Adams,,West,Yan Chen,,East,21-15,21-18,,1\n"
    )
    r = client.post("/ingest", files={"file": ("new.csv", csv_content, "text/csv")})
    assert r.status_code == 200
    assert "Ingested 1 of 1 rows" in r.text
    # new player shows on leaderboard
    r = client.get("/?category=girls_singles")
    assert "Zed Adams" in r.text


def test_ingest_upload_invalid(client):
    csv_content = (
        "date,category,team1_player1,team1_player2,team1_school,"
        "team2_player1,team2_player2,team2_school,game1,game2,game3,winning_team\n"
        "not-a-date,girls_singles,A,,S,B,,S,21-10,21-10,,1\n"
    )
    r = client.post("/ingest", files={"file": ("bad.csv", csv_content, "text/csv")})
    assert r.status_code == 200
    assert "validation error" in r.text


def test_manual_match_valid(client):
    r = client.post("/ingest/match", data={
        "date": "2026-03-01", "category": "boys_singles",
        "team1_player1": "Asha Verma", "team1_player2": "", "team1_school": "North",
        "team2_player1": "Bea Okafor", "team2_player2": "", "team2_school": "South",
        "game1": "21-15", "game2": "21-17", "game3": "", "winning_team": "1",
    })
    assert r.status_code == 200
    assert "Match saved" in r.text
    # existing player, no new players created
    assert "Created" not in r.text
    r = client.get("/players/search?q=asha")
    assert "Asha Verma" in r.text


def test_manual_match_creates_new_players(client):
    r = client.post("/ingest/match", data={
        "date": "2026-03-02", "category": "boys_doubles",
        "team1_player1": "New Person", "team1_player2": "Another Person", "team1_school": "West",
        "team2_player1": "Third Guy", "team2_player2": "", "team2_school": "East",
        "game1": "21-15", "game2": "21-18", "game3": "", "winning_team": "1",
    })
    assert r.status_code == 200
    # A doubles teammate left empty is allowed: saved with player2 missing.
    assert "Match saved" in r.text
    assert "Created 3 new player" in r.text
    conn = db_module.get_connection()
    p2 = conn.execute("SELECT team2_p2 FROM matches").fetchone()["team2_p2"]
    conn.close()
    assert p2 is None


def test_manual_match_doubles_valid(client):
    r = client.post("/ingest/match", data={
        "date": "2026-03-02", "category": "boys_doubles",
        "team1_player1": "New Person", "team1_player2": "Another Person", "team1_school": "West",
        "team2_player1": "Third Guy", "team2_player2": "Fourth Gal", "team2_school": "East",
        "game1": "21-15", "game2": "18-21", "game3": "21-19", "winning_team": "2",
    })
    assert r.status_code == 200
    assert "Match saved" in r.text
    assert "Created 4 new player" in r.text


def _seed_compare_clients(client, tmp_path):
    """Alpha wins twice (vs Gamma), Beta wins once (vs Delta): Alpha rated higher."""
    p = tmp_path / "prob.csv"
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COMPARE_HEADER)
        w.writerow(["2026-01-01", "boys_singles", "Alpha", "", "S", "Gamma", "", "S", "21-10", "21-10", "", "1"])
        w.writerow(["2026-01-02", "boys_singles", "Alpha", "", "S", "Gamma", "", "S", "21-10", "21-10", "", "1"])
        w.writerow(["2026-01-01", "boys_singles", "Beta", "", "S", "Delta", "", "S", "21-10", "21-10", "", "1"])
    conn = db_module.get_connection()
    db_module.init_db(conn)
    ingest_csv(conn, p)
    recompute_all(conn)
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM players")}
    conn.close()
    return ids["Alpha"], ids["Beta"]


def test_compare_predicts_outcome(client, tmp_path):
    alpha, beta = _seed_compare_clients(client, tmp_path)
    conn = db_module.get_connection()
    ratings = get_ratings_by_player(conn)
    conn.close()
    ra = ratings[alpha]["boys_singles"]
    rb = ratings[beta]["boys_singles"]
    assert ra > rb  # Alpha won twice, Beta once
    expected_pct = round(expected_score(ra, rb) * 100)

    r = client.get(f"/compare?a={alpha}&b={beta}&category=boys_singles")
    assert r.status_code == 200
    assert "Predicted outcome" in r.text
    assert f"{expected_pct}% win probability" in r.text


def test_compare_equal_ratings_predicts_fifty(client, tmp_path):
    # Both win exactly one match vs fresh opponents -> both 1516 -> 50%.
    p = tmp_path / "fifty.csv"
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COMPARE_HEADER)
        w.writerow(["2026-01-01", "girls_singles", "EvenA", "", "S", "FoeA", "", "S", "21-10", "21-10", "", "1"])
        w.writerow(["2026-01-01", "girls_singles", "EvenB", "", "S", "FoeB", "", "S", "21-10", "21-10", "", "1"])
    conn = db_module.get_connection()
    db_module.init_db(conn)
    ingest_csv(conn, p)
    recompute_all(conn)
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM players")}
    conn.close()

    r = client.get(f"/compare?a={ids['EvenA']}&b={ids['EvenB']}&category=girls_singles")
    assert "50% win probability" in r.text


def _seed_movers(client, tmp_path):
    p = tmp_path / "movers.csv"
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COMPARE_HEADER)
        # UpGuy beats IdleGuy early, then DownGuy later.
        w.writerow(["2026-01-01", "boys_singles", "UpGuy", "", "S", "IdleGuy", "", "S", "21-10", "21-10", "", "1"])
        w.writerow(["2026-02-01", "boys_singles", "UpGuy", "", "S", "DownGuy", "", "S", "21-10", "21-10", "", "1"])
    conn = db_module.get_connection()
    db_module.init_db(conn)
    ingest_csv(conn, p)
    recompute_all(conn)
    conn.close()


def test_movers_window_filters_inactive_players(client, tmp_path):
    _seed_movers(client, tmp_path)
    # Window after UpGuy's first match: he gained (vs DownGuy), DownGuy dropped
    # from the 1500 baseline, IdleGuy had no matches in the window -> excluded.
    r = client.get("/movers", params={"category": "boys_singles",
                                      "date_from": "2026-01-15", "date_to": "2026-02-15"})
    assert r.status_code == 200
    assert "UpGuy" in r.text and "DownGuy" in r.text
    assert "IdleGuy" not in r.text
    # Gainers section renders before decliners.
    assert r.text.index("UpGuy") < r.text.index("DownGuy")


def test_movers_full_season_default(client, tmp_path):
    _seed_movers(client, tmp_path)
    r = client.get("/movers", params={"category": "boys_singles"})
    assert r.status_code == 200
    # Full season includes IdleGuy's early loss.
    assert "IdleGuy" in r.text


def test_movers_invalid_dates_fall_back(client, tmp_path):
    _seed_movers(client, tmp_path)
    r = client.get("/movers", params={"category": "boys_singles", "date_from": "garbage",
                                      "date_to": "also-bad"})
    assert r.status_code == 200
    assert "UpGuy" in r.text


def test_how_it_works_page(client):
    r = client.get("/how-it-works")
    assert r.status_code == 200
    assert "1500" in r.text
    assert "K = 32" in r.text
    assert "mixed_doubles" in r.text


def test_options_endpoint(client):
    r = client.get("/options")
    assert r.status_code == 200
    data = r.json()
    names = [p["name"] for p in data["players"]]
    assert "Asha Verma" in names
    assert "North" in data["schools"]


def test_ingest_page_has_datalists(client):
    r = client.get("/ingest")
    assert r.status_code == 200
    assert 'list="playerNames"' in r.text
    assert 'list="schoolNames"' in r.text
    assert "Asha Verma" in r.text  # datalist options rendered


def test_manual_match_bad_score(client):
    r = client.post("/ingest/match", data={
        "date": "2026-03-03", "category": "boys_singles",
        "team1_player1": "A", "team1_player2": "", "team1_school": "S",
        "team2_player1": "B", "team2_player2": "", "team2_school": "S",
        "game1": "22-21", "game2": "21-10", "game3": "", "winning_team": "1",
    })
    assert r.status_code == 200
    assert "Match not saved" in r.text
    assert "won by 2" in r.text

def test_manual_form_context_tier(client):
    r = client.post("/ingest/match", data={
        "date": "2026-06-01", "category": "boys_singles",
        "team1_player1": "Ctx One", "team1_player2": "", "team1_school": "S",
        "team2_player1": "Ctx Two", "team2_player2": "", "team2_school": "S",
        "game1": "21-10", "game2": "21-10", "game3": "", "winning_team": "1",
        "context": "pals",
    })
    assert r.status_code == 200
    conn = db_module.get_connection()
    row = conn.execute(
        "SELECT seed, tier FROM matches WHERE date = '2026-06-01'").fetchone()
    conn.close()
    assert row["seed"] is None and row["tier"] == "pals"


def test_meet_form_records_and_detail_shows_card(client):
    # Sample data has North vs South matches on 2026-01-10.
    r = client.post("/meets", data={
        "date": "2026-01-10", "venue": "North",
        "school_a": "North", "school_b": "South",
        "score_a": "6", "score_b": "4", "winner": "North", "note": "",
    }, follow_redirects=True)
    assert r.status_code == 200
    assert "Meet recorded" in r.text
    assert "2 / 15" in r.text       # recorded-lineups column on the list

    conn = db_module.get_connection()
    meet_id = conn.execute(
        "SELECT id FROM meets WHERE date = '2026-01-10'").fetchone()["id"]
    conn.close()
    r = client.get(f"/meets/{meet_id}")
    assert r.status_code == 200
    assert "Asha Verma" in r.text  # sample girls_singles match that day
    assert "Cal Reyes" in r.text    # sample boys_singles match that day
    assert "1st" in r.text          # seed context pill
    assert "6–4" in r.text          # meet score in the header
    # Sparse-data honesty: the card says what is and isn't recorded.
    assert "2 of 15 lineups recorded" in r.text
    assert "(1 of 3 lineups)" in r.text


def test_meet_form_invalid_winner(client):
    r = client.post("/meets", data={
        "date": "2026-01-10", "venue": "",
        "school_a": "North", "school_b": "South",
        "score_a": "", "score_b": "", "winner": "Wrong School", "note": "",
    }, follow_redirects=True)
    assert "Meet not saved" in r.text
    assert "not one of the two schools" in r.text


def test_meet_detail_without_match_data(client):
    client.post("/meets", data={
        "date": "2030-01-01", "venue": "",
        "school_a": "Nowhere", "school_b": "Elsewhere",
        "score_a": "", "score_b": "", "winner": "", "note": "",
    })
    conn = db_module.get_connection()
    meet_id = conn.execute(
        "SELECT id FROM meets WHERE date = '2030-01-01'").fetchone()["id"]
    conn.close()
    r = client.get(f"/meets/{meet_id}")
    assert "No individual match data" in r.text


def test_league_filter(client):
    csv_content = (
        "date,category,team1_player1,team1_player2,team1_school,"
        "team2_player1,team2_player2,team2_school,game1,game2,game3,winning_team\n"
        "2026-02-01,boys_singles,Carl Bay,,Carlmont,Nowhere Neo,,Nowhere High,21-15,21-18,,1\n"
    )
    client.post("/ingest", files={"file": ("lg.csv", csv_content, "text/csv")})

    # Leaderboard: league filter keeps only league-school players.
    r = client.get("/", params={"category": "boys_singles", "league": "PAL Bay League"})
    assert "Carl Bay" in r.text
    assert "Nowhere Neo" not in r.text
    # Without a filter, both show.
    r = client.get("/", params={"category": "boys_singles"})
    assert "Carl Bay" in r.text
    assert "Nowhere Neo" in r.text
    # An unknown league name is ignored (same as no filter).
    r = client.get("/", params={"category": "boys_singles", "league": "Bogus League"})
    assert "Nowhere Neo" in r.text

    # Schools page: league filter narrows the school list.
    r = client.get("/schools", params={"league": "PAL Bay League"})
    assert "Carlmont" in r.text
    assert "Nowhere High" not in r.text
    assert "North" not in r.text  # sample-data school, not in the league
    r = client.get("/schools")
    assert "Nowhere High" in r.text

    # The dropdown renders on both pages.
    assert "PAL Bay League" in client.get("/").text
    assert "PAL Bay League" in client.get("/schools").text
