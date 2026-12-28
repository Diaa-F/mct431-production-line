"""One local operator account. Restarting the gateway revokes all sessions."""
import asyncio
from collections import defaultdict, deque
from pathlib import Path
import secrets
import time
from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from protocols.live_mqtt import audit

CONFIG = Path(__file__).resolve().parents[1]/"config"
COOKIE = "__Host-mct431"
LIFETIME = 4 * 3600
sessions = {}
attempts = defaultdict(deque)
LOGIN = Path(__file__).with_name("login.html").read_text(encoding="utf8")


def valid(token):
    return sessions.get(token, 0) > time.monotonic()


def same_origin(request):
    return request.headers.get("origin") == "https://" + request.headers.get("host", "")


def install(app):
    @app.middleware("http")
    async def protect(request: Request, call_next):
        path = request.url.path
        if request.url.scheme != "https" or (request.method not in ("GET","HEAD") and not same_origin(request)):
            return JSONResponse({"detail":"Secure same-origin request required"}, 403)
        if path not in ("/login","/session") and not valid(request.cookies.get(COOKIE)):
            if path == "/":
                return RedirectResponse("/login",303)
            return JSONResponse({"detail":"Sign in required"},401)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
        return response

    @app.get("/login", include_in_schema=False)
    async def login():
        return HTMLResponse(LOGIN)

    @app.post("/session", include_in_schema=False)
    async def signin(request: Request):
        address = request.client.host
        now = time.monotonic()
        recent = attempts[address]
        while recent and recent[0] < now-60:
            recent.popleft()
        if len(recent)>=5:
            return JSONResponse({"detail":"Wait one minute and try again."},429)
        recent.append(now)
        try:
            raw = await request.body()
            if len(raw)>512:
                raise ValueError
            body = await request.json()
            if not isinstance(body,dict) or not isinstance(body.get("password"),str):
                raise ValueError
            password = (CONFIG/"dashboard.local.key").read_bytes().strip()
            if len(password)<24 or body.get("username")!="operator" or not secrets.compare_digest(
                    password, body["password"].encode()):
                raise ValueError
        except (ValueError,UnicodeError):
            audit("Dashboard login rejected")
            return JSONResponse({"detail":"Check the operator name and password."},401)
        recent.clear()
        sessions.pop(request.cookies.get(COOKIE),None)
        for old in list(sessions):
            if not valid(old):
                sessions.pop(old,None)
        token = secrets.token_urlsafe(32)
        sessions[token] = now+LIFETIME
        audit("Dashboard login accepted")
        response = JSONResponse({"success":True})
        response.set_cookie(COOKIE,token,secure=True,httponly=True,samesite="strict",max_age=LIFETIME)
        return response

    @app.post("/logout", include_in_schema=False)
    async def logout(request: Request):
        sessions.pop(request.cookies.get(COOKIE),None)
        response = RedirectResponse("/login",303)
        response.delete_cookie(COOKIE,secure=True,httponly=True,samesite="strict")
        return response

