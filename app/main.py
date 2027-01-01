"""FastAPI application factory and entrypoint.

Routes live in app.routers (one module per domain); business logic lives in
app.services; SQL lives in app.repositories; shared constants in
app.constants. `app` remains a module-level instance so `uvicorn app.main:app`
and the test suite keep working unchanged.
"""

import logging
from pathlib import Path

from fastapi import FastAPI

from app.auth import AuthMiddleware
from app.db import get_connection, init_db
from app.ingest import ingest_csv
from app.ratings import recompute_all
from app.routers import (admin, api, auth, ingest, leaderboard, matches,
                         meets, players, views)


def create_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = FastAPI(title="Badminton Elo Rankings")
    app.add_middleware(AuthMiddleware)
    app.include_router(leaderboard.router)
    app.include_router(players.router)
    app.include_router(matches.router)
    app.include_router(meets.router)
    app.include_router(ingest.router)
    app.include_router(views.router)
    app.include_router(admin.router)
    app.include_router(api.router)
    app.include_router(auth.router)

    @app.on_event("startup")
    def startup() -> None:
        conn = get_connection()
        init_db(conn)
        n = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
        if n == 0:
            sample = Path(__file__).parent.parent / "data" / "sample.csv"
            if sample.exists():
                ingest_csv(conn, sample)
        recompute_all(conn)
        conn.close()

    return app


app = create_app()