# Task List — Badminton Elo Rankings

Design reference: `DESIGN.md`. Tasks are ordered; each should be independently
committable and testable.

## Task 1: Project scaffold
- [x] Python package layout (`app/`, `tests/`, `data/`)
- [x] FastAPI app skeleton with health route, runs via `uvicorn app.main:app`
- [x] SQLite schema creation (`players`, `matches`, `ratings`, `rating_history`)
- [x] Sample CSV fixture (`data/sample.csv`) covering singles, doubles, mixed
- [x] `requirements.txt` / pyproject, venv instructions
- **Acceptance**: `uvicorn` serves `/healthz`; DB file created with all tables on startup.

## Task 2: CSV ingestion
- [x] Parse single CSV: `date,category,team1_player1,team1_player2,team1_school,team2_player1,team2_player2,team2_school,game1,game2,game3,winning_team`
- [x] Normalize player names (trim, case-fold key); auto-create players with school
- [x] Validation: ISO date, category enum, score regex + badminton sanity (21-pt, win by 2, cap 30), player counts per category, winning_team in {1,2}
- [x] Collect and report all row errors (never silently drop); idempotent re-ingest (replacing prior matches from same file or dedupe by content)
- [x] Tests with valid + invalid fixtures
- **Acceptance**: ingesting `data/sample.csv` populates players + matches; bad rows produce clear error reports.

## Task 3: Rating engine
- [x] Recompute-all: sort matches by date (stable), reset ratings to 1500 baseline
- [x] Singles Elo (K=32, expected score from diff)
- [x] Doubles/mixed Elo vs opponents' average rating, symmetric teammate updates
- [x] Rating history snapshots per match per category
- [x] Composite rating: weighted avg over categories played, weights in one constant
- [x] W-L record per player per category
- [x] Tests: hand-computed small cases, doubles symmetry, composite renormalization
- **Acceptance**: pytest passes; sample CSV yields deterministic ratings + history.

## Task 4: Leaderboard page
- [x] `/` route: table of players sorted by selected rating
- [x] Category toggle (singles/doubles/mixed/composite) via HTMX
- [x] School filter dropdown
- [x] Shows rank, name, school, rating, W-L
- **Acceptance**: leaderboard renders in browser, toggle + filter work without full reloads.

## Task 5: Player page
- [x] `/players/{id}`: per-category Elo cards + composite
- [x] Rating history chart (Chart.js), per-category selection
- [x] W-L record, recent match list with scores
- [x] Type-ahead search (`/players/search?q=` HTMX partial) linked from nav
- **Acceptance**: searching a player and opening their page shows correct cards, chart, matches.

## Task 6: Compare page
- [x] `/compare?a={id}&b={id}`: side-by-side rating history overlay (Chart.js)
- [x] Current rating gap + per-category comparison
- [x] Head-to-head record (all categories; doubles now possible since all 4 players stored)
- **Acceptance**: compare view renders overlay for any two players who have played.

## Task 7: Ingest workflow
- [x] CLI: `python -m app.ingest path/to/file.csv`
- [x] Web upload form (POST) with validation error display + success summary
- [x] Trigger recompute after ingest
- **Acceptance**: uploading a CSV via the web UI updates ratings; invalid file shows row-level errors.

## Phase 2 (not started) (deferred)
- School aggregates page (avg composite Elo, school rank)
- Point-differential K weighting (stretch)
- Docker packaging + homelab deployment
- Season/date-range filtering
---

# Phase 2 Task List (prioritized)

## Task P1: Player merge tool + ingest duplicate detection
- [x] Ingest-time warning when a newly created player name is near-duplicate of an existing one (advisory, non-blocking; difflib ratio > 0.85 on space-stripped names)
- [x] Warnings surfaced in web ingest result + CLI output
- [x] `merge_players(conn, source_id, target_id)`: reassign match FKs, delete source player, recompute (history/ratings regenerate)
- [x] Detect degenerate matches (source and target appeared in the same match) and report; recompute skips them
- [x] UI: merge page from player page with target picker, preview (match counts, degenerate matches), confirm; success banner on target player page
- [x] Tests: merge mechanics, degenerate detection, duplicate warnings, validation
- **Acceptance**: merging two variant-name players consolidates their matches and ratings; ingest of a near-duplicate name prints a warning.

## Task P2: Predicted win probability on Compare page
- [x] Compute E = 1/(1+10^((rb-ra)/400)) for the selected category when both players have ratings
- [x] Display as percentage bar ("Asha 68% — Bea 32%"); hidden when ratings missing
- [x] Tests: hand-computed probabilities
- **Acceptance**: compare page shows predicted outcome for any two rated players.

## Task P3: Movers page (rating trends over a date range)
- [x] `/movers`: from/to date inputs (default = full season), event tabs (5 events)
- [x] Per player/event: baseline = last snapshot before `from` (else 1500), current = last snapshot through `to`; only players active in range
- [x] Top 10 gainers + top 10 decliners tables
- [x] Nav link; tests with hand-computed scenarios
- **Acceptance**: movers page reflects rating changes within the selected window.

## Task P4: Meets + placings capture
- [x] `meets` table: date, venue, school_a, school_b, score_a, score_b, winner, note, source_file
- [x] `placings` table: date, category, school, player1_id, player2_id (nullable for singles), placement, source_file
- [x] CSV ingest with header auto-detection (venue -> meets, placement -> placings, else matches); validation; idempotent per source_file
- [x] `/meets` page: season meet results; player page: tournament placings section
- [x] Seed CSVs transcribed from season data (git-ignored); README + ingest page format notes
- [x] Tests for both ingestors + pages
- **Acceptance**: meet totals and invitational placings are stored, displayed, and survive re-ingest.

## Task P5: School dashboard
- [ ] `/schools`: per school — player count, avg composite, meet record (W-L from meets table), top player
- [ ] Nav link; tests
- **Acceptance**: schools page ranks schools with aggregates consistent with leaderboard/meets data.

## Backlog (not scheduled)
- Upset tracker (lower-rated wins, by rating differential)
- Doubles pair chemistry (win rate per pair)
- Rating distribution histograms per event
- Ratings/leaderboard export (CSV/JSON)
- Bulk multi-file ingest; ingest dry-run preview
- Point-differential K weighting; docker/homelab deploy; provisional-rating flags
