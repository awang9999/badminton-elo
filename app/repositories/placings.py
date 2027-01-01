"""placings aggregate queries."""


def for_player(conn, player_id):
    return conn.execute(
        """SELECT pl.*, p1.name AS player1_name, p2.name AS player2_name
           FROM placings pl
           LEFT JOIN players p1 ON p1.id = pl.player1_id
           LEFT JOIN players p2 ON p2.id = pl.player2_id
           WHERE pl.player1_id = ? OR pl.player2_id = ?
           ORDER BY pl.date DESC, pl.placement""",
        (player_id, player_id),
    ).fetchall()