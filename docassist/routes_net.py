"""API for the offline guard (외부 접속 차단 기록). Owner: stream S3-net.

  GET  /api/netguard          guard state: installed, blocked_total, recent blocked attempts, child programs
  POST /api/netguard/probe    run the deliberate external attempts inside this process (self-check);
                              each one must be refused by the guard before any packet is sent
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from . import netguard, store

router = APIRouter(prefix="/api")


def _chip(st: dict[str, Any]) -> dict[str, Any]:
    n = st["blocked_total"]
    text = "오프라인 · 외부 전송 0건"
    if n:
        text += f" · 외부 접속 시도 {n}건 차단"
    return {"text": text, "ok": st["installed"]}


@router.get("/netguard")
def netguard_status():
    st = netguard.status()
    return {**st, "chip": _chip(st)}


@router.post("/netguard/probe")
def netguard_probe():
    # plain `def`: the node attempt takes a second or two, so this runs in a worker thread
    if not netguard.installed():
        return JSONResponse({"error": "외부 접속 차단 장치가 켜져 있지 않습니다. 프로그램을 닫고 다시 실행하세요."},
                            status_code=409)
    results = netguard.probe_all()
    ok = all(r.get("ok") for r in results)
    store.audit("net.probe", None, "", actor="reviewer", ok=ok, attempts=len(results),
                blocked=sum(1 for r in results if r.get("result") == "blocked"))
    st = netguard.status()
    return {"ok": ok, "results": results, "status": {**st, "chip": _chip(st)}}
