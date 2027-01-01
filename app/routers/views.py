"""View routes: movers, schools, how-it-works, options, health."""

import functools
import subprocess
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app.constants import (CATEGORIES, EVENT_LABELS, LEAGUES, TIER_LABELS,
                           league_of)
from app.db import get_connection
from app.ratings import (COMPOSITE_WEIGHTS_BOYS, COMPOSITE_WEIGHTS_GIRLS,
                         DIFF_CENTER, DIFF_MAX, DIFF_MIN, DIFF_SCALE,
                         K_FACTOR, START_RATING, TIER_WEIGHTS,
                         composite_rating, dominance_factor,
                         get_ratings_by_player)
from app.render import render
from app.services import movers as movers_svc

router = APIRouter()


@router.get("/movers", response_class=HTMLResponse)
def movers(request: Request, date_from: str = "", date_to: str = "",
           category: str = "", show_all: str = ""):
    """Biggest rating gainers/decliners within a date range, per event."""
    conn = get_connection()
    try:
        w = movers_svc.window(conn, category, date_from, date_to,
                              active_only=show_all != "1")
    finally:
        conn.close()
    return render(request, "movers.html", gainers=w["gainers"],
                  decliners=w["decliners"], category=w["category"],
                  categories=CATEGORIES, labels=EVENT_LABELS,
                  date_from=w["d_from"], date_to=w["d_to"],
                  season_lo=w["lo"], season_hi=w["hi"],
                  start_rating=START_RATING, show_all=show_all == "1")


@router.get("/schools", response_class=HTMLResponse)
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
                             {"players": 0, "composites": [], "top": None,
                              "w": 0, "l": 0})
        s["players"] += 1
        comp = composite_rating(ratings.get(p["id"], {}))
        if comp is not None:
            s["composites"].append(comp)
            if s["top"] is None or comp > s["top"]["composite"]:
                s["top"] = {"id": p["id"], "name": p["name"],
                            "composite": round(comp, 1)}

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
        avg = (round(sum(s["composites"]) / len(s["composites"]), 1)
               if s["composites"] else None)
        rows.append({"school": school, "players": s["players"], "avg": avg,
                     "w": s["w"], "l": s["l"], "top": s["top"]})
    rows.sort(key=lambda r: (-(r["avg"] if r["avg"] is not None else -1),
                             r["school"]))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return render(request, "schools.html", rows=rows,
                  leagues=sorted(LEAGUES), league=league)


@router.get("/options")
def options():
    """Known player names (with schools) and school names, for form dropdowns."""
    conn = get_connection()
    try:
        players = [
            {"name": r["name"], "school": r["school"]}
            for r in conn.execute("SELECT name, school FROM players ORDER BY name")
        ]
        schools = sorted({r["school"]
                          for r in conn.execute("SELECT DISTINCT school FROM players")})
    finally:
        conn.close()
    return {"players": players, "schools": schools}


@router.get("/how-it-works", response_class=HTMLResponse)
def how_it_works(request: Request):
    examples = [
        ("21-5, 21-5 — blowout", ["21-5", "21-5"]),
        ("21-13, 21-14 — typical margin", ["21-13", "21-14"]),
        ("21-19, 19-21, 21-19 — nail-biter", ["21-19", "19-21", "21-19"]),
        ("no scores reported (walkover, retirement)", []),
    ]
    return render(request, "how_it_works.html",
                  start_rating=START_RATING, k_factor=K_FACTOR,
                  weights_boys=COMPOSITE_WEIGHTS_BOYS,
                  weights_girls=COMPOSITE_WEIGHTS_GIRLS,
                  event_order=CATEGORIES, labels=EVENT_LABELS,
                  tier_weights=TIER_WEIGHTS, tier_labels=TIER_LABELS,
                  diff_center=DIFF_CENTER, diff_scale=DIFF_SCALE,
                  diff_min=DIFF_MIN, diff_max=DIFF_MAX,
                  diff_examples=[(label, dominance_factor(games))
                                 for label, games in examples])


@functools.lru_cache(maxsize=1)
def _git_commit() -> str:
    try:
        repo = Path(__file__).resolve().parent.parent.parent
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                             cwd=repo, capture_output=True, text=True,
                             timeout=2)
        return out.stdout.strip() if out.returncode == 0 else "unknown"
    except Exception:
        return "unknown"


@router.get("/healthz")
def healthz():
    """Operational health: DB reachability, data counts, schema version, commit."""
    data: dict = {"status": "ok", "commit": _git_commit()}
    try:
        conn = get_connection()
        try:
            data["matches"] = conn.execute(
                "SELECT COUNT(*) FROM matches").fetchone()[0]
            data["players"] = conn.execute(
                "SELECT COUNT(*) FROM players").fetchone()[0]
            data["meets"] = conn.execute(
                "SELECT COUNT(*) FROM meets").fetchone()[0]
            data["last_match_date"] = conn.execute(
                "SELECT MAX(date) FROM matches").fetchone()[0]
            data["schema_version"] = conn.execute(
                "SELECT MAX(version) FROM schema_version").fetchone()[0]
        finally:
            conn.close()
    except Exception as exc:
        data["status"] = "error"
        data["detail"] = str(exc)
        return JSONResponse(data, status_code=503)
    return data