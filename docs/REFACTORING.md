# Refactoring Review & Plan

Comprehensive review of data access, data modification, and storage schema, with three
refactoring directions and a phased implementation plan. Written 2027-01-01 from a full
read of `app/` (main 1170 lines / 29 routes, db, ingest, ratings, players, auth), the
templates, and the 102-test suite.

## 1. Current state

### 1.1 Storage schema (app/db.py)

**Strengths (better than they look):**
- CHECK constraints already enforce: category enum, `winning_team IN (1,2)`,
  `seed IN (1,2,3)`, tier enum, and the seed/tier mutual exclusion.
- Foreign keys with `PRAGMA foreign_keys = ON` per connection: matches→players (four
  slots), ratings→players, rating_history→players+matches, placings→players.
- `UNIQUE (name_key, school_key)` player identity; four indexes (matches date,
  rating_history (player, category), meets date, placings players).
- Pragmatic denormalization: per-match team schools stored as reported; games as
  g1/g2/g3 text columns.

**Gaps:**
- **(S1) meets ↔ matches have no relationship.** They are linked only by inference
  (date + school-pair casefold match). Editing a meet's date or schools silently
  orphans its matches (the detail page then shows 0/N lineups). No FK, no guard.
- **(S2) Ad-hoc migrations.** `init_db` = `CREATE TABLE IF NOT EXISTS` + one-off
  `ALTER TABLE players ADD COLUMN grad_year`. No schema_version table, no ordered
  migration path; future constraint changes need SQLite table-rebuilds — a systematic
  approach is needed before the schema grows again.
- **(S3)** `placings.date` is unindexed (minor); the singles/doubles player2 rule is
  app-level only, not schema-level.
- **(S4)** School names are free text in matches/meets/placings plus
  players.school/school_key; the strip/casefold normalization rule is duplicated across
  modules; near-miss variants ("San Mateo" vs "San Mateo Academy") will not link across
  sources.
- **(S5)** rating_history grows unbounded (fine for years); recompute deletes and
  rebuilds it wholesale (correct at this scale, O(all matches)).

### 1.2 Data access patterns

- Per-request `sqlite3.connect` via `get_connection()`; Row factory; FK pragma. No
  pooling — correct for SQLite at this scale.
- SQL is scattered: 29 routes in `main.py` plus helpers in `ingest.py`, `ratings.py`,
  `players.py`. No repository layer.
- **N+1 hotspots:**
  - `_match_display` (main.py): per-match, per-player-slot name lookups — a player page
    with 50 matches issues ~200 small queries.
  - `/movers`: one `rating_history` query per player inside the loop (238 players →
    238 queries per render).
  - `/meets/{id}`: loads all matches for the date, then filters pairs in Python
    (acceptable; bounded by date).
  - `_leaderboard_rows`: bulk loads (players, ratings, W-L) — good.
- Repeated queries: the DISTINCT-school list is rebuilt in 4+ routes; player-name maps
  are rebuilt per request.
- Template context is assembled ad hoc per route (`_render` injects `request`); no
  context processors; display logic is duplicated (`players.py::_describe/_match_teams`
  vs `main.py::_match_display`).
- Layering smell: `players.py` imports `normalize_name` from `ingest.py`
  (players → ingest dependency).

### 1.3 Data modification patterns

- **One write philosophy:** `recompute_all()` after every ingest/merge (delete ratings +
  history, rebuild from all matches). Correct and simple at ≤1000 matches; every change
  stays auditable through history.
- **Ingest semantics differ by source:**
  - CSV paths (`ingest_csv`, meets, placings): idempotent *replace* keyed on
    `source_file` (DELETE the file's rows, re-insert) — the "fix the CSV, re-upload"
    workflow.
  - Manual paths (forms/batch grids): append-only, `source_file='manual form'`. **No
    dedup/upsert**: re-submitting the same match/meet/placing duplicates it.
- **Transaction granularity:** `ingest_row` commits per row; batch endpoints continue
  past per-row errors and commit each row ("Saved X of Y" reporting); CSV files commit
  once at the end.
- **Provenance interaction:** `source_file` doubles as the replacement key; edits to
  CSV-sourced rows (e.g. meet edits) are overwritten when that CSV is re-uploaded
  (documented); manual rows are untouched by CSV re-uploads.
- **Merge (players.py):** re-points matches (four slots), drops source ratings/history,
  deletes the player; caller recomputes. Degenerate self-play matches are surfaced in
  the preview and skipped by the engine.
- **Bug (B1) — merge ignores placings.** `placings.player1_id/player2_id` have FKs to
  players, so merging a player who *has placings rows* raises `IntegrityError` on
  `DELETE FROM players`: the route 500s, the transaction rolls back, and the merge
  silently does not happen. Untested (test_merge.py has no placings case). Correct
  behavior: re-point placings like matches (awards move to the canonical record).
- No audit trail or soft deletes anywhere; deletes are hard (CSV replace, merge).

### 1.4 Code organization, tests, serving

- `main.py`: 1170 lines, 29 routes — HTTP + SQL + business logic + constants (LEAGUES,
  EVENT_LABELS, TIER_LABELS, CATEGORIES) in one module. Auth middleware (auth.py),
  engine (ratings.py), and ingest (ingest.py) are already separate.
- Templates: 16 files; base.html layout/nav/inline CSS; ingest.html is 450 lines (three
  grids + paste JS); no shared component partials beyond three result/hint fragments.
- Tests: 102 across 5 files — solid behavior net for routes/ingest/ratings/merge/meets.
  Gaps: merge+placings (B1), migration paths, no perf tests.
- Config scattered: DB_PATH (db.py), leagues/labels (main.py), auth env (auth.py),
  tier/weight constants (ratings.py). No app factory; module-level `app` (app.main:app)
  works with the current systemd/uvicorn runbook.
- Serving: single uvicorn worker behind systemd; **no WAL/busy_timeout pragmas**;
  `/healthz` minimal; no application-level logging (ingests, login failures, and rate
  limiter hits are silent beyond uvicorn access logs).

## 2. Three refactoring directions

### Direction A — Modular monolith: routers + services + repositories

**What:** split `main.py` into FastAPI `APIRouter` modules by domain (leaderboard,
players, meets, ingest, auth, health/options); move all SQL into `app/repositories/`
(players, matches, meets, placings, ratings/history); move cross-aggregate logic into
`app/services/` (leaderboard rows, movers window, meet-detail assembly, ingest
orchestration, player merge, shared display helpers). Routes become thin adapters:
parse input → call service → render template (contexts unchanged).

**Why easier to extend:** one obvious home per feature (match editing = repository
method + service + small route); unit-testable without HTTP; the duplicated display
helpers collapse; N+1 fixes localize to repository bulk/join methods.
**Why easier to serve:** smaller import graph; clean boundary for a future JSON API
(services are renderer-agnostic); easier onboarding.
**Trade-offs/risk:** large mechanical diff; behavior-drift risk — mitigated by keeping
templates + contexts byte-identical and running the full test suite + a smoke checklist
per step. No data changes.

### Direction B — Data-layer hardening: migrations, relationships, integrity

**What:**
1. **Versioned migrations**: `schema_version` table + ordered migrations applied by
   `init_db` (0001 baseline = current schema incl. grad_year; 0002 placings date index;
   0003 matches.meet_id FK + backfill; SQLite table-rebuild pattern where ALTER can't
   express a change). Replaces ad-hoc ALTERs.
2. **meets ↔ matches link (fixes S1)**: nullable `matches.meet_id` FK; backfill
   existing matches by the date+pair inference; meet detail prefers `meet_id` and falls
   back to inference for NULL rows; meet edit gets a guard (re-point or warn) when a
   date/school change would orphan matches.
3. **Merge/placings bug fix (B1)**: re-point placings in `merge_players` + test.
4. **Normalization consolidation**: one module (e.g. `app/normalize.py`) owning
   name_key/school_key rules, used by ingest, edit routes, and merge; `players.py`
   stops importing from `ingest.py`.
5. Small schema wins: `placings(date)` index; consider a schema-level CHECK for the
   placings singles/doubles player2 rule.
6. SQLite pragmas: WAL + busy_timeout in `get_connection`.

**Why easier to extend:** the schema evolves safely (no ALTER archaeology); the
meet/match relationship makes future features (meet reports, lineup audits) trustworthy;
one normalization path keeps new ingest sources from drifting.
**Why easier to serve:** WAL reduces read/write contention during ingest recomputes;
integrity reduces support incidents.
**Trade-offs/risk:** touches live data (hosted + local) — requires a backup before
migration, post-migration verification (row counts + rating deltas vs a pre-migration
recompute must be zero), and a rollback plan. The FK backfill must reuse today's
casefold pair-matching rule.

### Direction C — Serving & operations: factory, config, observability, scaling path

**What:**
1. **`create_app(config)` factory** + a Config dataclass sourced from env (DB path,
   auth user/pass/secret, leagues, labels); the module-level `app` becomes a thin
   uvicorn-compat shim so `app.main:app` (systemd) keeps working.
2. **Observability:** stdlib logging (ingest counts, recompute duration, login
   failures + rate-limit hits, merge events); richer `/healthz` (DB reachable, match
   count, last match date, git commit).
3. **Deploy hardening:** pre-deploy backup hook in the redeploy script (nightly
   `.backup` + S3 already exist); document the single-writer discipline (recompute
   serializes writes; WAL permits concurrent readers).
4. **Optional JSON API boundary:** `/api/` routers (leaderboard, player, ingest status)
   reusing the services — enables future mobile/dashboards without touching HTML routes.
   (Sketch only unless requested.)

**Why easier to serve:** config without code edits (credentials rotation, staging vs
prod); observable failures (logs instead of guesswork); safe restarts; a documented
scaling path (the repository layer would make a later Postgres move feasible; at current
scale one worker + WAL is sufficient).
**Why easier to extend:** new features inherit config + logging; the API boundary
invites non-HTML clients.
**Trade-offs/risk:** factory refactor touches the entrypoint and test fixtures
(conftest adapts); low behavior risk; logging must not leak credentials (mask).

## 3. Recommended plan (phased; each phase independently shippable)

**Phase 0 — Safety net + correctness (before any restructuring).**
- Fix B1 (merge re-points placings) + regression test (merge a player with placings:
  awards move, no 500, history regenerated).
- Characterization tests: recompute_all edge cases (result-only matches, degenerate
  self-play skip, seed/tier weighting interactions), CSV replace semantics, merge FK
  ordering.
- A smoke-checklist script (curl sequence over every page + key flows) for post-refactor
  verification.

**Phase 1 — Direction A (structure, no data change).**
- App-factory skeleton + router split + repositories/services extraction; templates and
  contexts identical; opportunistically fix the N+1s (bulk name map for `_match_display`,
  single grouped query for movers).
- Verify: full test suite + smoke checklist; deploy; hosted spot-check.

**Phase 2 — Direction B (data layer).**
- Migration system + baseline; grad_year folded into baseline (ALTER migration kept for
  old DBs); meet_id FK + backfill + detail lookup + edit guard; placings index;
  normalization consolidation; WAL pragmas.
- Verify locally first; then hosted: back up elo.db → migrate → compare counts and
  recompute rating deltas (must be zero) → rollback plan = restore backup.

**Phase 3 — Direction C (serving polish).**
- Logging + health enrichment + deploy backup hook (+ optional /api sketch).
- Update README / DESIGN / HOSTING runbook.

Rollback per phase: `git revert` (Phase 2 additionally: restore the DB backup).
Sequencing rationale: A before B because clean module boundaries make the schema work
easier to place and test; B before C because integrity + WAL benefit the polished
runtime; the B1 bug fix goes first because it is live-data correctness.

Rough effort: Phase 0 ~half session; Phase 1 ~1–2 sessions; Phase 2 ~1 session plus
hosted verification; Phase 3 ~half session.

## 4. Open questions for the owner

1. **meets ↔ matches**: (a) `meet_id` FK + backfill with inference fallback for legacy
   NULLs [recommended], or (b) keep pure inference and add an edit guard that blocks or
   warns on orphaning edits?
2. **Manual-entry duplicates**: add upsert/dedup (same date + pair + players updates
   instead of inserting), or keep append-only and rely on the edit UIs?
3. **JSON API** (Direction C optional item): now or later?
4. **Match editing** (discussed earlier): schedule after Phase 1, where the
   services/repositories make it straightforward?
5. **Postgres ambition**: repositories would make a future move feasible; not
   recommended at current scale — confirm staying on SQLite?
6. If not all three directions: which preference/ordering?

## 5. Owner decisions (2027-01-01)

1. **meets ↔ matches**: option (a) — `matches.meet_id` FK + backfill, with inference
   fallback for legacy NULL rows (Phase 2).
2. **Manual-entry duplicates**: add upsert/dedup — manual match/meet/placing entries
   with the same key update instead of duplicating (Phase 2).
3. **JSON API**: build in Phase 3 (not just a sketch).
4. **Match editing**: Phase 1.5 (after structure, before data migration).
5. **Database**: stay on SQLite (WAL + single-writer discipline; the repository layer
   keeps a future Postgres move feasible if ever needed).
6. **New owner request**: a hidden raw-data route — browse tables + export (per-table
   CSV/JSON plus a full `.sql` dump via `iterdump`). Auth-protected by the site login,
   not linked from navigation. Phase 1.5.

## 6. Revised plan

- **Phase 0 — DONE (2027-01-01)**: B1 merge/placings fix + regression tests;
  `scripts/smoke.sh` read-only smoke checklist. (Characterization coverage for
  recompute/ingest semantics already existed in test_ratings/test_ingest/test_meets.)
- **Phase 1 — DONE (2027-01-01, commits 5144bba / 663cc2f / cea45bd)**: constants +
  render + repositories + services layer; hot routes rewired (N+1 fixes: player page,
  movers, compare, batch meet lookup); app factory + six domain routers; main.py
  1170 → 44 lines. 104 tests + smoke 15/15; deployed and verified.
- **Phase 1.5 — DONE (2027-01-01, commit 26f549b)**: match editing + delete
  (FK-safe history cleanup) linked from player pages; hidden `/admin/data`
  browser with per-table CSV/JSON export + full `.sql` dump (site login
  applies). 106 tests; deployed.
- **Phase 2 — DONE (2027-01-01, commits 4fa6329 / 5d0e5b2 / 9e90c6d)**: versioned
  migration system (schema_version; migrations 1–3: grad_year, placings date index,
  matches.meet_id FK + pair backfill); WAL + busy_timeout; match→meet linking at
  ingest + link-on-meet-create + relink on date change + meet-edit guard;
  manual-entry dedup/upsert (matches/meets/placings); normalization consolidated
  into app/normalize.py. Hosted migration verified: backup taken
  (/root/elo-pre-phase2.db), 318 matches intact, 190 backfilled, ratings
  deterministic (zero delta by construction). Known gap: CSV meet ingestion
  doesn't link matches immediately (detail-page fallback covers display).
  112 tests; smoke 15/15.
- **Phase 3 — DONE (2027-01-01, commit babad51)**: stdlib logging (recompute
  durations, batch ingest summaries, login failures/lockouts, merges — visible
  via `journalctl -u elo`); enriched `/healthz` (DB counts, last match date,
  schema version, git commit); `scripts/redeploy.sh` safe-deploy hook
  (backup → pull → restart → health check, dogfooded on the host);
  read-only JSON API `/api/` (leaderboard, player, matches, meets, movers —
  site login applies); README / DESIGN / HOSTING updated. 113 tests;
  smoke 15/15; deployed and verified.

**Refactor complete — all four phases done.**