"""FastAPI app: local web server on 127.0.0.1 only, token-protected.

Access rules (security, see docs/ARCHITECTURE.md):
  - Bound to 127.0.0.1; the Host header must be 127.0.0.1/localhost (DNS-rebinding guard).
  - Every /api call needs the session token: cookie `da_token` (set by opening
    /?t=<token>, which the launcher does) or header `X-DA-Token` (browser extension).
  - Static files and the fictional mock form (/mock/*) need no token.
  - /pair (side-panel pairing: 6-digit code -> token) needs no token; it is rate limited
    and single use (routes_autofill).
"""

from __future__ import annotations

import hmac
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, hooks, netguard, store
from .config import get_settings

OPEN_PATHS = ("/static/", "/mock/", "/favicon.ico", "/pair")


def _token_ok(request: Request) -> bool:
    expected = get_settings().token
    given = request.headers.get("x-da-token") or request.cookies.get("da_token") or ""
    return bool(given) and hmac.compare_digest(given, expected)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    hooks.run_startup()
    yield
    hooks.run_shutdown()


def create_app() -> FastAPI:
    netguard.install()  # in-process network guard: loopback only, before anything else runs
    s = get_settings()
    # Import every route module first: modules register their tables (store.register_schema)
    # and hooks at import time, and init_db must see all of them.
    from . import (routes_app, routes_autofill, routes_core, routes_eval, routes_net, routes_opinion, routes_packs,
                   routes_review)

    store.init_db()
    app = FastAPI(title="DocAssist", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=_lifespan)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        # codes only: an exception message can quote document text
        store.audit("error", None, request.url.path, actor="system", kind=type(exc).__name__)
        from .judge import CriteriaError

        if isinstance(exc, CriteriaError):  # its message already says what to do next
            return JSONResponse({"error": str(exc)}, status_code=500)
        return JSONResponse(
            {"error": "처리 중 문제가 생겼습니다. 같은 파일로 한 번 더 시도하고, 계속되면 «자세히»의 기록을 담당자에게 전달하세요."},
            status_code=500,
        )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = (request.headers.get("host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost", "testserver"):
            return JSONResponse({"error": "이 프로그램은 이 PC(127.0.0.1)에서만 열 수 있습니다."}, status_code=403)
        path = request.url.path
        if path.startswith("/api/") and not _token_ok(request):
            return JSONResponse(
                {"error": "접속이 만료되었습니다. 프로그램 창을 닫고 바탕화면의 실행 파일을 다시 여세요."},
                status_code=401,
            )
        return await call_next(request)

    @app.get("/")
    def index(request: Request, t: str | None = None):
        if t:
            if not hmac.compare_digest(t, s.token):
                return JSONResponse({"error": "주소가 올바르지 않습니다. 실행 파일을 다시 여세요."}, status_code=401)
            resp = RedirectResponse("/", status_code=303)
            resp.set_cookie("da_token", s.token, httponly=True, samesite="strict")
            return resp
        if not _token_ok(request):
            return Response(
                "<!doctype html><meta charset=utf-8><title>서류 검토 보조</title>"
                "<body style='font-family:sans-serif;padding:40px'>"
                "<h2>접속 정보가 없습니다</h2><p>바탕화면의 서류 검토 보조 실행 파일을 다시 여세요. 자동으로 이 화면이 열립니다.</p>",
                media_type="text/html",
                status_code=401,
            )
        return FileResponse(s.web_dir / "index.html")

    app.mount("/static", StaticFiles(directory=s.web_dir), name="static")

    app.include_router(routes_core.router)
    app.include_router(routes_review.router)
    app.include_router(routes_opinion.router)
    app.include_router(routes_autofill.router)
    app.include_router(routes_eval.router)
    app.include_router(routes_app.router)
    app.include_router(routes_net.router)
    app.include_router(routes_packs.router)  # criteria packs
    routes_autofill.install(app)  # CORS for chrome-extension:// on /api/autofill/* and /pair (outermost)
    return app
