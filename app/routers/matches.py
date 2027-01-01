"""Match maintenance routes: edit and delete (linked from player pages)."""

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.constants import CATEGORIES, EVENT_LABELS
from app.db import get_connection, init_db
from app.ingest import validate_match_row
from app.ratings import recompute_all
from app.repositories import matches as matches_repo
from app.repositories import meets as meets_repo
from app.repositories import players as players_repo
from app.render import render

router = APIRouter()

CONTEXT_CHOICES = [("", "not specified"), ("1", "League — 1st seed"),
                   ("2", "League — 2nd seed"), ("3", "League — 3rd seed"),
                   ("pals", "PALs invitational"), ("ccs", "CCS invitational"),
                   ("norcal", "NorCal invitational")]


def _context_of(match) -> str:
    if match["tier"]:
        return match["tier"]
    if match["seed"]:
        return str(match["seed"])
    return ""


def _form_from_match(match) -> dict:
    return {
        "date": match["date"], "category": match["category"],
        "game1": match["g1"] or "", "game2": match["g2"] or "",
        "game3": match["g3"] or "",
        "winning_team": str(match["winning_team"]),
        "context": _context_of(match),
    }


def _edit_ctx(conn, match, form: dict, errors: list[str], saved: str = "") -> dict:
    names = players_repo.name_map(conn)

    def team(p1, p2, school):
        label = " / ".join(names.get(pid, "?") for pid in (p1, p2) if pid)
        return f"{label} ({school or '—'})"

    return {
        "match_id": match["id"], "saved": saved, "errors": errors,
        "categories": CATEGORIES, "labels": EVENT_LABELS,
        "context_choices": CONTEXT_CHOICES, "form": form,
        "team1": team(match["team1_p1"], match["team1_p2"],
                      match["team1_school"]),
        "team2": team(match["team2_p1"], match["team2_p2"],
                      match["team2_school"]),
    }


@router.get("/matches/{match_id:int}/edit", response_class=HTMLResponse)
def match_edit_page(request: Request, match_id: int, saved: str = ""):
    conn = get_connection()
    try:
        match = matches_repo.get(conn, match_id)
        if not match:
            return render(request, "error.html",
                          message="Match not found", code=404)
        return render(request, "match_edit.html",
                      **_edit_ctx(conn, match, _form_from_match(match),
                                  [], saved))
    finally:
        conn.close()


@router.post("/matches/{match_id:int}/edit", response_class=HTMLResponse)
async def match_edit_save(request: Request, match_id: int):
    form_data = await request.form()
    form = {k: (form_data.get(k) or "").strip() for k in
            ("date", "category", "game1", "game2", "game3", "winning_team",
             "context")}
    form["context"] = form["context"].casefold()
    seed = form["context"] if form["context"] in ("1", "2", "3") else ""
    tier = form["context"] if form["context"] in ("pals", "ccs", "norcal") else ""

    conn = get_connection()
    try:
        match = matches_repo.get(conn, match_id)
        if not match:
            return render(request, "error.html",
                          message="Match not found", code=404)
        names = players_repo.name_map(conn)

        def team_name(p1, p2):
            return " / ".join(names.get(pid, "?") for pid in (p1, p2) if pid)

        # Validate the full row so the shared ingest rules apply; players and
        # schools ride along unchanged (they are edited via the player tools).
        row = {
            "date": form["date"], "category": form["category"],
            "team1_player1": team_name(match["team1_p1"], match["team1_p2"]),
            "team1_player2": "",
            "team1_school": match["team1_school"] or "",
            "team2_player1": team_name(match["team2_p1"], match["team2_p2"]),
            "team2_player2": "",
            "team2_school": match["team2_school"] or "",
            "game1": form["game1"], "game2": form["game2"],
            "game3": form["game3"], "winning_team": form["winning_team"],
            "seed": seed, "tier": tier,
        }
        errors = validate_match_row(row)
        if errors:
            return render(request, "match_edit.html",
                          **_edit_ctx(conn, match, form, errors))
        matches_repo.update(
            conn, match_id, form["date"], form["category"],
            form["game1"] or None, form["game2"] or None,
            form["game3"] or None, int(form["winning_team"]),
            int(seed) if seed else None, tier or None)
        if form["date"] != match["date"]:
            # Date moved: re-resolve the meet link for the new date.
            new_meet = None
            if match["team1_school"] and match["team2_school"]:
                new_meet = meets_repo.find_meet_for_pair(
                    conn, form["date"], match["team1_school"],
                    match["team2_school"])
            matches_repo.set_meet_id(
                conn, match_id, new_meet["id"] if new_meet else None)
        recompute_all(conn)
    finally:
        conn.close()
    return RedirectResponse(f"/matches/{match_id}/edit?saved=1",
                            status_code=303)


@router.post("/matches/{match_id:int}/delete")
def match_delete(request: Request, match_id: int):
    conn = get_connection()
    try:
        init_db(conn)
        match = matches_repo.get(conn, match_id)
        if not match:
            return render(request, "error.html",
                          message="Match not found", code=404)
        matches_repo.delete(conn, match_id)
        recompute_all(conn)
    finally:
        conn.close()
    return RedirectResponse("/", status_code=303)