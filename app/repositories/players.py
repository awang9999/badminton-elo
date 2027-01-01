"""players aggregate queries."""


def get(conn, player_id):
    return conn.execute("SELECT * FROM players WHERE id = ?",
                        (player_id,)).fetchone()


def all_brief(conn):
    return conn.execute(
        "SELECT id, name, school, grad_year FROM players").fetchall()


def names_with_schools(conn):
    return conn.execute(
        "SELECT name, school FROM players ORDER BY name").fetchall()


def distinct_schools(conn):
    return sorted(r["school"]
                  for r in conn.execute("SELECT DISTINCT school FROM players"))


def name_map(conn):
    return {r["id"]: r["name"]
            for r in conn.execute("SELECT id, name FROM players")}


def update(conn, player_id, name, school, name_key, school_key, grad_year):
    conn.execute(
        """UPDATE players SET name = ?, school = ?, name_key = ?,
           school_key = ?, grad_year = ? WHERE id = ?""",
        (name, school, name_key, school_key, grad_year, player_id),
    )
    conn.commit()