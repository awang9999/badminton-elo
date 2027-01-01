"""Canonical key normalization shared by ingest, editing, and merging.

Player identity is (name_key, school_key); these functions are the single
source of truth for deriving both.
"""


def normalize_name(name: str) -> str:
    """Identity key for a player name: whitespace-collapsed, case-folded."""
    return " ".join(name.split()).casefold()


def school_key(school: str) -> str:
    """Identity key for a school name."""
    return (school or "").strip().casefold()