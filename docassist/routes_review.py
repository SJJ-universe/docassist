"""API for 근거 검색, 판정 수정, 서류 종류 수정, 폴더 감시. Owner: stream S1.

  GET  /api/search?case_id=&q=&k=          evidence blocks (page-accurate, block ids)
  GET  /api/index/stats?case_id=           index size and active channels
  POST /api/judgments/{id}/override        {verdict, note} reviewer override (audit); verdict null clears;
                                           409 while the item waits for the background judge, when the row is
                                           not in the latest run, when the case is outdated, or while another
                                           operation (supplement, re-judgment, type change) changes the case
  POST /api/docs/{id}/doctype              {doc_type} manual document type (audit, synchronous case refresh)
  GET  /api/watch                          inbox path, watcher state, recent ledger
  POST /api/watch                          {action: "open" | "scan"} open the inbox in Explorer / scan now
  GET  /api/review/vocab                   Korean labels for field keys, document types, verdicts, the OCR mark
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import index, judge, pipeline, review_log, store, watcher
from .models import DOC_TYPE_LABELS, DOC_TYPE_TAGS, FIELD_KEYS, OCR_MARK, VERDICT_LABELS, DocType, Verdict

router = APIRouter(prefix="/api")

_NO_CASE = "건을 찾지 못했습니다. 목록을 새로 고치세요."


class OverrideIn(BaseModel):
    verdict: str | None = None
    note: str = ""


class DocTypeIn(BaseModel):
    doc_type: str


class WatchIn(BaseModel):
    action: str = "open"


@router.get("/search")
def search(case_id: str, q: str = "", k: int = 8):
    if not store.get_case(case_id):
        raise HTTPException(404, _NO_CASE)
    q = (q or "").strip()
    if not q:
        raise HTTPException(400, "찾을 낱말을 입력하세요. 예: 참가 인원, 보장 기간")
    k = max(1, min(int(k), 30))
    results = index.search(case_id, q, k)
    return {"query": q, "channels": index.channels(), "results": [e.to_dict() for e in results]}


@router.get("/index/stats")
def index_stats(case_id: str):
    if not store.get_case(case_id):
        raise HTTPException(404, _NO_CASE)
    return index.stats(case_id)


def _judgment_row(jid: int) -> dict[str, Any]:
    j = store.row("SELECT * FROM judgments WHERE id=?", (jid,))
    if not j:
        raise HTTPException(404, "판정 결과를 찾지 못했습니다. 화면을 새로 고치세요.")
    return j


OVERRIDE_BUSY_MSG = "다른 창에서 보완자료 반영이나 다시 판정이 진행 중입니다. 끝난 뒤 화면을 새로 고치고 다시 고치세요."
OVERRIDE_OLD_ROW_MSG = "화면을 연 뒤 다시 판정되었습니다. 화면을 새로 고친 뒤 다시 고치세요."
OVERRIDE_OUTDATED_MSG = "판정한 뒤 서류나 기준표가 바뀌었습니다. «다시 판정»을 누른 뒤 판정을 고치세요."


@router.post("/judgments/{jid}/override")
def override(jid: int, body: OverrideIn):
    """A reviewer decision is written only on the latest row of a current run, never while another operation
    changes the case (refused at once, not queued): a decision written there would be lost or carried onto a
    reading the reviewer did not see."""
    case_id = _judgment_row(jid)["case_id"]
    try:
        with store.case_operation(case_id, "override", wait=False):
            with store._lock:  # noqa: SLF001 - the background judge must not fill the row between check and write
                return _override(jid, body)
    except store.CaseBusy:
        raise HTTPException(409, OVERRIDE_BUSY_MSG) from None


def _override(jid: int, body: OverrideIn) -> dict[str, Any]:
    j = _judgment_row(jid)
    payload = json.loads(j["payload_json"])
    if payload.get("pending"):  # no machine verdict to correct yet; the reviewer can read meanwhile
        raise HTTPException(409, "판정 모델이 아직 판정하는 중입니다. 판정이 끝난 뒤 수정하세요.")
    if j["run_id"] != store.latest_run_id(j["case_id"]):  # a re-run replaced the row the screen showed
        raise HTTPException(409, OVERRIDE_OLD_ROW_MSG)
    if not judge.freshness(j["case_id"])["ok"]:  # the documents, the version or the table changed after the run
        raise HTTPException(409, OVERRIDE_OUTDATED_MSG)
    verdict = (body.verdict or "").strip() or None
    note = (body.note or "").strip()
    valid = {v.value for v in Verdict}
    if verdict is not None and verdict not in valid:
        raise HTTPException(400, "판정 값이 올바르지 않습니다. 충족·불일치·보완 필요·판단 유보 중에서 고르세요.")
    previous = json.loads(j["override_json"]) if j["override_json"] else None
    who = review_log.actor()  # the evaluation reviewer name when set (담당자 비교평가), else "reviewer"
    # the audit keeps ids and the verdict transition only; the note itself stays with the judgment row
    if verdict is None:
        store.set_judgment_override(jid, None)
        store.audit("judgment.override_cleared", j["case_id"], payload["item_id"], actor=who, judgment_id=jid,
                    previous=(previous or {}).get("verdict"), machine_verdict=payload["verdict"])
        ov = None
    else:
        if len(note) < 2:
            raise HTTPException(400, "수정 사유를 한 줄 적어 주세요. 이력에 함께 남습니다.")
        ov = {"verdict": verdict, "verdict_label": VERDICT_LABELS[Verdict(verdict)], "note": note[:500],
              "actor": who, "ts": store.now(), "machine_verdict": payload["verdict"]}
        store.set_judgment_override(jid, ov)
        store.audit("judgment.override", j["case_id"], payload["item_id"], actor=who, judgment_id=jid, verdict=verdict,
                    machine_verdict=payload["verdict"], previous=(previous or {}).get("verdict"), has_note=True,
                    guard=payload.get("guard"))
    js = store.latest_judgments(j["case_id"])
    return {"ok": True, "judgment": {**payload, "id": jid, "override": ov}, "summary": judge.summarize(js)}


def _kept_overrides(case_id: str, before: list[dict[str, Any]]) -> int:
    """How many reviewer overrides survived a re-run (judge.run_case carries them over)."""
    had = {j["item_id"] for j in before if j.get("override")}
    return sum(1 for j in store.latest_judgments(case_id) if j.get("override") and j["item_id"] in had)


@router.post("/docs/{doc_id}/doctype")
def set_doctype(doc_id: str, body: DocTypeIn):
    from .routes_core import _doc_view

    d = store.get_document(doc_id)
    if not d:
        raise HTTPException(404, "문서를 찾지 못했습니다. 화면을 새로 고치세요.")
    try:
        dt = DocType(body.doc_type)
    except ValueError:
        raise HTTPException(400, "서류 종류가 올바르지 않습니다. 목록에서 고르세요.") from None
    with store.case_operation(d["case_id"], "doctype"):  # one mutation of the case at a time
        store.bump_input_rev(d["case_id"])  # before the document changes: the old run no longer confirms an opinion
        before = store.latest_judgments(d["case_id"])
        store.update_document(doc_id, doc_type=dt.value, doc_type_conf=1.0, doc_type_method="manual")
        store.audit("doc.doctype", d["case_id"], doc_id, previous=d["doc_type"], doc_type=dt.value,
                    filename=d["filename"])
        result = pipeline.refresh_case(d["case_id"], background=False)  # kept overrides are counted right after
        kept = _kept_overrides(d["case_id"], before)
    return {"document": _doc_view(store.get_document(doc_id)), "refresh": result, "overrides_kept": kept}


@router.get("/watch")
def watch_status():
    return watcher.status()


@router.post("/watch")
def watch_action(body: WatchIn):
    st = watcher.status()
    if body.action == "open":
        try:
            watcher.open_folder()
        except Exception:  # noqa: BLE001 - tell the user where the folder is instead
            raise HTTPException(500, f"폴더를 열지 못했습니다. 탐색기에서 {st['inbox']} 를 직접 여세요.") from None
        return {"ok": True, "inbox": st["inbox"]}
    if body.action == "scan":
        return {"ok": True, "inbox": st["inbox"], **watcher.scan_inbox()}
    raise HTTPException(400, "알 수 없는 요청입니다. 화면을 새로 고치세요.")


@router.get("/review/vocab")
def vocab():
    return {
        # `unit`: what the screens print after a number (명, 원, 개; "" for none)
        "field_keys": {k: {"label": v[0], "kind": v[1], "unit": v[2]}
                       for k, v in FIELD_KEYS.items()},
        # the order papers are listed in (the order of the required papers, then the optional ones)
        "doc_order": [d.value for d in DocType],
        "doc_types": [{"code": d.value, "label": DOC_TYPE_LABELS[d], "tag": DOC_TYPE_TAGS[d]} for d in DocType],
        "verdicts": [{"code": v.value, "label": VERDICT_LABELS[v]} for v in Verdict],
        "ocr_mark": OCR_MARK,
    }
