"""Player routes: search, profile, editing, merging."""

import logging
import sqlite3
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.constants import CATEGORIES, EVENT_LABELS
from app.db import get_connection
from app.normalize import normalize_name, school_key
from app.players import (MergeError, find_players_by_name, merge_players,
                         merge_preview)
from app.ratings import (composite_rating, expected_score,
                         get_ratings_by_player)
from app.repositories import meets as meets_repo
from app.repositories import players as players_repo
from app.render import render
from app.services import display
from app.services import player_page as player_page_svc

log = logging.getLogger(__name__)

router = APIRouter()


@router.get("/players/search", response_class=HTMLResponse)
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
    return render(request, "partials/search_results.html", rows=rows)


@router.get("/players/{player_id}", response_class=HTMLResponse)
def player_page(request: Request, player_id: int, category: str = "",
                merged: str = "", saved: str = ""):
    conn = get_connection()
    try:
        ctx = player_page_svc.context(conn, player_id, category)
        if ctx is None:
            return render(request, "error.html",
                          message="Player not found", code=404)
    finally:
        conn.close()
    return render(
        request, "player.html", **ctx,
        merged=merged, saved=saved, ordinal=display.ordinal,
        categories=CATEGORIES, labels=EVENT_LABELS,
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
        return conn.execute("SELECT * FROM players WHERE id = ?",
                            (int(raw),)).fetchone()
    matches = find_players_by_name(conn, raw)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        options = "; ".join(f"id {p['id']}: {p['name']} ({p['school']})"
                            for p in matches)
        raise MergeError(f"'{raw}' matches multiple players — pick one by id: {options}")
    return None


@router.get("/players/{player_id}/edit", response_class=HTMLResponse)
def player_edit_page(request: Request, player_id: int):
    conn = get_connection()
    try:
        player = players_repo.get(conn, player_id)
        if not player:
            return render(request, "error.html",
                          message="Player not found", code=404)
        schools = players_repo.distinct_schools(conn)
    finally:
        conn.close()
    return render(request, "edit_player.html", player=player, errors=[],
                  schools=schools)


@router.post("/players/{player_id}/edit", response_class=HTMLResponse)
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
        player = players_repo.get(conn, player_id)
        if not player:
            return render(request, "error.html",
                          message="Player not found", code=404)
        if not errors:
            try:
                players_repo.update(conn, player_id, name, school,
                                    normalize_name(name), school_key(school),
                                    grad_year)
            except sqlite3.IntegrityError:
                errors.append("another player already has this name and school — "
                              "merge them from the player page instead")
        if errors:
            merged_player = dict(player)
            merged_player.update({"name": name, "school": school,
                                  "grad_year": grad_raw})
            return render(request, "edit_player.html", player=merged_player,
                          errors=errors,
                          schools=players_repo.distinct_schools(conn))
    finally:
        conn.close()
    return RedirectResponse(f"/players/{player_id}?saved=1", status_code=303)


@router.get("/players/{player_id}/merge", response_class=HTMLResponse)
def merge_page(request: Request, player_id: int, target: str = ""):
    conn = get_connection()
    try:
        source = players_repo.get(conn, player_id)
        if not source:
            return render(request, "error.html",
                          message="Player not found", code=404)
        all_players = conn.execute(
            "SELECT id, name, school FROM players ORDER BY name").fetchall()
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
    return render(request, "merge.html", source=source,
                  all_players=all_players,
                  target=target, preview=preview, target_error=target_error)


@router.post("/players/{player_id}/merge")
def merge_submit(request: Request, player_id: int, target: str = Form(...)):
    from app.ratings import recompute_all
    conn = get_connection()
    try:
        try:
            tgt = _resolve_target(conn, target)
        except MergeError:
            tgt = None  # the GET page re-resolves and shows the disambiguation error
        if not tgt or tgt["id"] == player_id:
            return RedirectResponse(
                f"/players/{player_id}/merge?target={quote(target)}",
                status_code=303)
        result = merge_players(conn, player_id, tgt["id"])
        recompute_all(conn)
        log.info("merge: '%s' (id %d) into player %d — %d match(es) moved",
                 result["source_name"], player_id, tgt["id"],
                 result["matches_moved"])
    finally:
        conn.close()
    return RedirectResponse(
        f"/players/{tgt['id']}?merged={quote(result['source_name'])}",
        status_code=303)


@router.get("/compare", response_class=HTMLResponse)
def compare(request: Request, a: int = 0, b: int = 0, category: str = ""):
    conn = get_connection()
    try:
        pa = players_repo.get(conn, a)
        pb = players_repo.get(conn, b)
        if not pa or not pb:
            return render(request, "error.html",
                          message="Player not found", code=404)
        ratings = get_ratings_by_player(conn)
        ra, rb = ratings.get(a, {}), ratings.get(b, {})
        if category not in CATEGORIES or (category not in ra and category not in rb):
            category = next((c for c in CATEGORIES if c in ra or c in rb),
                            CATEGORIES[0])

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
        names = players_repo.name_map(conn)
        meet_index = meets_repo.pair_index(conn)
        h2h = []
        for m in conn.execute("SELECT * FROM matches ORDER BY date, id"):
            ids = {m["team1_p1"], m["team1_p2"],
                   m["team2_p1"], m["team2_p2"]} - {None}
            if a in ids and b in ids:
                h2h.append(display.match_display(names, meet_index, m))
    finally:
        conn.close()

    gap = None
    prob_a = None
    if category in ra and category in rb:
        gap = round(ra[category] - rb[category], 1)
        prob_a = round(expected_score(ra[category], rb[category]) * 100)
    return render(
        request, "compare.html", pa=pa, pb=pb, ratings_a=ra, ratings_b=rb,
        composite_a=composite_rating(ra), composite_b=composite_rating(rb),
        category=category, gap=gap, prob_a=prob_a,
        categories=CATEGORIES, labels=EVENT_LABELS,
        chart={"labels": dates,
               "a": [ha.get(d) for d in dates],
               "b": [hb.get(d) for d in dates]},
        h2h=h2h,
    )