"""CSV ingestion: parse, validate, normalize match rows into SQLite."""

import csv
import datetime
import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.normalize import normalize_name, school_key
from app.db import get_connection, init_db

VALID_CATEGORIES = {
    "boys_singles", "girls_singles",
    "boys_doubles", "girls_doubles", "mixed_doubles",
}
SINGLES_EVENTS = {"boys_singles", "girls_singles"}
DOUBLES_EVENTS = {"boys_doubles", "girls_doubles", "mixed_doubles"}
VALID_TIERS = {"pals", "ccs", "norcal"}
REQUIRED_COLUMNS = [
    "date", "category",
    "team1_player1", "team1_player2", "team1_school",
    "team2_player1", "team2_player2", "team2_school",
    "game1", "game2", "game3", "winning_team",
]
SCORE_RE = re.compile(r"^(\d{1,2})-(\d{1,2})$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass
class IngestReport:
    source_file: str
    kind: str = "matches"  # matches | meets | placings
    rows_read: int = 0
    rows_ingested: int = 0
    players_created: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    duplicates: int = 0  # identical manual entries skipped/merged
    updated: int = 0     # existing manual records updated instead of duplicated

    @property
    def ok(self) -> bool:
        return not self.errors


def _field(row: dict, col: str) -> str:
    """Dict value as a stripped string. csv.DictReader yields None for fields
    missing from a short row, so treat None as empty."""
    return (row.get(col) or "").strip()



DUPLICATE_THRESHOLD = 0.85


def _find_similar_players(conn, name_key: str, school_key: str,
                          exclude_id: int | None = None) -> list[str]:
    """Names of existing players at the same school whose names are similar
    to name_key (space-stripped comparison)."""
    stripped = name_key.replace(" ", "")
    similar = []
    for row in conn.execute(
        "SELECT id, name, school, name_key FROM players WHERE school_key = ?",
        (school_key,),
    ):
        if row["id"] == exclude_id:
            continue
        other = row["name_key"].replace(" ", "")
        ratio = difflib.SequenceMatcher(None, stripped, other).ratio()
        if ratio >= DUPLICATE_THRESHOLD:
            similar.append(f"{row['name']} ({row['school']})")
    return similar


def _validate_score(raw: str) -> str | None:
    """Return an error message if the game score is not sane badminton scoring."""
    m = SCORE_RE.match(raw.strip())
    if not m:
        return f"invalid score '{raw}' (expected e.g. 21-18)"
    a, b = int(m.group(1)), int(m.group(2))
    if a == b:
        return f"score '{raw}' has equal sides"
    winner, loser = max(a, b), min(a, b)
    if winner > 30:
        return f"score '{raw}': winner exceeds 30-point cap"
    if winner < 21:
        return f"score '{raw}': winner below 21"
    if winner < 30 and loser > winner - 2:
        return f"score '{raw}': games must be won by 2 (or at 30 cap)"
    return None


def validate_match_row(row: dict[str, str]) -> list[str]:
    """Public match-row validation (same rules as CSV / manual ingest)."""
    return [e.replace("row 1:", "match:") for e in _validate_row(row, 1)]


def _validate_row(row: dict[str, str], line_no: int) -> list[str]:
    errors: list[str] = []
    prefix = f"row {line_no}:"

    date = _field(row, "date")
    if not DATE_RE.match(date):
        errors.append(f"{prefix} invalid date '{date}' (expected YYYY-MM-DD)")
    else:
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            errors.append(f"{prefix} invalid date '{date}'")

    category = _field(row, "category")
    if category not in VALID_CATEGORIES:
        errors.append(f"{prefix} invalid category '{category}'")

    g1 = _field(row, "game1")
    g2 = _field(row, "game2")
    g3 = _field(row, "game3")
    if not g1 and not g2:
        pass  # result-only match: scores were not reported
    elif not g1 or not g2:
        errors.append(
            f"{prefix} incomplete scores: provide both game1 and game2, "
            f"or leave all game fields empty for a result-only match"
        )
    else:
        for col, raw in (("game1", g1), ("game2", g2), ("game3", g3)):
            if raw:
                err = _validate_score(raw)
                if err:
                    errors.append(f"{prefix} {col}: {err}")

    try:
        winning_team = int(_field(row, "winning_team"))
        if winning_team not in (1, 2):
            errors.append(f"{prefix} winning_team must be 1 or 2")
    except ValueError:
        errors.append(f"{prefix} winning_team '{_field(row, 'winning_team')}' is not 1 or 2")
        winning_team = 0

    seed_raw = _field(row, "seed")
    if seed_raw and seed_raw not in ("1", "2", "3"):
        errors.append(
            f"{prefix} seed must be 1, 2, or 3 (or empty for an unknown lineup), "
            f"got '{seed_raw}'"
        )
    tier_raw = _field(row, "tier").casefold()
    if tier_raw and tier_raw not in VALID_TIERS:
        errors.append(
            f"{prefix} tier must be pals, ccs, or norcal (or empty for a league "
            f"match), got '{tier_raw}'"
        )
    if seed_raw and tier_raw:
        errors.append(
            f"{prefix} a match is either a league lineup (seed) or an invitational "
            f"tier, not both"
        )

    t1p1 = _field(row, "team1_player1")
    t1p2 = _field(row, "team1_player2")
    t2p1 = _field(row, "team2_player1")
    t2p2 = _field(row, "team2_player2")

    if not t1p1 or not t2p1:
        errors.append(f"{prefix} team1_player1 and team2_player1 are required")

    # Doubles events: player2 is optional — a teammate whose name was never
    # reported is stored as missing (NULL) and the match still counts.
    if category in SINGLES_EVENTS:
        if t1p2:
            errors.append(f"{prefix} {category} must not have team1_player2")
        if t2p2:
            errors.append(f"{prefix} {category} must not have team2_player2")

    return errors


def _get_or_create_player(conn, name: str, school: str,
                          warnings: list[str] | None = None) -> tuple[int, bool]:
    """Return (player_id, created). A player's identity is (name, school):
    the same name at a different school is a different player."""
    name_key = normalize_name(name)
    skey = school_key(school)
    row = conn.execute(
        "SELECT id FROM players WHERE name_key = ? AND school_key = ?",
        (name_key, skey),
    ).fetchone()
    if row:
        return row["id"], False
    if warnings is not None:
        similar = _find_similar_players(conn, name_key, skey)
        if similar:
            warnings.append(
                f"created '{name.strip()}' — similar existing player(s): "
                f"{', '.join(similar)}; merge if same person"
            )
    cur = conn.execute(
        "INSERT INTO players (name, school, name_key, school_key) VALUES (?, ?, ?, ?)",
        (name.strip(), school.strip(), name_key, skey),
    )
    return cur.lastrowid, True


def ingest_row(conn, row: dict[str, str], source_file: str,
               label: str = "row", dedup: bool = False) -> tuple[IngestReport, bool]:
    """Validate and insert a single match row (CSV dict or form data).

    Returns (report, inserted). The report carries any validation errors.
    """
    report = IngestReport(source_file=source_file)
    report.rows_read = 1

    row_errors = _validate_row(row, 1)
    if row_errors:
        report.errors = [e.replace("row 1:", f"{label}:") for e in row_errors]
        return report, False

    category = _field(row, "category")
    t1_school = _field(row, "team1_school")
    t2_school = _field(row, "team2_school")

    created = []

    def slot(name: str, school: str) -> int | None:
        name = name.strip()
        if not name:
            return None
        pid, was_created = _get_or_create_player(conn, name, school,
                                                 warnings=report.warnings)
        created.append(was_created)
        return pid

    p1 = slot(_field(row, "team1_player1"), t1_school)
    p2 = slot(_field(row, "team1_player2"), t1_school)
    p3 = slot(_field(row, "team2_player1"), t2_school)
    p4 = slot(_field(row, "team2_player2"), t2_school)
    report.players_created = sum(created)

    g1 = _field(row, "game1") or None
    g2 = _field(row, "game2") or None
    g3 = _field(row, "game3") or None
    seed_raw = _field(row, "seed")
    tier_raw = _field(row, "tier").casefold()
    if dedup:
        # Identical manual entry (same date/category/teams/scores/context):
        # skip instead of duplicating. Rubber matches differ in scores and
        # are unaffected.
        dup = conn.execute(
            """SELECT id FROM matches WHERE date = ? AND category = ?
               AND team1_p1 IS ? AND team1_p2 IS ? AND team2_p1 IS ?
               AND team2_p2 IS ? AND team1_school IS ? AND team2_school IS ?
               AND g1 IS ? AND g2 IS ? AND g3 IS ? AND winning_team = ?
               AND seed IS ? AND tier IS ?""",
            (_field(row, "date"), category, p1, p2, p3, p4,
             t1_school or None, t2_school or None, g1, g2, g3,
             int(_field(row, "winning_team")),
             int(seed_raw) if seed_raw else None, tier_raw or None)).fetchone()
        if dup:
            report.duplicates += 1
            return report, False
    # Link the match to a meet with the same date + school pair, if any.
    meet_id = None
    if t1_school and t2_school:
        pair = tuple(sorted([t1_school.casefold(), t2_school.casefold()]))
        for m in conn.execute(
                "SELECT id, school_a, school_b FROM meets WHERE date = ?",
                (_field(row, "date"),)):
            if tuple(sorted([m["school_a"].casefold(),
                             m["school_b"].casefold()])) == pair:
                meet_id = m["id"]
                break
    conn.execute(
        """INSERT INTO matches
           (date, category, team1_p1, team1_p2, team2_p1, team2_p2,
            team1_school, team2_school,
            g1, g2, g3, winning_team, seed, tier, source_file, meet_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            _field(row, "date"), category,
            p1, p2 or None, p3, p4 or None,
            t1_school or None, t2_school or None,
            g1, g2, g3,
            int(_field(row, "winning_team")),
            int(seed_raw) if seed_raw else None,
            tier_raw or None,
            source_file,
            meet_id,
        ),
    )
    conn.commit()
    report.rows_ingested = 1
    return report, True


def ingest_csv(conn, path: Path | str, replace_source: bool = True) -> IngestReport:
    """Parse and ingest a match CSV. Replaces any prior matches from the same file."""
    path = Path(path)
    report = IngestReport(source_file=str(path))

    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        header = [h.strip() for h in (reader.fieldnames or [])]
        missing = [c for c in REQUIRED_COLUMNS if c not in header]
        if missing:
            report.errors.append(f"missing columns: {', '.join(missing)}")
            return report

        if replace_source:
            conn.execute("DELETE FROM matches WHERE source_file = ?", (str(path),))

        for line_no, row in enumerate(reader, start=2):
            report.rows_read += 1
            row_report, inserted = ingest_row(conn, row, str(path), label=f"row {line_no}")
            report.errors.extend(row_report.errors)
            report.warnings.extend(
                f"row {line_no}: {w}" for w in row_report.warnings
            )
            report.players_created += row_report.players_created
            if inserted:
                report.rows_ingested += 1

    return report


MEET_REQUIRED = ["date", "school_a", "school_b"]
PLACING_REQUIRED = ["date", "category", "player1", "placement"]


def detect_kind(header: list[str]) -> str:
    """Classify a CSV by its header: meets vs placings vs matches."""
    cols = {h.strip().lower() for h in header}
    if "venue" in cols or ("school_a" in cols and "school_b" in cols):
        return "meets"
    if "placement" in cols:
        return "placings"
    return "matches"


def validate_meet_row(row: dict, prefix: str = "") -> tuple[list[str], dict]:
    """Validate one meet row (CSV or web form). Returns (errors, cleaned)
    with cleaned values ready for insertion."""
    errors = []
    cleaned = {"date": _field(row, "date"), "venue": _field(row, "venue") or None}
    errors += _validate_date(cleaned["date"], prefix)

    school_a = _field(row, "school_a")
    school_b = _field(row, "school_b")
    cleaned["school_a"], cleaned["school_b"] = school_a, school_b
    if not school_a or not school_b:
        errors.append(f"{prefix} school_a and school_b are required")

    for col in ("score_a", "score_b"):
        raw = _field(row, col)
        cleaned[col] = None
        if raw:
            try:
                value = int(raw)
                if value < 0:
                    errors.append(f"{prefix} {col} cannot be negative")
                else:
                    cleaned[col] = value
            except ValueError:
                errors.append(f"{prefix} {col} '{raw}' is not a number")

    winner = _field(row, "winner")
    cleaned["winner"] = winner or None
    if winner and school_a and school_b:
        if winner.casefold() not in (school_a.casefold(), school_b.casefold()):
            errors.append(
                f"{prefix} winner '{winner}' is not one of the two schools")

    cleaned["note"] = _field(row, "note") or None
    return errors, cleaned


def _validate_date(raw: str, prefix: str) -> list[str]:
    if not DATE_RE.match(raw):
        return [f"{prefix} invalid date '{raw}' (expected YYYY-MM-DD)"]
    try:
        datetime.date.fromisoformat(raw)
        return []
    except ValueError:
        return [f"{prefix} invalid date '{raw}'"]


def ingest_meets_csv(conn, path: Path | str, replace_source: bool = True) -> IngestReport:
    """Ingest a team-meet results CSV. Columns:
    date,venue,school_a,school_b,score_a,score_b,winner,note
    """
    path = Path(path)
    report = IngestReport(source_file=str(path), kind="meets")

    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        header = [h.strip() for h in (reader.fieldnames or [])]
        missing = [c for c in MEET_REQUIRED if c not in header]
        if missing:
            report.errors.append(f"missing columns: {', '.join(missing)}")
            return report

        if replace_source:
            conn.execute("DELETE FROM meets WHERE source_file = ?", (str(path),))

        for line_no, row in enumerate(reader, start=2):
            report.rows_read += 1
            errors, cleaned = validate_meet_row(row, f"row {line_no}:")
            if errors:
                report.errors.extend(errors)
                continue

            conn.execute(
                """INSERT INTO meets
                   (date, venue, school_a, school_b, score_a, score_b, winner, note, source_file)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    cleaned["date"], cleaned["venue"],
                    cleaned["school_a"], cleaned["school_b"],
                    cleaned["score_a"], cleaned["score_b"],
                    cleaned["winner"], cleaned["note"],
                    str(path),
                ),
            )
            report.rows_ingested += 1

    conn.commit()
    return report


def ingest_placings_csv(conn, path: Path | str, replace_source: bool = True) -> IngestReport:
    """Ingest a tournament placings CSV. Columns:
    date,category,school,player1,player2,placement
    """
    path = Path(path)
    report = IngestReport(source_file=str(path), kind="placings")

    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        header = [h.strip() for h in (reader.fieldnames or [])]
        missing = [c for c in PLACING_REQUIRED if c not in header]
        if missing:
            report.errors.append(f"missing columns: {', '.join(missing)}")
            return report

        if replace_source:
            conn.execute("DELETE FROM placings WHERE source_file = ?", (str(path),))

        for line_no, row in enumerate(reader, start=2):
            report.rows_read += 1
            prefix = f"row {line_no}:"
            errors = _validate_date(_field(row, "date"), prefix)

            category = _field(row, "category")
            if category not in VALID_CATEGORIES:
                errors.append(f"{prefix} invalid category '{category}'")

            player1 = _field(row, "player1")
            player2 = _field(row, "player2")
            if not player1:
                errors.append(f"{prefix} player1 is required")
            if category in DOUBLES_EVENTS and not player2:
                errors.append(f"{prefix} {category} requires player2")
            if category in SINGLES_EVENTS and player2:
                errors.append(f"{prefix} {category} must not have player2")

            placement_raw = _field(row, "placement")
            placement = 0
            try:
                placement = int(placement_raw)
                if placement < 1:
                    errors.append(f"{prefix} placement must be >= 1")
                    placement = 0
            except ValueError:
                errors.append(f"{prefix} placement '{placement_raw}' is not a number")

            if errors:
                report.errors.extend(errors)
                continue

            school = _field(row, "school")
            p1, c1 = _get_or_create_player(conn, player1, school, warnings=report.warnings)
            p2, c2 = None, False
            if player2:
                p2, c2 = _get_or_create_player(conn, player2, school, warnings=report.warnings)
            report.players_created += int(c1) + int(c2)

            conn.execute(
                """INSERT INTO placings
                   (date, category, school, player1_id, player2_id, placement, source_file)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (_field(row, "date"), category, school or None,
                 p1, p2, placement, str(path)),
            )
            report.rows_ingested += 1

    conn.commit()
    return report


def ingest_placing_row(
    conn,
    date: str, category: str, school: str,
    player1: str, player2: str, placement_raw: str,
    source_file: str = "manual form",
) -> IngestReport:
    """Validate and insert a single tournament placing (web-form entry).

    Mirrors the per-row rules of ingest_placings_csv — keep both in sync.
    """
    report = IngestReport(source_file=source_file, kind="placings")
    report.rows_read = 1
    errors = _validate_date(date, "placing")

    if category not in VALID_CATEGORIES:
        errors.append(f"invalid category '{category}'")
    if not player1.strip():
        errors.append("player1 is required")
    if category in DOUBLES_EVENTS and not player2.strip():
        errors.append(f"{category} requires player2")
    if category in SINGLES_EVENTS and player2.strip():
        errors.append(f"{category} must not have player2")

    placement = 0
    try:
        placement = int(placement_raw)
        if placement < 1:
            errors.append("placement must be >= 1")
            placement = 0
    except ValueError:
        errors.append(f"placement '{placement_raw}' is not a number")

    if errors:
        report.errors = errors
        return report

    p1, c1 = _get_or_create_player(conn, player1.strip(), school,
                                   warnings=report.warnings)
    p2, c2 = None, False
    if player2.strip():
        p2, c2 = _get_or_create_player(conn, player2.strip(), school,
                                       warnings=report.warnings)
    report.players_created = int(c1) + int(c2)

    # Duplicate award (same date + event + players): update instead of adding.
    existing = conn.execute(
        """SELECT id FROM placings WHERE date = ? AND category = ?
           AND player1_id = ? AND player2_id IS ?""",
        (date, category, p1, p2)).fetchone()
    if existing:
        conn.execute(
            """UPDATE placings SET school = ?, placement = ? WHERE id = ?""",
            (school.strip() or None, placement, existing["id"]))
        conn.commit()
        report.duplicates += 1
        report.rows_ingested = 1
        return report

    conn.execute(
        """INSERT INTO placings
           (date, category, school, player1_id, player2_id, placement, source_file)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (date, category, school.strip() or None, p1, p2, placement, source_file),
    )
    conn.commit()
    report.rows_ingested = 1
    return report


def ingest_auto(conn, path: Path | str) -> IngestReport:
    """Ingest a CSV, detecting its kind (matches / meets / placings) from the header."""
    path = Path(path)
    with open(path, newline="", encoding="utf-8") as f:
        header = next(csv.reader(f), [])
    kind = detect_kind(header)
    if kind == "meets":
        return ingest_meets_csv(conn, path)
    if kind == "placings":
        return ingest_placings_csv(conn, path)
    return ingest_csv(conn, path)


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2:
        print("usage: python -m app.ingest <csv-file>", file=sys.stderr)
        sys.exit(2)

    conn = get_connection()
    init_db(conn)
    rep = ingest_auto(conn, sys.argv[1])
    print(f"{rep.source_file} [{rep.kind}]: read {rep.rows_read}, "
          f"ingested {rep.rows_ingested}, created {rep.players_created} players")
    for e in rep.errors:
        print(f"  ERROR {e}", file=sys.stderr)
    for w in rep.warnings:
        print(f"  WARN {w}", file=sys.stderr)
    sys.exit(0 if rep.ok else 1)