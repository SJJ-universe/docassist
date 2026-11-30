"""API for 사이드패널 자동 채우기, 칸 대응표, 입력 기록, 시험용 가상 신청 화면.

Endpoints
  GET  /api/autofill/cases                 cases the side panel can choose from
  GET  /api/autofill/cases/{id}            documents + extracted values (best value per key)
  GET  /api/autofill/fieldmaps             field map tables per screen version
  POST /api/autofill/match                 scanned page fields -> fill plan with confidence and notes
  POST /api/autofill/log                   input log rows written after a fill (+ audit)
  GET  /api/autofill/log?case_id=          input log
  GET  /api/autofill/files/{doc_id}        stored copy of a document for a file input (attach)
  POST /api/autofill/pair-code             review UI (cookie session) gets a 6-digit code, 5 minutes
  POST /pair                               side panel exchanges the code for the session token
                                           (token-exempt, rate limited, single use)
  GET  /mock/apply, /mock/*                the FICTIONAL application form (no token)

CORS: only `chrome-extension://<id>` origins, only for /api/autofill/* and /pair (see `install`).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from . import autofill, store
from .config import APP_ROOT, get_settings

router = APIRouter()

MOCK_DIR = APP_ROOT / "docassist" / "web" / "mock"
EXTENSION_ORIGIN = re.compile(r"^chrome-extension://[a-p]{32}$")
CORS_PATHS = ("/api/autofill/", "/pair")


# ---- request bodies ------------------------------------------------------------

class Option(BaseModel):
    value: str = Field("", max_length=300)
    text: str = Field("", max_length=300)


class ScannedField(BaseModel):
    selector: str = Field(..., max_length=300)
    label: str = Field("", max_length=300)
    name: str = Field("", max_length=200)
    id: str = Field("", max_length=200)
    type: str = Field("text", max_length=40)
    tag: str = Field("input", max_length=40)
    placeholder: str = Field("", max_length=200)
    autocomplete: str = Field("", max_length=80)
    options: list[Option] = Field(default_factory=list, max_length=300)


class PageScan(BaseModel):
    url: str = Field("", max_length=2000)
    title: str = Field("", max_length=300)
    signature: str = Field("", max_length=120)
    fields: list[ScannedField] = Field(default_factory=list, max_length=400)


class MatchRequest(BaseModel):
    case_id: str = Field(..., max_length=64)
    page: PageScan


class LogEntry(BaseModel):
    selector: str = Field("", max_length=300)
    field_key: str | None = Field(None, max_length=64)
    label: str = Field("", max_length=300)
    value: str = Field("", max_length=2000)
    confidence: float | None = None
    action: str = Field("", max_length=20)
    status: str = Field("", max_length=20)
    note: str = Field("", max_length=300)
    evidence: dict[str, Any] | None = None


class LogRequest(BaseModel):
    case_id: str = Field(..., max_length=64)
    page_url: str = Field("", max_length=2000)
    fieldmap: str | None = Field(None, max_length=64)
    entries: list[LogEntry] = Field(default_factory=list, max_length=400)


class PairRequest(BaseModel):
    code: str = Field("", max_length=12)


# ---- engine API (token required, see app.guard) -----------------------------------

def _need_case(case_id: str) -> dict[str, Any]:
    c = store.get_case(case_id)
    if not c:
        raise HTTPException(404, "검토 건을 찾지 못했습니다. 도우미에서 검토 건을 다시 고르세요.")
    return c


@router.get("/api/autofill/cases")
def cases():
    out = []
    for c in store.list_cases():
        n = store.row("SELECT COUNT(DISTINCT key) AS n FROM fields WHERE case_id=?", (c["id"],))["n"]
        out.append({"id": c["id"], "case_no": c.get("case_no"), "title": c.get("title"),
                    "doc_count": c.get("doc_count", 0), "value_count": n, "status": c.get("status")})
    return out


@router.get("/api/autofill/cases/{case_id}")
def case_detail(case_id: str):
    _need_case(case_id)
    return autofill.case_view(case_id)


@router.get("/api/autofill/fieldmaps")
def fieldmaps():
    return [
        {"id": m["id"], "title": m.get("title"), "enabled": bool(m.get("enabled", True)),
         "screen_version": m.get("screen_version"), "signature": m.get("signature") or {},
         "field_count": len(m.get("fields") or []), "never_touch": m.get("never_touch") or [],
         "fields": m.get("fields") or [], "file": m.get("file")}
        for m in autofill.load_fieldmaps(include_disabled=True)
    ]


@router.post("/api/autofill/match")
def match(req: MatchRequest):
    _need_case(req.case_id)
    return autofill.match(req.case_id, req.page.model_dump())


@router.post("/api/autofill/log")
def write_log(req: LogRequest):
    _need_case(req.case_id)
    entries = [e.model_dump() for e in req.entries]
    return autofill.write_log(req.case_id, req.page_url, entries, req.fieldmap, actor="reviewer")


@router.get("/api/autofill/log")
def read_log(case_id: str | None = None, limit: int = 500):
    return autofill.list_log(case_id, max(1, min(limit, 2000)))


@router.get("/api/autofill/files/{doc_id}")
def doc_file(doc_id: str):
    d = store.get_document(doc_id)
    if not d or not d.get("stored_path") or not Path(d["stored_path"]).is_file():
        raise HTTPException(404, "첨부할 파일을 찾지 못했습니다. 검토 화면에서 자료를 다시 넣으세요.")
    return FileResponse(d["stored_path"], filename=d["filename"])


# ---- pairing -------------------------------------------------------------------------

def _pairing(request: Request) -> autofill.Pairing:
    st = request.app.state
    if not hasattr(st, "da_pairing"):
        st.da_pairing = autofill.Pairing()
    return st.da_pairing


@router.post("/api/autofill/pair-code")
def pair_code(request: Request):
    out = _pairing(request).issue()
    store.audit("autofill.pair_code", None, "", actor="reviewer", ttl=out["ttl"])
    return out


@router.post("/pair")
async def pair(request: Request):
    origin = request.headers.get("origin")
    if origin and not EXTENSION_ORIGIN.match(origin):
        return JSONResponse({"error": "로컬 AI 도우미(Edge 확장)에서만 연결할 수 있습니다."}, status_code=403)
    if "application/json" not in (request.headers.get("content-type") or ""):
        return JSONResponse({"error": "연결 요청 형식이 맞지 않습니다. 도우미를 새로 고친 뒤 다시 연결하세요."},
                            status_code=415)
    try:
        body = PairRequest.model_validate(await request.json())
    except Exception:  # noqa: BLE001 - any malformed body is the same user-facing problem
        return JSONResponse({"error": "연결 번호 6자리를 넣으세요."}, status_code=400)
    code = re.sub(r"\D", "", body.code)
    result = _pairing(request).exchange(code)
    if result == "ok":
        s = get_settings()
        store.audit("autofill.paired", None, "", actor="extension")
        return {"token": s.token, "engine": f"http://{s.host}:{s.port}"}
    store.audit("autofill.pair_refused", None, "", actor="extension", reason=result)
    if result == "limited":
        return JSONResponse({"error": "연결 시도가 너무 많습니다. 1분 뒤 다시 시도하세요."}, status_code=429)
    if result == "withdrawn":
        return JSONResponse({"error": "번호가 여러 번 틀려 그 번호를 없앴습니다. 검토 화면에서 새 번호를 받으세요."},
                            status_code=401)
    return JSONResponse({"error": "번호가 맞지 않거나 시간이 지났습니다. 검토 화면 «자세히 → 확장 연결»에서 새 번호를 받으세요."},
                        status_code=401)


# ---- fictional mock application form ------------------------------------------------

@router.get("/mock/apply")
def mock_apply():
    return FileResponse(MOCK_DIR / "apply.html", media_type="text/html; charset=utf-8")


@router.get("/mock/{path:path}")
def mock_static(path: str):
    target = (MOCK_DIR / path).resolve()
    if MOCK_DIR.resolve() not in target.parents or not target.is_file():
        raise HTTPException(404, "시험 화면 파일을 찾지 못했습니다.")
    return FileResponse(target)


# ---- CORS for the extension only ---------------------------------------------------------

def install(app) -> None:
    """Answer CORS for chrome-extension:// origins on /api/autofill/* and /pair.

    Added after the token guard in app.create_app, so it runs first (outermost) and
    preflight requests (no token) are answered here. Other origins get no CORS headers.
    """

    @app.middleware("http")
    async def extension_cors(request: Request, call_next):
        path = request.url.path
        origin = request.headers.get("origin") or ""
        allowed = path.startswith(CORS_PATHS) and bool(EXTENSION_ORIGIN.match(origin))
        if request.method == "OPTIONS" and request.headers.get("access-control-request-method") and allowed:
            return Response(status_code=204, headers={
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, X-DA-Token",
                "Access-Control-Max-Age": "600",
                "Vary": "Origin",
            })
        response = await call_next(request)
        if allowed:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
        return response
