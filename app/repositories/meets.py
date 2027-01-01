"""meets aggregate queries."""


def get(conn, meet_id):
    return conn.execute("SELECT * FROM meets WHERE id = ?",
                        (meet_id,)).fetchone()


def find_meet_for_pair(conn, date, school_a, school_b):
    """The meet for this date + school pair (casefold, either order), or None."""
    pair = tuple(sorted([school_a.casefold(), school_b.casefold()]))
    for m in conn.execute(
            "SELECT id, school_a, school_b FROM meets WHERE date = ?",
            (date,)):
        if tuple(sorted([m["school_a"].casefold(),
                         m["school_b"].casefold()])) == pair:
            return m
    return None


def link_matches(conn, meet_id, date, school_a, school_b):
    """Attach unlinked matches with this date + school pair to the meet."""
    pair = {school_a.casefold(), school_b.casefold()}
    n = 0
    for m in conn.execute(
            "SELECT id, team1_school, team2_school FROM matches "
            "WHERE meet_id IS NULL AND date = ?", (date,)):
        schools = {(m["team1_school"] or "").casefold(),
                   (m["team2_school"] or "").casefold()}
        if schools == pair:
            conn.execute("UPDATE matches SET meet_id = ? WHERE id = ?",
                         (meet_id, m["id"]))
            n += 1
    conn.commit()
    return n


def list_with_lineups(conn):
    """Meets newest-first with per-meet recorded-lineup counts."""
    return conn.execute(
        """SELECT m.*, COUNT(x.id) AS lineups_recorded
           FROM meets m
           LEFT JOIN matches x
             ON x.date = m.date
            AND ((LOWER(x.team1_school) = LOWER(m.school_a)
                  AND LOWER(x.team2_school) = LOWER(m.school_b))
              OR (LOWER(x.team1_school) = LOWER(m.school_b)
                  AND LOWER(x.team2_school) = LOWER(m.school_a)))
           GROUP BY m.id
           ORDER BY m.date DESC, m.id DESC"""
    ).fetchall()


def pair_index(conn):
    """(date, sorted school pair as stored) -> (school_a, school_b).

    Labels a match's source meet without per-match queries. Exact-match
    semantics, matching the original per-match lookup SQL.
    """
    out = {}
    for r in conn.execute("SELECT date, school_a, school_b FROM meets"):
        key = (r["date"], tuple(sorted([r["school_a"], r["school_b"]])))
        out[key] = (r["school_a"], r["school_b"])
    return out


def insert(conn, cleaned, source_file="manual form"):
    cur = conn.execute(
        """INSERT INTO meets
           (date, venue, school_a, school_b, score_a, score_b, winner, note,
            source_file)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (cleaned["date"], cleaned["venue"], cleaned["school_a"],
         cleaned["school_b"], cleaned["score_a"], cleaned["score_b"],
         cleaned["winner"], cleaned["note"], source_file),
    )
    conn.commit()
    return cur.lastrowid


def update(conn, meet_id, cleaned):
    conn.execute(
        """UPDATE meets SET date = ?, venue = ?, school_a = ?, school_b = ?,
           score_a = ?, score_b = ?, winner = ?, note = ? WHERE id = ?""",
        (cleaned["date"], cleaned["venue"], cleaned["school_a"],
         cleaned["school_b"], cleaned["score_a"], cleaned["score_b"],
         cleaned["winner"], cleaned["note"], meet_id),
    )
    conn.commit()