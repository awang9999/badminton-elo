"""SQLite schema and connection helpers."""

import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "elo.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  school TEXT NOT NULL,
  name_key TEXT NOT NULL,
  school_key TEXT NOT NULL,
  grad_year INTEGER,
  UNIQUE (name_key, school_key)
);

CREATE TABLE IF NOT EXISTS matches (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL,
  category TEXT NOT NULL CHECK (category IN ('boys_singles', 'girls_singles', 'boys_doubles', 'girls_doubles', 'mixed_doubles')),
  team1_p1 INTEGER NOT NULL REFERENCES players(id),
  team1_p2 INTEGER REFERENCES players(id),
  team2_p1 INTEGER NOT NULL REFERENCES players(id),
  team2_p2 INTEGER REFERENCES players(id),
  team1_school TEXT,          -- school as reported for team 1 on this match
  team2_school TEXT,          -- school as reported for team 2 on this match
  g1 TEXT,                    -- NULL for result-only matches (scores not reported)
  g2 TEXT,
  g3 TEXT,
  winning_team INTEGER NOT NULL CHECK (winning_team IN (1, 2)),
  seed INTEGER CHECK (seed IN (1, 2, 3)),        -- league lineup; NULL = unknown
  tier TEXT CHECK (tier IN ('pals', 'ccs', 'norcal')),  -- invitational tier; NULL = league
  source_file TEXT,
  CHECK (seed IS NULL OR tier IS NULL)  -- a match is a league lineup OR an invitational tier
);

CREATE TABLE IF NOT EXISTS ratings (
  player_id INTEGER NOT NULL REFERENCES players(id),
  category TEXT NOT NULL,
  rating REAL NOT NULL,
  PRIMARY KEY (player_id, category)
);

CREATE TABLE IF NOT EXISTS rating_history (
  player_id INTEGER NOT NULL REFERENCES players(id),
  category TEXT NOT NULL,
  match_id INTEGER NOT NULL REFERENCES matches(id),
  date TEXT NOT NULL,
  rating REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS meets (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL,
  venue TEXT,
  school_a TEXT NOT NULL,
  school_b TEXT NOT NULL,
  score_a INTEGER,
  score_b INTEGER,
  winner TEXT,
  note TEXT,
  source_file TEXT
);

CREATE TABLE IF NOT EXISTS placings (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL,
  category TEXT NOT NULL CHECK (category IN ('boys_singles', 'girls_singles', 'boys_doubles', 'girls_doubles', 'mixed_doubles')),
  school TEXT,
  player1_id INTEGER NOT NULL REFERENCES players(id),
  player2_id INTEGER REFERENCES players(id),
  placement INTEGER NOT NULL CHECK (placement >= 1),
  source_file TEXT
);

CREATE INDEX IF NOT EXISTS idx_matches_date ON matches(date);
CREATE INDEX IF NOT EXISTS idx_history_player ON rating_history(player_id, category);
CREATE INDEX IF NOT EXISTS idx_meets_date ON meets(date);
CREATE INDEX IF NOT EXISTS idx_placings_player ON placings(player1_id, player2_id);
"""


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL lets readers run alongside the ingest recompute writer; busy_timeout
    # smooths brief lock contention instead of failing immediately.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()


CURRENT_VERSION = 3


def _migration_1(conn) -> None:
    """grad_year column on players (legacy DBs created before it existed)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(players)")}
    if "grad_year" not in cols:
        conn.execute("ALTER TABLE players ADD COLUMN grad_year INTEGER")


def _migration_2(conn) -> None:
    """Index placings by date (tournament-day queries)."""
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_placings_date ON placings(date)")


def _migration_3(conn) -> None:
    """matches.meet_id FK + backfill from date/school-pair inference."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(matches)")}
    if "meet_id" not in cols:
        conn.execute(
            "ALTER TABLE matches ADD COLUMN meet_id INTEGER "
            "REFERENCES meets(id)")
    # Backfill: link matches to the meet with the same date + school pair.
    index = {}
    for m in conn.execute("SELECT id, date, school_a, school_b FROM meets"):
        key = (m["date"],
               tuple(sorted([m["school_a"].casefold(),
                             m["school_b"].casefold()])))
        index.setdefault(key, m["id"])
    for match in conn.execute(
            "SELECT id, date, team1_school, team2_school FROM matches "
            "WHERE meet_id IS NULL"):
        t1, t2 = match["team1_school"], match["team2_school"]
        if not t1 or not t2:
            continue
        key = (match["date"],
               tuple(sorted([t1.casefold(), t2.casefold()])))
        meet_id = index.get(key)
        if meet_id:
            conn.execute("UPDATE matches SET meet_id = ? WHERE id = ?",
                         (meet_id, match["id"]))
    conn.commit()


MIGRATIONS = {1: _migration_1, 2: _migration_2, 3: _migration_3}


def _migrate(conn) -> None:
    """Apply pending migrations in order, tracking applied versions.

    Databases created before versioning existed are stamped at the version
    their actual schema supports (grad_year presence is the marker), so no
    migration runs twice and none is skipped.
    """
    conn.execute("""CREATE TABLE IF NOT EXISTS schema_version (
        version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)""")
    conn.commit()
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    current = row[0] or 0
    if current == 0:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(players)")}
        if "grad_year" in cols:
            current = 1
            conn.execute(
                "INSERT INTO schema_version (version, applied_at) "
                "VALUES (1, datetime('now'))")
            conn.commit()
    for version in range(current + 1, CURRENT_VERSION + 1):
        MIGRATIONS[version](conn)
        conn.execute(
            "INSERT INTO schema_version (version, applied_at) "
            "VALUES (?, datetime('now'))", (version,))
        conn.commit()