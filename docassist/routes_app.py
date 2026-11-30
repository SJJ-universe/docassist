"""Program-level API: quit, practice cases, build info, first-use card. Owner: stream S3-dist.

  POST /api/app/quit           graceful shutdown (stops the llama-server this program started)
  POST /api/app/load-samples   ingest the bundled fictional cases 2026-0731 and 2026-0802 (idempotent);
                               ?first=1 only the first one (the first-use card opens it: `open` = its case id)
  GET  /api/app/info           version, data folder, log path, whether practice cases are bundled
  GET  /api/app/first-use      {show, samples}: show the first-use card until it is dismissed or used
  POST /api/app/first-use      {seen: true | false}: remember in the data folder that it was dismissed (or undo)
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Body, HTTPException

from . import __version__, pipeline, review_log, store
from .config import APP_ROOT, get_settings

router = APIRouter(prefix="/api/app")

# Small program settings kept in the data folder (this PC), e.g. that the first-use card was dismissed.
store.register_schema("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT);")
FIRST_USE_KEY = "first_use_seen"

SAMPLE_BUNDLES = ("제출서류_2026-0731.zip", "제출서류_2026-0802.zip")
SAMPLE_SOURCE_PREFIX = review_log.PRACTICE_SOURCE_PREFIX  # practice cases stay out of the reviewer comparison
QUIT_MESSAGE = "프로그램을 껐습니다. 다시 쓰려면 DocAssist.exe를 실행하세요."

_quit_handler: Callable[[], None] | None = None
_boot: dict = {}
_samples_lock = threading.Lock()


def set_quit_handler(fn: Callable[[], None] | None) -> None:
    """The launcher registers how to stop its server (uvicorn `should_exit`)."""
    global _quit_handler
    _quit_handler = fn


def set_boot_info(info: dict) -> None:
    """Start-up timing measured by the launcher (extraction, Python start, app start)."""
    _boot.clear()
    _boot.update(info)


def samples_dir() -> Path:
    return APP_ROOT / "samples" / "out"


@router.get("/info")
def info():
    s = get_settings()
    return {
        "version": __version__,
        "frozen": bool(getattr(sys, "frozen", False)),
        "app_root": str(APP_ROOT),
        "home": str(s.home),
        "log": str(s.logs_dir / "app.log"),
        "pid": os.getpid(),
        "port": s.port,
        "samples": all((samples_dir() / n).is_file() for n in SAMPLE_BUNDLES),
        "can_quit": _quit_handler is not None,
        "boot": dict(_boot),
    }


@router.post("/quit")
def quit_app():
    handler = _quit_handler
    if handler is None:
        raise HTTPException(409, "이 방식으로 켠 프로그램은 화면에서 끌 수 없습니다. 프로그램 창을 닫아 끄세요.")
    store.audit("app.quit", None, "app", actor="reviewer")
    # answer first, then stop: the server finishes this response before it shuts down
    threading.Timer(0.3, handler).start()
    return {"ok": True, "message": QUIT_MESSAGE}


@router.post("/load-samples")
def load_samples(first: bool = False):
    # plain `def`: ingest takes seconds, FastAPI runs it in a worker thread
    folder = samples_dir()
    names = SAMPLE_BUNDLES[:1] if first else SAMPLE_BUNDLES
    missing = [n for n in names if not (folder / n).is_file()]
    if missing:
        raise HTTPException(404, "가상 사례 파일을 찾지 못했습니다. DocAssist 배포본을 다시 받아 실행하세요.")
    with _samples_lock:
        existing = {c["source"]: c["id"] for c in store.list_cases() if str(c.get("source") or "").startswith(
            SAMPLE_SOURCE_PREFIX)}
        loaded, skipped, case_of = [], [], {}
        for name in names:
            source = SAMPLE_SOURCE_PREFIX + name
            if source in existing:
                skipped.append(existing[source])
                case_of[name] = existing[source]
                continue
            ids = pipeline.ingest([folder / name], source)
            loaded += ids
            if ids:
                case_of[name] = ids[0]
    if loaded:
        msg = f"가상 사례 {len(loaded)}건을 불러왔습니다. 목록에서 골라 연습하세요."
    else:
        msg = "가상 사례는 이미 목록에 있습니다. 목록에서 골라 연습하세요."
    return {"case_ids": loaded, "skipped": skipped, "open": case_of.get(names[0]), "message": msg}


def _setting(key: str) -> str | None:
    r = store.row("SELECT value FROM app_settings WHERE key=?", (key,))
    return r["value"] if r else None


@router.get("/first-use")
def first_use():
    return {"show": _setting(FIRST_USE_KEY) != "1",
            "samples": all((samples_dir() / n).is_file() for n in SAMPLE_BUNDLES[:1])}


@router.post("/first-use")
def set_first_use(body: dict[str, Any] | None = Body(default=None)):
    seen = (body or {}).get("seen", True)
    if not isinstance(seen, bool):  # «"false"» must not read as «seen»
        raise HTTPException(400, "요청 값을 읽지 못했습니다. 화면을 새로 고친 뒤 다시 누르세요.")
    store.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES (?, ?)", (FIRST_USE_KEY, "1" if seen else "0"))
    store.audit("app.first_use", None, "first-use", actor="reviewer", seen=seen)
    return {"show": not seen}
