"""matches aggregate queries."""


def for_player(conn, player_id):
    return conn.execute(
        """SELECT * FROM matches
           WHERE team1_p1 = ? OR team1_p2 = ? OR team2_p1 = ? OR team2_p2 = ?
           ORDER BY date DESC, id DESC""",
        (player_id,) * 4,
    ).fetchall()


def by_date(conn, date):
    return conn.execute(
        "SELECT * FROM matches WHERE date = ? ORDER BY id",
        (date,)).fetchall()


def tiers_on_date(conn, date):
    return {r["tier"] for r in conn.execute(
        "SELECT DISTINCT tier FROM matches WHERE date = ?", (date,))
        if r["tier"]}


def list_filtered(conn, date=None, category=None, limit=200):
    sql = "SELECT * FROM matches"
    where, params = [], []
    if date:
        where.append("date = ?")
        params.append(date)
    if category:
        where.append("category = ?")
        params.append(category)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY date DESC, id DESC LIMIT ?"
    params.append(limit)
    return conn.execute(sql, params).fetchall()


def get(conn, match_id):
    return conn.execute("SELECT * FROM matches WHERE id = ?",
                        (match_id,)).fetchone()


def update(conn, match_id, date, category, g1, g2, g3, winning_team, seed, tier):
    conn.execute(
        """UPDATE matches SET date = ?, category = ?, g1 = ?, g2 = ?, g3 = ?,
           winning_team = ?, seed = ?, tier = ? WHERE id = ?""",
        (date, category, g1, g2, g3, winning_team, seed, tier, match_id),
    )
    conn.commit()


def set_meet_id(conn, match_id, meet_id):
    conn.execute("UPDATE matches SET meet_id = ? WHERE id = ?",
                 (meet_id, match_id))
    conn.commit()


def delete(conn, match_id):
    # rating_history.match_id references matches — clear the match's history
    # rows first (recompute_all rebuilds the rest).
    conn.execute("DELETE FROM rating_history WHERE match_id = ?", (match_id,))
    conn.execute("DELETE FROM matches WHERE id = ?", (match_id,))
    conn.commit()


def count(conn):
    return conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]


def date_bounds(conn):
    return conn.execute(
        "SELECT MIN(date) AS lo, MAX(date) AS hi FROM matches").fetchone()