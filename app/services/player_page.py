"""Player page context assembly."""

from app.constants import CATEGORIES, TIER_LABELS
from app.ratings import composite_rating
from app.repositories import matches as matches_repo
from app.repositories import meets as meets_repo
from app.repositories import placings as placings_repo
from app.repositories import players as players_repo
from app.repositories import ratings as ratings_repo
from app.services import display


def context(conn, player_id: int, category: str) -> dict | None:
    """Full player-page context, or None when the player does not exist."""
    player = players_repo.get(conn, player_id)
    if not player:
        return None
    ratings = ratings_repo.get_ratings_by_player(conn).get(player_id, {})
    comp = composite_rating(ratings)
    wl = ratings_repo.get_wl_records(conn).get(player_id, {})
    if category not in CATEGORIES or category not in ratings:
        category = next((c for c in CATEGORIES if c in ratings), CATEGORIES[0])
    history = conn.execute(
        """SELECT date, rating FROM rating_history
           WHERE player_id = ? AND category = ? ORDER BY date, match_id""",
        (player_id, category),
    ).fetchall()
    names = players_repo.name_map(conn)
    meet_index = meets_repo.pair_index(conn)
    matches = [display.match_display(names, meet_index, m, player_id)
               for m in matches_repo.for_player(conn, player_id)]
    placings = [dict(p) for p in placings_repo.for_player(conn, player_id)]
    # Tournament source per placing: the tier of matches played that date.
    for p in placings:
        tiers = matches_repo.tiers_on_date(conn, p["date"])
        p["tournament"] = TIER_LABELS[next(iter(tiers))] if len(tiers) == 1 else None
    return {
        "player": player, "ratings": ratings, "composite": comp, "wl": wl,
        "category": category,
        "history": {"labels": [h["date"] for h in history],
                    "ratings": [round(h["rating"], 1) for h in history]},
        "matches": matches, "placings": placings,
    }