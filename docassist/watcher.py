"""Inbox folder watch (받은 서류 폴더 감시).

Owner: stream S1. Files or folders dropped into `settings.inbox_dir` are ingested
automatically, once. A ledger keyed by sha256 makes sure the same content is never
ingested twice (also after a restart or a rename). Originals in the inbox are only
read: never moved, renamed or deleted.

Flow: watchdog event -> wait until the folder has been quiet for DEBOUNCE seconds ->
scan the top level of the inbox -> skip partial downloads, junk and ledgered content ->
ingest each archive / folder on its own and all loose documents of one scan together
(so files of one case that arrive together stay one case). A slow poll catches events
the OS did not report. Set DOCASSIST_WATCH=0 to disable.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

from . import classify, hooks, pipeline, store
from .config import get_settings

LEDGER_SQL = """
CREATE TABLE IF NOT EXISTS inbox_ledger (
    sha256 TEXT PRIMARY KEY,
    name TEXT,
    path TEXT,
    size INTEGER,
    kind TEXT,                 -- file | folder
    status TEXT,               -- processing | done | error
    case_ids_json TEXT DEFAULT '[]',
    message TEXT DEFAULT '',
    seen_at REAL,
    done_at REAL
);
"""
store.register_schema(LEDGER_SQL)

DEBOUNCE_SECONDS = float(os.environ.get("DOCASSIST_WATCH_DEBOUNCE", "3"))
POLL_SECONDS = float(os.environ.get("DOCASSIST_WATCH_POLL", "30"))
BROKEN_ZIP_GRACE = 60.0       # an unreadable zip older than this is reported as broken

_scan_lock = threading.Lock()


def _ensure() -> None:
    with store.connect() as c:
        c.executescript(LEDGER_SQL)


# ---- fingerprints ---------------------------------------------------------------

def _file_sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _folder_files(p: Path) -> list[Path]:
    return sorted(f for f in p.rglob("*") if f.is_file() and not classify.is_junk(f.name))


def fingerprint(p: Path) -> str:
    """sha256 of a file, or of a folder's (relative path, content sha) list."""
    if p.is_dir():
        h = hashlib.sha256()
        for f in _folder_files(p):
            h.update(f.relative_to(p).as_posix().encode("utf-8"))
            h.update(_file_sha(f).encode())
        return "dir:" + h.hexdigest()
    return _file_sha(p)


def _newest_mtime(p: Path) -> float:
    if p.is_dir():
        return max([f.stat().st_mtime for f in _folder_files(p)] + [p.stat().st_mtime])
    return p.stat().st_mtime


def _readable(p: Path) -> bool:
    try:
        targets = _folder_files(p) if p.is_dir() else [p]
        for f in targets:
            with open(f, "rb") as fh:
                fh.read(1)
        return True
    except OSError:     # still being written (Windows keeps the file locked)
        return False


def _is_stable(p: Path, debounce: float) -> bool:
    try:
        if p.is_dir() and not _folder_files(p):
            return False
        return time.time() - _newest_mtime(p) >= debounce and _readable(p)
    except OSError:
        return False


# ---- ledger ---------------------------------------------------------------------

def _ledger_get(sha: str) -> dict[str, Any] | None:
    _ensure()
    return store.row("SELECT * FROM inbox_ledger WHERE sha256=?", (sha,))


def _ledger_put(sha: str, p: Path, status: str, case_ids: list[str] | None = None, message: str = "") -> None:
    _ensure()
    size = sum(f.stat().st_size for f in _folder_files(p)) if p.is_dir() else p.stat().st_size
    store.execute(
        "INSERT INTO inbox_ledger(sha256, name, path, size, kind, status, case_ids_json, message, seen_at, done_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(sha256) DO UPDATE SET status=excluded.status, case_ids_json=excluded.case_ids_json,"
        " message=excluded.message, done_at=excluded.done_at",
        (sha, p.name, str(p), size, "folder" if p.is_dir() else "file", status,
         json.dumps(case_ids or []), message, store.now(), store.now() if status != "processing" else None),
    )


def ledger(limit: int = 20) -> list[dict[str, Any]]:
    _ensure()
    out = store.rows("SELECT * FROM inbox_ledger ORDER BY seen_at DESC LIMIT ?", (limit,))
    for r in out:
        r["case_ids"] = json.loads(r.pop("case_ids_json") or "[]")
    return out


# ---- scan -----------------------------------------------------------------------

def _candidates(inbox: Path) -> list[Path]:
    if not inbox.exists():
        return []
    return sorted(p for p in inbox.iterdir() if not classify.is_junk(p.name))


def scan_inbox(inbox: Path | None = None, debounce: float | None = None) -> dict[str, Any]:
    """One pass over the inbox. Returns {ingested: [...], waiting: n, skipped: n}."""
    inbox = Path(inbox or get_settings().inbox_dir)
    debounce = DEBOUNCE_SECONDS if debounce is None else debounce
    result: dict[str, Any] = {"ingested": [], "waiting": 0, "skipped": 0, "errors": []}
    with _scan_lock:
        units: list[tuple[list[tuple[Path, str]], str]] = []
        loose: list[tuple[Path, str]] = []
        for p in _candidates(inbox):
            if not _is_stable(p, debounce):
                result["waiting"] += 1
                continue
            if p.is_file() and p.suffix.lower() == ".zip" and not zipfile.is_zipfile(p):
                if time.time() - p.stat().st_mtime < BROKEN_ZIP_GRACE:
                    result["waiting"] += 1
                    continue
            try:
                sha = fingerprint(p)
            except OSError:
                result["waiting"] += 1
                continue
            if _ledger_get(sha) is not None:
                result["skipped"] += 1
                continue
            if p.is_dir() or p.suffix.lower() == ".zip":
                units.append(([(p, sha)], p.name))
            else:
                loose.append((p, sha))
        if loose:
            name = loose[0][0].name if len(loose) == 1 else f"{loose[0][0].name} 외 {len(loose) - 1}개"
            units.append((loose, name))
        for items, source in units:
            for p, sha in items:
                _ledger_put(sha, p, "processing")
            try:
                case_ids = pipeline.ingest([p for p, _ in items], source)
            except Exception as e:  # noqa: BLE001 - one bad file must not stop the watcher
                msg = "자료를 정리하지 못했습니다. 파일을 다시 받아 폴더에 넣으세요."
                for p, sha in items:
                    _ledger_put(sha, p, "error", message=msg)
                store.audit("inbox.error", None, source, actor="system", kind=type(e).__name__)
                result["errors"].append({"source": source, "message": msg})
                continue
            if not case_ids:   # nothing readable inside (broken or empty archive)
                msg = "읽을 수 있는 서류가 없습니다. 압축 파일을 다시 받아 폴더에 넣으세요."
                for p, sha in items:
                    _ledger_put(sha, p, "error", message=msg)
                store.audit("inbox.empty", None, source, actor="system")
                result["errors"].append({"source": source, "message": msg})
                continue
            for p, sha in items:
                _ledger_put(sha, p, "done", case_ids)
            for cid in case_ids:
                store.audit("inbox.ingested", cid, source, actor="system", files=[p.name for p, _ in items])
            result["ingested"].append({"source": source, "case_ids": case_ids})
    return result


# ---- background watcher -----------------------------------------------------------

class InboxWatcher:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._observer: Any = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._last_event = 0.0
        self.inbox: Path | None = None
        self.last_scan: dict[str, Any] | None = None
        self.last_error: str = ""

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def notify(self) -> None:
        self._last_event = time.time()
        self._wake.set()

    def start(self, inbox: Path | None = None, debounce: float | None = None) -> None:
        if self.running:
            return
        self.inbox = Path(inbox or get_settings().inbox_dir)
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.debounce = DEBOUNCE_SECONDS if debounce is None else debounce
        self._stop.clear()
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer

            watcher = self

            class _Handler(FileSystemEventHandler):
                def on_any_event(self, event: Any) -> None:  # noqa: D401 - watchdog callback
                    watcher.notify()

            self._observer = Observer()
            self._observer.schedule(_Handler(), str(self.inbox), recursive=True)
            self._observer.daemon = True
            self._observer.start()
        except Exception as e:  # noqa: BLE001 - fall back to polling only
            self._observer = None
            self.last_error = type(e).__name__
        self._thread = threading.Thread(target=self._loop, name="docassist-inbox", daemon=True)
        self._thread.start()
        self.notify()   # first pass picks up files that arrived while the program was closed

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(timeout=POLL_SECONDS)
            self._wake.clear()
            if self._stop.is_set():
                break
            while time.time() - self._last_event < self.debounce and not self._stop.is_set():
                self._stop.wait(min(0.5, self.debounce))
            if self._stop.is_set():
                break
            try:
                self.last_scan = scan_inbox(self.inbox, self.debounce)
                if self.last_scan["waiting"]:   # files still arriving: look again after a quiet period
                    self.notify()
            except Exception as e:  # noqa: BLE001
                self.last_error = type(e).__name__

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=3)
            except Exception:  # noqa: BLE001
                pass
            self._observer = None
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None


_watcher = InboxWatcher()


def get_watcher() -> InboxWatcher:
    return _watcher


@hooks.on_startup
def start() -> None:
    if os.environ.get("DOCASSIST_WATCH", "1") == "0":
        return
    _watcher.start()


@hooks.on_shutdown
def stop() -> None:
    _watcher.stop()


def status() -> dict[str, Any]:
    inbox = Path(_watcher.inbox or get_settings().inbox_dir)
    return {"inbox": str(inbox), "running": _watcher.running, "recent": ledger(10),
            "last_scan": _watcher.last_scan}


def open_folder(path: Path | None = None) -> None:
    """Open the inbox in Explorer (or the platform file manager)."""
    p = Path(path or get_settings().inbox_dir)
    p.mkdir(parents=True, exist_ok=True)
    if sys.platform.startswith("win"):
        os.startfile(str(p))  # type: ignore[attr-defined]  # noqa: S606 - local folder only
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])  # noqa: S603, S607
    else:
        subprocess.Popen(["xdg-open", str(p)])  # noqa: S603, S607
