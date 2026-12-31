"""CSV ingestion: parse, validate, normalize match rows into SQLite."""

import csv
import datetime
import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.db import get_connection, init_db

VALID_CATEGORIES = {
    "boys_singles", "girls_singles",
    "boys_doubles", "girls_doubles", "mixed_doubles",
}
SINGLES_EVENTS = {"boys_singles", "girls_singles"}
DOUBLES_EVENTS = {"boys_doubles", "girls_doubles", "mixed_doubles"}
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
    rows_read: int = 0
    rows_ingested: int = 0
    players_created: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def normalize_name(name: str) -> str:
    return " ".join(name.split()).casefold()


DUPLICATE_THRESHOLD = 0.85


def _find_similar_players(conn, name_key: str, exclude_id: int | None = None) -> list[str]:
    """Names of existing players similar to name_key (space-stripped comparison)."""
    stripped = name_key.replace(" ", "")
    similar = []
    for row in conn.execute("SELECT id, name, school, name_key FROM players"):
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


def _validate_row(row: dict[str, str], line_no: int) -> list[str]:
    errors: list[str] = []
    prefix = f"row {line_no}:"

    date = row.get("date", "").strip()
    if not DATE_RE.match(date):
        errors.append(f"{prefix} invalid date '{date}' (expected YYYY-MM-DD)")
    else:
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            errors.append(f"{prefix} invalid date '{date}'")

    category = row.get("category", "").strip()
    if category not in VALID_CATEGORIES:
        errors.append(f"{prefix} invalid category '{category}'")

    g1 = row.get("game1", "").strip()
    g2 = row.get("game2", "").strip()
    g3 = row.get("game3", "").strip()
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
        winning_team = int(row.get("winning_team", "").strip())
        if winning_team not in (1, 2):
            errors.append(f"{prefix} winning_team must be 1 or 2")
    except ValueError:
        errors.append(f"{prefix} winning_team '{row.get('winning_team', '')}' is not 1 or 2")
        winning_team = 0

    t1p1 = row.get("team1_player1", "").strip()
    t1p2 = row.get("team1_player2", "").strip()
    t2p1 = row.get("team2_player1", "").strip()
    t2p2 = row.get("team2_player2", "").strip()

    if not t1p1 or not t2p1:
        errors.append(f"{prefix} team1_player1 and team2_player1 are required")

    if category in DOUBLES_EVENTS:
        if not t1p2:
            errors.append(f"{prefix} {category} requires team1_player2")
        if not t2p2:
            errors.append(f"{prefix} {category} requires team2_player2")
    elif category in SINGLES_EVENTS:
        if t1p2:
            errors.append(f"{prefix} {category} must not have team1_player2")
        if t2p2:
            errors.append(f"{prefix} {category} must not have team2_player2")

    return errors


def _get_or_create_player(conn, name: str, school: str,
                          warnings: list[str] | None = None) -> tuple[int, bool]:
    """Return (player_id, created). School is updated to the latest seen value."""
    name_key = normalize_name(name)
    school_key = school.strip().casefold()
    row = conn.execute(
        "SELECT id FROM players WHERE name_key = ?", (name_key,)
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE players SET school = ?, school_key = ? WHERE id = ?",
            (school.strip(), school_key, row["id"]),
        )
        return row["id"], False
    if warnings is not None:
        similar = _find_similar_players(conn, name_key)
        if similar:
            warnings.append(
                f"created '{name.strip()}' — similar existing player(s): "
                f"{', '.join(similar)}; merge if same person"
            )
    cur = conn.execute(
        "INSERT INTO players (name, school, name_key, school_key) VALUES (?, ?, ?, ?)",
        (name.strip(), school.strip(), name_key, school_key),
    )
    return cur.lastrowid, True


def ingest_row(conn, row: dict[str, str], source_file: str,
               label: str = "row") -> tuple[IngestReport, bool]:
    """Validate and insert a single match row (CSV dict or form data).

    Returns (report, inserted). The report carries any validation errors.
    """
    report = IngestReport(source_file=source_file)
    report.rows_read = 1

    row_errors = _validate_row(row, 1)
    if row_errors:
        report.errors = [e.replace("row 1:", f"{label}:") for e in row_errors]
        return report, False

    category = row["category"].strip()
    t1_school = row.get("team1_school", "").strip()
    t2_school = row.get("team2_school", "").strip()

    created = []

    def slot(name: str, school: str) -> int | None:
        name = name.strip()
        if not name:
            return None
        pid, was_created = _get_or_create_player(conn, name, school,
                                                 warnings=report.warnings)
        created.append(was_created)
        return pid

    p1 = slot(row["team1_player1"], t1_school)
    p2 = slot(row["team1_player2"], t1_school)
    p3 = slot(row["team2_player1"], t2_school)
    p4 = slot(row["team2_player2"], t2_school)
    report.players_created = sum(created)

    g1 = row.get("game1", "").strip() or None
    g2 = row.get("game2", "").strip() or None
    g3 = row.get("game3", "").strip() or None
    conn.execute(
        """INSERT INTO matches
           (date, category, team1_p1, team1_p2, team2_p1, team2_p2,
            g1, g2, g3, winning_team, source_file)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            row["date"].strip(), category,
            p1, p2 or None, p3, p4 or None,
            g1, g2, g3,
            int(row["winning_team"]), source_file,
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


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2:
        print("usage: python -m app.ingest <csv-file>", file=sys.stderr)
        sys.exit(2)

    conn = get_connection()
    init_db(conn)
    rep = ingest_csv(conn, sys.argv[1])
    print(f"{rep.source_file}: read {rep.rows_read}, ingested {rep.rows_ingested}, "
          f"created {rep.players_created} players")
    for e in rep.errors:
        print(f"  ERROR {e}", file=sys.stderr)
    for w in rep.warnings:
        print(f"  WARN {w}", file=sys.stderr)
    sys.exit(0 if rep.ok else 1)