"""Auth routes: login / logout (middleware lives in app.auth)."""

import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import (COOKIE, MAX_AGE, auth_enabled, check_credentials,
                      clear_failures, client_ip, current_user, is_locked,
                      make_session_cookie, note_failure, safe_next)
from app.render import render

log = logging.getLogger(__name__)

router = APIRouter()


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = ""):
    if not auth_enabled():
        return RedirectResponse("/", status_code=303)
    if current_user(request):
        return RedirectResponse(safe_next(next), status_code=303)
    return render(request, "login.html", next=next, error="")


@router.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request):
    if not auth_enabled():
        return RedirectResponse("/", status_code=303)
    form = await request.form()
    username = (form.get("username") or "").strip()
    password = form.get("password") or ""
    next_url = safe_next(form.get("next"))
    ip = client_ip(request)
    if is_locked(ip):
        log.warning("login locked out for %s", ip)
        return render(request, "login.html", next=next_url,
                      error="Too many failed attempts. Wait a few minutes "
                            "and try again.")
    if check_credentials(username, password):
        clear_failures(ip)
        response = RedirectResponse(next_url, status_code=303)
        response.set_cookie(COOKIE, make_session_cookie(username),
                            max_age=MAX_AGE, httponly=True, samesite="lax",
                            secure=request.url.scheme == "https")
        return response
    note_failure(ip)
    log.warning("login failed for %r from %s", username, ip)
    return render(request, "login.html", next=next_url,
                  error="Incorrect username or password.")


@router.get("/logout")
def logout(request: Request):
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE)
    return response