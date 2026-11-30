"""Criteria-pack API: the user loads the standards, looks over the check items drawn from them and applies
them. Token and loopback as every /api/* route (app.py). Refusals answer `{error, code}` with a Korean next step.

  GET    /api/packs                          {active, builtin, packs}
  POST   /api/packs                          multipart `files` (+ form `title`) -> {pack, problems}: a draft,
                                             not applied
  GET    /api/packs/template                 the spreadsheet template (xlsx)
  GET    /api/packs/{id}                     {pack, items, problems, checks}; `builtin`: the read-only table
                                             used without a pack
  PUT    /api/packs/{id}/items/{item_id}     change an item -> the item
  POST   /api/packs/{id}/items               a new item -> the item
  DELETE /api/packs/{id}/items/{item_id}
  POST   /api/packs/{id}/review-all          every item in use marked reviewed
  POST   /api/packs/{id}/apply               the judge uses it (`builtin` goes back) -> {active,
                                             outdated_cases, unreviewed}
  DELETE /api/packs/{id}                     not the active one
  GET    /api/packs/{id}/export              table.yaml download
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, File, Form, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response

from . import criteria_pack as packs

router = APIRouter(prefix="/api/packs")

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TEMPLATE_NAME = "기준묶음_서식.xlsx"
NOT_FOUND_MSG = "기준 묶음을 찾지 못했습니다. «검토 기준» 화면을 새로 고친 뒤 다시 고르세요."
ITEM_NOT_FOUND_MSG = "확인 항목을 찾지 못했습니다. «검토 기준» 화면을 새로 고친 뒤 다시 고르세요."


def _answer(e: packs.PackError) -> JSONResponse:
    return JSONResponse({"error": str(e), "code": e.code}, status_code=e.status)


def _pid(pid: str, builtin: bool = True) -> str:
    if (builtin and pid == packs.BUILTIN) or packs.PACK_ID.match(pid or ""):
        return pid
    raise packs.PackError(NOT_FOUND_MSG, 404, "not_found")


def _item_id(item_id: str) -> str:
    if packs.ITEM_ID.match(item_id or ""):
        return item_id
    raise packs.PackError(ITEM_NOT_FOUND_MSG, 404, "not_found")


def _body(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise packs.PackError("바꿀 값을 읽지 못했습니다. 화면을 새로 고친 뒤 다시 저장하세요.", 400, "invalid")
    return body


@router.get("")
def list_packs():
    return packs.list_packs()


@router.post("")
def create_pack(files: list[UploadFile] | None = File(default=None), title: str = Form(default="")):
    # plain `def`: reading the standards takes seconds; FastAPI runs it in a worker thread
    try:
        if not files:
            raise packs.PackError("기준 문서를 끌어다 놓거나 고르세요.", 400, "empty")
        if len(files) > packs.MAX_FILES:
            raise packs.PackError(f"기준 문서가 너무 많습니다. 한 번에 {packs.MAX_FILES}개까지 넣으세요.", 400, "invalid")
        with tempfile.TemporaryDirectory(prefix="da_packup_") as tmp:
            paths: list[Path] = []
            for i, f in enumerate(files):
                # a name the file system cannot hold («..», a device name, reserved characters) is written under a
                # safe one, as the pack's own copy is (criteria_pack._safe_name)
                name = packs._safe_name(f.filename or "기준문서", set())  # noqa: SLF001
                d = Path(tmp) / f"{i:02d}"
                d.mkdir()
                p = d / name
                try:
                    with open(p, "wb") as out:
                        shutil.copyfileobj(f.file, out)
                except OSError as e:
                    raise packs.PackError("파일을 받지 못했습니다. 파일 이름을 짧은 한글·영문으로 바꾼 뒤 다시 넣으세요.", 400,
                                          "invalid") from e
                paths.append(p)
            return packs.build_draft(paths, title)
    except packs.PackError as e:
        return _answer(e)


@router.get("/template")
def template():
    return Response(packs.template_xlsx(), media_type=XLSX,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(TEMPLATE_NAME)}"})


@router.get("/{pid}")
def get_pack(pid: str):
    try:
        return packs.detail(_pid(pid))
    except packs.PackError as e:
        return _answer(e)


@router.put("/{pid}/items/{item_id}")
def update_item(pid: str, item_id: str, body: Any = Body(default=None)):
    try:
        return packs.update_item(_pid(pid), _item_id(item_id), _body(body))
    except packs.PackError as e:
        return _answer(e)


@router.post("/{pid}/items")
def add_item(pid: str, body: Any = Body(default=None)):
    try:
        return packs.add_item(_pid(pid), _body(body))
    except packs.PackError as e:
        return _answer(e)


@router.delete("/{pid}/items/{item_id}")
def delete_item(pid: str, item_id: str):
    try:
        return packs.delete_item(_pid(pid), _item_id(item_id))
    except packs.PackError as e:
        return _answer(e)


@router.post("/{pid}/review-all")
def review_all(pid: str):
    try:
        return packs.review_all(_pid(pid))
    except packs.PackError as e:
        return _answer(e)


@router.post("/{pid}/apply")
def apply(pid: str):
    try:
        return packs.apply(_pid(pid))
    except packs.PackError as e:
        return _answer(e)


@router.delete("/{pid}")
def delete_pack(pid: str):
    try:
        return packs.delete_pack(_pid(pid))
    except packs.PackError as e:
        return _answer(e)


@router.get("/{pid}/export")
def export(pid: str):
    try:
        path, name = packs.export_path(_pid(pid))
    except packs.PackError as e:
        return _answer(e)
    return FileResponse(path, filename=name, media_type="application/x-yaml")
