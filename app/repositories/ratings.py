"""Read facade for rating queries.

The rating engine in app.ratings owns the SQL for now; this module is the
single read facade routes/services go through (Phase 2 may move the queries
here outright).
"""

from app.ratings import get_ratings_by_player, get_wl_records  # noqa: F401