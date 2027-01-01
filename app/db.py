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
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    # Migrations for databases created before a column was added.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(players)")}
    if "grad_year" not in cols:
        conn.execute("ALTER TABLE players ADD COLUMN grad_year INTEGER")
    conn.commit()