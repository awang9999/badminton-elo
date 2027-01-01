"""Meet routes: list, record, detail, edit."""

from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.constants import CATEGORIES, LEAGUE_LINEUPS_PER_EVENT
from app.db import get_connection, init_db
from app.ingest import validate_meet_row
from app.repositories import meets as meets_repo
from app.repositories import players as players_repo
from app.render import render
from app.services import display
from app.services import meets as meets_svc

router = APIRouter()


@router.get("/meets", response_class=HTMLResponse)
def meets_page(request: Request, saved: str = "", error: str = ""):
    conn = get_connection()
    try:
        mctx = meets_svc.list_context(conn)
    finally:
        conn.close()
    return render(request, "meets.html", meets=mctx["meets"],
                  ordinal=display.ordinal,
                  saved=saved, error=error, schools=mctx["schools"],
                  lineups_expected=LEAGUE_LINEUPS_PER_EVENT * len(CATEGORIES))


@router.post("/meets")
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
    if errors:
        return RedirectResponse(
            "/meets?error=" + quote("; ".join(errors)), status_code=303)
    conn = get_connection()
    try:
        init_db(conn)
        existing = meets_repo.find_meet_for_pair(
            conn, cleaned["date"], cleaned["school_a"], cleaned["school_b"])
        if existing:
            meet_id = existing["id"]
            meets_repo.update(conn, meet_id, cleaned)
        else:
            meet_id = meets_repo.insert(conn, cleaned)
        meets_repo.link_matches(conn, meet_id, cleaned["date"],
                                cleaned["school_a"], cleaned["school_b"])
    finally:
        conn.close()
    return RedirectResponse("/meets?saved=1", status_code=303)


@router.get("/meets/{meet_id:int}", response_class=HTMLResponse)
def meet_detail(request: Request, meet_id: int, saved: str = "",
                warn: str = "", linked: str = ""):
    """One league meet: header plus the full match-up card for that date/pair."""
    conn = get_connection()
    try:
        meet = meets_repo.get(conn, meet_id)
        if not meet:
            return render(request, "error.html",
                          message="Meet not found", code=404)
        detail = meets_svc.detail_sections(conn, meet)
    finally:
        conn.close()
    return render(request, "meets_detail.html", meet=meet, **detail,
                  saved=saved, warn=warn, linked=linked)


@router.get("/meets/{meet_id:int}/edit", response_class=HTMLResponse)
def meet_edit_page(request: Request, meet_id: int):
    conn = get_connection()
    try:
        meet = meets_repo.get(conn, meet_id)
        if not meet:
            return render(request, "error.html",
                          message="Meet not found", code=404)
        schools = players_repo.distinct_schools(conn)
    finally:
        conn.close()
    return render(request, "meet_edit.html", meet=meet, errors=[],
                  schools=schools)


@router.post("/meets/{meet_id:int}/edit", response_class=HTMLResponse)
async def meet_edit_save(request: Request, meet_id: int):
    form = await request.form()
    row = {k: (form.get(k) or "").strip() for k in
           ("date", "venue", "school_a", "school_b", "score_a", "score_b",
            "winner", "note")}
    errors, cleaned = validate_meet_row(row, "meet:")
    conn = get_connection()
    try:
        old = conn.execute("SELECT date, school_a, school_b FROM meets "
                           "WHERE id = ?", (meet_id,)).fetchone()
        if not old:
            return render(request, "error.html",
                          message="Meet not found", code=404)
        if errors:
            return render(request, "meet_edit.html",
                          meet={**row, "id": meet_id}, errors=errors,
                          schools=players_repo.distinct_schools(conn))
        linked = conn.execute(
            "SELECT COUNT(*) FROM matches WHERE meet_id = ?",
            (meet_id,)).fetchone()[0]
        meets_repo.update(conn, meet_id, cleaned)
        warn = ""
        if linked and (cleaned["date"] != old["date"]
                       or cleaned["school_a"].casefold()
                       != old["school_a"].casefold()
                       or cleaned["school_b"].casefold()
                       != old["school_b"].casefold()):
            warn = f"&warn=linked&linked={linked}"
    finally:
        conn.close()
    return RedirectResponse(f"/meets/{meet_id}?saved=1{warn}",
                            status_code=303)