"""Core API: health, cases, ingest, documents, judgments, audit. Owner: foundation."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter, Body, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from . import __version__, judge, kordoc_bridge, model_server, pipeline, store
from .config import get_settings
from .models import DOC_TYPE_LABELS, DOC_TYPE_TAGS, DocType

router = APIRouter(prefix="/api")


def _doc_view(d: dict) -> dict:
    dt = DocType(d["doc_type"] or "other")
    return {
        "id": d["id"], "filename": d["filename"], "rel_path": d["rel_path"], "file_type": d["file_type"],
        "doc_type": dt.value, "doc_type_label": DOC_TYPE_LABELS[dt], "doc_type_tag": DOC_TYPE_TAGS[dt],
        "doc_type_conf": d["doc_type_conf"], "doc_type_method": d["doc_type_method"],
        "page_count": d["page_count"], "parse_ok": bool(d["parse_ok"]), "parse_error": d["parse_error"],
        "version": d["version"], "supersedes": d["supersedes"], "sha256": d["sha256"],
        # several submitted documents found in this one file (merged PDF): [{page, doc_type, label, title}]
        "parts": json.loads(d.get("parts_json") or "[]"),
    }


@router.get("/health")
def health():
    s = get_settings()
    return {"ok": True, "version": __version__, "host": f"{s.host}:{s.port}", "offline": True,
            "kordoc": kordoc_bridge.available()}


@router.get("/cases")
def list_cases():
    out = []
    for c in store.list_cases():
        js = store.latest_judgments(c["id"])
        out.append({**c, "summary": judge.summarize(js), "missing_count": len(c["meta"].get("missing_docs", [])),
                    # judged with another table than the one in force and not confirmed: the list says «다시 판정»
                    "rejudge": bool(js) and c.get("status") != "confirmed"
                               and not judge.judged_with(c["id"])["current"]})
    return out


@router.post("/ingest")
def ingest(files: list[UploadFile] = File(...), dedupe: bool = False):
    # `?dedupe=1` (what the screen sends): a bundle whose files are exactly the papers of a case already on the
    # list opens that case instead of making a second one (pipeline.ingest).
    # plain `def`: parsing and judging take seconds, so this runs in a worker thread and the
    # server keeps answering other requests (e.g. the side panel) meanwhile. In background mode
    # (model_queue) it returns after the rules; `pending` model items are judged afterwards.
    if not files:
        raise HTTPException(400, "파일을 끌어다 놓거나 선택하세요.")
    with tempfile.TemporaryDirectory(prefix="da_upload_") as tmp:
        paths = []
        for f in files:
            name = Path(f.filename or "upload.bin").name
            p = Path(tmp) / name
            with open(p, "wb") as out:
                shutil.copyfileobj(f.file, out)
            paths.append(p)
        source = paths[0].name if len(paths) == 1 else f"{paths[0].name} 외 {len(paths) - 1}개"
        notes: dict = {}
        case_ids = pipeline.ingest(paths, source, notes, dedupe=dedupe)
    unread = [str(n) for n in notes.get("unread", [])]
    if not case_ids and unread:
        raise HTTPException(422, UNREAD_UPLOAD_MSG.format(names=_names(unread)))
    if not case_ids:
        raise HTTPException(
            422,
            "넣은 파일에서 읽을 수 있는 서류를 찾지 못했습니다. 압축 파일이 손상되지 않았는지 확인하고, "
            "원본 파일을 다시 받아 넣으세요.",
        )
    pending = sum(judge.summarize(store.latest_judgments(cid))["unfinished"] for cid in case_ids)
    # `existing`: cases already on the list that these same papers belong to (no second case was made);
    # `unread`: files of which nothing could be read (no case was made of them); `model`: whether a judgment model
    # will fill the items left open (false: they are held for the person, nothing follows)
    return {"case_ids": case_ids, "pending": pending, "existing": notes.get("existing", []), "unread": unread,
            "model": _model_on()}


def _model_on() -> bool:
    """Whether a judgment model is connected or coming up. Never raises: a courtesy for the screen's wording."""
    try:
        return model_server.manager.status().get("state") in ("ready", "starting")
    except Exception:  # noqa: BLE001
        return False


UNREAD_UPLOAD_MSG = ("넣은 파일을 읽지 못했습니다({names}). HWP·HWPX·PDF 서류인지, 파일이 깨지지 않았는지 확인한 뒤 "
                     "원본 파일을 다시 받아 넣으세요.")


def _names(names: list[str]) -> str:
    return names[0] + (f" 외 {len(names) - 1}개" if len(names) > 1 else "")


@router.delete("/cases/{case_id}")
def delete_case(case_id: str):
    """«목록에서 지우기»: the case leaves the list with its stored papers and judgments. Opinion files already
    exported stay in the exports folder. Refused while a supplement or a re-judgment of the case runs."""
    if not store.get_case(case_id):
        raise HTTPException(404, "건을 찾지 못했습니다. 목록을 새로 고치세요.")
    try:
        with store.case_operation(case_id, "delete", wait=False):
            pipeline.delete_case(case_id)
    except store.CaseBusy:
        return JSONResponse({"error": "이 건의 보완자료 반영이나 다시 판정이 진행 중입니다. 끝난 뒤 다시 누르세요.",
                             "code": "busy"}, status_code=409)
    return {"ok": True, "deleted": case_id}


def _criteria_view(case_id: str | None = None) -> dict | None:
    try:
        t = judge.load_criteria()
    except judge.CriteriaError:
        return None
    view = {"id": t.get("id"), "title": t.get("title") or "", "example": bool(t.get("example")), "current": True}
    if case_id:  # the mark of a case follows the table it was judged with (judge.judged_with)
        view.update(judge.judged_with(case_id))
    return view


@router.get("/cases/{case_id}")
def get_case(case_id: str):
    c = store.get_case(case_id)
    if not c:
        raise HTTPException(404, "건을 찾지 못했습니다. 목록을 새로 고치세요.")
    with store._lock:  # noqa: SLF001 - the rows and their fingerprint come from one snapshot
        js = store.latest_judgments(case_id)
        seen = judge.seen_key(case_id, js)
    return {
        "case": c,
        "documents": [_doc_view(d) for d in store.list_documents(case_id, include_superseded=True)],
        "missing_docs": c["meta"].get("missing_docs", []),
        "fields": store.list_fields(case_id),
        "judgments": js,
        "summary": judge.summarize(js),
        # criteria scope of the latest run (judge.case_scope); its message is the case banner. None for a case
        # judged before scopes were recorded.
        "scope": c["meta"].get("scope"),
        # the table in force now; `example`: the built-in fictional example, marked «예시 기준(가상)» on the screens
        "criteria": _criteria_view(case_id),
        # whether the latest run still matches the documents, program version and criteria table
        # (judge.freshness); the screen offers «다시 판정» when it does not
        "freshness": judge.freshness(case_id),
        # fingerprint of the run, input revision and decisions this payload shows; the opinion pane sends it with
        # «확정» and «문구 확인함» so the server refuses a screen drawn before a change (judge.seen_key)
        "seen": seen,
        # documents whose re-read after an upgrade failed and that no reviewer has resolved (judge)
        "unverified": [{"id": d["id"], "filename": d["filename"]} for d in judge.unverified_documents(case_id)],
        # documents the engine could not read at all that no reviewer has checked in the original (judge)
        "unreadable": [{"id": d["id"], "filename": d["filename"]} for d in judge.unreadable_documents(case_id)],
    }


@router.post("/cases/{case_id}/documents/verify")
def verify_documents(case_id: str, body: dict | None = Body(default=None)):
    """«원문 대조 확인함» / «원본 확인함» for the documents the screen showed: `{doc_ids, rev}` are the gate blocker's
    documents and the input revision of the opinion view. A missing or empty list acknowledges nothing (400
    «no_docs»), a missing revision is 400 «no_rev»; a revision that moved, an id that is not currently unverified or
    unreadable (409 «changed») and a running supplement or re-judgment (409 «busy») are refused
    (judge.verify_documents); a replay of documents already acknowledged is a 200 that changes nothing («verified»
    empty). The confirm gate stops naming the documents verified. Audited with ids only."""
    if not store.get_case(case_id):
        raise HTTPException(404, "건을 찾지 못했습니다. 목록을 새로 고치세요.")
    ids = (body or {}).get("doc_ids")
    rev = (body or {}).get("rev")
    if ids is not None and not (isinstance(ids, list) and all(isinstance(x, str) for x in ids)):
        return JSONResponse({"error": judge.VERIFY_NO_DOCS_MSG, "code": "no_docs"}, status_code=400)
    if rev is not None and (isinstance(rev, bool) or not isinstance(rev, int)):
        return JSONResponse({"error": judge.VERIFY_NO_REV_MSG, "code": "no_rev"}, status_code=400)
    try:
        done = judge.verify_documents(case_id, ids, rev)
    except judge.VerifyRefused as e:
        return JSONResponse({"error": str(e), "code": e.code}, status_code=e.status)
    return {"verified": done, "unverified": [d["id"] for d in judge.unverified_documents(case_id)],
            "unreadable": [d["id"] for d in judge.unreadable_documents(case_id)]}


@router.post("/cases/{case_id}/refresh")
def refresh(case_id: str):
    """«다시 판정»: missing documents, extraction, index and judgments again (documents read before an earlier revision are
    read again first). Follows background mode: model items may still be pending when this returns."""
    if not store.get_case(case_id):
        raise HTTPException(404, "건을 찾지 못했습니다. 목록을 새로 고치세요.")
    store.audit("case.rejudge", case_id, case_id, actor="reviewer")
    return pipeline.refresh_case(case_id)


@router.get("/docs/{doc_id}/pages")
def doc_pages(doc_id: str):
    d = store.get_document(doc_id)
    if not d:
        raise HTTPException(404, "문서를 찾지 못했습니다.")
    pages: dict[int, list] = {}
    for b in store.list_blocks(doc_id):
        # a block read by OCR, or a mostly typed block holding text read by OCR: its `ocr_spans` (character ranges
        # of `text`) say which part, so the viewer can underline it (the item's evidence button already says
        # «스캔» for such text)
        spans = b.get("ocr_spans") or []
        pages.setdefault(b["page"], []).append(
            {"id": b["id"], "seq": b["seq"], "kind": b["kind"], "text": b["text"], "table": b["table"],
             "bbox": b["bbox"], "ocr": b.get("styled") in (0, False) or bool(spans), "ocr_spans": spans}
        )
    return {"document": _doc_view(d), "pages": [{"page": p, "blocks": bl} for p, bl in sorted(pages.items())]}


@router.get("/docs/{doc_id}/file")
def doc_file(doc_id: str):
    d = store.get_document(doc_id)
    if not d or not Path(d["stored_path"]).exists():
        raise HTTPException(404, "원본 파일을 찾지 못했습니다.")
    return FileResponse(d["stored_path"], filename=d["filename"])


@router.get("/audit")
def audit(case_id: str | None = None, limit: int = 200):
    return store.list_audit(case_id, limit)


@router.get("/criteria")
def criteria():
    return judge.load_criteria()
