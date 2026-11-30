"""Manage the local judgment model server (llama.cpp `llama-server`, MIT).

On app start (hooks.on_startup) the manager looks for a `llama-server.exe` and a `.gguf` model
and, when both exist and the configured model URL is a free loopback port, starts the server on
127.0.0.1 (default 8081). It stops only the process it started (hooks.on_shutdown). On Windows the
child is put in a kill-on-close job object, so it also ends if this program is closed abruptly.

Lookup order
  binary: DOCASSIST_LLAMA_BIN -> <app root>/vendor/llama/**/llama-server.exe
          (a folder whose name contains "cuda" first, then "vulkan", then any other)
  model:  DOCASSIST_LLAMA_GGUF -> first *.gguf in <app root>/models, <exe dir>/models, <home>/models
Options
  DOCASSIST_MODEL_AUTOSTART=0   do not start at app start (the UI can still start it)
  DOCASSIST_LLAMA_NGL           GPU layers (default 99 = all; 0 = CPU only, adds --device none)
  DOCASSIST_LLAMA_GPU_TIMEOUT   seconds a GPU start may take before the CPU fallback (default 60)
  DOCASSIST_LLAMA_CTX           context size (default 4096)

CPU builds: a llama.cpp folder named as a CPU build («b12024-cpu», «llama-b12024-bin-win-cpu-x64») has no GPU
back end, so it always runs CPU-only (-ngl 0 --device none, no GPU watch), whatever DOCASSIST_LLAMA_NGL says.
The pilot distribution bundles only such a build (tools/build_dist.py --llama cpu, the default): the pilot
office PC is fixed to the CPU (owner's decision, 2026-11-01).
"""

from __future__ import annotations

import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import hooks, llm
from .config import APP_ROOT, get_settings

_PREFER = ("cuda", "vulkan")


def find_binary() -> Path | None:
    env = os.environ.get("DOCASSIST_LLAMA_BIN")
    if env:
        p = Path(env)
        return p if p.is_file() else None
    root = APP_ROOT / "vendor" / "llama"
    if not root.is_dir():
        return None
    found = sorted(root.rglob("llama-server.exe")) or sorted(root.rglob("llama-server"))
    found = [p for p in found if p.is_file()]

    def rank(p: Path) -> tuple[int, int, str]:
        """Preferred backend first, then the newest llama.cpp build (b12024 beats b8793 and b11669)."""
        name = str(p.relative_to(root).parent).lower()
        m = re.search(r"b(\d+)", name)
        newest_first = -int(m.group(1)) if m else 0
        for i, key in enumerate(_PREFER):
            if key in name:
                return i, newest_first, str(p)
        return len(_PREFER), newest_first, str(p)

    return min(found, key=rank) if found else None


_CPU_BUILD_RE = re.compile(r"(?:^|[-_.])cpu(?:$|[-_.])")


def is_cpu_build(binary: Path | None) -> bool:
    """True when the binary sits in a CPU build folder: «cpu» as a whole dash/underscore/dot-separated part of
    the folder name (b12024-cpu, llama-b12024-bin-win-cpu-x64), not inside a longer word."""
    return binary is not None and bool(_CPU_BUILD_RE.search(binary.parent.name.lower()))


def model_dirs() -> list[Path]:
    dirs = [APP_ROOT / "models"]
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).resolve().parent / "models")
    dirs.append(get_settings().home / "models")
    return dirs


def find_model() -> Path | None:
    env = os.environ.get("DOCASSIST_LLAMA_GGUF")
    if env:
        p = Path(env)
        return p if p.is_file() else None
    for d in model_dirs():
        if d.is_dir():
            ggufs = sorted(p for p in d.glob("*.gguf") if p.is_file())
            if ggufs:
                return ggufs[0]
    return None


def _target() -> tuple[str, int] | None:
    """(host, port) of the configured model URL when it is loopback, else None."""
    try:
        url = llm.ensure_loopback(get_settings().llm_base_url)
    except llm.NonLoopbackURL:
        return None
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    host = parts.hostname or "127.0.0.1"
    if host == "localhost":  # bind the address the client will try first on this PC
        host = "127.0.0.1"
    return host, port


def _port_in_use(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def _kill_with_parent(proc: subprocess.Popen) -> Any:
    """Windows: assign the child to a job object that kills it when our handle closes."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = EXTENDED()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))  # ExtendedLimitInformation
        handle = k32.OpenProcess(0x0001 | 0x0100, False, proc.pid) if ok else None  # TERMINATE | SET_QUOTA
        assigned = bool(handle) and bool(k32.AssignProcessToJobObject(job, handle))
        if handle:
            k32.CloseHandle(handle)
        if not assigned:
            k32.CloseHandle(job)
            return None
        return job
    except Exception:  # noqa: BLE001 - best effort; stop still ends the process normally
        return None


GPU_FAIL_MSG = "그래픽 카드를 쓰지 못해 CPU로 판정합니다. 판정이 느릴 수 있습니다."
log = logging.getLogger("docassist.model_server")


def _command(binary: Path, model: Path, host: str, port: int, ngl: int, ctx: str, alias: str) -> list[str]:
    args = [str(binary), "-m", str(model), "--host", host, "--port", str(port), "-ngl", str(ngl),
            "-c", ctx, "--alias", alias, "--no-webui", "-np", "1",
            # The judge needs the answer letter as the first token: no thinking block, whatever the model
            # (the request also sends enable_thinking: false). Supported since llama.cpp b8xxx; we ship b12024.
            "--reasoning", "off",
            # no RAM prompt cache: it could restore an older full prompt and break the canonical prefix
            # reuse of llm.choose_letter_reusing (same input, same probabilities)
            "--cache-ram", "0"]
    if ngl == 0:  # CPU only: keep every operation off the GPU as well
        args += ["--device", "none"]
    return args


def _health_ok(host: str, port: int) -> bool:
    """llama-server answers /health with 200 once the model is loaded (503 while loading)."""
    try:
        r = httpx.get(f"http://{host}:{port}/health", timeout=2.0, trust_env=False)
        return r.status_code == 200
    except httpx.HTTPError:
        return False


class ModelServer:
    """Owns at most one llama-server process that this program started.

    GPU first, CPU fallback: when a GPU start (-ngl > 0) exits early or is not ready within
    `gpu_ready_timeout` seconds (DOCASSIST_LLAMA_GPU_TIMEOUT, default 60), the process is stopped
    and started once more with `-ngl 0 --device none`."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self._job: Any = None
        self._log = None
        self.started_at: float | None = None
        self.binary: Path | None = None
        self.model: Path | None = None
        self.last_error: str = ""
        self.cpu_fallback = False
        self.gpu_layers: int | None = None
        self.gpu_ready_timeout = float(os.environ.get("DOCASSIST_LLAMA_GPU_TIMEOUT", "60"))
        self._watch: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def managed(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _release(self) -> None:
        """Close the log file and job handle of a previous (exited) process."""
        if self._log:
            self._log.close()
            self._log = None
        if self._job:
            try:
                import ctypes
                from ctypes import wintypes

                k32 = ctypes.WinDLL("kernel32")
                k32.CloseHandle.argtypes = [wintypes.HANDLE]
                k32.CloseHandle(self._job)
            except Exception:  # noqa: BLE001
                pass
            self._job = None

    def _launch(self, binary: Path, model: Path, host: str, port: int, ngl: int) -> bool:
        """Start the process (caller holds the lock). False when it could not be started."""
        ctx = os.environ.get("DOCASSIST_LLAMA_CTX", "4096")
        args = _command(binary, model, host, port, ngl, ctx, get_settings().llm_model)
        log_dir = get_settings().home / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        self._log = open(log_dir / "llama-server.log", "a", encoding="utf-8", errors="replace")
        self._log.write(f"\n===== start {time.strftime('%Y-%m-%d %H:%M:%S')} ngl={ngl} =====\n")
        self._log.flush()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        env = {k: v for k, v in os.environ.items() if not k.upper().endswith("_PROXY")}
        try:
            self.proc = subprocess.Popen(args, stdout=self._log, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, cwd=str(binary.parent),
                                         creationflags=flags, env=env)
        except OSError as e:
            self.last_error = "판정 모델 서버를 시작하지 못했습니다. 보안 프로그램이 막았는지 담당자에게 확인하고, 계속되면 전송본을 다시 풀어 설치하세요."
            self._log.write(repr(e))
            self._log.close()
            self._log = None
            self.proc = None
            return False
        self._job = _kill_with_parent(self.proc)
        self.started_at = time.time()
        self.gpu_layers = ngl
        self.last_error = ""
        try:
            llm.get_client().reset()
        except llm.NonLoopbackURL:
            pass
        return True

    def start(self, gpu_layers: int | None = None) -> dict[str, Any]:
        with self._lock:
            if self.managed:
                return self.status()
            self._release()
            self.proc = None
            self.cpu_fallback = False
            target = _target()
            binary, model = find_binary(), find_model()
            self.binary, self.model = binary, model
            if target is None:
                self.last_error = "판정 모델 주소가 이 PC 밖을 가리킵니다. 설정의 모델 주소를 127.0.0.1 로 고치세요."
                return self.status()
            if binary is None or model is None:
                self.last_error = ""
                return self.status()
            host, port = target
            if _port_in_use(host, port):
                self.last_error = ""
                return self.status()  # someone else's server answers there; use it, never touch it
            if is_cpu_build(binary):
                ngl = 0  # no GPU back end in this build: CPU only, no GPU watch, no fallback notice
            else:
                ngl = gpu_layers if gpu_layers is not None else int(os.environ.get("DOCASSIST_LLAMA_NGL", "99"))
            if self._launch(binary, model, host, port, ngl) and ngl > 0:
                proc = self.proc
                self._watch = threading.Thread(target=self._watch_gpu, args=(proc, binary, model, host, port),
                                               name="llama-gpu-watch", daemon=True)
                self._watch.start()
            return self.status()

    def _watch_gpu(self, proc: subprocess.Popen, binary: Path, model: Path, host: str, port: int) -> None:
        """Restart once on the CPU when the GPU start dies early or never becomes ready."""
        deadline = time.monotonic() + self.gpu_ready_timeout
        reason = ""
        while True:
            if self.proc is not proc:
                return  # stopped or replaced meanwhile
            code = proc.poll()
            if code is not None:
                reason = f"exited with code {code}"
                break
            if _health_ok(host, port):
                return
            if time.monotonic() >= deadline:
                reason = f"not ready within {self.gpu_ready_timeout:.0f} s"
                break
            time.sleep(0.5)
        with self._lock:
            if self.proc is not proc:
                return
            log.warning("llama-server GPU start failed (%s); restarting on the CPU", reason)
            if self._log:
                self._log.write(f"\n===== GPU start failed ({reason}); restarting with -ngl 0 --device none =====\n")
                self._log.flush()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            self._release()
            self.proc = None
            if _port_in_use(host, port):
                self.last_error = "판정 모델 주소의 포트를 다른 프로그램이 쓰고 있습니다. 프로그램을 다시 켜세요."
                return
            if self._launch(binary, model, host, port, 0):
                self.cpu_fallback = True

    def stop(self) -> None:
        with self._lock:
            p = self.proc
            if p is not None and p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=5)
            self.proc = None
            self.started_at = None
            self._release()

    def status(self) -> dict[str, Any]:
        s = get_settings()
        binary = self.binary or find_binary()
        model = self.model or find_model()
        health: dict[str, Any] = {"ok": False, "state": "offline", "detail": ""}
        url_ok = True
        try:
            client = llm.get_client()
            health = client.health()
        except llm.NonLoopbackURL:
            url_ok = False
        exited = self.proc is not None and self.proc.poll() is not None
        if not url_ok:
            state, msg = "blocked", "판정 모델 주소가 이 PC 밖을 가리켜 사용하지 않습니다. 설정을 127.0.0.1 로 고치세요."
        elif health["state"] == "ready":
            state, msg = "ready", "판정 모델 연결됨 · 이 PC 안에서만 동작"
        elif health["state"] == "loading" or (self.managed and health["state"] == "offline"):
            state, msg = "starting", "판정 모델을 불러오는 중입니다. 잠시 후 다시 판정하세요."
        elif exited:
            state, msg = "error", "판정 모델 서버가 멈췄습니다. «판정 모델 켜기»를 다시 누르고, 계속되면 기록을 확인하세요."
        elif binary is None or model is None:
            state = "not_installed"
            msg = ("판정 모델이 설치되어 있지 않습니다. 모델 판정 항목은 판단 유보로 두고 담당자가 확인합니다."
                   " 모델을 쓰려면 실행 파일 옆 models 폴더에 모델 파일(.gguf)이 있는지 확인하세요.")
        else:
            state, msg = "offline", "판정 모델이 꺼져 있습니다. «판정 모델 켜기»를 누르세요."
        if self.cpu_fallback and state in ("starting", "ready"):
            msg = GPU_FAIL_MSG
        if self.last_error:
            msg = self.last_error
        return {
            "state": state,
            "message": msg,
            "url": s.llm_base_url,
            "model_name": model.name if model else None,
            "binary": binary.parent.name if binary else None,
            "managed": self.managed,
            "pid": self.proc.pid if self.managed else None,
            "started_at": self.started_at,
            "threshold": s.judge_threshold,
            "device": ("cpu" if self.gpu_layers == 0 else "gpu") if self.managed else None,
            "cpu_fallback": self.cpu_fallback,
        }


manager = ModelServer()
# the judge reuses llama-server's prompt cache only on the server started here (see llm.choose_letter_reusing)
llm.set_own_server_check(lambda: manager.managed)


def autostart() -> None:
    if os.environ.get("DOCASSIST_MODEL_AUTOSTART", "1") == "0":
        return
    manager.start()


hooks.on_startup(autostart)
hooks.on_shutdown(manager.stop)
