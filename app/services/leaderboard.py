"""Leaderboard row assembly."""

from app.constants import active_cutoff_year, league_of
from app.ratings import composite_rating
from app.repositories import players as players_repo
from app.repositories import ratings as ratings_repo


def rows(conn, category: str, school: str | None,
         league: str | None = None, active_only: bool = False) -> list[dict]:
    players = players_repo.all_brief(conn)
    ratings = ratings_repo.get_ratings_by_player(conn)
    wl = ratings_repo.get_wl_records(conn)
    cutoff = active_cutoff_year() if active_only else None
    out = []
    for p in players:
        if cutoff is not None and p["grad_year"] is not None \
                and p["grad_year"] < cutoff:
            continue
        if school and p["school"].casefold() != school.casefold():
            continue
        if league and league_of(p["school"]) != league:
            continue
        cats = ratings.get(p["id"], {})
        if category == "composite":
            rating = composite_rating(cats)
            if rating is None:
                continue
        else:
            rating = cats.get(category)
            if rating is None:
                continue
        if category == "composite":
            # Aggregate W-L across every category the player has recorded.
            recs = wl.get(p["id"], {})
            record = (sum(v[0] for v in recs.values()),
                      sum(v[1] for v in recs.values())) if recs else None
        else:
            record = wl.get(p["id"], {}).get(category)
        out.append({
            "id": p["id"], "name": p["name"], "school": p["school"],
            "rating": round(rating, 1), "wl": record,
        })
    out.sort(key=lambda r: -r["rating"])
    for i, r in enumerate(out, 1):
        r["rank"] = i
    return out