"""S2a: model server manager (lookup, status, no takeover of foreign servers) and its API."""

from __future__ import annotations

import socket
from pathlib import Path

from docassist import config, llm, model_server

from .test_s2a_llm import FakeLLM, free_port


def test_lookup_uses_env_paths(tmp_path, monkeypatch):
    exe = tmp_path / "llama" / "b1-cuda" / "llama-server.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    gguf = tmp_path / "models" / "tiny.gguf"
    gguf.parent.mkdir()
    gguf.write_bytes(b"GGUF")
    monkeypatch.setenv("DOCASSIST_LLAMA_BIN", str(exe))
    monkeypatch.setenv("DOCASSIST_LLAMA_GGUF", str(gguf))
    assert model_server.find_binary() == exe
    assert model_server.find_model() == gguf
    monkeypatch.setenv("DOCASSIST_LLAMA_BIN", str(tmp_path / "missing.exe"))
    assert model_server.find_binary() is None


def test_lookup_prefers_cuda_then_vulkan(tmp_path, monkeypatch):
    monkeypatch.delenv("DOCASSIST_LLAMA_BIN", raising=False)
    root = tmp_path / "app"
    for sub in ("b9-cpu", "b9-vulkan", "b9-cuda13.4"):
        p = root / "vendor" / "llama" / sub / "llama-server.exe"
        p.parent.mkdir(parents=True)
        p.write_bytes(b"")
    monkeypatch.setattr(model_server, "APP_ROOT", root)
    assert model_server.find_binary().parent.name == "b9-cuda13.4"


def test_status_not_installed_without_binary(home, monkeypatch):
    monkeypatch.setenv("DOCASSIST_LLAMA_BIN", str(home / "none.exe"))
    monkeypatch.setenv("DOCASSIST_LLAMA_GGUF", str(home / "none.gguf"))
    config.get_settings().llm_base_url = f"http://127.0.0.1:{free_port()}/v1"
    llm._cache.clear()
    m = model_server.ModelServer()
    st = m.start()
    assert st["state"] == "not_installed" and not st["managed"] and m.proc is None
    assert "판단 유보" in st["message"]


def test_start_never_takes_over_a_foreign_server(home, tmp_path, monkeypatch):
    """A server already answering on the port is used as is; nothing is started or stopped."""
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"")
    gguf = tmp_path / "m.gguf"
    gguf.write_bytes(b"GGUF")
    monkeypatch.setenv("DOCASSIST_LLAMA_BIN", str(exe))
    monkeypatch.setenv("DOCASSIST_LLAMA_GGUF", str(gguf))
    fake = FakeLLM()
    srv, url = fake.serve()
    try:
        config.get_settings().llm_base_url = url
        llm._cache.clear()
        m = model_server.ModelServer()
        st = m.start()
        assert m.proc is None and not st["managed"]
        assert st["state"] == "ready" and st["model_name"] == "m.gguf"
        m.stop()  # no-op: we did not start it
        assert fake.client().health()["ok"]
    finally:
        srv.shutdown()


def test_start_refuses_non_loopback_url(home, monkeypatch):
    config.get_settings().llm_base_url = "http://192.168.0.10:8081/v1"
    m = model_server.ModelServer()
    st = m.start()
    assert m.proc is None and st["state"] == "blocked"


def test_autostart_can_be_disabled(monkeypatch):
    called = []
    monkeypatch.setenv("DOCASSIST_MODEL_AUTOSTART", "0")
    monkeypatch.setattr(model_server.manager, "start", lambda *a, **k: called.append(1))
    model_server.autostart()
    assert called == []


def test_model_status_api(client, monkeypatch, home):
    monkeypatch.setenv("DOCASSIST_LLAMA_BIN", str(home / "none.exe"))
    config.get_settings().llm_base_url = f"http://127.0.0.1:{free_port()}/v1"
    llm._cache.clear()
    r = client.get("/api/model/status")
    assert r.status_code == 200
    body = r.json()
    assert body["state"] in ("not_installed", "offline")
    assert body["threshold"] == 0.8 and body["url"].startswith("http://127.0.0.1:")


def test_port_probe():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        assert model_server._port_in_use("127.0.0.1", s.getsockname()[1])
    assert not model_server._port_in_use("127.0.0.1", free_port())


def test_lookup_takes_the_newest_build_by_number(tmp_path, monkeypatch):
    """b12024 is newer than b8793 and b11669 although it sorts before b8793 as text."""
    monkeypatch.delenv("DOCASSIST_LLAMA_BIN", raising=False)
    root = tmp_path / "app"
    for sub in ("b8793-cuda13.4", "b11669-cuda13.4", "b12024-cuda13.4", "b12024-vulkan"):
        p = root / "vendor" / "llama" / sub / "llama-server.exe"
        p.parent.mkdir(parents=True)
        p.write_bytes(b"")
    monkeypatch.setattr(model_server, "APP_ROOT", root)
    assert model_server.find_binary().parent.name == "b12024-cuda13.4"


def test_server_command_switches_thinking_off(tmp_path):
    args = model_server._command(tmp_path / "llama-server.exe", tmp_path / "m.gguf", "127.0.0.1", 8081, 99, "4096", "local-judge")
    assert args[args.index("--reasoning") + 1] == "off"
    assert args[args.index("--cache-ram") + 1] == "0"  # no RAM prompt cache (canonical prefix reuse)


def test_cpu_build_is_told_by_a_whole_name_part():
    """The pilot build («b12024-cpu») is CPU-only; «cpu» inside a longer word does not count."""
    def is_cpu(folder: str) -> bool:
        return model_server.is_cpu_build(Path("C:/app/vendor/llama") / folder / "llama-server.exe")

    assert is_cpu("b12024-cpu") and is_cpu("llama-b12024-bin-win-cpu-x64") and is_cpu("B12024-CPU")
    assert not is_cpu("b12024-vulkan") and not is_cpu("b12024-cuda13.4")
    assert not is_cpu("test_cpu0") and not is_cpu("cpuinfo") and not is_cpu("b9-cpus")
    assert not model_server.is_cpu_build(None)
