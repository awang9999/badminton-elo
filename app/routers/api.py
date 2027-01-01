"""Read-only JSON API reusing the services layer.

Site login (app.auth middleware) applies; intended for future dashboards /
mobile clients. Write paths stay on the HTML forms and ingest endpoints.
"""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.constants import CATEGORIES, LEAGUES
from app.db import get_connection
from app.repositories import matches as matches_repo
from app.repositories import meets as meets_repo
from app.services import leaderboard as leaderboard_svc
from app.services import movers as movers_svc
from app.services import player_page as player_page_svc

router = APIRouter(prefix="/api")


@router.get("/leaderboard")
def api_leaderboard(category: str = "composite", school: str = "",
                    league: str = "", active: str = ""):
    if category not in CATEGORIES + ["composite"]:
        category = "composite"
    if league not in LEAGUES:  # unknown league names are ignored
        league = ""
    conn = get_connection()
    try:
        rows = leaderboard_svc.rows(conn, category, school or None,
                                    league or None, active_only=active == "1")
    finally:
        conn.close()
    return {"category": category, "rows": rows}


@router.get("/players/{player_id}")
def api_player(player_id: int):
    conn = get_connection()
    try:
        ctx = player_page_svc.context(conn, player_id, "")
        if ctx is None:
            return JSONResponse({"error": "player not found"},
                                status_code=404)
    finally:
        conn.close()
    return {
        "player": dict(ctx["player"]),
        "ratings": ctx["ratings"],
        "composite": ctx["composite"],
        "wl": ctx["wl"],
        "category": ctx["category"],
        "matches": ctx["matches"],
        "placings": ctx["placings"],
        "history": ctx["history"],
    }


@router.get("/matches")
def api_matches(date: str = "", category: str = "", limit: int = 200):
    conn = get_connection()
    try:
        rows = matches_repo.list_filtered(conn, date or None,
                                          category or None, limit)
    finally:
        conn.close()
    return {"matches": [dict(r) for r in rows]}


@router.get("/meets")
def api_meets():
    conn = get_connection()
    try:
        rows = meets_repo.list_with_lineups(conn)
    finally:
        conn.close()
    return {"meets": [dict(r) for r in rows]}


@router.get("/movers")
def api_movers(category: str = "", date_from: str = "", date_to: str = "",
               active: str = ""):
    conn = get_connection()
    try:
        w = movers_svc.window(conn, category, date_from, date_to,
                              active_only=active == "1")
    finally:
        conn.close()
    return {"category": w["category"], "gainers": w["gainers"],
            "decliners": w["decliners"], "date_from": w["d_from"],
            "date_to": w["d_to"]}