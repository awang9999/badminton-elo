"""Meet list + detail assembly."""

from app.constants import CATEGORIES, LEAGUE_LINEUPS_PER_EVENT
from app.repositories import matches as matches_repo
from app.repositories import meets as meets_repo
from app.repositories import players as players_repo
from app.services import display


def list_context(conn) -> dict:
    return {"meets": meets_repo.list_with_lineups(conn),
            "schools": players_repo.distinct_schools(conn)}


def detail_sections(conn, meet) -> dict:
    """Match-up card sections for one meet (date + school-pair attribution).

    Matches carry the schools as reported, so attribution is direct — no
    player join, and no dependence on a player's current school.
    """
    rows = conn.execute(
        """SELECT * FROM matches WHERE meet_id = ?
           OR (meet_id IS NULL AND date = ?) ORDER BY id""",
        (meet["id"], meet["date"])).fetchall()
    pair = {meet["school_a"].casefold(), meet["school_b"].casefold()}
    matches = [m for m in rows
               if m["meet_id"] == meet["id"]
               or {(m["team1_school"] or "").casefold(),
                   (m["team2_school"] or "").casefold()} == pair]
    names = players_repo.name_map(conn)
    sections = []
    for cat in CATEGORIES:
        cat_matches = [m for m in matches if m["category"] == cat]
        if not cat_matches:
            continue
        cat_matches.sort(key=lambda m: (m["seed"] is None, m["seed"] or 0, m["id"]))
        sections.append({
            "category": cat,
            "entries": [{
                "context": display.context_label(m),
                "team1": display.team_label(names, m["team1_p1"], m["team1_p2"]),
                "team1_school": m["team1_school"],
                "team2": display.team_label(names, m["team2_p1"], m["team2_p2"]),
                "team2_school": m["team2_school"],
                "games": ", ".join(g for g in (m["g1"], m["g2"], m["g3"]) if g)
                         or "not reported",
                "team1_won": m["winning_team"] == 1,
            } for m in cat_matches],
        })
    return {
        "sections": sections,
        "lineups_recorded": len(matches),
        "lineups_expected": LEAGUE_LINEUPS_PER_EVENT * len(CATEGORIES),
        "lineups_per_event": LEAGUE_LINEUPS_PER_EVENT,
    }