"""Double-click entry point: start the local server and open the review screen.

    python -m docassist                 # dev: open the browser automatically
    python -m docassist --no-browser
    DocAssist.exe                       # frozen single-file build (PyInstaller)
    DocAssist.exe self-test             # self-check (docassist.selftest)

Launcher duties
  - data home: DOCASSIST_HOME, else <exe dir>/DocAssist_data, else %LOCALAPPDATA%/DocAssist/data
  - single instance: <home>/session.json {pid, port, token, version, started_at}; a second launch
    that finds a live server (it answers /api/health with that token) reopens the screen and exits
  - port: 8765, else the next free port in 8766-8785 (the side panel's address can be changed)
  - console: Korean status lines only; unexpected errors go to <home>/logs/app.log
  - model items are judged in the background (docassist.model_queue) unless DOCASSIST_MODEL_BACKGROUND=0
  - quit: POST /api/app/quit, closing the console window, or Ctrl+C
  - onefile hygiene: stale extraction folders of earlier DocAssist runs are removed in the background
"""

from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import shutil
import socket
import sys
import threading
import time
import urllib.request
import warnings
import webbrowser
from pathlib import Path
from typing import Any, Callable

from . import __version__, safelog

DEFAULT_PORT = 8765
FALLBACK_PORTS = range(8766, 8786)
CONSOLE_TITLE = "서류 검토 보조 DocAssist"
BUNDLE_MARKER = "docassist_bundle.json"   # written into the onefile bundle root by tools/build_dist.py
RUN_LOCK = ".docassist_run.lock"           # held open by a running instance inside its extraction folder
STALE_MIN_AGE = 120                         # seconds; younger unlocked folders may still be extracting

log = logging.getLogger("docassist")
_KEEP_ALIVE: list[Any] = []


# ---- console ------------------------------------------------------------------------------------

def say(msg: str = "") -> None:
    try:
        print(msg, flush=True)
    except (OSError, ValueError):  # console already gone (window closed)
        pass


def _console_setup() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError, OSError):
            pass
    if os.name == "nt":
        try:
            import ctypes

            k32 = ctypes.windll.kernel32
            k32.SetConsoleOutputCP(65001)
            k32.SetConsoleCP(65001)
            k32.SetConsoleTitleW(CONSOLE_TITLE)
        except (AttributeError, OSError):
            pass


def _setup_logging(logs_dir: Path) -> Path:
    logs_dir.mkdir(parents=True, exist_ok=True)
    path = logs_dir / "app.log"
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    # exceptions as type and code locations only, never their message or traceback text: it can quote document
    # text (also for tracebacks that libraries log, e.g. uvicorn's «Exception in ASGI application»)
    handler.addFilter(safelog.ScrubFilter())
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for noisy in ("httpx", "httpcore", "watchdog", "multipart", "python_multipart"):
        logging.getLogger(noisy).setLevel(logging.WARNING)  # one line per model health poll otherwise
    return path


# ---- onefile extraction hygiene -------------------------------------------------------------------

def _hold_run_lock(bundle_dir: Path) -> Any:
    """Keep a file open inside our own extraction folder for the life of the process. Windows refuses
    to delete an open file, which is how other launches tell a live folder from a stale one."""
    try:
        return open(bundle_dir / RUN_LOCK, "w", encoding="ascii")
    except OSError:
        return None


def _is_ours(folder: Path, dedicated: bool) -> bool:
    if not folder.is_dir() or not folder.name.startswith("_MEI"):
        return False
    return dedicated or (folder / BUNDLE_MARKER).is_file()


def sweep_stale_extractions(own: Path, now: float | None = None) -> list[Path]:
    """Remove onefile extraction folders left by earlier DocAssist runs that were killed.

    Only siblings of our own folder are considered. In the dedicated DocAssist runtime folder every
    `_MEI*` folder is ours; anywhere else (e.g. %TEMP%) a folder must carry the DocAssist marker.
    A folder is touched only when it is not in use: its run lock can be deleted and the folder can
    be renamed (Windows refuses both while a process uses files inside). Returns removed folders."""
    own = Path(own).resolve()
    parent = own.parent
    dedicated = parent.name.lower() == "runtime" and parent.parent.name.lower() == "docassist"
    now = time.time() if now is None else now
    removed: list[Path] = []
    try:
        entries = list(parent.iterdir())
    except OSError:
        return removed
    for d in entries:
        try:
            if d.resolve() == own:
                continue
            if d.name.startswith("_MEI") and d.name.endswith(".stale") and d.is_dir() and dedicated:
                shutil.rmtree(d, ignore_errors=True)  # an earlier sweep renamed it already
                if not d.exists():
                    removed.append(d)
                continue
            if not _is_ours(d, dedicated):
                continue
            lock = d / RUN_LOCK
            if lock.exists():
                lock.unlink()  # PermissionError while that instance runs -> skip
            elif now - d.stat().st_mtime < STALE_MIN_AGE:
                continue  # may be a launch that is still extracting
            tomb = d.with_name(d.name + ".stale")
            d.rename(tomb)  # fails while any file inside is in use
        except OSError:
            continue
        shutil.rmtree(tomb, ignore_errors=True)
        removed.append(d)
    return removed


def _bundle_dir() -> Path | None:
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if getattr(sys, "frozen", False) and meipass else None


def _process_created(pid: int | None = None) -> float | None:
    """Creation time (epoch seconds) of a process, or of this one when pid is None (Windows only)."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32")
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.GetCurrentProcess() if pid is None else k32.OpenProcess(0x1000, False, pid)
        if not h:
            return None
        times = [wintypes.FILETIME() for _ in range(4)]
        ok = k32.GetProcessTimes(h, *(ctypes.byref(t) for t in times))
        if pid is not None:
            k32.CloseHandle(h)
        if not ok:
            return None
        ft = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        return (ft - 116444736000000000) / 1e7
    except (AttributeError, OSError):
        return None


def boot_times(main_at: float, ready_at: float | None = None) -> dict[str, float | None]:
    """Where start-up time goes in the onefile exe: bootloader extraction (parent start -> this
    process), Python start-up (-> main) and app start (main -> listening)."""
    own = _process_created()
    parent = _process_created(os.getppid()) if getattr(sys, "frozen", False) else None
    r = lambda v: round(v, 2) if v is not None else None  # noqa: E731
    return {
        "extract_s": r(own - parent) if own and parent and own >= parent else None,
        "python_start_s": r(main_at - own) if own else None,
        "app_start_s": r(ready_at - main_at) if ready_at else None,
    }


# ---- single instance --------------------------------------------------------------------------------

def _no_proxy_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def read_session(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("port") or not data.get("token"):
        return None
    return data


def session_alive(sess: dict[str, Any], timeout: float = 2.0) -> bool:
    """True when a DocAssist server answers /api/health on the recorded port with the recorded token."""
    try:
        port = int(sess["port"])
    except (KeyError, TypeError, ValueError):
        return False
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/health", headers={"X-DA-Token": str(sess["token"])})
    try:
        with _no_proxy_opener().open(req, timeout=timeout) as r:
            body = json.loads(r.read().decode("utf-8"))
        return r.status == 200 and bool(body.get("ok"))
    except (OSError, ValueError):
        return False


def write_session(path: Path, port: int, token: str) -> dict[str, Any]:
    data = {"pid": os.getpid(), "port": port, "token": token, "version": __version__,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return data


def remove_session(path: Path) -> None:
    """Remove session.json only when it is ours (another instance may have replaced it)."""
    sess = read_session(path)
    if sess is not None and sess.get("pid") != os.getpid():
        return
    try:
        path.unlink()
    except OSError:
        pass


# ---- port -------------------------------------------------------------------------------------------

def port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        if probe.connect_ex((host, port)) == 0:
            return False  # something answers there
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            if os.name == "nt":
                s.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", 0xFFFFFFFB), 1)
            s.bind((host, port))
        except OSError:
            return False
    return True


def choose_port(host: str, wanted: int, free: Callable[[str, int], bool] = port_free) -> int | None:
    """The wanted port, else (only for the default 8765) the first free one in 8766-8785."""
    if free(host, wanted):
        return wanted
    if wanted != DEFAULT_PORT:
        return None
    for p in FALLBACK_PORTS:
        if free(host, p):
            return p
    return None


# ---- children safety net -----------------------------------------------------------------------------

def _descendants_in(root_dir: Path) -> list[tuple[int, str]]:
    """(pid, image path) of our descendant processes whose executable lives under root_dir."""
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    parent_of: dict[int, int] = {}
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            parent_of[e.th32ProcessID] = e.th32ParentProcessID
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    me = os.getpid()
    mine = set()
    for pid in parent_of:
        seen, cur = set(), pid
        while cur in parent_of and cur not in seen and cur != 0:
            seen.add(cur)
            cur = parent_of[cur]
            if cur == me:
                mine.add(pid)
                break
    out = []
    root = str(Path(root_dir).resolve()).lower()
    for pid in mine:
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) and buf.value.lower().startswith(root):
                out.append((pid, buf.value))
        finally:
            k32.CloseHandle(h)
    return out


def end_bundled_children(bundle: Path | None) -> int:
    """After shutdown: end leftover node/llama processes that we started from our own bundle folder
    (they would keep extraction files locked). Never touches anything outside that folder."""
    if bundle is None or os.name != "nt":
        return 0
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    ended = 0
    for pid, image in _descendants_in(bundle):
        h = k32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if h:
            if k32.TerminateProcess(h, 1):
                ended += 1
                log.warning("ended leftover child %s (%s)", pid, image)
            k32.CloseHandle(h)
    return ended


# ---- model state lines ------------------------------------------------------------------------------

MODEL_LINES = {
    "starting": "판정 모델: 준비 중입니다. 그동안 넣은 자료의 모델 판정 항목은 준비가 끝나면 이어서 판정합니다.",
    "ready": "판정 모델: 준비되었습니다.",
    "not_installed": "판정 모델: 설치되어 있지 않습니다. 모델 판정 항목은 판단 유보로 두고 담당자가 확인합니다.",
    "offline": "판정 모델: 꺼져 있습니다. 화면 아래 «자세히»에서 켤 수 있습니다.",
    "error": "판정 모델: 켜지 못했습니다. 모델 판정 항목은 판단 유보로 둡니다.",
    "blocked": "판정 모델: 주소가 이 PC 밖을 가리켜 쓰지 않습니다.",
}
# DOCASSIST_MODEL_BACKGROUND=0: model items are judged during the upload, so early ones are held
STARTING_SYNC_LINE = "판정 모델: 준비 중입니다. 준비되기 전에 넣은 자료의 모델 판정 항목은 판단 유보로 둡니다."


def _watch_model(stop: threading.Event, logs_dir: Path) -> None:
    from . import model_queue, model_server

    printed, seen_error, fallback_said = None, False, False
    deadline = time.monotonic() + 900
    while not stop.is_set() and time.monotonic() < deadline:
        try:
            st = model_server.manager.status()
        except Exception:  # noqa: BLE001 - status is advisory
            st = {"state": "error"}
        state = st.get("state")
        if st.get("cpu_fallback") and not fallback_said:
            say(f"판정 모델: {model_server.GPU_FAIL_MSG}")
            fallback_said = True
        # a failed GPU start is restarted on the CPU right away, so an error counts only on its 2nd poll
        if state == "error" and not seen_error:
            seen_error = True
        else:
            seen_error = seen_error and state == "error"
            if state != printed:
                line = MODEL_LINES.get(state)
                if state == "starting" and not model_queue.enabled():
                    line = STARTING_SYNC_LINE
                if line:
                    say(line + (f" 기록: {logs_dir / 'llama-server.log'}" if state == "error" else ""))
                printed = state
        if state in ("ready", "not_installed", "blocked") or (state == "offline" and not st.get("managed")):
            return
        if state == "error" and printed == "error":
            return
        stop.wait(1.0)


# ---- main -------------------------------------------------------------------------------------------

def _self_test(args: list[str]) -> int:
    try:
        from . import selftest  # provided by the self-check stream; may be absent in older builds
    except ImportError:
        say("자체 점검 기능이 이 배포본에 들어 있지 않습니다. 최신 DocAssist 배포본을 받아 다시 실행하세요.")
        return 2
    return int(selftest.main(args) or 0)


def _open_browser(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001 - the address is printed anyway
        pass


def _install_close_handler(on_close: Callable[[], None]) -> Any:
    """Console window closed / logoff / shutdown: run quick cleanup (the onefile parent gives us
    about half a second before it ends this process)."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

        def handler(ctrl: int) -> bool:
            if ctrl in (2, 5, 6):  # CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT
                try:
                    on_close()
                except Exception:  # noqa: BLE001
                    pass
            return False  # let the default handler (and uvicorn's Ctrl+C handling) run

        cb = handler_type(handler)
        ctypes.windll.kernel32.SetConsoleCtrlHandler(cb, True)
        return cb  # keep a reference alive
    except (AttributeError, OSError):
        return None


def _warm_document_engine() -> None:
    """Run node + kordoc once while the server starts. The onefile build extracts node.exe afresh on
    every launch and antivirus scans it on first use; doing that here keeps it off the first page
    load (GET /api/health also runs kordoc)."""
    from . import kordoc_bridge

    t = time.perf_counter()
    ok = kordoc_bridge.available()
    log.info("document engine warm-up %.1f s (ok=%s)", time.perf_counter() - t, ok)


def _stop_queue() -> None:
    from . import model_queue

    model_queue.disable(timeout=0)


def register_queue_hooks() -> None:
    """Start/stop hooks of the model queue, registered after every module's own hooks.

    Background mode (default): model items are judged in the background, so a case opens after the rules
    (CPU-only PC: the model takes 10-35 s per case). On start the model server has been launched before cases
    left pending are queued again (the worker waits while it loads); on quit the worker stops before the model
    server does (shutdown runs in reverse).
    DOCASSIST_MODEL_BACKGROUND=0: items are judged during the upload, and items an earlier session left
    판정 중 become 판단 유보 for a person at start (model_queue.settle_leftovers)."""
    from . import hooks, model_queue

    if model_queue.wanted():
        hooks.on_startup(model_queue.enable)
        hooks.on_shutdown(_stop_queue)
    else:
        hooks.on_startup(model_queue.settle_leftovers)


def serve(no_browser: bool, main_at: float | None = None) -> int:
    from .config import get_settings

    main_at = time.time() if main_at is None else main_at

    s = get_settings()
    try:
        s.ensure_dirs()
        s.logs_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        say(f"자료 폴더를 만들지 못했습니다: {s.home}")
        say("DocAssist 폴더를 쓸 수 있는 곳(예: 바탕화면)으로 옮긴 뒤 다시 실행하세요.")
        return 1
    _setup_logging(s.logs_dir)
    # background threads: errors go to the log file, never as a traceback into the console
    threading.excepthook = lambda a: log.error("error in thread %s: %s", getattr(a.thread, "name", "?"),
                                               safelog.describe(a.exc_value))
    log.info("DocAssist %s starting (frozen=%s, home=%s)", __version__, getattr(sys, "frozen", False), s.home)

    bundle = _bundle_dir()
    run_lock = _hold_run_lock(bundle) if bundle else None
    if bundle:
        threading.Thread(target=lambda: log.info("swept %s", sweep_stale_extractions(bundle)),
                         name="sweep", daemon=True).start()

    sess = read_session(s.session_file)
    if sess and session_alive(sess):
        say("이미 켜져 있습니다. 화면을 다시 엽니다.")
        say(f"화면이 열리지 않으면 이 주소를 브라우저에 붙여 넣으세요: http://127.0.0.1:{sess['port']}/?t={sess['token']}")
        if not no_browser:
            _open_browser(f"http://127.0.0.1:{sess['port']}/?t={sess['token']}")
        time.sleep(3)
        return 0

    wanted = s.port
    port = choose_port(s.host, wanted)
    if port is None:
        if wanted == DEFAULT_PORT:
            say("8765~8785 포트를 모두 다른 프로그램이 쓰고 있어 켤 수 없습니다. 다른 프로그램을 닫고 다시 실행하세요.")
        else:
            say(f"{wanted} 포트를 다른 프로그램이 쓰고 있어 켤 수 없습니다. 그 프로그램을 닫거나 다른 포트를 지정하세요.")
        return 1
    s.port = port

    import uvicorn

    from . import model_queue, model_server, routes_app
    from .app import create_app

    app = create_app()
    register_queue_hooks()  # after create_app: every module has registered its own hooks
    threading.Thread(target=_warm_document_engine, name="kordoc-warmup", daemon=True).start()
    config = uvicorn.Config(app, host=s.host, port=port, log_config=None, log_level="warning",
                            access_log=False, timeout_graceful_shutdown=30)
    server = uvicorn.Server(config)
    routes_app.set_quit_handler(lambda: setattr(server, "should_exit", True))
    url = f"http://{s.host}:{port}/?t={s.token}"
    stop_watch = threading.Event()

    def on_close() -> None:
        model_queue.disable(timeout=0)  # an answer cut off by the kill below must not be written
        p = model_server.manager.proc
        if p is not None and p.poll() is None:
            p.kill()
        remove_session(s.session_file)

    _KEEP_ALIVE.append(_install_close_handler(on_close))  # the ctypes callback must stay referenced

    def announce() -> None:
        while not server.started and not server.should_exit:
            time.sleep(0.05)
        if server.should_exit:
            return
        write_session(s.session_file, port, s.token)
        boot = boot_times(main_at, time.time())
        routes_app.set_boot_info(boot)
        log.info("listening on %s:%s boot=%s", s.host, port, boot)
        say(f"서류 검토 보조 DocAssist {__version__} 를 켰습니다.")
        if port != wanted:
            say(f"{wanted} 포트를 다른 프로그램이 쓰고 있어 {port} 포트로 켰습니다.")
            say(f"Edge 옆 칸 도우미를 쓰면 도우미 설정의 «프로그램 주소»를 http://127.0.0.1:{port} 로 바꾸세요.")
        say(f"화면이 열리지 않으면 이 주소를 브라우저에 붙여 넣으세요: {url}")
        say(f"자료 폴더: {s.home}")
        say("이 창을 닫으면 프로그램이 꺼집니다.")
        if not no_browser:
            _open_browser(url)
        _watch_model(stop_watch, s.logs_dir)

    threading.Thread(target=announce, name="announce", daemon=True).start()
    try:
        server.run()
    except SystemExit:  # uvicorn exits this way when it cannot open the port
        if not server.started:
            say(f"{port} 포트를 열지 못했습니다. 잠시 뒤 DocAssist.exe 를 다시 실행하세요.")
            return 1
    finally:
        stop_watch.set()
        remove_session(s.session_file)
        ended = end_bundled_children(bundle)
        if ended:
            log.warning("ended %d leftover child process(es)", ended)
        if run_lock is not None:
            run_lock.close()
        log.info("DocAssist stopped")
    say("프로그램을 껐습니다. 다시 쓰려면 DocAssist.exe 를 실행하세요.")
    return 0 if server.started else 1


def main(argv: list[str] | None = None) -> int:
    from . import netguard

    netguard.install()  # loopback-only network guard, before anything else runs (self-test included)
    main_at = time.time()
    argv = list(sys.argv[1:] if argv is None else argv)
    if getattr(sys, "frozen", False):
        warnings.simplefilter("ignore")  # library deprecation notes are for developers, not the console
    _console_setup()
    if argv and argv[0] == "self-test":
        return _self_test(argv[1:])
    ap = argparse.ArgumentParser(prog="DocAssist", description="서류 검토 보조 로컬 서버")
    ap.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않음")
    args, unknown = ap.parse_known_args(argv)  # a stray argument must not end in an English usage error
    try:
        if unknown:
            log.info("ignored arguments: %s", unknown)
        return serve(args.no_browser, main_at)
    except KeyboardInterrupt:
        return 0
    except Exception as e:  # noqa: BLE001 - never show a traceback to the user
        log.error("unexpected error: %s", safelog.describe(e))
        try:
            from .config import get_settings

            where = get_settings().logs_dir / "app.log"
        except Exception:  # noqa: BLE001
            where = Path("DocAssist_data") / "logs" / "app.log"
        say("예상하지 못한 문제로 프로그램을 켜지 못했습니다. 창을 닫고 DocAssist.exe 를 다시 실행하세요.")
        say(f"계속되면 이 기록 파일을 담당자에게 전달하세요: {where}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
