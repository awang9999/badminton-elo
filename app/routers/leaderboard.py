"""Leaderboard route."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.constants import CATEGORIES, EVENT_LABELS, LEAGUES, league_of
from app.db import get_connection
from app.repositories import players as players_repo
from app.render import render
from app.services import leaderboard as leaderboard_svc

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def leaderboard(request: Request, category: str = "composite", school: str = "",
                league: str = "", show_all: str = ""):
    if category not in CATEGORIES + ["composite"]:
        category = "composite"
    if league not in LEAGUES:  # unknown league names are ignored
        league = ""
    conn = get_connection()
    try:
        schools = players_repo.distinct_schools(conn)
        if league:
            schools = [s for s in schools if league_of(s) == league]
        rows = leaderboard_svc.rows(conn, category, school or None,
                                    league or None, active_only=show_all != "1")
    finally:
        conn.close()
    return render(request, "leaderboard.html", rows=rows, category=category,
                  schools=schools, school=school, categories=CATEGORIES,
                  labels=EVENT_LABELS, leagues=sorted(LEAGUES), league=league,
                  show_all=show_all == "1")