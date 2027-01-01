# Badminton Elo Rankings

A small web app for a school badminton league. It ingests match results (CSV upload
or manual form entry), computes per-player Elo ratings across five events, and serves
a dashboard for leaderboards, player pages, and head-to-head comparisons. The codebase
is a layered FastAPI app (routers → services → repositories) with a versioned SQLite
schema, structured logging, a read-only JSON API, and a one-command safe redeploy —
see **Architecture** below; the design history lives in `docs/REFACTORING.md`.

## How game data is stored

**SQLite is the source of truth — CSVs are an input format only.**

- All matches live in `data/elo.db` (SQLite), in the `matches` table along with
  `players`, `ratings`, and `rating_history`. The database file is gitignored; it is
  created automatically on first run.
- **CSV upload**: an uploaded file is saved under `data/uploads/` for provenance and
  each match row records its `source_file`. Re-uploading the same file *replaces*
  that file's previously ingested rows (idempotent), so corrections are just
  "fix the CSV, re-upload".
- **Manual entry**: the ingest page uses batch grids — enter every match,
  placing, or meet from one day, or paste CSV/TSV lines straight into the
  match grid, review them, and save the whole batch at once (ratings recompute
  once per batch).
  Entries are tagged `source_file = "manual form"` and are never touched by
  CSV re-ingestion. Result-only matches are supported (all game fields empty),
  and the batch report says which league meet each saved match belongs to
  (date + school pair), nudging you to record any meet that is missing.
  Identical re-submissions are deduplicated (the same match/meet/placing updates
  or skips instead of duplicating), and saved league matches are linked to their
  meet via `matches.meet_id`.
- **Ratings are never incrementally updated.** Every ingest triggers a full
  recomputation of all ratings and history from the complete matches table, in date
  order. At league scale (≤ ~1000 matches/season) this is instant and always correct.
- **Schema changes go through versioned migrations** (`app/db.py`): a
  `schema_version` table tracks applied migrations and `init_db` runs any that
  are pending on startup — existing databases upgrade in place, new ones are
  created at the current schema directly. No manual DB surgery.

### Schema summary

```sql
players(id, name, school, name_key, school_key, grad_year)
        -- identity = (name_key, school_key); grad_year = graduation year (nullable)
matches(id, date, category, team1_p1, team1_p2, team2_p1, team2_p2,
        team1_school, team2_school, g1, g2, g3, winning_team, seed, tier,
        source_file, meet_id)
        -- team*_school = schools as reported for that match (stored even though
        --   identity is name+school on the players table)
        -- seed = league lineup 1/2/3; tier = invitational level (pals/ccs/norcal);
        -- a match carries one or the other (or neither = unknown)
        -- meet_id = nullable FK to the league meet this match belongs to
meets(id, date, venue, school_a, school_b, score_a, score_b, winner, note,
      source_file)
placings(id, date, category, school, player1_id, player2_id, placement,
         source_file)
ratings(player_id, category, rating)              -- current rating per player per event
rating_history(player_id, category, match_id, date, rating)  -- after each match
schema_version(version, applied_at)               -- migration tracking
```

## The rating model (short version)

Full explanation for users lives on the app's `/how-it-works` page; implementation
notes for contributors:

- Five **independent rating pools**: `boys_singles`, `girls_singles`, `boys_doubles`,
  `girls_doubles`, `mixed_doubles`. First match in an event starts a player at 1500.
- Standard Elo: `E = 1 / (1 + 10^((opp − self)/400))`, update `R += K × W × (S − E)`
  with `K = 32` and lineup weight `W`. League-match winner/loser changes are
  symmetric; invitational tiers are asymmetric (see Lineup weighting).
- Doubles events: the opposing team is represented by the **average rating of its
  two players**; both teammates receive the same delta.
- **Lineup weighting (W)**: first-seed games move ratings by the full K,
  second-seed by 2/3, third-seed by 1/3 — mirroring the league's 3/2/1 meet
  scoring. Invitational matches (a tier instead of a lineup) are weighted
  asymmetrically by level — PALs ×1.1/×0.9, CCS ×1.2/×0.8, NorCal ×1.3/×0.7
  (win/loss) — they require significant filtering to enter. Point-differential
  weighting scales both sides by how decisive the match was (see
  `dominance_factor` in `app/ratings.py`).
- **Combined** = weighted average over the eligible events a player has
  played (weights renormalized). Boys play BS/BD/MX, girls play GS/GD/MX;
  per-gender weights (40/30/30) sum to the full 1.0 in
  `COMPOSITE_WEIGHTS_BOYS` / `COMPOSITE_WEIGHTS_GIRLS`. Placeholders for now.

## Architecture

Layered FastAPI app — each layer only depends on the one below it:

```
HTTP request
  → app/routers/      thin HTTP adapters, one module per domain
                      (leaderboard, players, matches, meets, ingest, views,
                       auth, admin, api)
  → app/services/     cross-aggregate logic (leaderboard rows, movers window,
                      player-page assembly, meet detail sections, batch ingest)
  → app/repositories/ SQL per aggregate (players, matches, meets, placings,
                      ratings)
```

- `app/main.py` is just the app factory (`create_app`) — middleware, router
  registration, and startup (init + sample ingest + recompute).
- `app/constants.py` holds the shared taxonomy (categories, labels, leagues,
  active-player cutoff); `app/normalize.py` is the single source for identity
  keys (name_key/school_key) used by ingest, editing, and merging.
- `app/db.py` owns the SQLite connection (WAL + busy_timeout), the schema, and
  the versioned migration system.
- `app/ingest.py` / `app/ratings.py` are the ingest and rating-engine modules;
  `app/auth.py` is the site-login middleware; `app/players.py` holds merge logic.
- **Observability**: structured logging to the service journal (recompute
  durations, batch summaries, login failures, merges); `/healthz` reports DB
  counts, schema version, and the deployed commit.
- **JSON API**: `/api/*` (read-only: leaderboard, player, matches, meets,
  movers) reuses the same services layer; site login applies.
- **Maintenance**: `/admin/data` (hidden, login-protected) browses raw tables
  and exports CSV/JSON/SQL; `scripts/redeploy.sh` does backup → pull →
  restart → health-check; `scripts/smoke.sh` is a read-only page smoke test.
- Operations runbook: `docs/HOSTING.md`; refactor review + plan:
  `docs/REFACTORING.md`.

## Project structure

```
elo/
├── app/
│   ├── main.py            # app factory (create_app) + module-level app shim
│   ├── db.py              # SQLite connection (WAL), schema, versioned migrations
│   ├── constants.py       # categories, labels, leagues, active-player cutoff
│   ├── normalize.py       # identity keys (name_key/school_key) — single source
│   ├── render.py          # shared Jinja2 template rendering
│   ├── auth.py            # site-login middleware
│   ├── ingest.py          # CSV parsing/validation, ingest_row, CLI entry
│   ├── ratings.py         # Elo engine: recompute_all, composite, W-L, constants
│   ├── players.py         # merge logic (preview + merge)
│   ├── routers/           # HTTP adapters per domain (leaderboard, players,
│   │                      #   matches, meets, ingest, views, auth, admin, api)
│   ├── services/          # cross-aggregate logic (leaderboard, movers,
│   │                      #   player_page, meets, display, ingest_batch)
│   ├── repositories/      # SQL per aggregate (players, matches, meets,
│   │                      #   placings, ratings)
│   └── templates/         # Jinja2 templates (base + pages + partials/)
├── scripts/
│   ├── smoke.sh           # read-only page smoke test (local)
│   └── redeploy.sh        # safe deploy: backup → pull → restart → health check
├── data/
│   ├── sample.csv         # demo data, auto-ingested on first run if DB is empty
│   ├── elo.db             # SQLite database (gitignored, auto-created)
│   └── uploads/           # uploaded CSVs kept for provenance (gitignored)
├── tests/                 # pytest suite (ingest, ratings, routes, meets, merge)
├── docs/
│   ├── HOSTING.md         # operations runbook
│   └── REFACTORING.md     # refactor review + plan (design history)
├── DESIGN.md              # high-level design + decisions log
├── TASKS.md               # task breakdown and status
└── requirements.txt
```

No frontend build step: templates are server-rendered Jinja2, with HTMX for
interactivity and Chart.js from CDN for charts.

## Getting started

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# run the app (auto-creates data/elo.db and ingests data/sample.csv if empty)
.venv/bin/uvicorn app.main:app --reload
# → http://127.0.0.1:8000
```

### Tests

```bash
.venv/bin/python -m pytest tests/ -q
```

All tests use temporary databases (`tmp_path` + monkeypatched `DB_PATH`), so they
never touch `data/elo.db`.

### CLI ingestion

```bash
.venv/bin/python -m app.ingest path/to/matches.csv
```

### JSON API & health

A read-only JSON API mirrors the main views (site login applies):
`/api/leaderboard`, `/api/players/{id}`, `/api/matches`, `/api/meets`,
`/api/movers`. `/healthz` reports DB reachability, data counts, schema
version, and the deployed commit. Application events (ingests, recomputes,
login failures, merges) are logged to the service journal
(`journalctl -u elo`).

## CSV format

Uploads are **auto-detected by header**: a `venue`/`school_a` header means a meets
file, a `placement` header means a placings file, otherwise it's a matches file.
`python -m app.ingest` dispatches the same way.

### Matches

```
date,category,team1_player1,team1_player2,team1_school,team2_player1,team2_player2,team2_school,game1,game2,game3,winning_team,seed,tier
```

- `date`: ISO `YYYY-MM-DD`
- `category`: one of the five event names above
- `team*_player2`: empty for singles events; for doubles events, leave one
  empty only if that teammate was never reported (stored as missing — the
  match still counts and the short team is rated against the pair average)
- `game*`: match-winner perspective — the match winner's score comes first in
  every game, so games they dropped read `x-21` (a 2–1 win reads
  `21-18, 19-21, 21-15`); `game3` empty for 2–0 wins. Player pages re-order
  scores to the viewed player's perspective.
  All three game fields empty = result-only match (winner recorded, scores not reported)
- `winning_team`: `1` or `2`
- `seed` (optional): league lineup position — `1`, `2`, or `3`; empty = unknown.
  Weights rating movement: 1st ×1, 2nd ×2/3, 3rd ×1/3.
- `tier` (optional): invitational level — `pals`, `ccs`, or `norcal`
  (PALs = level 1, CCS = level 2, NorCal = level 3). A match is a league
  lineup (`seed`) or an invitational tier, not both. Tiers sit above league
  matches and scale by level (NorCal > CCS > PALs): `TIER_WEIGHTS` in
  `app/ratings.py` — PALs ×1.1/×0.9, CCS ×1.2/×0.8, NorCal ×1.3/×0.7
  (win/loss).
- `team*_school`: the pair's school, **stored on the match as reported** —
  meet attribution and match-up cards don't depend on a player's current
  school record.
- Players are identified by **name + school**: the same name at two different
  schools is two players (e.g. Justin Li of Westmoor vs Justin Li of South San
  Francisco). Spelling variants of one player are merged from the player page.

### Meets (team results)

```
date,venue,school_a,school_b,score_a,score_b,winner,note
```

Scores and winner are optional (useful when the total wasn't recorded); if a
winner is given it must be one of the two schools. Shown on `/meets`, which
also has a form to record a meet directly and a **Recorded** column showing
how many of the meet's 15 lineups are in the data. Each meet links to a
detail page with the full match-up card (lineups, seeds/tiers, scores) and
per-event coverage counts, so sparse data is visible rather than implicit.

League meet scoring: within each event, the first-seeded lineup's winner gets
3 points, second-seeded 2, third-seeded 1 — five events, so a full meet totals
30. When all three lineups per event are recorded but the total wasn't
reported, the total can be inferred from match results (inferred rows are
noted as such in the seed file). Meets with only first-seed lineups recorded
cannot be inferred: other schools in the league report just their first-seed
games, so totals for those meets must come from league records instead.

League membership lives in `LEAGUES` in `app/main.py` (school names, matched
case-insensitively). The leaderboard and `/schools` pages carry a league
filter; schools outside every league (invitational-only teams) only appear
under "All leagues".

### Placings (tournament results)

```
date,category,school,player1,player2,placement
```

`player2` is required for doubles events and must be empty for singles.
Players are created if unknown; placings show on player pages. Placings do
not affect Elo ratings.

Validation rejects bad dates, unknown categories, nonsensical scores (must be
won at 21, by 2, capped at 30), and wrong player counts per event. Invalid rows
are reported individually, never silently dropped.

## Contributor notes

- **Python 3.14+**, no framework magic beyond FastAPI; keep it simple — plain
  `sqlite3`, no ORM.
- **One validation path**: manual form entries and CSV rows both go through
  `ingest_row()` in `app/ingest.py`. Don't add validation anywhere else.
- **Tunable constants** live at the top of `app/ratings.py` (`START_RATING`,
  `K_FACTOR`, `COMPOSITE_WEIGHTS_BOYS`/`_GIRLS`). The `/how-it-works` page
  reads them, so it stays in sync automatically.
- **Event labels/abbreviations** (BS, GS, BD, GD, MX) are in `EVENT_LABELS` in
  `app/main.py`.
- Routes render templates via `_render()`; HTMX partials live in
  `templates/partials/`.
- Before committing, run the test suite; there is no linter configured yet.
- Design decisions are recorded in `DESIGN.md` (decisions log at the bottom) —
  append there when making a non-obvious choice.

## Roadmap (phase 2)

- School-level aggregates (avg combined Elo, school ranking)
- Point-differential K weighting (stretch)
- Docker packaging + homelab deployment
- Season/date-range filtering