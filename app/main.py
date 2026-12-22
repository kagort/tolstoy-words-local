"""Веб-приложение: uvicorn app.main:app"""

from __future__ import annotations

import logging
import os
import secrets
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.concurrency import run_in_threadpool

from app import __version__
from app.config import settings
from app.models import CURRENT_USER
from app.services import accounts, guests
from app.web import archives, custom_maps, epochs, export, guest, pages, quick_analysis, registration
from app.web.deps import is_admin

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
PUBLIC_PATHS = ("/login", "/static/", "/static-vendor/", "/healthz", "/favicon.ico")
GUEST_EXPORTS = {"/export/dashboard.html", "/export/overview.xlsx", "/export/overview.csv", "/export/overview.json",
                 "/export/profile.xlsx", "/export/profile.csv", "/export/profile.json",
                 "/export/portrait.xlsx", "/export/portrait.txt"}


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        guest_path = path == "/guest" or path.startswith("/guest/")
        quick_path = path == "/analysis/quick"
        public = path in ("/guest-preview", "/register", "/privacy", "/consent") or quick_path or path.startswith(PUBLIC_PATHS) or path == "/static-vendor/plotly.min.js"
        public = public or (request.method == "GET" and path.startswith("/help/term/"))
        user = request.session.get("user")
        account_id = request.session.get("account_id") if user else None
        if user and not is_admin(request) and not account_id:
            request.session.pop("user", None)
            user = None
        guest_id = request.session.get("guest_id") if not user else None
        request.state.workspace_guest = bool(guest_id)
        feedback = path in ("/feedback", "/feedback-clear", "/guest/feedback") or path.startswith(("/feedback/", "/export/feedback."))
        if feedback and not is_admin(request):
            return JSONResponse({"error": "Доступно администратору"}, status_code=403 if user or guest_id else 401)
        if guest_id and path.startswith("/export/") and path not in GUEST_EXPORTS:
            return JSONResponse({"error": "Гостю доступны обзор, дашборд, портрет слова и профиль сочетания"}, status_code=403)
        if not guest_path and not public and not user and not guest_id:
            if path.startswith("/api/") or path.startswith("/export/"):
                return JSONResponse({"error": "Требуется вход"}, status_code=401)
            return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
        token = CURRENT_USER.set(user)
        try:
            if guest_id and not (guest_path or public or path == "/logout"):
                lease = guests.lease(guest_id, touch=path != "/api/jobs")
                try:
                    await run_in_threadpool(lease.__enter__)
                except HTTPException as exc:
                    request.session.pop("guest_id", None)
                    if path.startswith(("/api/", "/export/")):
                        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
                    return RedirectResponse("/login", status_code=303)
                try:
                    with guests.database(guest_id):
                        response = await call_next(request)
                finally:
                    await run_in_threadpool(lease.__exit__, *sys.exc_info())
            elif account_id and not guest_path and (not public or quick_path):
                with accounts.database(account_id):
                    response = await call_next(request)
            else:
                response = await call_next(request)
            if guest_path or quick_path or path in ("/register", "/admin/registrations") or (not public and (guest_id or account_id)):
                response.headers["Cache-Control"] = "no-store"
            return response
        finally:
            CURRENT_USER.reset(token)


def create_app() -> FastAPI:
    app = FastAPI(title=settings.site_title, version=__version__, docs_url=None, redoc_url=None)
    secret = settings.secret_key
    if secret in ("", "change-me"):
        secret = secrets.token_urlsafe(32)
        log.warning("SECRET_KEY не задан: сгенерирован временный ключ (после перезапуска придётся войти заново)")
    # порядок важен: сначала добавляем Auth, затем Session — Session будет внешним слоем
    app.add_middleware(AuthMiddleware)
    app.add_middleware(SessionMiddleware, secret_key=secret, same_site="lax", https_only=os.getenv("HTTPS_ONLY") == "1",
                       max_age=14 * 24 * 3600)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.exception_handler(guests.MaterialLimit)
    async def material_limit(request: Request, exc: guests.MaterialLimit):
        if request.url.path.startswith("/guest/") or "text/html" not in request.headers.get("accept", ""):
            return JSONResponse({"detail": exc.detail, "guest_limit": exc.detail}, status_code=422)
        request.session["guest_limit"] = exc.detail
        return RedirectResponse("/analysis" if request.url.path.startswith("/analysis") else "/dictionaries", 303)

    @app.get("/static-vendor/plotly.min.js", include_in_schema=False)
    def plotly_js():
        import plotly

        path = Path(plotly.__file__).parent / "package_data" / "plotly.min.js"
        return FileResponse(path, media_type="application/javascript", headers={"Cache-Control": "public, max-age=604800"})

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"status": "ok", "version": __version__}

    app.include_router(archives.router)
    app.include_router(pages.router)
    app.include_router(custom_maps.router)
    app.include_router(epochs.router)
    app.include_router(registration.router)
    app.include_router(guest.router)
    app.include_router(quick_analysis.router)
    app.include_router(export.router)
    return app


app = create_app()
