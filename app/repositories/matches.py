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


def count(conn):
    return conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]


def date_bounds(conn):
    return conn.execute(
        "SELECT MIN(date) AS lo, MAX(date) AS hi FROM matches").fetchone()