"""S3-net: in-process network guard (docassist.netguard).

Every deliberate external attempt here targets 1.1.1.1 / example.com and must be refused by the
audit hook before the operating system sees it. Each test first asserts that the guard is installed
and that its decision for that target is "block", so no attempt can ever run unguarded.
"""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from docassist import netguard, store


@pytest.fixture(autouse=True)
def guard():
    netguard.install()
    assert netguard.installed()
    yield


def _armed(kind: str, host) -> None:
    """Refuse to run an attempt unless the guard would block it (never let a probe leave the PC)."""
    assert netguard.installed() and netguard.would_block(kind, host)


def test_install_is_idempotent():
    assert netguard.install() is False
    st = netguard.status()
    assert st["installed"] and st["installed_at"]


@pytest.mark.parametrize("host,local", [
    ("127.0.0.1", True), ("127.5.6.7", True), ("::1", True), ("[::1]", True), ("localhost", True),
    ("LOCALHOST.", True), ("::ffff:127.0.0.1", True), (None, True), ("", True),
    ("1.1.1.1", False), ("10.0.0.5", False), ("192.168.0.10", False), ("example.com", False),
    ("::ffff:1.1.1.1", False), ("2606:4700::1111", False), ("localhost.example.com", False),
])
def test_local_host_decision(host, local):
    assert netguard.is_local_host(host) is local


def test_bind_decision_treats_wildcard_as_lan():
    assert netguard.would_block("bind", "0.0.0.0")
    assert netguard.would_block("bind", "")
    assert netguard.would_block("bind", "::")
    assert netguard.would_block("bind", "192.168.0.10")
    assert not netguard.would_block("bind", "127.0.0.1")
    assert not netguard.would_block("bind", "::1")


def test_lookup_decision():
    assert netguard.would_block("lookup", "example.com")
    assert netguard.would_block("lookup", socket.gethostname() + ".invalid")
    for h in (None, "", "localhost", "127.0.0.1", "1.1.1.1", "::1"):
        assert not netguard.would_block("lookup", h)  # IP literals need no DNS query


def test_tcp_connect_refused_in_process():
    _armed("connect", "1.1.1.1")
    before = netguard.status()["blocked_total"]
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(2)
        with pytest.raises(netguard.Blocked) as ei:
            s.connect(("1.1.1.1", 443))
    assert isinstance(ei.value, ConnectionRefusedError)
    assert ei.value.kind == "connect" and ei.value.target == "1.1.1.1:443"
    st = netguard.status()
    assert st["blocked_total"] == before + 1
    rec = st["recent"][0]
    assert rec["kind"] == "connect" and rec["target"] == "1.1.1.1:443"
    assert rec["caller"].startswith("tests.test_s3_net_guard:")


def test_connect_ex_and_hostname_connect_refused():
    _armed("connect", "example.com")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        with pytest.raises(netguard.Blocked):
            s.connect_ex(("1.1.1.1", 80))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        with pytest.raises(netguard.Blocked):
            s.connect(("example.com", 443))  # the C layer would resolve the name itself


def test_ipv6_connect_refused():
    if not socket.has_ipv6:
        pytest.skip("no IPv6")
    _armed("connect", "2606:4700::1111")
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
        with pytest.raises(netguard.Blocked):
            s.connect(("2606:4700::1111", 443, 0, 0))


def test_name_resolution_refused():
    _armed("lookup", "example.com")
    with pytest.raises(netguard.Blocked) as ei:
        socket.getaddrinfo("example.com", 443)
    assert isinstance(ei.value, socket.gaierror)
    with pytest.raises(netguard.Blocked):
        socket.gethostbyname("example.com")
    with pytest.raises(netguard.Blocked):
        socket.gethostbyname_ex("example.com")
    with pytest.raises(netguard.Blocked):
        socket.gethostbyaddr("1.1.1.1")
    with pytest.raises(netguard.Blocked):
        socket.getnameinfo(("1.1.1.1", 443), 0)


def test_udp_send_refused():
    _armed("connect", "1.1.1.1")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        with pytest.raises(netguard.Blocked):
            s.sendto(b"\0", ("1.1.1.1", 53))


def test_lan_bind_refused_loopback_bind_allowed():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        with pytest.raises(netguard.Blocked):
            s.bind(("0.0.0.0", 0))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        with pytest.raises(netguard.Blocked):
            s.bind(("", 0))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        assert s.getsockname()[0] == "127.0.0.1"


def test_loopback_traffic_still_works():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):  # noqa: D401
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        port = srv.server_address[1]
        for host in ("127.0.0.1", "localhost"):
            r = httpx.get(f"http://{host}:{port}/", timeout=5, trust_env=False)
            assert r.text == "ok"
        assert socket.getaddrinfo("localhost", port)

        async def aio():
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET / HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
            await writer.drain()
            data = await reader.read()
            writer.close()
            return data

        assert asyncio.run(aio()).endswith(b"ok")
    finally:
        srv.shutdown()
        srv.server_close()


def test_httpx_request_refused_before_dns():
    _armed("lookup", "example.com")
    with httpx.Client(trust_env=False, timeout=5) as c:
        with pytest.raises(httpx.ConnectError) as ei:
            c.get("https://example.com/")
    exc, chain = ei.value, []
    while exc is not None and len(chain) < 10:
        chain.append(exc)
        exc = exc.__cause__ or exc.__context__
    assert any(isinstance(e, netguard.Blocked) for e in chain)


def test_httpx_mock_transport_unaffected():
    t = httpx.MockTransport(lambda r: httpx.Response(200, json={"host": r.url.host}))
    with httpx.Client(transport=t) as c:
        assert c.get("https://example.com/").json() == {"host": "example.com"}


def test_asyncio_proactor_connect_refused():
    _armed("connect", "1.1.1.1")

    async def go():
        await asyncio.wait_for(asyncio.open_connection("1.1.1.1", 443), 5)

    with pytest.raises(netguard.Blocked):
        asyncio.run(go())


def test_browser_open_of_external_url_refused():
    import webbrowser

    _armed("connect", "example.com")
    with pytest.raises(netguard.Blocked):
        webbrowser.open("https://example.com/")


def test_child_programs_are_logged_without_paths_or_scripts(home):
    subprocess.run([sys.executable, "-c", "pass"], check=True)
    st = netguard.status()
    kid = next(c for c in st["children"] if c["program"].lower().startswith("python"))
    assert kid["source"] == "python" and kid["count"] >= 1
    assert kid["last_args"] == ["-c", "(script)"]
    netguard.note_child(r"C:\Program Files\nodejs\node.exe",
                        ["--require", r"C:\Users\someone\app\offline-guard.cjs", r"--out=C:\Users\someone\x.pdf"])
    node = next(c for c in netguard.status()["children"] if c["program"].lower() == "node.exe")
    assert "someone" not in json.dumps(node, ensure_ascii=False)
    assert node["last_args"][1].endswith("offline-guard.cjs")


def test_split_cmdline_matches_windows_rules():
    cmd = subprocess.list2cmdline([r"C:\Program Files\nodejs\node.exe", "-e", 'say("hi there")', r"C:\a b\c.js"])
    assert netguard.split_cmdline(cmd) == [r"C:\Program Files\nodejs\node.exe", "-e", 'say("hi there")',
                                           r"C:\a b\c.js"]


def test_records_flush_to_log_and_audit(home):
    _armed("connect", "1.1.1.1")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        with pytest.raises(netguard.Blocked):
            s.connect(("1.1.1.1", 8443))
    netguard.flush()
    rows = [a for a in store.list_audit() if a["action"] == "net.blocked"]
    assert rows and rows[0]["target"] == "1.1.1.1:8443" and rows[0]["detail"]["kind"] == "connect"
    lines = (home / "logs" / netguard.LOG_NAME).read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[-1])
    assert rec["target"] == "1.1.1.1:8443" and rec["result"] == "blocked" and rec["kind"] == "connect"


def test_ring_buffer_keeps_last_100(home):
    for i in range(netguard.RING_SIZE + 5):
        netguard.record_external("fetch", f"host{i}.example:443", source="node")
    st = netguard.status()
    assert len(st["recent"]) == netguard.RING_SIZE
    assert st["recent"][0]["target"] == f"host{netguard.RING_SIZE + 4}.example:443"
    assert st["recent"][0]["kind"] == "node.fetch"


def test_proxy_variables_removed_at_install(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setenv("LLAMA_ARG_HF_REPO", "someone/model")
    netguard._scrub_env()  # noqa: SLF001 - what install does on first call
    import os

    assert "HTTPS_PROXY" not in os.environ and "LLAMA_ARG_HF_REPO" not in os.environ
    assert {"HTTPS_PROXY", "LLAMA_ARG_HF_REPO"} <= set(netguard.status()["proxy_env_removed"])
    assert os.environ["LLAMA_ARG_OFFLINE"] == "1"  # llama-server inherits its own --offline switch


def test_python_probes_all_blocked(home):
    rows = netguard.probe_python()
    assert [r["name"] for r in rows] == ["py_connect", "py_dns", "py_httpx", "py_asyncio", "py_udp", "py_bind_lan"]
    for r in rows:
        assert r["result"] == "blocked" and r["ok"] and r["recorded"], r


def test_api_netguard_needs_token_and_reports(client):
    from fastapi.testclient import TestClient

    anon = TestClient(client.app)
    assert anon.get("/api/netguard").status_code == 401
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        _armed("connect", "1.1.1.1")
        with pytest.raises(netguard.Blocked):
            s.connect(("1.1.1.1", 443))
    body = client.get("/api/netguard").json()
    assert body["installed"] and body["blocked_total"] >= 1
    assert body["chip"]["text"].startswith("오프라인 · 외부 전송 0건 · 외부 접속 시도 ")
    assert body["recent"][0]["target"] == "1.1.1.1:443"
