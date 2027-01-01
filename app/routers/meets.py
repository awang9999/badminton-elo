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
        meets_repo.insert(conn, cleaned)
    finally:
        conn.close()
    return RedirectResponse("/meets?saved=1", status_code=303)


@router.get("/meets/{meet_id:int}", response_class=HTMLResponse)
def meet_detail(request: Request, meet_id: int, saved: str = ""):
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
                  saved=saved)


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
        exists = conn.execute("SELECT id FROM meets WHERE id = ?",
                              (meet_id,)).fetchone()
        if not exists:
            return render(request, "error.html",
                          message="Meet not found", code=404)
        if not errors:
            meets_repo.update(conn, meet_id, cleaned)
        else:
            return render(request, "meet_edit.html",
                          meet={**row, "id": meet_id}, errors=errors,
                          schools=players_repo.distinct_schools(conn))
    finally:
        conn.close()
    return RedirectResponse(f"/meets/{meet_id}?saved=1", status_code=303)