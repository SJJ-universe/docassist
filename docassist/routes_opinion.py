"""API for 판정 모델 상태, 검토 의견 초안·편집·확정·출력, 보완자료 재검토. Owner: stream S2a.

  GET  /api/model/status                      model server state (+ message for the UI)
  POST /api/model/start | /api/model/stop     start/stop the llama-server this program manages
  GET  /api/cases/{id}/opinion[?version=n]    {opinion | null, versions[]}
  POST /api/cases/{id}/opinion/draft          new auto draft from the current judgments
  PUT  /api/cases/{id}/opinion                {items:[{head, body, kind}], base_version, actor} -> new version
                                              (409 «busy» while another operation changes the case)
  POST /api/cases/{id}/opinion/confirm        {version, seen, actor} -> confirm, audit, export HWPX+PDF; `version`
                                              is the opinion version the screen shows (required: 400 «no_version»;
                                              another version is refused), `seen` the fingerprint of the judgments
                                              it showed (409 «changed» when they changed since, or when missing)
  POST /api/cases/{id}/opinion/ack            {version, seen, actor} -> «문구 확인함»: reviewer text re-read after
                                              the input changed (new version); `version` and `seen` as for confirm
  POST /api/cases/{id}/opinion/export         {version} -> export HWPX+PDF
  GET  /api/cases/{id}/opinion/files/{name}   download an exported file
  POST /api/cases/{id}/supplement             multipart `files` -> before/after diff + redraft
  GET  /api/cases/{id}/supplements            earlier supplement reviews
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from . import classify, compare, model_server, opinion, review_log, store

router = APIRouter(prefix="/api")


def _fail(e: opinion.OpinionError) -> JSONResponse:
    return JSONResponse({"error": str(e), "code": e.code}, status_code=e.status)


def _seen(body: dict[str, Any] | None) -> str:
    """The fingerprint of the judgments the screen showed (judge.seen_key, from GET /api/cases/{id} or the opinion
    view). Missing (an old page or another client) never matches: the screen is asked to reload."""
    v = (body or {}).get("seen")
    return v if isinstance(v, str) else ""


def _need_case(case_id: str) -> dict[str, Any]:
    c = store.get_case(case_id)
    if not c:
        raise HTTPException(404, "건을 찾지 못했습니다. 목록을 새로 고치세요.")
    return c


def _actor(body: dict[str, Any] | None) -> str:
    default = review_log.actor()  # the evaluation reviewer name when set (담당자 비교평가), else "reviewer"
    a = str((body or {}).get("actor") or default).strip()
    return a[:40] or default


def _version(body: dict[str, Any] | None, key: str = "version") -> int | None:
    v = (body or {}).get(key)
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        raise HTTPException(400, "의견 판 번호를 읽지 못했습니다. 화면을 새로 고친 뒤 다시 시도하세요.") from None


# ---- model server ----------------------------------------------------------

@router.get("/model/status")
def model_status():
    return model_server.manager.status()


@router.post("/model/start")
def model_start():
    st = model_server.manager.start()
    store.audit("model.start", None, "llama-server", state=st["state"])
    return st


@router.post("/model/stop")
def model_stop():
    model_server.manager.stop()
    store.audit("model.stop", None, "llama-server")
    return model_server.manager.status()


# ---- opinion -----------------------------------------------------------------

@router.get("/cases/{case_id}/opinion")
def get_opinion(case_id: str, version: int | None = None):
    _need_case(case_id)
    return {"opinion": opinion.view(case_id, version), "versions": opinion.history(case_id)}


@router.post("/cases/{case_id}/opinion/draft")
def draft_opinion(case_id: str, body: dict[str, Any] | None = Body(default=None)):
    """A screen asks for a draft: refused (409 «busy») while another operation changes the case."""
    _need_case(case_id)
    try:
        op = opinion.draft(case_id, actor=_actor(body) if body else "system", from_screen=True)
    except opinion.OpinionError as e:
        return _fail(e)
    return {"opinion": op, "versions": opinion.history(case_id)}


@router.put("/cases/{case_id}/opinion")
def edit_opinion(case_id: str, body: dict[str, Any] = Body(...)):
    _need_case(case_id)
    try:
        op = opinion.edit(case_id, body.get("items") or [], _version(body, "base_version"), actor=_actor(body))
    except opinion.OpinionError as e:
        return _fail(e)
    return {"opinion": op, "versions": opinion.history(case_id)}


@router.post("/cases/{case_id}/opinion/confirm")
def confirm_opinion(case_id: str, body: dict[str, Any] | None = Body(default=None)):
    """The screen names the version it shows and the fingerprint of the judgments it shows (both required): a
    newer version, or judgments changed since, are refused, so an old screen never confirms what it did not
    show."""
    _need_case(case_id)
    try:
        res = opinion.confirm(case_id, _version(body), actor=_actor(body), seen=_seen(body), need_version=True)
    except opinion.OpinionError as e:
        return _fail(e)
    return {**res, "versions": opinion.history(case_id)}


@router.post("/cases/{case_id}/opinion/ack")
def acknowledge_opinion(case_id: str, body: dict[str, Any] | None = Body(default=None)):
    _need_case(case_id)
    try:
        op = opinion.acknowledge(case_id, _version(body), actor=_actor(body), seen=_seen(body), need_version=True)
    except opinion.OpinionError as e:
        return _fail(e)
    return {"opinion": op, "versions": opinion.history(case_id)}


@router.post("/cases/{case_id}/opinion/export")
def export_opinion(case_id: str, body: dict[str, Any] | None = Body(default=None)):
    _need_case(case_id)
    version = _version(body)
    try:
        ex = opinion.export(case_id, version, actor=_actor(body))
    except opinion.OpinionError as e:
        return _fail(e)
    return {"export": ex, "opinion": opinion.view(case_id, version), "versions": opinion.history(case_id)}


@router.get("/cases/{case_id}/opinion/files/{name}")
def opinion_file(case_id: str, name: str):
    _need_case(case_id)
    p = opinion.export_path(case_id, name)
    if p is None:
        raise HTTPException(404, "저장된 파일을 찾지 못했습니다. «출력 HWPX·PDF»를 다시 누르세요.")
    media = "application/pdf" if p.suffix.lower() == ".pdf" else "application/octet-stream"
    return FileResponse(p, filename=p.name, media_type=media)


# ---- supplement ----------------------------------------------------------------

OTHER_CASE_MSG = ("넣은 자료의 건 번호({other})가 이 건({own})과 다릅니다. 다른 건의 서류로 보여 반영하지 않았습니다. "
                  "이 건의 보완자료가 맞으면 파일이나 폴더 이름의 건 번호를 고친 뒤 다시 넣으세요.")


def _other_case_numbers(case_id: str, paths: list[Path]) -> list[str]:
    """Case numbers the upload carries (folder, file or archive names, as at intake) when none of them is this
    case's number: papers of another case. Empty when the case has no number, the upload names none, or one of
    its numbers is this case's (a bundle may carry the number of the case next to other digits)."""
    own = (store.get_case(case_id) or {}).get("case_no") or ""
    if not own:
        return []
    with tempfile.TemporaryDirectory(prefix="da_supp_peek_") as tmp:
        try:
            files = classify.unpack(paths, Path(tmp))
        except Exception:  # noqa: BLE001 - the real unpack reports what it cannot read
            return []
        found = {classify._case_no_of(f) for f in files}   # noqa: SLF001
    found.discard(None)
    return [] if not found or own in found else sorted(found)


@router.post("/cases/{case_id}/supplement")
def supplement(case_id: str, files: list[UploadFile] = File(...)):
    # plain `def`: FastAPI runs it in a worker thread, so parsing and model calls do not block the server
    _need_case(case_id)
    if not files:
        raise HTTPException(400, "보완자료 파일을 끌어다 놓거나 선택하세요.")
    with tempfile.TemporaryDirectory(prefix="da_supp_upload_") as tmp:
        paths: list[Path] = []
        for i, f in enumerate(files):
            name = Path(f.filename or "").name
            if name in ("", ".", ".."):
                name = f"supplement_{i + 1}.bin"
            p = Path(tmp) / name
            n = 1
            while p.exists():  # two uploads with the same name keep both
                n += 1
                p = Path(tmp) / f"{Path(name).stem}_{n}{Path(name).suffix}"
            p.write_bytes(f.file.read())
            paths.append(p)
        source = paths[0].name if len(paths) == 1 else f"{paths[0].name} 외 {len(paths) - 1}개"
        other = _other_case_numbers(case_id, paths)
        if other:
            own = (store.get_case(case_id) or {}).get("case_no") or ""
            return JSONResponse({"error": OTHER_CASE_MSG.format(other=", ".join(other), own=own), "code": "other_case"},
                                status_code=409)
        try:
            res = compare.run_supplement(case_id, paths, source, actor=review_log.actor())
        except opinion.OpinionError as e:
            return _fail(e)
    return res


@router.get("/cases/{case_id}/supplements")
def supplements(case_id: str):
    _need_case(case_id)
    return compare.list_reviews(case_id)
