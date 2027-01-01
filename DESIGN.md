# Badminton Elo Rankings — High-Level Design

Small web app that ingests badminton match results from CSV, computes per-player Elo
ratings, and serves a dashboard for searching players, comparing them, and viewing
school-level aggregates (phase 2).

## Scope

- League scale: <= ~1000 matches per school season. All ratings are recomputed
  from scratch on every data load (correct, simple, fast at this scale).
- Categories (independent rating pools): **boys_singles**, **girls_singles**, **boys_doubles**, **girls_doubles**, **mixed_doubles**.
  Players are added automatically when they first appear in a CSV.
- Combined rating: weighted average across categories the player has played.

## Architecture

```
CSV files ──> ingest (parse/validate/normalize) ──> SQLite
                                                      │
              rating engine (recompute all) <─────────┘
                    │
                    v
              FastAPI app ──> Jinja + HTMX + Chart.js dashboard
```

### Layering

`app/routers/` (HTTP adapters, one module per domain) → `app/services/`
(cross-aggregate logic) → `app/repositories/` (SQL per aggregate); shared
identity keys live in `app/normalize.py`; schema evolution goes through
versioned migrations in `app/db.py`. A read-only JSON API (`/api/`) reuses
the same services layer.

### Stack

- Python 3, FastAPI, SQLite (stdlib `sqlite3` or SQLAlchemy — decide at impl time)
- Parsing with stdlib `csv` (dataset is tiny; pandas not needed)
- Frontend: Jinja2 templates + HTMX for interactivity + Chart.js for rating history
- Deployment: runs with `uvicorn`; Dockerized for homelab later

## Data model

```sql
CREATE TABLE players (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,            -- normalized (trim, case-folded for matching)
  school TEXT NOT NULL,
  UNIQUE (name, school)
);

CREATE TABLE matches (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL,            -- ISO date
  category TEXT NOT NULL CHECK (category IN ('boys_singles','girls_singles','boys_doubles','girls_doubles','mixed_doubles')),
  team1_p1 INTEGER NOT NULL REFERENCES players(id),
  team1_p2 INTEGER REFERENCES players(id),  -- NULL for singles
  team2_p1 INTEGER NOT NULL REFERENCES players(id),
  team2_p2 INTEGER REFERENCES players(id),  -- NULL for singles
  team1_school TEXT,             -- school as reported for team 1
  team2_school TEXT,             -- school as reported for team 2
  g1 TEXT,                       -- e.g. "21-18"; NULL for result-only matches
  g2 TEXT,
  g3 TEXT,                       -- NULL if 2-0
  winning_team INTEGER NOT NULL CHECK (winning_team IN (1, 2)),
  seed INTEGER CHECK (seed IN (1, 2, 3)),  -- league lineup; NULL = unknown
  tier TEXT CHECK (tier IN ('pals', 'ccs', 'norcal')),  -- invitational tier
  source_file TEXT,
  CHECK (seed IS NULL OR tier IS NULL)  -- league lineup XOR invitational tier
);

CREATE TABLE ratings (
  player_id INTEGER NOT NULL REFERENCES players(id),
  category TEXT NOT NULL,
  rating REAL NOT NULL,
  PRIMARY KEY (player_id, category)
);
```

Team membership is explicit: team1 = (team1_p1, team1_p2), team2 = (team2_p1,
team2_p2). This makes doubles head-to-head stats possible for free. Player
schools are stored on the player record (for filtering/aggregates), not on the
match — a match row does not repeat school columns.

## CSV format

Single CSV file, header row:

```
date,category,team1_player1,team1_player2,team1_school,team2_player1,team2_player2,team2_school,game1,game2,game3,winning_team,seed
2026-01-10,girls_singles,Asha Verma,,North,Bea Okafor,,South,21-18,21-19,,1,1
2026-01-12,boys_doubles,Cal Reyes,Dee Lin,North,Eli Novak,Fin Iyer,South,21-15,18-21,21-17,2,2
```

- `team1_player2` / `team2_player2` empty for the singles events; for doubles
  events a teammate may be left empty when their name was never reported
  (stored as NULL — the match still counts; the engine's team-average path
  handles a one-player team).
- `team*_school` is the pair's school, stored on each match as reported.
  A player's identity is (name, school), so the same name at two schools is
  two different players; the per-match school keeps meet attribution stable
  even if a player's record school changes.
- `winning_team` is `1` or `2`.
- `seed` (optional) is the lineup position `1`/`2`/`3`; empty = unknown lineup
  (counts at full rating weight).
- `game3` empty when a team wins 2-0.
- Validation rules: valid ISO date, category in enum, scores match `^\d{1,2}-\d{1,2}$`
  with a sane winner (badminton scoring: 21-point games, win by 2, cap at 30),
  non-empty names, correct player count per category. Invalid rows are reported,
  not silently dropped.

## Rating engine

- Starting rating: **1500** for a player's first match in each event.
- K-factor: **32** (configurable constant), scaled by lineup seed weight:
  1st ×1, 2nd ×2/3, 3rd ×1/3, unknown ×1 — mirrors the 3/2/1 meet scoring.
- Match context: a match is a league lineup (`seed` 1/2/3) or an invitational
  tier (`tier`: pals = level 1, ccs = level 2, norcal = level 3), never both.
  Tiers sit above league matches and scale by level — each level shifts win
  +0.1 / loss −0.1 from the (1.0, 1.0) baseline: PALs ×1.1/×0.9, CCS
  ×1.2/×0.8, NorCal ×1.3/×0.7 (`TIER_WEIGHTS`). League and unknown-lineup
  matches stay symmetric.
- Processing order: all matches sorted by date (stable, file order breaks ties).
- Singles events: standard Elo — expected score from rating difference;
  symmetric update for league matches, asymmetric for invitational tiers.
- Point differential: a clamped factor from the total-point margin scales both
  sides' movement (`dominance_factor`: center 15, scale 40, bounds [0.6, 1.5]);
  matches without reported scores move at face value.
- Doubles events: opposing team's expected score is computed from the two
  opponents' **average** rating; both teammates update symmetrically against it.
- Implemented: point-differential weighting — `dominance_factor` scales both
  sides by the total-point margin (winner's points minus loser's), centered on
  the season median (~15), swinging 1.0 per 40 points, clamped to [0.6, 1.5];
  result-only matches (walkovers, retirements) move at face value.
- Doubles head-to-head comes for free now that all four players are stored.
- Combined: weighted average of the player's event ratings, placeholder
  weights `{boys_singles: 0.2, girls_singles: 0.2, boys_doubles: 0.15,
  girls_doubles: 0.15, mixed_doubles: 0.3}` (TBD with real data), renormalized
  over events the player has played. Weights live in one config constant.
- Rating history: engine stores per-match rating snapshots (table
  `rating_history(player_id, category, date, rating)`) so the dashboard can chart it.

## API / pages

| Route | Purpose |
|---|---|
| `GET /` | Leaderboard: all players by selected rating (event toggle + combined), school filter |
| `GET /players/search?q=` | Type-ahead search (HTMX partial) |
| `GET /players/{id}` | Player page: per-category Elo cards, composite, rating history chart, W-L record, match list |
| `GET /compare?a={id}&b={id}` | Side-by-side: rating history overlay, current gap, head-to-head if any |
| `GET /ingest` | Batch entry grids (matches, placings, meets) + paste-to-grid parser + CSV upload |
| `POST /ingest` (or CLI `python -m app.ingest path.csv`) | Upload/ingest CSV, recompute, report validation errors |
| `POST /ingest/matches`, `POST /ingest/placings`, `POST /ingest/meets` | Batch grid submit (JSON rows): shared per-row validators, one recompute per batch (matches only), meet-linkage report |
| `POST /ingest/match`, `POST /ingest/placing` | Single-row endpoints (same validation path; kept for scripts/tests) |
| `GET /meets` | League meet results + recorded-lineup counts (meet entry lives on the Ingest page) |
| `GET /meets/{id}` | Meet detail: header + full match-up card with per-event lineup coverage |
| `GET/POST /meets/{id}/edit` | Edit a meet: date, venue, schools, scores, winner, note |
| `GET /movers` | Biggest rating gainers/decliners over a date range, per event |
| Phase 2: `GET /schools` | School aggregates: avg composite Elo, school rank, player counts |

## Project layout

```
elo/
  app/
    main.py           # FastAPI app + routes
    db.py             # schema + connection helpers
    ingest.py         # CSV parsing + validation
    ratings.py        # Elo engine + composite
    templates/        # Jinja: base, leaderboard, player, compare, schools
    static/           # htmx, chart.js (vendored), minimal css
  data/               # sample CSVs
  tests/
  DESIGN.md
```

## Phase 2 (deferred)

- School-level aggregates (avg composite Elo, school leaderboard).
- Point-differential K weighting.
- Docker/homelab deployment.
- Multiple seasons / date-range filtering on the dashboard.

## Decisions log

- Single CSV file (not one per category). ✅
- Doubles/mixed CSVs carry all four player names; outcome via `winning_team` 1|2. ✅
- Five separate events as independent rating pools: boys/girls singles and
  doubles, plus mixed doubles (replaces the earlier singles/doubles/mixed split). ✅
- Composite weights: placeholder 0.2/0.2/0.15/0.15/0.3, revisit once real data exists. ✅
- School aggregates deferred to phase 2. ✅
- Stack: Python + FastAPI + SQLite + Jinja/HTMX/Chart.js. ✅