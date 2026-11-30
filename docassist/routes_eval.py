"""API for 담당자 비교평가 (reviewer comparison sessions). Owner: stream S3. Lives behind «자세히».

  GET  /api/eval/reviewer               {reviewer}  ("" = evaluation mode off)
  POST /api/eval/reviewer               {name}      set or clear the evaluation reviewer name
  POST /api/cases/{id}/review/beat      {active_seconds}  active review time while the case view is open
  GET  /api/eval/export                 comparison record (JSON download, Korean file name); 409 while a
                                        case still has model items 판정 중
"""

from __future__ import annotations

import time
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import review_log, store

router = APIRouter(prefix="/api")


class ReviewerIn(BaseModel):
    name: str = ""


class BeatIn(BaseModel):
    active_seconds: float = 0.0


@router.get("/eval/reviewer")
def get_reviewer():
    return {"reviewer": review_log.reviewer()}


@router.post("/eval/reviewer")
def set_reviewer(body: ReviewerIn):
    return {"reviewer": review_log.set_reviewer(body.name)}


@router.post("/cases/{case_id}/review/beat")
def review_beat(case_id: str, body: BeatIn):
    if not store.get_case(case_id):
        raise HTTPException(404, "건을 찾지 못했습니다. 목록을 새로 고치세요.")
    return review_log.beat(case_id, body.active_seconds)


def export_filename(reviewer: str, ts: float | None = None) -> str:
    day = time.strftime("%Y%m%d", time.localtime(ts or time.time()))
    who = review_log.clean_name(reviewer).replace(" ", "_") or "이름없음"
    return f"비교평가기록_{who}_{day}.json"


@router.get("/eval/export")
def export():
    try:
        data = review_log.export()
    except review_log.ExportPending as e:  # placeholders are not verdicts: wait for the background judge
        return JSONResponse({"error": str(e)}, status_code=409)
    name = export_filename(data["reviewer"], data["exported_at"])
    disp = f"attachment; filename=\"review_log.json\"; filename*=UTF-8''{quote(name)}"
    return JSONResponse(data, headers={"Content-Disposition": disp})
