"""Shared match display helpers.

Name resolution is batched by callers (players.name_map / meets.pair_index)
so pages do not issue per-match lookups.
"""

from app.constants import SEED_LABELS, TIER_LABELS


def ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def team_label(names: dict, p1, p2) -> str:
    return " / ".join(names.get(pid, "?") for pid in (p1, p2) if pid)


def context_label(match) -> str:
    """Display label for a match's context: league seed or invitational tier."""
    if match["seed"]:
        return SEED_LABELS.get(match["seed"], "")
    return TIER_LABELS.get(match["tier"] or "", "")


def match_display(names: dict, meet_index: dict, match,
                  perspective_pid: int | None = None) -> dict:
    games = [g for g in (match["g1"], match["g2"], match["g3"]) if g]
    # Scores are stored from the match winner's perspective (winner's score
    # first in each game). For a specific viewer, re-order so their score
    # leads.
    if games and perspective_pid is not None:
        t1_ids = {match["team1_p1"], match["team1_p2"]} - {None}
        t2_ids = {match["team2_p1"], match["team2_p2"]} - {None}
        if perspective_pid in t1_ids and perspective_pid not in t2_ids:
            side = 1
        elif perspective_pid in t2_ids and perspective_pid not in t1_ids:
            side = 2
        else:
            side = 0  # not on exactly one side: keep stored order
        if side:
            reordered = []
            for g in games:
                a, b = (int(x) for x in g.split("-"))
                # stored convention: a = match winner's score
                if match["winning_team"] == 1:
                    s1, s2 = a, b
                else:
                    s1, s2 = b, a
                reordered.append(f"{s1}-{s2}" if side == 1 else f"{s2}-{s1}")
            games = reordered
    t1 = team_label(names, match["team1_p1"], match["team1_p2"])
    t2 = team_label(names, match["team2_p1"], match["team2_p2"])
    winner = t1 if match["winning_team"] == 1 else t2
    loser = t2 if match["winning_team"] == 1 else t1
    # Source: invitational tier name, or the league meet this match belongs
    # to (meets link by date + school pair — there is no meet FK yet).
    if match["tier"]:
        source = TIER_LABELS.get(match["tier"], match["tier"])
    else:
        t1s, t2s = match["team1_school"], match["team2_school"]
        meet = None
        if t1s and t2s:
            pair = tuple(sorted([t1s, t2s]))
            meet = meet_index.get((match["date"], pair))
        source = (f"Meet: {meet[0]} vs {meet[1]}" if meet else "League")
    return {
        "id": match["id"],
        "date": match["date"], "category": match["category"],
        "teams": f"{t1} vs {t2}",
        "score": ", ".join(games) if games else "not reported",
        "winner": winner, "loser": loser, "source": source,
    }