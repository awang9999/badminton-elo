# Task List — Badminton Elo Rankings

Design reference: `DESIGN.md`. Tasks are ordered; each should be independently
committable and testable.

## Task 1: Project scaffold
- [ ] Python package layout (`app/`, `tests/`, `data/`)
- [ ] FastAPI app skeleton with health route, runs via `uvicorn app.main:app`
- [ ] SQLite schema creation (`players`, `matches`, `ratings`, `rating_history`)
- [ ] Sample CSV fixture (`data/sample.csv`) covering singles, doubles, mixed
- [ ] `requirements.txt` / pyproject, venv instructions
- **Acceptance**: `uvicorn` serves `/healthz`; DB file created with all tables on startup.

## Task 2: CSV ingestion
- [ ] Parse single CSV: `date,category,team1_player1,team1_player2,team1_school,team2_player1,team2_player2,team2_school,game1,game2,game3,winning_team`
- [ ] Normalize player names (trim, case-fold key); auto-create players with school
- [ ] Validation: ISO date, category enum, score regex + badminton sanity (21-pt, win by 2, cap 30), player counts per category, winning_team in {1,2}
- [ ] Collect and report all row errors (never silently drop); idempotent re-ingest (replacing prior matches from same file or dedupe by content)
- [ ] Tests with valid + invalid fixtures
- **Acceptance**: ingesting `data/sample.csv` populates players + matches; bad rows produce clear error reports.

## Task 3: Rating engine
- [ ] Recompute-all: sort matches by date (stable), reset ratings to 1500 baseline
- [ ] Singles Elo (K=32, expected score from diff)
- [ ] Doubles/mixed Elo vs opponents' average rating, symmetric teammate updates
- [ ] Rating history snapshots per match per category
- [ ] Composite rating: weighted avg over categories played, weights in one constant
- [ ] W-L record per player per category
- [ ] Tests: hand-computed small cases, doubles symmetry, composite renormalization
- **Acceptance**: pytest passes; sample CSV yields deterministic ratings + history.

## Task 4: Leaderboard page
- [ ] `/` route: table of players sorted by selected rating
- [ ] Category toggle (singles/doubles/mixed/composite) via HTMX
- [ ] School filter dropdown
- [ ] Shows rank, name, school, rating, W-L
- **Acceptance**: leaderboard renders in browser, toggle + filter work without full reloads.

## Task 5: Player page
- [ ] `/players/{id}`: per-category Elo cards + composite
- [ ] Rating history chart (Chart.js), per-category selection
- [ ] W-L record, recent match list with scores
- [ ] Type-ahead search (`/players/search?q=` HTMX partial) linked from nav
- **Acceptance**: searching a player and opening their page shows correct cards, chart, matches.

## Task 6: Compare page
- [ ] `/compare?a={id}&b={id}`: side-by-side rating history overlay (Chart.js)
- [ ] Current rating gap + per-category comparison
- [ ] Head-to-head record (all categories; doubles now possible since all 4 players stored)
- **Acceptance**: compare view renders overlay for any two players who have played.

## Task 7: Ingest workflow
- [ ] CLI: `python -m app.ingest path/to/file.csv`
- [ ] Web upload form (POST) with validation error display + success summary
- [ ] Trigger recompute after ingest
- **Acceptance**: uploading a CSV via the web UI updates ratings; invalid file shows row-level errors.

## Phase 2 (deferred)
- School aggregates page (avg composite Elo, school rank)
- Point-differential K weighting (stretch)
- Docker packaging + homelab deployment
- Season/date-range filtering