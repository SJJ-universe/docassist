"""S3-dist: llama-server GPU start that fails or hangs is restarted once on the CPU."""

from __future__ import annotations

import json
import sys
import textwrap
import time
from pathlib import Path

import pytest

from docassist import config, llm, model_server

from .test_s2a_llm import free_port

FAKE = textwrap.dedent(
    """
    import json, os, sys, time
    from http.server import BaseHTTPRequestHandler, HTTPServer
    args = sys.argv[1:]
    with open(os.environ["FAKE_LLAMA_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps(args) + "\\n")
    ngl = args[args.index("-ngl") + 1]
    port = int(args[args.index("--port") + 1])
    if ngl != "0":
        if os.environ.get("FAKE_LLAMA_GPU") == "exit":
            sys.exit(3)          # e.g. no usable GPU driver
        time.sleep(600)          # e.g. stuck initialising the GPU
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"status":"ok"}' if self.path == "/health" else b'{"data":[]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *a):
            pass
    HTTPServer(("127.0.0.1", port), H).serve_forever()
    """
)


@pytest.fixture()
def fake_llama(home, tmp_path, monkeypatch):
    script = tmp_path / "fake_llama_server.py"
    script.write_text(FAKE, encoding="utf-8")
    gguf = tmp_path / "tiny.gguf"
    gguf.write_bytes(b"GGUF")
    calls = tmp_path / "calls.jsonl"
    monkeypatch.setenv("DOCASSIST_LLAMA_BIN", str(script))
    monkeypatch.setenv("DOCASSIST_LLAMA_GGUF", str(gguf))
    monkeypatch.setenv("FAKE_LLAMA_LOG", str(calls))
    monkeypatch.delenv("DOCASSIST_LLAMA_NGL", raising=False)
    orig = model_server._command
    monkeypatch.setattr(model_server, "_command", lambda *a, **k: [sys.executable, *orig(*a, **k)])
    port = free_port()
    config.get_settings().llm_base_url = f"http://127.0.0.1:{port}/v1"
    llm._cache.clear()
    m = model_server.ModelServer()
    m.gpu_ready_timeout = 3
    yield m, calls
    m.stop()
    llm._cache.clear()


def _wait(pred, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.2)
    return False


def _calls(path: Path) -> list[list[str]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.mark.parametrize("gpu_mode", ["exit", "hang"])
def test_gpu_failure_falls_back_to_cpu(fake_llama, monkeypatch, gpu_mode):
    m, calls = fake_llama
    monkeypatch.setenv("FAKE_LLAMA_GPU", gpu_mode)
    first = m.start()  # the GPU process may already have exited here ("exit" mode)
    assert first["model_name"] == "tiny.gguf" and first["binary"] is not None
    assert _wait(lambda: m.status()["state"] == "ready", 30), m.status()
    st = m.status()
    assert m.cpu_fallback and st["cpu_fallback"] and st["device"] == "cpu"
    assert st["message"] == "그래픽 카드를 쓰지 못해 CPU로 판정합니다. 판정이 느릴 수 있습니다."
    seen = _calls(calls)
    assert len(seen) == 2, seen
    gpu, cpu = seen
    assert gpu[gpu.index("-ngl") + 1] == "99" and "--device" not in gpu
    assert cpu[cpu.index("-ngl") + 1] == "0" and cpu[cpu.index("--device") + 1] == "none"
    log = (config.get_settings().home / "logs" / "llama-server.log").read_text(encoding="utf-8")
    assert "GPU start failed" in log and "restarting with -ngl 0 --device none" in log


def test_cpu_request_has_no_fallback(fake_llama, monkeypatch):
    """CPU mode requested up front: no watchdog, no fallback flag, one process."""
    m, calls = fake_llama
    monkeypatch.setenv("DOCASSIST_LLAMA_NGL", "0")
    m.start()
    assert _wait(lambda: m.status()["state"] == "ready", 30)
    time.sleep(m.gpu_ready_timeout + 0.5)
    st = m.status()
    assert not st["cpu_fallback"] and st["device"] == "cpu"
    assert st["message"] == "판정 모델 연결됨 · 이 PC 안에서만 동작"
    assert len(_calls(calls)) == 1


def test_stop_during_gpu_wait_cancels_fallback(fake_llama, monkeypatch):
    m, calls = fake_llama
    monkeypatch.setenv("FAKE_LLAMA_GPU", "hang")
    m.start()
    assert _wait(lambda: len(_calls(calls)) == 1, 15)
    m.stop()
    time.sleep(m.gpu_ready_timeout + 1.0)
    assert m.proc is None and not m.cpu_fallback
    assert len(_calls(calls)) == 1


def test_cpu_build_never_tries_the_gpu(fake_llama, monkeypatch, tmp_path):
    """The pilot distribution bundles a CPU build: one CPU process from the start, even with GPU layers set,
    and no fallback notice (a GPU try would hang here)."""
    m, calls = fake_llama
    cpu_dir = tmp_path / "b12024-cpu"
    cpu_dir.mkdir()
    script = cpu_dir / "llama-server.py"
    script.write_text(FAKE, encoding="utf-8")
    monkeypatch.setenv("DOCASSIST_LLAMA_BIN", str(script))
    monkeypatch.setenv("DOCASSIST_LLAMA_NGL", "99")
    monkeypatch.setenv("FAKE_LLAMA_GPU", "hang")
    first = m.start()
    assert first["binary"] == "b12024-cpu"
    assert _wait(lambda: m.status()["state"] == "ready", 30), m.status()
    time.sleep(m.gpu_ready_timeout + 0.5)
    st = m.status()
    assert st["device"] == "cpu" and not st["cpu_fallback"] and m._watch is None
    assert st["message"] == "판정 모델 연결됨 · 이 PC 안에서만 동작"
    seen = _calls(calls)
    assert len(seen) == 1, seen
    assert seen[0][seen[0].index("-ngl") + 1] == "0" and seen[0][seen[0].index("--device") + 1] == "none"
