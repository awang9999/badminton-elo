"""Batch ingest orchestration for the grid endpoints (JSON payloads).

Each function validates/inserts its rows and returns the template context for
partials/ingest_batch_result.html. The route owns payload parsing, the
connection lifecycle, and rendering.
"""

from app.ingest import DATE_RE, ingest_placing_row, ingest_row, validate_meet_row
from app.ratings import recompute_all
from app.repositories import meets as meets_repo


import logging

log = logging.getLogger(__name__)


def matches_batch(conn, date: str, items: list) -> dict:
    failures: list[str] = []
    saved = players_created = linked = duplicates = 0
    unlinked: list[str] = []

    if not DATE_RE.match(date):
        failures.append(f"batch date '{date}' is invalid (expected YYYY-MM-DD)")
    else:
        meet_index = meets_repo.pair_index(conn)
        inserted_any = False
        for i, item in enumerate(items):
            row_num = (item.get("row") if isinstance(item, dict) else None) or (i + 1)
            if not isinstance(item, dict):
                failures.append(f"Row {row_num}: invalid row data")
                continue
            context = str(item.get("context") or "").strip().casefold()
            row = {
                "date": date,
                "category": str(item.get("category") or ""),
                "team1_player1": str(item.get("team1_player1") or ""),
                "team1_player2": str(item.get("team1_player2") or ""),
                "team1_school": str(item.get("team1_school") or ""),
                "team2_player1": str(item.get("team2_player1") or ""),
                "team2_player2": str(item.get("team2_player2") or ""),
                "team2_school": str(item.get("team2_school") or ""),
                "game1": str(item.get("game1") or ""),
                "game2": str(item.get("game2") or ""),
                "game3": str(item.get("game3") or ""),
                "winning_team": str(item.get("winning_team") or ""),
                "seed": context if context in ("1", "2", "3") else "",
                "tier": context if context in ("pals", "ccs", "norcal") else "",
            }
            if not (row["team1_player1"].strip() and row["team2_player1"].strip()):
                failures.append(f"Row {row_num}: player names are required")
                continue
            report, inserted = ingest_row(conn, row, "manual form",
                                          label=f"Row {row_num}", dedup=True)
            if not inserted:
                if report.errors:
                    failures.extend(report.errors)
                else:
                    duplicates += 1
                continue
            saved += 1
            players_created += report.players_created
            inserted_any = True
            # League rows: report meet linkage (date + school pair).
            t1s = row["team1_school"].strip()
            t2s = row["team2_school"].strip()
            if not row["tier"] and t1s and t2s:
                pair = tuple(sorted([t1s, t2s]))
                if meet_index.get((date, pair)):
                    linked += 1
                else:
                    unlinked.append(f"Row {row_num} ({t1s} vs {t2s})")
        if inserted_any:
            recompute_all(conn)

    notes = []
    if unlinked:
        notes.append("No meet recorded for " + "; ".join(unlinked)
                     + " — record them on the Meets page so these matches "
                       "show their source.")
    elif linked:
        notes.append(f"All {linked} saved league match(es) linked to "
                     "recorded meets.")
    if duplicates:
        notes.append(f"{duplicates} identical row(s) already existed — "
                     "nothing was duplicated.")
    log.info("matches batch %s: saved=%d duplicates=%d failed=%d",
             date, saved, duplicates, len(failures))
    return {"kind": "matches", "noun": "matches", "total": len(items),
            "saved": saved, "players_created": players_created,
            "failures": failures, "notes": notes}


def placings_batch(conn, date: str, items: list) -> dict:
    failures: list[str] = []
    saved = players_created = duplicates = 0
    if not DATE_RE.match(date):
        failures.append(f"batch date '{date}' is invalid (expected YYYY-MM-DD)")
    else:
        for i, item in enumerate(items):
            row_num = (item.get("row") if isinstance(item, dict) else None) or (i + 1)
            if not isinstance(item, dict):
                failures.append(f"Row {row_num}: invalid row data")
                continue
            report = ingest_placing_row(
                conn, date,
                str(item.get("category") or ""), str(item.get("school") or ""),
                str(item.get("player1") or ""), str(item.get("player2") or ""),
                str(item.get("placement") or ""))
            if report.ok:
                saved += 1
                players_created += report.players_created
                duplicates += report.duplicates
            else:
                failures.extend(f"Row {row_num}: {e}" for e in report.errors)
    notes = []
    if duplicates:
        notes.append(f"{duplicates} identical placing(s) updated instead of "
                     "duplicated.")
    log.info("placings batch %s: saved=%d duplicates=%d failed=%d",
             date, saved, duplicates, len(failures))
    return {"kind": "placings", "noun": "placings", "total": len(items),
            "saved": saved, "players_created": players_created,
            "failures": failures, "notes": notes}


def meets_batch(conn, date: str, items: list) -> dict:
    """Meets don't affect ratings: validate each row and upsert."""
    failures: list[str] = []
    saved = updated = 0
    if not DATE_RE.match(date):
        failures.append(f"batch date '{date}' is invalid (expected YYYY-MM-DD)")
    else:
        for i, item in enumerate(items):
            row_num = (item.get("row") if isinstance(item, dict) else None) or (i + 1)
            if not isinstance(item, dict):
                failures.append(f"Row {row_num}: invalid row data")
                continue
            row = {
                "date": date,
                "venue": str(item.get("venue") or ""),
                "school_a": str(item.get("school_a") or ""),
                "school_b": str(item.get("school_b") or ""),
                "score_a": str(item.get("score_a") or ""),
                "score_b": str(item.get("score_b") or ""),
                "winner": str(item.get("winner") or ""),
                "note": str(item.get("note") or ""),
            }
            errors, cleaned = validate_meet_row(row, f"Row {row_num}:")
            if errors:
                failures.extend(errors)
                continue
            existing = meets_repo.find_meet_for_pair(
                conn, cleaned["date"], cleaned["school_a"], cleaned["school_b"])
            if existing:
                meet_id = existing["id"]
                meets_repo.update(conn, meet_id, cleaned)
                updated += 1
            else:
                meet_id = meets_repo.insert(conn, cleaned)
                saved += 1
            meets_repo.link_matches(conn, meet_id, cleaned["date"],
                                    cleaned["school_a"], cleaned["school_b"])
    notes = []
    if updated:
        notes.append(f"{updated} existing meet(s) updated instead of "
                     "duplicated.")
    log.info("meets batch %s: saved=%d updated=%d failed=%d",
             date, saved, updated, len(failures))
    return {"kind": "meets", "noun": "meets", "total": len(items),
            "saved": saved, "players_created": 0,
            "failures": failures, "notes": notes}