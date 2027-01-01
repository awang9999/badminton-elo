"""Ingest routes: pages, single-row entry, CSV upload, batch grids."""

from pathlib import Path

from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.responses import HTMLResponse

from app.db import get_connection, init_db
from app.ingest import ingest_auto, ingest_placing_row, ingest_row
from app.ratings import recompute_all
from app.render import render
from app.routers.views import options
from app.services import ingest_batch

router = APIRouter()


@router.get("/ingest", response_class=HTMLResponse)
def ingest_page(request: Request, uploaded: str = ""):
    data = options()
    return render(request, "ingest.html", uploaded=uploaded,
                  players_json=data["players"], schools=data["schools"])


@router.post("/ingest", response_class=HTMLResponse)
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
    return render(request, "partials/ingest_result.html", report=report)


@router.post("/ingest/match", response_class=HTMLResponse)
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
        report, inserted = ingest_row(conn, row, "manual form", label="match",
                                      dedup=True)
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
    return render(request, "partials/ingest_result.html", report=report,
                  meet_note=meet_note)


@router.get("/ingest/meet-hint", response_class=HTMLResponse)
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
    return render(request, "partials/meet_hint.html",
                  meet=dict(meet) if meet else None,
                  date=date, school_a=school_a, school_b=school_b)


@router.post("/ingest/placing", response_class=HTMLResponse)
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
    return render(request, "partials/ingest_result.html", report=report)


@router.post("/ingest/matches", response_class=HTMLResponse)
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
    conn = get_connection()
    try:
        init_db(conn)
        ctx = ingest_batch.matches_batch(conn, date, items)
    finally:
        conn.close()
    return render(request, "partials/ingest_batch_result.html", **ctx)


@router.post("/ingest/placings", response_class=HTMLResponse)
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
    conn = get_connection()
    try:
        init_db(conn)
        ctx = ingest_batch.placings_batch(conn, date, items)
    finally:
        conn.close()
    return render(request, "partials/ingest_batch_result.html", **ctx)


@router.post("/ingest/meets", response_class=HTMLResponse)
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
    conn = get_connection()
    try:
        init_db(conn)
        ctx = ingest_batch.meets_batch(conn, date, items)
    finally:
        conn.close()
    return render(request, "partials/ingest_batch_result.html", **ctx)