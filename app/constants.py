"""Shared constants: event taxonomy, labels, league membership, date helpers."""

import datetime

CATEGORIES = ["boys_singles", "girls_singles", "boys_doubles",
              "girls_doubles", "mixed_doubles"]

EVENT_LABELS = {
    "boys_singles": "BS",
    "girls_singles": "GS",
    "boys_doubles": "BD",
    "girls_doubles": "GD",
    "mixed_doubles": "MX",
}

TIER_LABELS = {"pals": "PALs", "ccs": "CCS", "norcal": "NorCal"}

SEED_LABELS = {1: "1st", 2: "2nd", 3: "3rd"}

# League lineups recorded per event.
LEAGUE_LINEUPS_PER_EVENT = 3

# School -> league membership. Schools not listed here belong to no league
# (e.g. invitational-only teams) and only appear under "All leagues".
LEAGUES = {
    "PAL Bay League": {
        "Carlmont", "Aragon", "Westmoor", "Menlo-Atherton", "San Mateo",
        "Mills", "Burlingame", "South San Francisco",
    },
}
_LEAGUE_MEMBERS_CF = {
    name: frozenset(m.casefold() for m in members) for name, members in LEAGUES.items()
}


def league_of(school: str) -> str | None:
    """League name for a school, or None if it is not in any league."""
    key = (school or "").casefold()
    for league, members in _LEAGUE_MEMBERS_CF.items():
        if key in members:
            return league
    return None


def active_cutoff_year(today: datetime.date | None = None) -> int:
    """Grad-year cutoff for the "active players" filter.

    A player counts as active when their grad year is unknown (NULL) or at
    least this cutoff. Jan-Jun the graduating class of the current calendar
    year is still in school; from Jul onward it is the next class.
    """
    today = today or datetime.date.today()
    return today.year if today.month <= 6 else today.year + 1