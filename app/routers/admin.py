"""Hidden raw-data browser and export routes.

Not linked from the site navigation; the site-wide login (app.auth) still
applies. Reachable at /admin/data for direct maintenance and export use.
"""

import csv
import io
import json

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from app.db import get_connection
from app.render import render

router = APIRouter()

TABLES = ["players", "matches", "meets", "placings", "ratings",
          "rating_history"]
PAGE_SIZE = 100


def _columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


@router.get("/admin/data", response_class=HTMLResponse)
def admin_index(request: Request):
    conn = get_connection()
    try:
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in TABLES}
    finally:
        conn.close()
    return render(request, "admin_data.html", tables=counts)


@router.get("/admin/export")
def admin_export(request: Request, table: str = "", format: str = "csv"):
    if format not in ("csv", "json", "sql"):
        return Response("Unknown format", status_code=400)
    if format != "sql" and table not in TABLES:
        return Response("Unknown table", status_code=404)
    conn = get_connection()
    try:
        if format == "sql":
            dump = "\n".join(conn.iterdump())
            return Response(dump, media_type="text/plain; charset=utf-8",
                            headers={"Content-Disposition":
                                     'attachment; filename="elo.sql"'})
        columns = _columns(conn, table)
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {table}")]
    finally:
        conn.close()
    if format == "json":
        body = json.dumps(rows, indent=1)
        media = "application/json"
    else:
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
        body = buf.getvalue()
        media = "text/csv"
    return Response(body, media_type=media,
                    headers={"Content-Disposition":
                             f'attachment; filename="{table}.{format}"'})


@router.get("/admin/data/{table}", response_class=HTMLResponse)
def admin_table_view(request: Request, table: str, offset: int = 0):
    if table not in TABLES:
        return render(request, "error.html", message="Unknown table", code=404)
    offset = max(0, offset)
    conn = get_connection()
    try:
        total = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        columns = _columns(conn, table)
        rows = conn.execute(
            f"SELECT * FROM {table} LIMIT ? OFFSET ?",
            (PAGE_SIZE, offset)).fetchall()
    finally:
        conn.close()
    return render(request, "admin_table.html", table=table, columns=columns,
                  rows=rows, total=total, offset=offset, page_size=PAGE_SIZE)