"""Movers window computation (gainers/decliners over a date range)."""

from app.constants import CATEGORIES, active_cutoff_year
from app.ingest import DATE_RE
from app.ratings import START_RATING
from app.repositories import matches as matches_repo


def window(conn, category: str, date_from: str, date_to: str,
           active_only: bool) -> dict:
    if category not in CATEGORIES:
        category = CATEGORIES[0]
    bounds = matches_repo.date_bounds(conn)
    lo, hi = bounds["lo"], bounds["hi"]
    d_from = date_from if DATE_RE.match(date_from or "") else (lo or "")
    d_to = date_to if DATE_RE.match(date_to or "") else (hi or "")
    if d_from and d_to and d_from > d_to:
        d_from, d_to = d_to, d_from

    gainers: list[dict] = []
    decliners: list[dict] = []
    if lo:
        cutoff = active_cutoff_year() if active_only else None
        # One grouped query instead of a history query per player.
        by_player: dict = {}
        q = """SELECT p.id, p.name, p.school, p.grad_year, h.date, h.rating
               FROM rating_history h JOIN players p ON p.id = h.player_id
               WHERE h.category = ?
               ORDER BY h.player_id, h.date, h.match_id"""
        for r in conn.execute(q, (category,)):
            entry = by_player.setdefault(
                r["id"], {"name": r["name"], "school": r["school"],
                          "grad_year": r["grad_year"], "hist": []})
            entry["hist"].append((r["date"], r["rating"]))
        rows = []
        for pid, entry in by_player.items():
            if cutoff is not None and entry["grad_year"] is not None \
                    and entry["grad_year"] < cutoff:
                continue
            hist = entry["hist"]
            in_range = [h for h in hist if d_from <= h[0] <= d_to]
            if not in_range:
                continue
            before = [h for h in hist if h[0] < d_from]
            baseline = before[-1][1] if before else START_RATING
            current = [h for h in hist if h[0] <= d_to][-1][1]
            change = current - baseline
            if abs(change) < 0.05:
                continue
            rows.append({
                "id": pid, "name": entry["name"], "school": entry["school"],
                "baseline": round(baseline, 1), "current": round(current, 1),
                "change": round(change, 1),
            })
        gainers = sorted((r for r in rows if r["change"] > 0),
                         key=lambda r: (-r["change"], r["name"]))[:10]
        decliners = sorted((r for r in rows if r["change"] < 0),
                           key=lambda r: (r["change"], r["name"]))[:10]
    return {"category": category, "lo": lo, "hi": hi, "d_from": d_from,
            "d_to": d_to, "gainers": gainers, "decliners": decliners}