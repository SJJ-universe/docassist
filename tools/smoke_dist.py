"""Smoke test of the built DocAssist.exe (the real single-file program, not the source tree).

    python tools/smoke_dist.py --exe dist\\DocAssist_0.5.0\\DocAssist.exe [--cpu] [--out result.json]

Runs, each with a temporary DOCASSIST_HOME on 127.0.0.1:8801 and llama-server on 127.0.0.1:8181:
  A  cold start (first launch): health, model ready, ingest 0731 + 0802 (expected verdict counts),
     OCR flag of the scanned block in 0731's 행사일정표 (proves the bundled PP-OCR models),
     a reviewer decision on each 판단 유보 item (kept 판단 유보: the confirm gate asks for one),
     opinion draft -> confirm -> HWPX + PDF, supplement re-review with 추가제출_2026-0731.zip,
     quit via API -> every child process gone, extraction folder gone
  B  warm start with PATH=C:\\Windows\\System32;C:\\Windows (no installed Python/Node needed), ingest 0802,
     then a hard kill of the process tree we started -> extraction folder left behind
  C  warm start: the folder left by B is swept; a second launch says «이미 켜져 있습니다» and exits;
     quit via API -> clean
  E  console window closed (WM_CLOSE to its conhost window) -> children gone, extraction folder gone
  D  (--cpu) DOCASSIST_LLAMA_NGL=0: ingest + judge time per case on the CPU
The exe judges model items in the background: after each ingest (and after the supplement) the run waits
until the case has no pending item (timeout 600 s) before any count check. Two times per case:
`ingest_*_first_screen_s` (the upload returned: the case opens) and `ingest_*_s` (every item decided).
Writes a JSON result and prints a short Korean summary. Stops only processes it started (by PID).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples" / "out"
EXPECT = {
    "0731": {"total": 14, "met": 11, "mismatch": 1, "supplement": 1, "defer": 1},
    "0802": {"total": 14, "met": 14, "mismatch": 0, "supplement": 0, "defer": 0},
    "0731_after_supplement": {"total": 14, "met": 13, "mismatch": 0, "supplement": 0, "defer": 1},
}
RESTRICTED_PATH = r"C:\Windows\System32;C:\Windows"
CPU_BUILD_RE = re.compile(r"(?:^|[-_.])cpu(?:$|[-_.])")  # same rule as docassist.model_server.is_cpu_build


# ---- process tree (toolhelp) -----------------------------------------------------------------------------

class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


def snapshot() -> dict[int, tuple[int, str]]:
    k32 = ctypes.WinDLL("kernel32")
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    h = k32.CreateToolhelp32Snapshot(0x2, 0)
    out = {}
    e = PROCESSENTRY32W()
    e.dwSize = ctypes.sizeof(e)
    ok = k32.Process32FirstW(h, ctypes.byref(e))
    while ok:
        out[e.th32ProcessID] = (e.th32ParentProcessID, e.szExeFile)
        ok = k32.Process32NextW(h, ctypes.byref(e))
    k32.CloseHandle(h)
    return out


def descendants(root_pid: int, snap: dict[int, tuple[int, str]] | None = None) -> dict[int, str]:
    snap = snap or snapshot()
    kids: dict[int, list[int]] = {}
    for pid, (ppid, _) in snap.items():
        kids.setdefault(ppid, []).append(pid)
    out, todo = {}, [root_pid]
    while todo:
        p = todo.pop()
        for c in kids.get(p, []):
            if c not in out:
                out[c] = snap[c][1]
                todo.append(c)
    return out


class Tracker:
    """Records every descendant of the launched exe while it runs."""

    def __init__(self, pid: int) -> None:
        self.pid, self.seen, self._stop = pid, {}, threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.seen.update(descendants(self.pid))
            except OSError:
                pass
            self._stop.wait(0.25)

    def stop(self) -> None:
        self._stop.set()
        self.t.join(timeout=5)

    def alive(self) -> dict[int, str]:
        snap = snapshot()
        return {p: n for p, n in self.seen.items() if p in snap and snap[p][1] == n}


# ---- one launch -----------------------------------------------------------------------------------------

class Run:
    def __init__(self, exe: Path, home: Path, port: int, llama_port: int, extra_env: dict[str, str] | None = None,
                 path: str | None = None) -> None:
        self.token = secrets.token_urlsafe(16)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("DOCASSIST_")}
        env.update({"DOCASSIST_HOME": str(home), "DOCASSIST_PORT": str(port), "DOCASSIST_TOKEN": self.token,
                    "DOCASSIST_LLM_URL": f"http://127.0.0.1:{llama_port}/v1", "PYTHONIOENCODING": "utf-8"})
        if path is not None:
            env["PATH"] = path
        env.update(extra_env or {})
        self.base = f"http://127.0.0.1:{port}"
        self.lines: list[str] = []
        self.t0 = time.perf_counter()
        self.proc = subprocess.Popen([str(exe), "--no-browser"], env=env, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(exe.parent),
                                     creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
        self.tracker = Tracker(self.proc.pid)
        threading.Thread(target=self._read, daemon=True).start()
        self.http = httpx.Client(base_url=self.base, headers={"X-DA-Token": self.token}, timeout=900, trust_env=False)

    def _read(self) -> None:
        for raw in iter(self.proc.stdout.readline, b""):
            self.lines.append(raw.decode("utf-8", "replace").rstrip())

    def wait_health(self, timeout: float = 180) -> float:
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            if self.proc.poll() is not None:
                raise RuntimeError(f"exe exited early ({self.proc.returncode}): {self.lines[-10:]}")
            try:
                if self.http.get("/api/health", timeout=2).status_code == 200:
                    return round(time.perf_counter() - self.t0, 2)
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise RuntimeError("no health within timeout")

    def wait_model(self, timeout: float = 240) -> tuple[float | None, dict]:
        end = time.perf_counter() + timeout
        st = {}
        while time.perf_counter() < end:
            st = self.http.get("/api/model/status").json()
            if st["state"] == "ready":
                return round(time.perf_counter() - self.t0, 2), st
            if st["state"] in ("not_installed", "blocked"):
                return None, st
            time.sleep(0.5)
        return None, st

    def ingest(self, path: Path) -> tuple[str, float]:
        """Upload one bundle. Returns (case id, seconds until the call returned = the case can be opened)."""
        t = time.perf_counter()
        with open(path, "rb") as f:
            r = self.http.post("/api/ingest", files=[("files", (path.name, f, "application/zip"))])
        r.raise_for_status()
        return r.json()["case_ids"][0], round(time.perf_counter() - t, 2)

    def wait_decided(self, cid: str, timeout: float = 600) -> bool:
        """The exe judges model items in the background: poll until no item of the case is pending."""
        end = time.perf_counter() + timeout
        while True:
            js = self.http.get(f"/api/cases/{cid}").json()["judgments"]
            if not any(j.get("pending") for j in js):
                return True
            if time.perf_counter() >= end:
                return False
            time.sleep(0.25)

    def ingest_decided(self, path: Path, timeout: float = 600) -> tuple[str, float, float, bool]:
        """Upload and wait until every item is decided. Returns (case id, seconds to the first screen,
        seconds until all items are decided, decided within the timeout)."""
        t = time.perf_counter()
        cid, first = self.ingest(path)
        done = self.wait_decided(cid, timeout)
        return cid, first, round(time.perf_counter() - t, 2), done

    def summary(self, cid: str) -> dict:
        return self.http.get(f"/api/cases/{cid}").json()["summary"]

    def not_met(self, cid: str) -> list[dict]:
        """Items that are not 충족, with the model probability where there is one."""
        out = []
        for j in self.http.get(f"/api/cases/{cid}").json()["judgments"]:
            if j.get("verdict") != "met":
                out.append({"item": j.get("item_id"), "verdict": j.get("verdict"), "method": j.get("method"),
                            "probability": j.get("probability"), "reason": (j.get("reason") or "")[:80]})
        return out

    def info(self) -> dict:
        return self.http.get("/api/app/info").json()

    def quit(self, timeout: float = 90) -> dict:
        t = time.perf_counter()
        r = self.http.post("/api/app/quit")
        try:
            code = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = None
        self.tracker.stop()
        time.sleep(0.5)
        return {"api": r.status_code, "message": r.json().get("message"), "exit_code": code,
                "seconds": round(time.perf_counter() - t, 2), "children_seen": sorted(set(self.tracker.seen.values())),
                "children_alive": self.tracker.alive()}

    def hard_kill(self) -> None:
        """Kill the process tree we started (by PID)."""
        subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True)
        self.proc.wait(timeout=30)
        self.tracker.stop()

    def cleanup(self) -> None:
        if self.proc.poll() is None:
            self.hard_kill()
        self.http.close()


def wait_gone(p: Path, timeout: float = 30) -> bool:
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        if not p.exists():
            return True
        time.sleep(0.25)
    return not p.exists()


def ocr_blocks(home: Path, case_id: str) -> list[dict]:
    con = sqlite3.connect(home / "docassist.sqlite3")
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute("SELECT b.page, b.kind, b.ocr_conf, substr(b.text,1,60) AS text FROM blocks b JOIN documents d"
                           " ON d.id=b.doc_id WHERE d.case_id=? AND d.doc_type='schedule' AND b.styled=0",
                           (case_id,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


def check_counts(name: str, got: dict, cpu_not_met: list[dict] | None = None) -> dict:
    """Counts against EXPECT (the outcome of the two example cases). On the CPU (cpu_not_met given) a model
    item may defer where EXPECT has a decision: CPU numerics can move a borderline probability under the 0.80
    threshold, and a defer is the safe side (shown to the reviewer). Any other difference fails."""
    exp = EXPECT[name]
    exact = all(got.get(k) == v for k, v in exp.items())
    res = {"ok": exact, "exact": exact, "got": {k: got.get(k) for k in exp}, "expected": exp}
    if exact or cpu_not_met is None:
        return res
    extra = (got.get("defer") or 0) - exp["defer"]
    drops = [exp[k] - (got.get(k) or 0) for k in ("met", "mismatch", "supplement")]
    model_defers = [j["item"] for j in cpu_not_met if j.get("verdict") == "defer" and j.get("method") == "model"]
    if got.get("total") == exp["total"] and extra > 0 and min(drops) >= 0 and sum(drops) == extra \
            and len(model_defers) >= extra:
        res.update(ok=True, cpu_model_defers=model_defers)
    return res


# ---- scenarios ---------------------------------------------------------------------------------------------

def run_a(exe: Path, home: Path, args) -> dict:
    res: dict = {}
    r = Run(exe, home, args.port, args.llama_port)
    try:
        res["start_to_health_s"] = r.wait_health()
        res["start_to_model_ready_s"], st = r.wait_model()
        res["model"] = {k: st.get(k) for k in ("state", "device", "cpu_fallback", "message", "binary", "model_name")}
        cpu = st.get("device") == "cpu"
        info = r.info()
        res["app_root"] = info["app_root"]
        res["frozen"] = info["frozen"]
        res["boot"] = info.get("boot")
        # *_first_screen_s: the upload returned (case opens, rules decided); ingest_*_s: every item decided
        cid12, res["ingest_0731_first_screen_s"], res["ingest_0731_s"], res["decided_0731"] = r.ingest_decided(
            SAMPLES / "제출서류_2026-0731.zip")
        cid15, res["ingest_0802_first_screen_s"], res["ingest_0802_s"], res["decided_0802"] = r.ingest_decided(
            SAMPLES / "제출서류_2026-0802.zip")
        res["not_met_0731"], res["not_met_0802"] = r.not_met(cid12), r.not_met(cid15)
        res["counts_0731"] = check_counts("0731", r.summary(cid12), res["not_met_0731"] if cpu else None)
        res["counts_0802"] = check_counts("0802", r.summary(cid15), res["not_met_0802"] if cpu else None)
        case12 = r.http.get(f"/api/cases/{cid12}").json()
        res["missing_0731"] = [m["doc_type"] for m in case12["missing_docs"]]
        # opinion: reviewer decision on every 판단 유보 item (the confirm gate asks for one; kept 판단 유보 with a
        # note, so the counts checked after the supplement stay the same) -> draft -> confirm (exports HWPX + PDF)
        t = time.perf_counter()
        held = [j for j in case12["judgments"] if j["verdict"] == "defer" and not (j.get("override") or {}).get("verdict")]
        for j in held:
            r.http.post(f"/api/judgments/{j['id']}/override", json={"verdict": "defer", "note": "점검: 원문 확인 · 판단 유보 유지"})
        d = r.http.post(f"/api/cases/{cid12}/opinion/draft").json()
        ver = d["opinion"]["version"]
        c = r.http.post(f"/api/cases/{cid12}/opinion/confirm",
                        json={"version": ver, "seen": d["opinion"].get("seen", "")}).json()
        ex = c.get("export") or {}
        files = {}
        for fmt in ("hwpx", "pdf"):
            if ex.get(fmt):
                body = r.http.get(ex[fmt]["url"]).content
                files[fmt] = {"name": ex[fmt]["name"], "bytes": len(body),
                              "magic_ok": body[:5] == b"%PDF-" if fmt == "pdf" else body[:2] == b"PK"}
        res["opinion"] = {"version": ver, "status": (c.get("opinion") or {}).get("status"), "files": files,
                          "decided_defer": len(held), "error": c.get("error"),
                          "errors": ex.get("errors"), "seconds": round(time.perf_counter() - t, 2),
                          "ok": ex.get("ok") is True and all(f["magic_ok"] for f in files.values()) and len(files) == 2}
        # supplement re-review
        t = time.perf_counter()
        with open(SAMPLES / "추가제출_2026-0731.zip", "rb") as f:
            s = r.http.post(f"/api/cases/{cid12}/supplement",
                            files=[("files", ("추가제출_2026-0731.zip", f, "application/zip"))]).json()
        secs = round(time.perf_counter() - t, 2)
        decided = r.wait_decided(cid12)  # the re-review is synchronous; this only guards the count check
        res["supplement"] = {"counts": s.get("counts"), "seconds": secs, "decided": decided,
                             "after": check_counts("0731_after_supplement", r.summary(cid12),
                                                   r.not_met(cid12) if cpu else None),
                             "missing_after": [m["doc_type"] for m in r.http.get(f"/api/cases/{cid12}").json()["missing_docs"]]}
        res["console"] = list(r.lines)
        res["quit"] = r.quit()
        res["extraction_removed"] = wait_gone(Path(res["app_root"]), 30)
        res["session_removed"] = not (home / "session.json").exists()
        res["ocr_blocks_0731"] = ocr_blocks(home, cid12)
        res["ocr_ok"] = len(res["ocr_blocks_0731"]) == 1 and res["ocr_blocks_0731"][0]["page"] == 2
    finally:
        r.cleanup()
    return res


def run_b(exe: Path, home: Path, args) -> dict:
    res: dict = {}
    r = Run(exe, home, args.port, args.llama_port, path=RESTRICTED_PATH)
    try:
        res["start_to_health_s"] = r.wait_health()
        res["start_to_model_ready_s"], st = r.wait_model()
        info = r.info()
        res["app_root"], res["boot"] = info["app_root"], info.get("boot")
        cid, res["ingest_0802_first_screen_s"], res["ingest_0802_s"], res["decided_0802"] = r.ingest_decided(
            SAMPLES / "제출서류_2026-0802.zip")
        res["counts_0802"] = check_counts("0802", r.summary(cid), r.not_met(cid) if st.get("device") == "cpu" else None)
        res["children_seen"] = sorted(set(r.tracker.seen.values()))
        r.hard_kill()
        time.sleep(1.0)
        res["left_after_hard_kill"] = Path(res["app_root"]).exists()
        res["children_alive_after_kill"] = r.tracker.alive()
    finally:
        r.cleanup()
    return res


def run_c(exe: Path, home: Path, args, stale_root: str | None) -> dict:
    res: dict = {}
    r = Run(exe, home, args.port, args.llama_port)
    try:
        res["start_to_health_s"] = r.wait_health()
        res["start_to_model_ready_s"], _ = r.wait_model()
        info = r.info()
        res["app_root"], res["boot"] = info["app_root"], info.get("boot")
        if stale_root:
            res["stale_swept"] = wait_gone(Path(stale_root), 60)
        # second launch while running: reopen notice, exit 0, no second server
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("DOCASSIST_")}
        env.update({"DOCASSIST_HOME": str(home), "DOCASSIST_PORT": str(args.port), "PYTHONIOENCODING": "utf-8"})
        t = time.perf_counter()
        second = subprocess.run([str(exe), "--no-browser"], env=env, capture_output=True, timeout=120)
        out = second.stdout.decode("utf-8", "replace")
        res["second_launch"] = {"exit_code": second.returncode, "seconds": round(time.perf_counter() - t, 2),
                                "reopen_notice": "이미 켜져 있습니다. 화면을 다시 엽니다." in out}
        res["quit"] = r.quit()
        res["extraction_removed"] = wait_gone(Path(res["app_root"]), 30)
    finally:
        r.cleanup()
    return res


def run_d(exe: Path, home: Path, args) -> dict:
    res: dict = {}
    r = Run(exe, home, args.port, args.llama_port, extra_env={"DOCASSIST_LLAMA_NGL": "0"})
    try:
        res["start_to_health_s"] = r.wait_health()
        res["start_to_model_ready_s"], st = r.wait_model()
        res["device"] = st.get("device")
        cid12, res["ingest_0731_first_screen_s"], res["ingest_0731_s"], res["decided_0731"] = r.ingest_decided(
            SAMPLES / "제출서류_2026-0731.zip")
        cid15, res["ingest_0802_first_screen_s"], res["ingest_0802_s"], res["decided_0802"] = r.ingest_decided(
            SAMPLES / "제출서류_2026-0802.zip")
        res["counts_0731"] = check_counts("0731", r.summary(cid12))
        res["counts_0802"] = check_counts("0802", r.summary(cid15))
        res["not_met_0731"], res["not_met_0802"] = r.not_met(cid12), r.not_met(cid15)
        res["quit"] = r.quit()
    finally:
        r.cleanup()
    return res


def run_e(exe: Path, home: Path, args) -> dict:
    """Close the console window (the way most people quit): launched in its own classic console
    window through conhost.exe, then WM_CLOSE is posted to that window."""
    token = secrets.token_urlsafe(16)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("DOCASSIST_")}
    env.update({"DOCASSIST_HOME": str(home), "DOCASSIST_PORT": str(args.port), "DOCASSIST_TOKEN": token,
                "DOCASSIST_LLM_URL": f"http://127.0.0.1:{args.llama_port}/v1"})
    conhost = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "conhost.exe"
    p = subprocess.Popen([str(conhost), str(exe), "--no-browser"], env=env, creationflags=subprocess.CREATE_NEW_CONSOLE)
    tracker = Tracker(p.pid)
    http = httpx.Client(base_url=f"http://127.0.0.1:{args.port}", headers={"X-DA-Token": token}, trust_env=False,
                        timeout=10)
    res: dict = {}
    try:
        end = time.perf_counter() + 180
        while time.perf_counter() < end:
            try:
                if http.get("/api/health").status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        res["app_root"] = http.get("/api/app/info").json()["app_root"]
        for _ in range(240):
            if http.get("/api/model/status").json()["state"] in ("ready", "not_installed"):
                break
            time.sleep(0.5)
        user32 = ctypes.WinDLL("user32")
        proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        pids = set(descendants(p.pid)) | {p.pid}
        found = []

        def cb(hwnd, _lparam):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            cls = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls, 64)
            if pid.value in pids and cls.value == "ConsoleWindowClass":
                found.append(hwnd)
            return True

        user32.EnumWindows(proc_type(cb), 0)
        res["window_found"] = bool(found)
        if found:
            t = time.perf_counter()
            user32.PostMessageW(found[0], 0x0010, 0, 0)  # WM_CLOSE
            p.wait(timeout=60)
            res["closed_in_s"] = round(time.perf_counter() - t, 2)
        tracker.stop()
        # a GPU process can take a few seconds to finish terminating (driver teardown)
        end = time.perf_counter() + 20
        while tracker.alive() and time.perf_counter() < end:
            time.sleep(0.25)
        res["children_seen"] = sorted(set(tracker.seen.values()))
        res["children_alive"] = tracker.alive()
        res["children_gone_s"] = round(time.perf_counter() - t, 2) if found else None
        res["session_removed"] = not (home / "session.json").exists()
        # the onefile parent has about 5 s after the window closes; if a child still held files then,
        # the folder stays and the next launch sweeps it
        res["extraction_removed_by_bootloader"] = wait_gone(Path(res["app_root"]), 5)
        if not res["extraction_removed_by_bootloader"]:
            nxt = Run(exe, home, args.port, args.llama_port)
            try:
                nxt.wait_health()
                res["swept_by_next_launch"] = wait_gone(Path(res["app_root"]), 60)
                nxt.quit()
            finally:
                nxt.cleanup()
        res["extraction_removed"] = not Path(res["app_root"]).exists()
    finally:
        http.close()
        if p.poll() is None:
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
    return res


def korean_summary(result: dict) -> list[str]:
    a, b, c = result.get("A", {}), result.get("B", {}), result.get("C", {})
    ok = lambda v: "통과" if v else "실패"  # noqa: E731

    def judged(c: dict) -> str:
        items = c.get("cpu_model_defers")
        return ok(c.get("ok")) + (f", CPU에서 {'·'.join(items)} 판단 유보" if items else "")

    def took(r: dict, case: str) -> str:  # the case opens after the rules; model items follow in the background
        return f"화면 {r.get(f'ingest_{case}_first_screen_s')}초 · 전체 {r.get(f'ingest_{case}_s')}초"
    lines = [
        f"DocAssist.exe 점검 ({result['exe_mb']} MB)",
        f"  처음 켜기: 화면 준비 {a.get('start_to_health_s')}초 · 판정 모델 준비 {a.get('start_to_model_ready_s')}초 "
        f"({str(a.get('model', {}).get('device') or '-').upper()}, {a.get('model', {}).get('binary')})",
        f"  다시 켜기: 화면 준비 {b.get('start_to_health_s')}초 / {c.get('start_to_health_s')}초",
        f"  2026-0731 판정 {judged(a.get('counts_0731', {}))} ({took(a, '0731')}) · "
        f"2026-0802 판정 {judged(a.get('counts_0802', {}))} ({took(a, '0802')})",
        f"  스캔 표 OCR 표시 {ok(a.get('ocr_ok'))} · 의견서 HWPX·PDF {ok(a.get('opinion', {}).get('ok'))} · "
        f"보완자료 재검토 {ok(a.get('supplement', {}).get('after', {}).get('ok'))}",
        f"  끄기: 하위 프로세스 정리 {ok(not a.get('quit', {}).get('children_alive'))} · 임시 폴더 정리 {ok(a.get('extraction_removed'))}",
        f"  Python·Node 없는 PATH 실행 {ok(b.get('counts_0802', {}).get('ok'))} · 강제 종료 후 남은 폴더 다음 실행에서 정리 "
        f"{ok(c.get('stale_swept'))} · 두 번째 실행 안내 {ok(c.get('second_launch', {}).get('reopen_notice'))}",
    ]
    e = result.get("E", {})
    how = "바로" if e.get("extraction_removed_by_bootloader") else "다음 실행에서"
    lines.append(f"  창 닫기로 끄기: 하위 프로세스 정리 {ok(e.get('window_found') and not e.get('children_alive'))} · "
                 f"임시 폴더 정리 {ok(e.get('extraction_removed'))} ({how})")
    if "D" in result:
        d = result["D"]
        same = d.get("counts_0731", {}).get("exact") and d.get("counts_0802", {}).get("exact")
        lines.append(f"  CPU 판정: 0731 {took(d, '0731')} · 0802 {took(d, '0802')} · "
                     f"GPU와 같은 결과 {'예' if same else '아니오 (JSON의 not_met 참고)'}")
    lines.append("  종합: " + ("모두 통과" if result["ok"] else "실패 항목이 있습니다. JSON 결과를 확인하세요."))
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="DocAssist.exe 점검")
    ap.add_argument("--exe", required=True)
    ap.add_argument("--port", type=int, default=8801)
    ap.add_argument("--llama-port", type=int, default=8181)
    ap.add_argument("--cpu", action="store_true", help="CPU 판정 시간도 잰다 (DOCASSIST_LLAMA_NGL=0)")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    exe = Path(args.exe).resolve()
    if not exe.is_file():
        print(f"실행 파일이 없습니다: {exe}. 먼저 python tools/build_dist.py 로 만드세요.")
        return 2
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass
    tmp = Path(tempfile.mkdtemp(prefix="da_smoke_"))
    result: dict = {"exe": str(exe), "exe_mb": round(exe.stat().st_size / 1e6, 1),
                    "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        print("A: 처음 켜기와 전체 흐름", flush=True)
        result["A"] = run_a(exe, tmp / "home_a", args)
        print("B: PATH 를 비운 다시 켜기와 강제 종료", flush=True)
        result["B"] = run_b(exe, tmp / "home_b", args)
        print("C: 다시 켜기, 남은 폴더 정리, 두 번째 실행", flush=True)
        result["C"] = run_c(exe, tmp / "home_b", args, result["B"].get("app_root") if result["B"].get(
            "left_after_hard_kill") else None)
        print("E: 창 닫기로 끄기", flush=True)
        result["E"] = run_e(exe, tmp / "home_e", args)
        if args.cpu:
            print("D: CPU 판정 시간", flush=True)
            result["D"] = run_d(exe, tmp / "home_d", args)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    a, b, c = result["A"], result["B"], result["C"]
    checks = [a["decided_0731"], a["decided_0802"], a["supplement"]["decided"], b["decided_0802"],
              a["counts_0731"]["ok"], a["counts_0802"]["ok"], a["ocr_ok"], a["opinion"]["ok"],
              a["supplement"]["after"]["ok"], a["quit"]["exit_code"] == 0, not a["quit"]["children_alive"],
              a["extraction_removed"], a["session_removed"], a["frozen"],
              b["counts_0802"]["ok"], not b["children_alive_after_kill"],
              c.get("stale_swept", True), c["second_launch"]["exit_code"] == 0, c["second_launch"]["reopen_notice"],
              c["quit"]["exit_code"] == 0, not c["quit"]["children_alive"], c["extraction_removed"]]
    m = a.get("model", {})
    if CPU_BUILD_RE.search(str(m.get("binary") or "").lower()):  # a CPU build: CPU only, never a GPU try
        checks += [m.get("device") == "cpu", not m.get("cpu_fallback")]
    e = result["E"]
    checks += [e.get("window_found"), not e.get("children_alive"), e.get("extraction_removed"), e.get("session_removed")]
    if "D" in result:  # CPU numerics may move a probability across the threshold: report, do not fail
        d = result["D"]
        d["verdicts_match_gpu"] = d["counts_0731"]["exact"] and d["counts_0802"]["exact"]
        checks += [d["quit"]["exit_code"] == 0, not d["quit"]["children_alive"], d.get("device") == "cpu",
                   d["decided_0731"], d["decided_0802"]]
    result["ok"] = all(checks)
    out = Path(args.out) if args.out else exe.parent.parent / f"smoke_{exe.parent.name}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n".join(korean_summary(result)))
    print(f"결과 파일: {out}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
