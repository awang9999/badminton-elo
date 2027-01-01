"""FastAPI application: routes and templates."""

import datetime
import sqlite3
from pathlib import Path

from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.auth import (COOKIE, MAX_AGE, AuthMiddleware, auth_enabled,
                      check_credentials, clear_failures, client_ip, current_user,
                      is_locked, make_session_cookie, note_failure, safe_next)
from app.db import get_connection, init_db
from app.ingest import (ingest_csv, ingest_placing_row, ingest_row,
                        normalize_name, validate_meet_row)
from app.ingest import DATE_RE, ingest_auto
from app.players import (
    MergeError, find_players_by_name, merge_players, merge_preview,
)
from app.ratings import (
    COMPOSITE_WEIGHTS_BOYS,
    COMPOSITE_WEIGHTS_GIRLS,
    DIFF_CENTER,
    DIFF_MAX,
    DIFF_MIN,
    DIFF_SCALE,
    K_FACTOR,
    START_RATING,
    TIER_WEIGHTS,
    composite_rating,
    dominance_factor,
    expected_score,
    get_ratings_by_player,
    get_wl_records,
    recompute_all,
)

app = FastAPI(title="Badminton Elo Rankings")
app.add_middleware(AuthMiddleware)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
CATEGORIES = ["boys_singles", "girls_singles", "boys_doubles", "girls_doubles", "mixed_doubles"]
EVENT_LABELS = {
    "boys_singles": "BS",
    "girls_singles": "GS",
    "boys_doubles": "BD",
    "girls_doubles": "GD",
    "mixed_doubles": "MX",
}

# School -> league membership. Schools not listed here belong to no league
# (e.g. invitational-only teams) and only appear under "All leagues".
LEAGUES = {
    "PAL Bay League": {
        "Carlmont", "Aragon", "Westmoor", "Menlo-Atherton", "San Mateo",
        "Mills", "Burlingame", "South San Francisco",
    },
}
_LEAGUE_MEMBERS_CF = {
    name: frozenset(m.casefold() for m in members) for name, members in LEAGUES.items()
}


def league_of(school: str) -> str | None:
    """League name for a school, or None if it is not in any league."""
    key = (school or "").casefold()
    for league, members in _LEAGUE_MEMBERS_CF.items():
        if key in members:
            return league
    return None


@app.on_event("startup")
def startup() -> None:
    conn = get_connection()
    init_db(conn)
    n = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    if n == 0:
        sample = Path(__file__).parent.parent / "data" / "sample.csv"
        if sample.exists():
            ingest_csv(conn, sample)
    recompute_all(conn)
    conn.close()


def _render(request: Request, template: str, **ctx):
    ctx["request"] = request
    return templates.TemplateResponse(request, template, ctx)


def active_cutoff_year(today: datetime.date | None = None) -> int:
    """Grad-year cutoff for the "active players" filter.

    A player counts as active when their grad year is unknown (NULL) or at
    least this cutoff. Jan-Jun the graduating class of the current calendar
    year is still in school; from Jul onward it is the next class.
    """
    today = today or datetime.date.today()
    return today.year if today.month <= 6 else today.year + 1


def _leaderboard_rows(conn, category: str, school: str | None,
                      league: str | None = None,
                      active_only: bool = False) -> list[dict]:
    players = conn.execute(
        "SELECT id, name, school, grad_year FROM players").fetchall()
    ratings = get_ratings_by_player(conn)
    wl = get_wl_records(conn)
    cutoff = active_cutoff_year() if active_only else None
    rows = []
    for p in players:
        if cutoff is not None and p["grad_year"] is not None and p["grad_year"] < cutoff:
            continue
        if school and p["school"].casefold() != school.casefold():
            continue
        if league and league_of(p["school"]) != league:
            continue
        cats = ratings.get(p["id"], {})
        if category == "composite":
            rating = composite_rating(cats)
            if rating is None:
                continue
        else:
            rating = cats.get(category)
            if rating is None:
                continue
        if category == "composite":
            # Aggregate W-L across every category the player has recorded.
            recs = wl.get(p["id"], {})
            record = (sum(v[0] for v in recs.values()),
                      sum(v[1] for v in recs.values())) if recs else None
        else:
            record = wl.get(p["id"], {}).get(category)
        rows.append({
            "id": p["id"], "name": p["name"], "school": p["school"],
            "rating": round(rating, 1), "wl": record,
        })
    rows.sort(key=lambda r: -r["rating"])
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return rows


@app.get("/", response_class=HTMLResponse)
def leaderboard(request: Request, category: str = "composite", school: str = "",
               league: str = "", show_all: str = ""):
    if category not in CATEGORIES + ["composite"]:
        category = "composite"
    if league not in LEAGUES:  # unknown league names are ignored
        league = ""
    conn = get_connection()
    try:
        schools = sorted({r["school"] for r in conn.execute("SELECT DISTINCT school FROM players")})
        if league:
            schools = [s for s in schools if league_of(s) == league]
        rows = _leaderboard_rows(conn, category, school or None, league or None,
                                 active_only=show_all != "1")
    finally:
        conn.close()
    return _render(request, "leaderboard.html", rows=rows, category=category,
                   schools=schools, school=school, categories=CATEGORIES,
                   labels=EVENT_LABELS, leagues=sorted(LEAGUES), league=league,
                   show_all=show_all == "1")


@app.get("/players/search", response_class=HTMLResponse)
def search_players(request: Request, q: str = ""):
    conn = get_connection()
    try:
        if len(q.strip()) < 1:
            return HTMLResponse("")
        rows = conn.execute(
            """SELECT id, name, school FROM players
               WHERE name LIKE ? ORDER BY name LIMIT 10""",
            (f"%{q.strip()}%",),
        ).fetchall()
    finally:
        conn.close()
    return _render(request, "partials/search_results.html", rows=rows)


def _match_display(conn, match, perspective_pid: int | None = None) -> dict:
    def names(p1, p2):
        out = []
        for pid in (p1, p2):
            if pid is None:
                continue
            row = conn.execute("SELECT name FROM players WHERE id = ?", (pid,)).fetchone()
            out.append(row["name"] if row else "?")
        return " / ".join(out)

    games = [g for g in (match["g1"], match["g2"], match["g3"]) if g]
    # Scores are stored from the match winner's perspective (winner's score
    # first in each game). For a specific viewer, re-order so their score leads.
    if games and perspective_pid is not None:
        t1_ids = {match["team1_p1"], match["team1_p2"]} - {None}
        t2_ids = {match["team2_p1"], match["team2_p2"]} - {None}
        if perspective_pid in t1_ids and perspective_pid not in t2_ids:
            side = 1
        elif perspective_pid in t2_ids and perspective_pid not in t1_ids:
            side = 2
        else:
            side = 0  # not on exactly one side: keep stored order
        if side:
            reordered = []
            for g in games:
                a, b = (int(x) for x in g.split("-"))
                # stored convention: a = match winner's score
                if match["winning_team"] == 1:
                    s1, s2 = a, b
                else:
                    s1, s2 = b, a
                reordered.append(f"{s1}-{s2}" if side == 1 else f"{s2}-{s1}")
            games = reordered
    t1 = names(match["team1_p1"], match["team1_p2"])
    t2 = names(match["team2_p1"], match["team2_p2"])
    winner = t1 if match["winning_team"] == 1 else t2
    loser = t2 if match["winning_team"] == 1 else t1
    # Source: invitational tier name, or the league meet this match belongs to
    # (meets link by date + school pair — there is no meet FK on matches).
    if match["tier"]:
        source = TIER_LABELS.get(match["tier"], match["tier"])
    else:
        meet = conn.execute(
            """SELECT school_a, school_b FROM meets WHERE date = ?
                 AND ((school_a = ? AND school_b = ?)
                   OR (school_a = ? AND school_b = ?))""",
            (match["date"], match["team1_school"], match["team2_school"],
             match["team2_school"], match["team1_school"])).fetchone()
        source = (f"Meet: {meet['school_a']} vs {meet['school_b']}" if meet
                  else "League")
    return {
        "date": match["date"], "category": match["category"],
        "teams": f"{t1} vs {t2}",
        "score": ", ".join(games) if games else "not reported",
        "winner": winner, "loser": loser, "source": source,
    }


@app.get("/players/{player_id}", response_class=HTMLResponse)
def player_page(request: Request, player_id: int, category: str = "",
                merged: str = "", saved: str = ""):
    conn = get_connection()
    try:
        player = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
        if not player:
            return _render(request, "error.html", message="Player not found", code=404)
        ratings = get_ratings_by_player(conn).get(player_id, {})
        comp = composite_rating(ratings)
        wl = get_wl_records(conn).get(player_id, {})
        if category not in CATEGORIES or category not in ratings:
            category = next((c for c in CATEGORIES if c in ratings), CATEGORIES[0])
        history = conn.execute(
            """SELECT date, rating FROM rating_history
               WHERE player_id = ? AND category = ? ORDER BY date, match_id""",
            (player_id, category),
        ).fetchall()
        matches = conn.execute(
            """SELECT * FROM matches
               WHERE team1_p1 = ? OR team1_p2 = ? OR team2_p1 = ? OR team2_p2 = ?
               ORDER BY date DESC, id DESC""",
            (player_id,) * 4,
        ).fetchall()
        matches = [_match_display(conn, m, player_id) for m in matches]
        placings = conn.execute(
            """SELECT pl.*, p1.name AS player1_name, p2.name AS player2_name
               FROM placings pl
               LEFT JOIN players p1 ON p1.id = pl.player1_id
               LEFT JOIN players p2 ON p2.id = pl.player2_id
               WHERE pl.player1_id = ? OR pl.player2_id = ?
               ORDER BY pl.date DESC, pl.placement""",
            (player_id, player_id),
        ).fetchall()
        # Tournament source per placing: the tier of matches played that date.
        placings = [dict(p) for p in placings]
        for p in placings:
            tiers = {r["tier"] for r in conn.execute(
                "SELECT DISTINCT tier FROM matches WHERE date = ?",
                (p["date"],)) if r["tier"]}
            p["tournament"] = TIER_LABELS[next(iter(tiers))] if len(tiers) == 1 else None
    finally:
        conn.close()
    return _render(
        request, "player.html", player=player, ratings=ratings, composite=comp,
        wl=wl, category=category, merged=merged, saved=saved,
        placings=placings, ordinal=_ordinal,
        history={"labels": [h["date"] for h in history],
                 "ratings": [round(h["rating"], 1) for h in history]},
        matches=matches,
        categories=CATEGORIES,
        labels=EVENT_LABELS,
    )


def _resolve_target(conn, raw: str):
    """Resolve a merge target given as player id or name.

    Raises MergeError when a name matches several players and the right one
    can't be guessed (e.g. two players named Justin Li at different schools).
    """
    raw = (raw or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        return conn.execute("SELECT * FROM players WHERE id = ?", (int(raw),)).fetchone()
    matches = find_players_by_name(conn, raw)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        options = "; ".join(f"id {p['id']}: {p['name']} ({p['school']})" for p in matches)
        raise MergeError(f"'{raw}' matches multiple players — pick one by id: {options}")
    return None


@app.get("/players/{player_id}/edit", response_class=HTMLResponse)
def player_edit_page(request: Request, player_id: int):
    conn = get_connection()
    try:
        player = conn.execute("SELECT * FROM players WHERE id = ?",
                              (player_id,)).fetchone()
        if not player:
            return _render(request, "error.html", message="Player not found", code=404)
        schools = sorted({r["school"] for r in
                          conn.execute("SELECT DISTINCT school FROM players")})
    finally:
        conn.close()
    return _render(request, "edit_player.html", player=player, errors=[],
                   schools=schools)


@app.post("/players/{player_id}/edit", response_class=HTMLResponse)
async def player_edit_save(request: Request, player_id: int):
    form = await request.form()
    name = (form.get("name") or "").strip()
    school = (form.get("school") or "").strip()
    grad_raw = (form.get("grad_year") or "").strip()
    errors: list[str] = []
    if not name:
        errors.append("name is required")
    if not school:
        errors.append("school is required")
    grad_year: int | None = None
    if grad_raw:
        try:
            grad_year = int(grad_raw)
            if not 1990 <= grad_year <= 2100:
                errors.append("graduation year must be between 1990 and 2100")
                grad_year = None
        except ValueError:
            errors.append(f"graduation year '{grad_raw}' is not a number")
            grad_year = None
    conn = get_connection()
    try:
        player = conn.execute("SELECT * FROM players WHERE id = ?",
                              (player_id,)).fetchone()
        if not player:
            return _render(request, "error.html", message="Player not found", code=404)
        if not errors:
            try:
                conn.execute(
                    """UPDATE players SET name = ?, school = ?, name_key = ?,
                       school_key = ?, grad_year = ? WHERE id = ?""",
                    (name, school, normalize_name(name), school.casefold(),
                     grad_year, player_id))
                conn.commit()
            except sqlite3.IntegrityError:
                errors.append("another player already has this name and school — "
                              "merge them from the player page instead")
        if errors:
            merged_player = dict(player)
            merged_player.update({"name": name, "school": school,
                                  "grad_year": grad_raw})
            schools = sorted({r["school"] for r in
                              conn.execute("SELECT DISTINCT school FROM players")})
            return _render(request, "edit_player.html", player=merged_player,
                           errors=errors, schools=schools)
    finally:
        conn.close()
    return RedirectResponse(f"/players/{player_id}?saved=1", status_code=303)


@app.get("/players/{player_id}/merge", response_class=HTMLResponse)
def merge_page(request: Request, player_id: int, target: str = ""):
    conn = get_connection()
    try:
        source = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
        if not source:
            return _render(request, "error.html", message="Player not found", code=404)
        all_players = conn.execute("SELECT id, name, school FROM players ORDER BY name").fetchall()
        preview = None
        target_error = None
        if target:
            tgt = None
            try:
                tgt = _resolve_target(conn, target)
            except MergeError as exc:
                target_error = str(exc)
            if not target_error:
                if not tgt:
                    target_error = f"No player found matching '{target}'"
                elif tgt["id"] == player_id:
                    target_error = "Cannot merge a player into themselves"
                else:
                    try:
                        preview = merge_preview(conn, player_id, tgt["id"])
                    except MergeError as exc:
                        target_error = str(exc)
    finally:
        conn.close()
    return _render(request, "merge.html", source=source, all_players=all_players,
                   target=target, preview=preview, target_error=target_error)


@app.post("/players/{player_id}/merge")
def merge_submit(request: Request, player_id: int, target: str = Form(...)):
    from urllib.parse import quote
    conn = get_connection()
    try:
        try:
            tgt = _resolve_target(conn, target)
        except MergeError:
            tgt = None  # the GET page re-resolves and shows the disambiguation error
        if not tgt or tgt["id"] == player_id:
            return RedirectResponse(
                f"/players/{player_id}/merge?target={quote(target)}", status_code=303)
        result = merge_players(conn, player_id, tgt["id"])
        recompute_all(conn)
    finally:
        conn.close()
    return RedirectResponse(
        f"/players/{tgt['id']}?merged={quote(result['source_name'])}", status_code=303)


@app.get("/compare", response_class=HTMLResponse)
def compare(request: Request, a: int = 0, b: int = 0, category: str = ""):
    conn = get_connection()
    try:
        pa = conn.execute("SELECT * FROM players WHERE id = ?", (a,)).fetchone()
        pb = conn.execute("SELECT * FROM players WHERE id = ?", (b,)).fetchone()
        if not pa or not pb:
            return _render(request, "error.html", message="Player not found", code=404)
        ratings = get_ratings_by_player(conn)
        ra, rb = ratings.get(a, {}), ratings.get(b, {})
        if category not in CATEGORIES or (category not in ra and category not in rb):
            category = next((c for c in CATEGORIES if c in ra or c in rb), CATEGORIES[0])

        def hist(pid):
            rows = conn.execute(
                """SELECT date, rating FROM rating_history
                   WHERE player_id = ? AND category = ? ORDER BY date, match_id""",
                (pid, category),
            ).fetchall()
            return {r["date"]: round(r["rating"], 1) for r in rows}

        ha, hb = hist(a), hist(b)
        dates = sorted(set(ha) | set(hb))

        # Head-to-head: matches where both players appeared (any teams).
        h2h = []
        for m in conn.execute("SELECT * FROM matches ORDER BY date, id"):
            ids = {m["team1_p1"], m["team1_p2"], m["team2_p1"], m["team2_p2"]} - {None}
            if a in ids and b in ids:
                h2h.append(_match_display(conn, m))
    finally:
        conn.close()

    gap = None
    prob_a = None
    if category in ra and category in rb:
        gap = round(ra[category] - rb[category], 1)
        prob_a = round(expected_score(ra[category], rb[category]) * 100)
    return _render(
        request, "compare.html", pa=pa, pb=pb, ratings_a=ra, ratings_b=rb,
        composite_a=composite_rating(ra), composite_b=composite_rating(rb),
        category=category, gap=gap, prob_a=prob_a,
        categories=CATEGORIES, labels=EVENT_LABELS,
        chart={"labels": dates,
               "a": [ha.get(d) for d in dates],
               "b": [hb.get(d) for d in dates]},
        h2h=h2h,
    )


@app.get("/schools", response_class=HTMLResponse)
def schools_page(request: Request, league: str = ""):
    """Per-school aggregates: player count, avg composite, meet record, top player."""
    if league not in LEAGUES:  # unknown league names are ignored
        league = ""
    conn = get_connection()
    try:
        players = conn.execute("SELECT id, name, school FROM players").fetchall()
        ratings = get_ratings_by_player(conn)
        meets = conn.execute("SELECT school_a, school_b, winner FROM meets").fetchall()
    finally:
        conn.close()

    stats: dict[str, dict] = {}
    for p in players:
        s = stats.setdefault(p["school"],
                             {"players": 0, "composites": [], "top": None, "w": 0, "l": 0})
        s["players"] += 1
        comp = composite_rating(ratings.get(p["id"], {}))
        if comp is not None:
            s["composites"].append(comp)
            if s["top"] is None or comp > s["top"]["composite"]:
                s["top"] = {"id": p["id"], "name": p["name"], "composite": round(comp, 1)}

    for m in meets:
        winner = (m["winner"] or "").casefold()
        if not winner:
            continue
        for school in (m["school_a"], m["school_b"]):
            if school not in stats:
                continue
            if school.casefold() == winner:
                stats[school]["w"] += 1
            else:
                stats[school]["l"] += 1

    rows = []
    for school, s in stats.items():
        if league and league_of(school) != league:
            continue
        avg = round(sum(s["composites"]) / len(s["composites"]), 1) if s["composites"] else None
        rows.append({"school": school, "players": s["players"], "avg": avg,
                     "w": s["w"], "l": s["l"], "top": s["top"]})
    rows.sort(key=lambda r: (-(r["avg"] if r["avg"] is not None else -1), r["school"]))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return _render(request, "schools.html", rows=rows,
                   leagues=sorted(LEAGUES), league=league)


@app.get("/movers", response_class=HTMLResponse)
def movers(request: Request, date_from: str = "", date_to: str = "",
           category: str = "", show_all: str = ""):
    """Biggest rating gainers/decliners within a date range, per event."""
    conn = get_connection()
    try:
        bounds = conn.execute("SELECT MIN(date) AS lo, MAX(date) AS hi FROM matches").fetchone()
        lo, hi = bounds["lo"], bounds["hi"]
        if category not in CATEGORIES:
            category = CATEGORIES[0]
        d_from = date_from if DATE_RE.match(date_from or "") else (lo or "")
        d_to = date_to if DATE_RE.match(date_to or "") else (hi or "")
        if d_from and d_to and d_from > d_to:
            d_from, d_to = d_to, d_from

        gainers: list[dict] = []
        decliners: list[dict] = []
        if lo:
            cutoff = None if show_all == "1" else active_cutoff_year()
            rows = []
            for p in conn.execute("SELECT id, name, school, grad_year FROM players"):
                if cutoff is not None and p["grad_year"] is not None and p["grad_year"] < cutoff:
                    continue
                hist = conn.execute(
                    """SELECT date, rating FROM rating_history
                       WHERE player_id = ? AND category = ? ORDER BY date, match_id""",
                    (p["id"], category),
                ).fetchall()
                in_range = [h for h in hist if d_from <= h["date"] <= d_to]
                if not in_range:
                    continue
                before = [h for h in hist if h["date"] < d_from]
                baseline = before[-1]["rating"] if before else START_RATING
                current = [h for h in hist if h["date"] <= d_to][-1]["rating"]
                change = current - baseline
                if abs(change) < 0.05:
                    continue
                rows.append({
                    "id": p["id"], "name": p["name"], "school": p["school"],
                    "baseline": round(baseline, 1), "current": round(current, 1),
                    "change": round(change, 1),
                })
            gainers = sorted((r for r in rows if r["change"] > 0),
                             key=lambda r: (-r["change"], r["name"]))[:10]
            decliners = sorted((r for r in rows if r["change"] < 0),
                               key=lambda r: (r["change"], r["name"]))[:10]
    finally:
        conn.close()
    return _render(request, "movers.html", gainers=gainers, decliners=decliners,
                   category=category, categories=CATEGORIES, labels=EVENT_LABELS,
                   date_from=d_from, date_to=d_to, season_lo=lo, season_hi=hi,
                   start_rating=START_RATING, show_all=show_all == "1")


@app.get("/options")
def options():
    """Known player names (with schools) and school names, for form dropdowns."""
    conn = get_connection()
    try:
        players = [
            {"name": r["name"], "school": r["school"]}
            for r in conn.execute("SELECT name, school FROM players ORDER BY name")
        ]
        schools = sorted({r["school"] for r in conn.execute("SELECT DISTINCT school FROM players")})
    finally:
        conn.close()
    return {"players": players, "schools": schools}


@app.get("/ingest", response_class=HTMLResponse)
def ingest_page(request: Request, uploaded: str = ""):
    data = options()
    return _render(request, "ingest.html", uploaded=uploaded,
                   players_json=data["players"], schools=data["schools"])


@app.post("/ingest", response_class=HTMLResponse)
async def ingest_upload(request: Request, file: UploadFile):
    content = await file.read()
    tmp = Path("data") / "uploads" / (file.filename or "upload.csv")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(content)

    conn = get_connection()
    try:
        init_db(conn)
        report = ingest_auto(conn, tmp)
        if report.ok and report.kind == "matches":
            recompute_all(conn)
    finally:
        conn.close()
    return _render(request, "partials/ingest_result.html", report=report)


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


SEED_LABELS = {1: "1st", 2: "2nd", 3: "3rd"}
TIER_LABELS = {"pals": "PALs", "ccs": "CCS", "norcal": "NorCal"}
# A full league meet fields three lineups per event (the 3/2/1 scoring).
LEAGUE_LINEUPS_PER_EVENT = 3


def _context_label(match) -> str:
    """Display label for a match's context: league seed or invitational tier."""
    if match["seed"]:
        return SEED_LABELS.get(match["seed"], "")
    return TIER_LABELS.get(match["tier"] or "", "")


@app.get("/meets", response_class=HTMLResponse)
def meets_page(request: Request, saved: str = "", error: str = ""):
    conn = get_connection()
    try:
        meets = conn.execute(
            """SELECT m.*, COUNT(x.id) AS lineups_recorded
               FROM meets m
               LEFT JOIN matches x
                 ON x.date = m.date
                AND ((LOWER(x.team1_school) = LOWER(m.school_a)
                      AND LOWER(x.team2_school) = LOWER(m.school_b))
                  OR (LOWER(x.team1_school) = LOWER(m.school_b)
                      AND LOWER(x.team2_school) = LOWER(m.school_a)))
               GROUP BY m.id
               ORDER BY m.date DESC, m.id DESC"""
        ).fetchall()
        schools = [r["school"] for r in conn.execute(
            "SELECT DISTINCT school FROM players ORDER BY school")]
    finally:
        conn.close()
    return _render(request, "meets.html", meets=meets, ordinal=_ordinal,
                   saved=saved, error=error, schools=schools,
                   lineups_expected=LEAGUE_LINEUPS_PER_EVENT * len(CATEGORIES))


@app.post("/meets")
def meet_create(
    request: Request,
    date: str = Form(...),
    venue: str = Form(""),
    school_a: str = Form(...),
    school_b: str = Form(...),
    score_a: str = Form(""),
    score_b: str = Form(""),
    winner: str = Form(""),
    note: str = Form(""),
):
    row = {
        "date": date, "venue": venue,
        "school_a": school_a, "school_b": school_b,
        "score_a": score_a, "score_b": score_b,
        "winner": winner, "note": note,
    }
    errors, cleaned = validate_meet_row(row, "meet:")
    from urllib.parse import quote
    if errors:
        return RedirectResponse(
            "/meets?error=" + quote("; ".join(errors)), status_code=303)
    conn = get_connection()
    try:
        init_db(conn)
        conn.execute(
            """INSERT INTO meets
               (date, venue, school_a, school_b, score_a, score_b, winner, note, source_file)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'manual form')""",
            (cleaned["date"], cleaned["venue"], cleaned["school_a"], cleaned["school_b"],
             cleaned["score_a"], cleaned["score_b"], cleaned["winner"], cleaned["note"]),
        )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse("/meets?saved=1", status_code=303)


@app.get("/meets/{meet_id:int}", response_class=HTMLResponse)
def meet_detail(request: Request, meet_id: int, saved: str = ""):
    """One league meet: header plus the full match-up card for that date/pair."""
    conn = get_connection()
    try:
        meet = conn.execute("SELECT * FROM meets WHERE id = ?", (meet_id,)).fetchone()
        if not meet:
            return _render(request, "error.html", message="Meet not found", code=404)
        # Matches carry the schools as reported, so attribution is direct —
        # no player join, and no dependence on a player's current school.
        rows = conn.execute(
            "SELECT * FROM matches WHERE date = ? ORDER BY id",
            (meet["date"],),
        ).fetchall()
        pair = {meet["school_a"].casefold(), meet["school_b"].casefold()}
        matches = [m for m in rows
                   if {(m["team1_school"] or "").casefold(),
                       (m["team2_school"] or "").casefold()} == pair]
        names = {r["id"]: r["name"]
                 for r in conn.execute("SELECT id, name FROM players")}
    finally:
        conn.close()

    def team_label(p1, p2) -> str:
        return " / ".join(names.get(pid, "?") for pid in (p1, p2) if pid)

    sections = []
    for cat in CATEGORIES:
        cat_matches = [m for m in matches if m["category"] == cat]
        if not cat_matches:
            continue
        cat_matches.sort(key=lambda m: (m["seed"] is None, m["seed"] or 0, m["id"]))
        sections.append({
            "category": cat,
            "entries": [{
                "context": _context_label(m),
                "team1": team_label(m["team1_p1"], m["team1_p2"]),
                "team1_school": m["team1_school"],
                "team2": team_label(m["team2_p1"], m["team2_p2"]),
                "team2_school": m["team2_school"],
                "games": ", ".join(g for g in (m["g1"], m["g2"], m["g3"]) if g)
                         or "not reported",
                "team1_won": m["winning_team"] == 1,
            } for m in cat_matches],
        })
    return _render(request, "meets_detail.html", meet=meet, sections=sections,
                   lineups_recorded=len(matches),
                   lineups_expected=LEAGUE_LINEUPS_PER_EVENT * len(CATEGORIES),
                   lineups_per_event=LEAGUE_LINEUPS_PER_EVENT, saved=saved)


@app.get("/meets/{meet_id:int}/edit", response_class=HTMLResponse)
def meet_edit_page(request: Request, meet_id: int):
    conn = get_connection()
    try:
        meet = conn.execute("SELECT * FROM meets WHERE id = ?",
                            (meet_id,)).fetchone()
        if not meet:
            return _render(request, "error.html", message="Meet not found", code=404)
        schools = sorted({r["school"] for r in
                          conn.execute("SELECT DISTINCT school FROM players")})
    finally:
        conn.close()
    return _render(request, "meet_edit.html", meet=meet, errors=[], schools=schools)


@app.post("/meets/{meet_id:int}/edit", response_class=HTMLResponse)
async def meet_edit_save(request: Request, meet_id: int):
    form = await request.form()
    row = {k: (form.get(k) or "").strip() for k in
           ("date", "venue", "school_a", "school_b", "score_a", "score_b",
            "winner", "note")}
    errors, cleaned = validate_meet_row(row, "meet:")
    conn = get_connection()
    try:
        exists = conn.execute("SELECT id FROM meets WHERE id = ?",
                              (meet_id,)).fetchone()
        if not exists:
            return _render(request, "error.html", message="Meet not found", code=404)
        if not errors:
            conn.execute(
                """UPDATE meets SET date = ?, venue = ?, school_a = ?, school_b = ?,
                   score_a = ?, score_b = ?, winner = ?, note = ? WHERE id = ?""",
                (cleaned["date"], cleaned["venue"], cleaned["school_a"],
                 cleaned["school_b"], cleaned["score_a"], cleaned["score_b"],
                 cleaned["winner"], cleaned["note"], meet_id))
            conn.commit()
        else:
            schools = sorted({r["school"] for r in
                              conn.execute("SELECT DISTINCT school FROM players")})
            return _render(request, "meet_edit.html",
                           meet={**row, "id": meet_id}, errors=errors,
                           schools=schools)
    finally:
        conn.close()
    return RedirectResponse(f"/meets/{meet_id}?saved=1", status_code=303)


@app.post("/ingest/match", response_class=HTMLResponse)
async def ingest_match(
    request: Request,
    date: str = Form(...),
    category: str = Form(...),
    team1_player1: str = Form(...),
    team1_player2: str = Form(""),
    team1_school: str = Form(""),
    team2_player1: str = Form(...),
    team2_player2: str = Form(""),
    team2_school: str = Form(""),
    game1: str = Form(""),
    game2: str = Form(""),
    game3: str = Form(""),
    winning_team: str = Form(...),
    context: str = Form(""),
):
    # One "match context" select: league lineup seeds or invitational tiers.
    context = (context or "").strip().casefold()
    row = {
        "date": date, "category": category,
        "team1_player1": team1_player1, "team1_player2": team1_player2,
        "team1_school": team1_school,
        "team2_player1": team2_player1, "team2_player2": team2_player2,
        "team2_school": team2_school,
        "game1": game1, "game2": game2, "game3": game3,
        "winning_team": winning_team,
        "seed": context if context in ("1", "2", "3") else "",
        "tier": context if context in ("pals", "ccs", "norcal") else "",
    }
    conn = get_connection()
    meet_note = ""
    try:
        init_db(conn)
        report, inserted = ingest_row(conn, row, "manual form", label="match")
        if inserted:
            recompute_all(conn)
        # League matches belong to a meet: report which one (meets link by
        # date + school pair). Tier matches are invitationals — no meet.
        if inserted and not row["tier"]:
            meet = None
            if team1_school.strip() and team2_school.strip():
                meet = conn.execute(
                    """SELECT school_a, school_b FROM meets WHERE date = ?
                       AND ((school_a = ? AND school_b = ?)
                         OR (school_a = ? AND school_b = ?))""",
                    (date, team1_school, team2_school,
                     team2_school, team1_school)).fetchone()
            if meet:
                meet_note = (f"Linked to meet: {meet['school_a']} vs "
                             f"{meet['school_b']} ({date}).")
            elif team1_school.strip() and team2_school.strip():
                meet_note = (f"No meet recorded for {date}, {team1_school} vs "
                             f"{team2_school} — record it on the Meets page so "
                             f"this match shows its source.")
    finally:
        conn.close()
    return _render(request, "partials/ingest_result.html", report=report,
                   meet_note=meet_note)


@app.get("/ingest/meet-hint", response_class=HTMLResponse)
def meet_hint(
    request: Request,
    date: str = "", school_a: str = "", school_b: str = "", context: str = "",
):
    """Live hint on the match form: which meet a league match belongs to."""
    context = (context or "").strip().casefold()
    if context in ("pals", "ccs", "norcal"):
        return HTMLResponse("")  # invitational — no league meet
    if not (date.strip() and school_a.strip() and school_b.strip()):
        return HTMLResponse("")
    conn = get_connection()
    try:
        meet = conn.execute(
            """SELECT school_a, school_b FROM meets WHERE date = ?
               AND ((school_a = ? AND school_b = ?)
                 OR (school_a = ? AND school_b = ?))""",
            (date, school_a, school_b, school_b, school_a)).fetchone()
    finally:
        conn.close()
    return _render(request, "partials/meet_hint.html",
                   meet=dict(meet) if meet else None,
                   date=date, school_a=school_a, school_b=school_b)


@app.post("/ingest/placing", response_class=HTMLResponse)
async def ingest_placing(
    request: Request,
    date: str = Form(...),
    category: str = Form(...),
    school: str = Form(""),
    player1: str = Form(...),
    player2: str = Form(""),
    placement: str = Form(...),
):
    conn = get_connection()
    try:
        init_db(conn)
        report = ingest_placing_row(conn, date, category, school,
                                    player1, player2, placement)
    finally:
        conn.close()
    return _render(request, "partials/ingest_result.html", report=report)


@app.post("/ingest/matches", response_class=HTMLResponse)
async def ingest_matches_batch(request: Request):
    """Batch match entry from the ingest grid: one date, many rows.

    Every row goes through the same ingest_row validation as CSV rows and the
    single-match form; ratings recompute once for the whole batch.
    """
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    date = str(payload.get("date") or "").strip()
    items = payload.get("rows") or []
    if not isinstance(items, list):
        items = []

    failures: list[str] = []
    saved = players_created = linked = 0
    unlinked: list[str] = []

    if not DATE_RE.match(date):
        failures.append(f"batch date '{date}' is invalid (expected YYYY-MM-DD)")
    else:
        conn = get_connection()
        try:
            init_db(conn)
            inserted_any = False
            for i, item in enumerate(items):
                row_num = (item.get("row") if isinstance(item, dict) else None) or (i + 1)
                if not isinstance(item, dict):
                    failures.append(f"Row {row_num}: invalid row data")
                    continue
                context = str(item.get("context") or "").strip().casefold()
                row = {
                    "date": date,
                    "category": str(item.get("category") or ""),
                    "team1_player1": str(item.get("team1_player1") or ""),
                    "team1_player2": str(item.get("team1_player2") or ""),
                    "team1_school": str(item.get("team1_school") or ""),
                    "team2_player1": str(item.get("team2_player1") or ""),
                    "team2_player2": str(item.get("team2_player2") or ""),
                    "team2_school": str(item.get("team2_school") or ""),
                    "game1": str(item.get("game1") or ""),
                    "game2": str(item.get("game2") or ""),
                    "game3": str(item.get("game3") or ""),
                    "winning_team": str(item.get("winning_team") or ""),
                    "seed": context if context in ("1", "2", "3") else "",
                    "tier": context if context in ("pals", "ccs", "norcal") else "",
                }
                if not (row["team1_player1"].strip() and row["team2_player1"].strip()):
                    failures.append(f"Row {row_num}: player names are required")
                    continue
                report, inserted = ingest_row(conn, row, "manual form",
                                              label=f"Row {row_num}")
                if not inserted:
                    failures.extend(report.errors)
                    continue
                saved += 1
                players_created += report.players_created
                inserted_any = True
                # League rows: report meet linkage (date + school pair).
                t1s = row["team1_school"].strip()
                t2s = row["team2_school"].strip()
                if not row["tier"] and t1s and t2s:
                    meet = conn.execute(
                        """SELECT school_a, school_b FROM meets WHERE date = ?
                           AND ((school_a = ? AND school_b = ?)
                             OR (school_a = ? AND school_b = ?))""",
                        (date, t1s, t2s, t2s, t1s)).fetchone()
                    if meet:
                        linked += 1
                    else:
                        unlinked.append(f"Row {row_num} ({t1s} vs {t2s})")
            if inserted_any:
                recompute_all(conn)
        finally:
            conn.close()

    notes = []
    if unlinked:
        notes.append("No meet recorded for " + "; ".join(unlinked)
                     + " — record them on the Meets page so these matches show their source.")
    elif linked:
        notes.append(f"All {linked} saved league match(es) linked to recorded meets.")
    return _render(request, "partials/ingest_batch_result.html",
                   kind="matches", noun="matches", total=len(items), saved=saved,
                   players_created=players_created, failures=failures, notes=notes)


@app.post("/ingest/placings", response_class=HTMLResponse)
async def ingest_placings_batch(request: Request):
    """Batch placing entry from the ingest grid: one date, many rows."""
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    date = str(payload.get("date") or "").strip()
    items = payload.get("rows") or []
    if not isinstance(items, list):
        items = []

    failures: list[str] = []
    saved = players_created = 0
    if not DATE_RE.match(date):
        failures.append(f"batch date '{date}' is invalid (expected YYYY-MM-DD)")
    else:
        conn = get_connection()
        try:
            init_db(conn)
            for i, item in enumerate(items):
                row_num = (item.get("row") if isinstance(item, dict) else None) or (i + 1)
                if not isinstance(item, dict):
                    failures.append(f"Row {row_num}: invalid row data")
                    continue
                report = ingest_placing_row(
                    conn, date,
                    str(item.get("category") or ""), str(item.get("school") or ""),
                    str(item.get("player1") or ""), str(item.get("player2") or ""),
                    str(item.get("placement") or ""))
                if report.ok:
                    saved += 1
                    players_created += report.players_created
                else:
                    failures.extend(f"Row {row_num}: {e}" for e in report.errors)
        finally:
            conn.close()
    return _render(request, "partials/ingest_batch_result.html",
                   kind="placings", noun="placings", total=len(items), saved=saved,
                   players_created=players_created, failures=failures, notes=[])


@app.post("/ingest/meets", response_class=HTMLResponse)
async def ingest_meets_batch(request: Request):
    """Batch meet entry from the ingest grid: one date, many rows.

    Meets don't affect ratings, so no recompute — just validate each row with
    the shared validate_meet_row and insert.
    """
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    date = str(payload.get("date") or "").strip()
    items = payload.get("rows") or []
    if not isinstance(items, list):
        items = []

    failures: list[str] = []
    saved = 0
    if not DATE_RE.match(date):
        failures.append(f"batch date '{date}' is invalid (expected YYYY-MM-DD)")
    else:
        conn = get_connection()
        try:
            init_db(conn)
            for i, item in enumerate(items):
                row_num = (item.get("row") if isinstance(item, dict) else None) or (i + 1)
                if not isinstance(item, dict):
                    failures.append(f"Row {row_num}: invalid row data")
                    continue
                row = {
                    "date": date,
                    "venue": str(item.get("venue") or ""),
                    "school_a": str(item.get("school_a") or ""),
                    "school_b": str(item.get("school_b") or ""),
                    "score_a": str(item.get("score_a") or ""),
                    "score_b": str(item.get("score_b") or ""),
                    "winner": str(item.get("winner") or ""),
                    "note": str(item.get("note") or ""),
                }
                errors, cleaned = validate_meet_row(row, f"Row {row_num}:")
                if errors:
                    failures.extend(errors)
                    continue
                conn.execute(
                    """INSERT INTO meets
                       (date, venue, school_a, school_b, score_a, score_b, winner, note, source_file)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'manual form')""",
                    (cleaned["date"], cleaned["venue"], cleaned["school_a"],
                     cleaned["school_b"], cleaned["score_a"], cleaned["score_b"],
                     cleaned["winner"], cleaned["note"]),
                )
                saved += 1
            conn.commit()
        finally:
            conn.close()
    return _render(request, "partials/ingest_batch_result.html",
                   kind="meets", noun="meets", total=len(items), saved=saved,
                   players_created=0, failures=failures, notes=[])


@app.get("/how-it-works", response_class=HTMLResponse)
def how_it_works(request: Request):
    examples = [
        ("21-5, 21-5 — blowout", ["21-5", "21-5"]),
        ("21-13, 21-14 — typical margin", ["21-13", "21-14"]),
        ("21-19, 19-21, 21-19 — nail-biter", ["21-19", "19-21", "21-19"]),
        ("no scores reported (walkover, retirement)", []),
    ]
    return _render(request, "how_it_works.html",
                   start_rating=START_RATING, k_factor=K_FACTOR,
                   weights_boys=COMPOSITE_WEIGHTS_BOYS,
                   weights_girls=COMPOSITE_WEIGHTS_GIRLS,
                   event_order=CATEGORIES, labels=EVENT_LABELS,
                   tier_weights=TIER_WEIGHTS, tier_labels=TIER_LABELS,
                   diff_center=DIFF_CENTER, diff_scale=DIFF_SCALE,
                   diff_min=DIFF_MIN, diff_max=DIFF_MAX,
                   diff_examples=[(label, dominance_factor(games))
                                  for label, games in examples])


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = ""):
    if not auth_enabled():
        return RedirectResponse("/", status_code=303)
    if current_user(request):
        return RedirectResponse(safe_next(next), status_code=303)
    return _render(request, "login.html", next=next, error="")


@app.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request):
    if not auth_enabled():
        return RedirectResponse("/", status_code=303)
    form = await request.form()
    username = (form.get("username") or "").strip()
    password = form.get("password") or ""
    next_url = safe_next(form.get("next"))
    ip = client_ip(request)
    if is_locked(ip):
        return _render(request, "login.html", next=next_url,
                       error="Too many failed attempts. Wait a few minutes "
                             "and try again.")
    if check_credentials(username, password):
        clear_failures(ip)
        response = RedirectResponse(next_url, status_code=303)
        response.set_cookie(COOKIE, make_session_cookie(username),
                            max_age=MAX_AGE, httponly=True, samesite="lax",
                            secure=request.url.scheme == "https")
        return response
    note_failure(ip)
    return _render(request, "login.html", next=next_url,
                   error="Incorrect username or password.")


@app.get("/logout")
def logout(request: Request):
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE)
    return response


@app.get("/healthz")
def healthz():
    return {"status": "ok"}