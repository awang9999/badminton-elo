"""Elo rating engine: recomputes all ratings from the matches table."""

import logging
import math
import time

from app.db import get_connection

log = logging.getLogger(__name__)

START_RATING = 1500.0
K_FACTOR = 32.0
# Lineup weighting mirrors the league's 3/2/1 meet scoring: a first-seed game
# moves ratings by the full K, second-seed by 2/3, third-seed by 1/3. Games
# with no recorded lineup and no tier count at full weight.
SEED_WEIGHTS = {1: 1.0, 2: 2.0 / 3.0, 3: 1.0 / 3.0}
# Invitationals sit above standard league matches and require significant
# filtering to enter: wins there count for more, losses cost less. Each
# level above league shifts the weights one more step (win +0.1, loss
# -0.1); league and unseeded matches stay at the (1.0, 1.0) baseline.
#   PALs (level 1):   win x1.1, loss x0.9
#   CCS  (level 2):   win x1.2, loss x0.8
#   NorCal (level 3): win x1.3, loss x0.7
TIER_WEIGHTS = {
    "pals": (1.1, 0.9),
    "ccs": (1.2, 0.8),
    "norcal": (1.3, 0.7),
}
# Point-differential (dominance) weighting: how decisively a match was won
# scales both sides' movement. Calibrated to the season's margin distribution
# (median total-point margin ~= 15): a typical match moves ~= its base
# weight, every 40 points of margin swings the factor by 1.0, clamped so no
# match moves more than 1.5x or less than 0.6x base. Matches without
# reported scores (walkovers, retirements, result-only rows) get 1.0.
DIFF_CENTER = 15.0
DIFF_SCALE = 40.0
DIFF_MIN = 0.6
DIFF_MAX = 1.5


def seed_weight(seed) -> float:
    """Rating-update weight for a match's lineup seed; unknown = full weight."""
    if seed is None:
        return 1.0
    return SEED_WEIGHTS.get(int(seed), 1.0)


def match_weights(match) -> tuple[float, float]:
    """(winner, loser) K multipliers for one match.

    Seeded league matches scale both sides by the lineup seed (the 3/2/1
    rule); invitational tiers shift wins up and losses down by level
    (TIER_WEIGHTS). Matches with neither seed nor tier stay symmetric at
    full weight.
    """
    tier_weights = TIER_WEIGHTS.get(match["tier"] or "")
    if tier_weights:
        return tier_weights
    w = seed_weight(match["seed"])
    return w, w


def dominance_factor(games: list[str]) -> float:
    """Margin multiplier from game scores; 1.0 when no scores are reported.

    Game strings are stored from the match winner's perspective (winner's
    score first), so the margin is the winner's total points minus the
    loser's total. Bounded to [DIFF_MIN, DIFF_MAX].
    """
    if not games:
        return 1.0
    try:
        wp = sum(int(g.split("-")[0]) for g in games)
        lp = sum(int(g.split("-")[1]) for g in games)
    except (ValueError, IndexError):
        return 1.0
    f = 1.0 + ((wp - lp) - DIFF_CENTER) / DIFF_SCALE
    return max(DIFF_MIN, min(DIFF_MAX, f))


def _side_delta(w_win: float, w_loss: float, score: float, expected: float,
                factor: float = 1.0) -> float:
    """One side's rating update: win weight if it won, loss weight if it lost."""
    w = w_win if score == 1.0 else w_loss
    return w * K_FACTOR * factor * (score - expected)
# Boys play BS/BD/MX and girls play GS/GD/MX (boys cannot play GS/GD, girls
# cannot play BS/BD), so each player is eligible for only three events.
# Per-gender weights sum to the full 1.0 across those three: singles carry
# the most (40%), doubles and mixed doubles 30% each.
COMPOSITE_WEIGHTS_BOYS = {
    "boys_singles": 0.4,
    "boys_doubles": 0.3,
    "mixed_doubles": 0.3,
}
COMPOSITE_WEIGHTS_GIRLS = {
    "girls_singles": 0.4,
    "girls_doubles": 0.3,
    "mixed_doubles": 0.3,
}
# Fallback set (MX-only players, or data with both boys' and girls' events).
COMPOSITE_WEIGHTS_ALL = {**COMPOSITE_WEIGHTS_BOYS, **COMPOSITE_WEIGHTS_GIRLS}


def expected_score(rating: float, opp_rating: float) -> float:
    return 1.0 / (1.0 + 10 ** ((opp_rating - rating) / 400.0))


def _parse_score(game: str) -> tuple[int, int]:
    a, b = game.split("-")
    return int(a), int(b)


def match_points(match) -> tuple[tuple[int, int], tuple[int, int]]:
    """Total points for team1 and team2 across all games."""
    t1 = t2 = 0
    for game in (match["g1"], match["g2"], match["g3"]):
        if game:
            a, b = _parse_score(game)
            t1 += a
            t2 += b
    return (t1, t2)


def recompute_all(conn) -> dict:
    """Recompute ratings, history, and composite from all matches. Returns summary."""
    t0 = time.monotonic()
    conn.execute("DELETE FROM ratings")
    conn.execute("DELETE FROM rating_history")

    # Current rating per (player_id, category), lazily initialized to START_RATING.
    current: dict[tuple[int, str], float] = {}
    history_rows: list[tuple] = []
    played: dict[int, set[str]] = {}
    skipped_degenerate = 0

    matches = conn.execute("SELECT * FROM matches ORDER BY date, id").fetchall()

    for match in matches:
        category = match["category"]
        team1 = [match["team1_p1"], match["team1_p2"]]
        team2 = [match["team2_p1"], match["team2_p2"]]
        team1 = [p for p in team1 if p is not None]
        team2 = [p for p in team2 if p is not None]

        # Skip degenerate matches (e.g. left over from a player merge where the
        # same person ended up on both teams or twice in one team).
        all_ids = team1 + team2
        if len(set(all_ids)) != len(all_ids) or (set(team1) & set(team2)):
            skipped_degenerate += 1
            continue

        for pid in team1 + team2:
            key = (pid, category)
            if key not in current:
                current[key] = START_RATING
            played.setdefault(pid, set()).add(category)

        # Winner and loser deltas: league matches use the same weight on both
        # sides; invitational tiers amplify wins and dampen losses. The
        # point-differential factor scales both sides together.
        w_win, w_loss = match_weights(match)
        score1 = 1.0 if match["winning_team"] == 1 else 0.0
        diff_f = dominance_factor(
            [g for g in (match["g1"], match["g2"], match["g3"]) if g])

        # Doubles/mixed: opponents are represented by their average rating.
        if len(team1) == 1 and len(team2) == 1:
            r1 = current[(team1[0], category)]
            r2 = current[(team2[0], category)]
            e1 = expected_score(r1, r2)
            delta1 = _side_delta(w_win, w_loss, score1, e1, diff_f)
            delta2 = _side_delta(w_win, w_loss, 1.0 - score1, 1.0 - e1, diff_f)
            updates = [(team1[0], delta1), (team2[0], delta2)]
        else:
            avg2 = sum(current[(p, category)] for p in team2) / len(team2)
            avg1 = sum(current[(p, category)] for p in team1) / len(team1)
            e1 = expected_score(avg1, avg2)
            delta1 = _side_delta(w_win, w_loss, score1, e1, diff_f)
            delta2 = _side_delta(w_win, w_loss, 1.0 - score1, 1.0 - e1, diff_f)
            updates = [(p, delta1) for p in team1] + [(p, delta2) for p in team2]

        for pid, d in updates:
            current[(pid, category)] += d
            history_rows.append((pid, category, match["id"], match["date"],
                                 current[(pid, category)]))

    conn.executemany(
        "INSERT INTO rating_history (player_id, category, match_id, date, rating) "
        "VALUES (?, ?, ?, ?, ?)",
        history_rows,
    )
    conn.executemany(
        "INSERT INTO ratings (player_id, category, rating) VALUES (?, ?, ?)",
        [(pid, cat, rating) for (pid, cat), rating in current.items()],
    )
    conn.commit()
    log.info("recompute: %d matches, %d rated pools, %d degenerate skipped "
             "(%.2fs)", len(matches), len(current), skipped_degenerate,
             time.monotonic() - t0)
    return {"matches": len(matches), "rated_pools": len(current),
            "skipped_degenerate": skipped_degenerate}


def composite_rating(ratings: dict[str, float]) -> float | None:
    """Weighted average over eligible events present, weights renormalized.

    Eligibility is gender-based: boys play BS/BD/MX, girls play GS/GD/MX.
    It is inferred from the gendered events (BS/BD vs GS/GD) a player has
    ratings in; mixed doubles is always eligible. Data containing both
    boys' and girls' events falls back to blending everything present.
    """
    if not ratings:
        return None
    has_boys = bool(ratings.keys() & {"boys_singles", "boys_doubles"})
    has_girls = bool(ratings.keys() & {"girls_singles", "girls_doubles"})
    if has_boys and not has_girls:
        weights = COMPOSITE_WEIGHTS_BOYS
    elif has_girls and not has_boys:
        weights = COMPOSITE_WEIGHTS_GIRLS
    else:
        weights = COMPOSITE_WEIGHTS_ALL
    present = {c: r for c, r in ratings.items() if c in weights}
    total_w = sum(weights[c] for c in present)
    if total_w == 0:
        return None
    return sum(r * weights[c] for c, r in present.items()) / total_w


def get_ratings_by_player(conn) -> dict[int, dict[str, float]]:
    out: dict[int, dict[str, float]] = {}
    for row in conn.execute("SELECT player_id, category, rating FROM ratings"):
        out.setdefault(row["player_id"], {})[row["category"]] = row["rating"]
    return out


def get_wl_records(conn) -> dict[int, dict[str, tuple[int, int]]]:
    """Wins-losses per player per category, computed from match rows."""
    wl: dict[int, dict[str, tuple[int, int]]] = {}

    def bump(pid: int, category: str, win: bool) -> None:
        rec = wl.setdefault(pid, {}).setdefault(category, [0, 0])
        rec[0 if win else 1] += 1

    for match in conn.execute("SELECT * FROM matches"):
        cat = match["category"]
        win1 = match["winning_team"] == 1
        for pid in (match["team1_p1"], match["team1_p2"]):
            if pid is not None:
                bump(pid, cat, win1)
        for pid in (match["team2_p1"], match["team2_p2"]):
            if pid is not None:
                bump(pid, cat, not win1)
    return {pid: {cat: tuple(rec) for cat, rec in cats.items()} for pid, cats in wl.items()}