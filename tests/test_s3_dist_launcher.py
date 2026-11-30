"""S3-dist: launcher pieces (data home, port choice, single instance, extraction sweep, self-test)."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from docassist import __main__ as launcher
from docassist import __version__, config

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows file locking and process APIs")


# ---- data home ------------------------------------------------------------------------------------

def test_frozen_home_next_to_exe_when_writable(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    assert config.resolve_frozen_home(tmp_path / "app") == tmp_path / "app" / "DocAssist_data"
    assert (tmp_path / "app" / "DocAssist_data").is_dir()


def test_frozen_home_falls_back_to_localappdata(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    real = config.writable_dir
    monkeypatch.setattr(config, "writable_dir", lambda d: False if "DocAssist_data" in str(d) else real(d))
    assert config.resolve_frozen_home(tmp_path / "readonly") == tmp_path / "lad" / "DocAssist" / "data"


def test_writable_dir_reports_unwritable(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert not config.writable_dir(blocker / "sub")  # parent is a file
    assert config.writable_dir(tmp_path / "ok")


def test_home_env_wins_without_touching_the_exe_folder(tmp_path, monkeypatch):
    app = tmp_path / "app"
    app.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(app / "DocAssist.exe"))
    monkeypatch.setenv("DOCASSIST_HOME", str(tmp_path / "h"))
    assert config.Settings(token="t").home == tmp_path / "h"
    assert not (app / "DocAssist_data").exists()  # no probe folder next to the exe
    monkeypatch.delenv("DOCASSIST_HOME")
    assert config.Settings(token="t").home == app / "DocAssist_data"


def test_settings_paths(tmp_path):
    s = config.Settings(home=tmp_path, token="t")
    assert s.logs_dir == tmp_path / "logs" and s.session_file == tmp_path / "session.json"


# ---- port -------------------------------------------------------------------------------------------

def test_choose_port_prefers_default_then_range():
    busy = {8765, 8766}
    free = lambda h, p: p not in busy  # noqa: E731
    assert launcher.choose_port("127.0.0.1", 8765, free) == 8767
    assert launcher.choose_port("127.0.0.1", 8765, lambda h, p: True) == 8765
    assert launcher.choose_port("127.0.0.1", 8765, lambda h, p: False) is None
    # an explicit port (DOCASSIST_PORT) is never moved
    assert launcher.choose_port("127.0.0.1", 8801, lambda h, p: p != 8801) is None
    assert launcher.choose_port("127.0.0.1", 8801, lambda h, p: True) == 8801


def test_port_free_sees_a_listener():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        assert not launcher.port_free("127.0.0.1", s.getsockname()[1])
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert launcher.port_free("127.0.0.1", port)


# ---- single instance ----------------------------------------------------------------------------------

class _Health(BaseHTTPRequestHandler):
    token = "right"

    def do_GET(self):
        ok = self.path == "/api/health" and self.headers.get("X-DA-Token") == self.token
        body = json.dumps({"ok": True} if ok else {"error": "x"}).encode()
        self.send_response(200 if ok else 401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def test_session_roundtrip_and_liveness(tmp_path):
    srv = HTTPServer(("127.0.0.1", 0), _Health)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        port = srv.server_address[1]
        path = tmp_path / "session.json"
        data = launcher.write_session(path, port, "right")
        assert data["pid"] == os.getpid() and data["version"] == __version__ and data["started_at"]
        sess = launcher.read_session(path)
        assert sess["port"] == port and sess["token"] == "right"
        assert launcher.session_alive(sess)
        assert not launcher.session_alive({**sess, "token": "wrong"})
    finally:
        srv.shutdown()
    assert not launcher.session_alive(sess, timeout=0.5)  # nothing listens any more


def test_remove_session_only_removes_our_own(tmp_path):
    path = tmp_path / "session.json"
    path.write_text(json.dumps({"pid": os.getpid() + 1, "port": 1, "token": "x"}), encoding="utf-8")
    launcher.remove_session(path)
    assert path.exists()  # another instance owns it
    launcher.write_session(path, 1, "x")
    launcher.remove_session(path)
    assert not path.exists()
    assert launcher.read_session(path) is None
    path.write_text("{broken", encoding="utf-8")
    assert launcher.read_session(path) is None


def test_second_launch_reopens_the_screen(tmp_path, monkeypatch, capsys):
    """A live session makes the launcher print the notice, open the browser and exit 0."""
    srv = HTTPServer(("127.0.0.1", 0), _Health)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    opened = []
    try:
        s = config.Settings(home=tmp_path / "home", token="new-token")
        config.set_settings(s)
        s.ensure_dirs()
        launcher.write_session(s.session_file, srv.server_address[1], "right")
        monkeypatch.setattr(launcher, "_open_browser", opened.append)
        monkeypatch.setattr(launcher.time, "sleep", lambda x: None)
        monkeypatch.setattr(launcher, "_setup_logging", lambda d: d / "app.log")  # keep pytest's root logger
        assert launcher.serve(no_browser=False) == 0
    finally:
        srv.shutdown()
        config.set_settings(None)  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert "이미 켜져 있습니다. 화면을 다시 엽니다." in out
    assert opened == [f"http://127.0.0.1:{srv.server_address[1]}/?t=right"]


# ---- extraction sweep ------------------------------------------------------------------------------

def _mei(parent: Path, name: str, age: float, marker: bool = True) -> Path:
    d = parent / name
    (d / "docassist").mkdir(parents=True)
    (d / "docassist" / "x.txt").write_text("x")
    if marker:
        (d / launcher.BUNDLE_MARKER).write_text("{}")
    t = time.time() - age
    os.utime(d, (t, t))
    return d


@windows_only
def test_sweep_removes_only_stale_unlocked_folders(tmp_path):
    rt = tmp_path / "DocAssist" / "runtime"
    own = _mei(rt, "_MEI1001", 0)
    stale = _mei(rt, "_MEI1002", 3600, marker=False)       # dedicated folder: marker not required
    young = _mei(rt, "_MEI1003", 5)                         # may still be extracting
    busy = _mei(rt, "_MEI1004", 3600)
    held = open(busy / launcher.RUN_LOCK, "w")              # a running instance holds this
    killed = _mei(rt, "_MEI1005", 0)
    (killed / launcher.RUN_LOCK).write_text("")             # lock left by a hard-killed instance
    other = rt / "notes"
    other.mkdir()
    try:
        removed = launcher.sweep_stale_extractions(own)
    finally:
        held.close()
    assert sorted(p.name for p in removed) == ["_MEI1002", "_MEI1005"]
    assert own.exists() and young.exists() and busy.exists() and other.exists()
    assert not stale.exists() and not killed.exists()
    assert not list(rt.glob("*.stale"))


@windows_only
def test_sweep_in_shared_temp_needs_the_marker(tmp_path):
    temp = tmp_path / "Temp"
    own = _mei(temp, "_MEI2001", 0)
    foreign = _mei(temp, "_MEI2002", 3600, marker=False)   # another PyInstaller app: never touched
    ours = _mei(temp, "_MEI2003", 3600)
    removed = launcher.sweep_stale_extractions(own)
    assert [p.name for p in removed] == ["_MEI2003"]
    assert foreign.exists() and not ours.exists() and own.exists()


@windows_only
def test_sweep_skips_a_folder_with_a_file_in_use(tmp_path):
    rt = tmp_path / "DocAssist" / "runtime"
    own = _mei(rt, "_MEI3001", 0)
    busy = _mei(rt, "_MEI3002", 3600)
    f = open(busy / "docassist" / "x.txt", "rb")  # rename of the folder fails while this is open
    try:
        assert launcher.sweep_stale_extractions(own) == []
    finally:
        f.close()
    assert busy.exists()


@windows_only
def test_run_lock_is_held_open(tmp_path):
    lock = launcher._hold_run_lock(tmp_path)
    try:
        with pytest.raises(PermissionError):
            os.remove(tmp_path / launcher.RUN_LOCK)
    finally:
        lock.close()
    os.remove(tmp_path / launcher.RUN_LOCK)


# ---- leftover children ---------------------------------------------------------------------------------

@windows_only
def test_end_bundled_children_only_ends_bundle_processes(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    ping = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "PING.EXE"
    shutil.copy2(ping, bundle / "ping.exe")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    ours = subprocess.Popen([str(bundle / "ping.exe"), "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL,
                            creationflags=flags)
    outside = subprocess.Popen([str(ping), "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL, creationflags=flags)
    try:
        time.sleep(0.5)
        found = launcher._descendants_in(bundle)
        assert [pid for pid, _ in found] == [ours.pid]
        assert launcher.end_bundled_children(bundle) == 1
        ours.wait(timeout=10)
        assert outside.poll() is None  # not under the bundle folder: left alone
    finally:
        for p in (ours, outside):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=10)
    assert launcher.end_bundled_children(None) == 0


def test_log_file_without_http_client_noise(tmp_path):
    import logging

    root = logging.getLogger()
    saved = (list(root.handlers), root.level)
    noisy = {n: logging.getLogger(n).level for n in ("httpx", "httpcore")}
    try:
        path = launcher._setup_logging(tmp_path / "logs")
        logging.getLogger("docassist.x").info("hello from the app")
        logging.getLogger("httpx").info("HTTP Request: GET /health")
        for h in root.handlers:
            h.flush()
        text = path.read_text(encoding="utf-8")
        assert "hello from the app" in text and "HTTP Request" not in text
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
            h.close()
        for h in saved[0]:
            root.addHandler(h)
        root.setLevel(saved[1])
        for n, lvl in noisy.items():
            logging.getLogger(n).setLevel(lvl)


@windows_only
def test_boot_times_breakdown():
    own = launcher._process_created()
    assert own is not None and abs(launcher._process_created(os.getpid()) - own) < 0.01
    now = time.time()
    bt = launcher.boot_times(now, now + 1.5)
    assert bt["extract_s"] is None  # not a onefile build
    assert bt["python_start_s"] > 0 and bt["app_start_s"] == 1.5


# ---- self-test dispatch ------------------------------------------------------------------------------

def test_self_test_dispatch(monkeypatch):
    seen = []
    fake = types.ModuleType("docassist.selftest")
    fake.main = lambda args: seen.append(args) or 0
    monkeypatch.setitem(sys.modules, "docassist.selftest", fake)
    import docassist

    monkeypatch.setattr(docassist, "selftest", fake, raising=False)
    assert launcher.main(["self-test", "--json"]) == 0
    assert seen == [["--json"]]


def test_self_test_missing_module(monkeypatch, capsys):
    import docassist

    monkeypatch.setitem(sys.modules, "docassist.selftest", None)  # import raises ImportError
    monkeypatch.delattr(docassist, "selftest", raising=False)  # else `from . import` finds the loaded one
    assert launcher.main(["self-test"]) == 2
    out = capsys.readouterr().out
    assert "자체 점검 기능이 이 배포본에 들어 있지 않습니다" in out and "Traceback" not in out


def test_unknown_arguments_are_ignored(monkeypatch):
    seen = []
    monkeypatch.setattr(launcher, "serve", lambda no_browser, main_at=None: seen.append(no_browser) or 0)
    assert launcher.main(["--no-browser", "--what"]) == 0
    assert seen == [True]


def test_unexpected_error_prints_korean_and_log_path(tmp_path, monkeypatch, capsys):
    s = config.Settings(home=tmp_path / "home", token="t")
    config.set_settings(s)
    try:
        def boom(no_browser, main_at=None):
            raise ValueError("internal detail")

        monkeypatch.setattr(launcher, "serve", boom)
        assert launcher.main([]) == 1
    finally:
        config.set_settings(None)  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert "예상하지 못한 문제" in out and str(tmp_path / "home" / "logs" / "app.log") in out
    assert "ValueError" not in out and "Traceback" not in out and "internal detail" not in out
