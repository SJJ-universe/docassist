"""S3-net: the observed-run tool (tools/offline_check.py): endpoint classification, the process-tree
monitor on a real child process, and the Korean record. The full run (app + model) is a manual step
documented in docs/OFFLINE_TEST.md."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("offline_check", ROOT / "tools" / "offline_check.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["offline_check"] = mod
    spec.loader.exec_module(mod)
    return mod


oc = _load()


def test_classify_endpoints():
    assert oc.classify({"type": "tcp", "laddr": ["127.0.0.1", 5000], "raddr": ["127.0.0.1", 8765],
                        "status": "ESTABLISHED"}) == "ok"
    assert oc.classify({"type": "tcp", "laddr": ["::1", 5000], "raddr": ["::1", 8765], "status": "ESTABLISHED"}) == "ok"
    assert oc.classify({"type": "tcp", "laddr": ["10.0.0.5", 5000], "raddr": ["40.104.69.50", 443],
                        "status": "SYN_SENT"}) == "external"
    assert oc.classify({"type": "tcp", "laddr": ["127.0.0.1", 8765], "raddr": None, "status": "LISTEN"}) == "ok"
    assert oc.classify({"type": "tcp", "laddr": ["0.0.0.0", 8765], "raddr": None, "status": "LISTEN"}) == "lan_listen"
    assert oc.classify({"type": "udp", "laddr": ["0.0.0.0", 5353], "raddr": None, "status": "NONE"}) == "udp_any"
    assert oc.classify({"type": "udp", "laddr": ["127.0.0.1", 5353], "raddr": None, "status": "NONE"}) == "ok"


def test_monitor_sees_a_child_connection():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    code = (f"import socket, time\ns = socket.create_connection(('127.0.0.1', {port}))\n"
            "time.sleep(1.5)\ns.close()\n")
    child = subprocess.Popen([sys.executable, "-c", code])
    mon = oc.TreeMonitor(child.pid, interval=0.1)
    mon.start()
    try:
        child.wait(timeout=20)
        time.sleep(0.3)
    finally:
        mon.stop()
        srv.shutdown()
        srv.server_close()
    rows = [c for c in mon.conns.values() if c["raddr"] == ["127.0.0.1", port]]
    assert rows and rows[0]["class"] == "ok" and rows[0]["process"].lower().startswith("python")
    assert mon.polls >= 5 and child.pid in mon.procs


def test_record_renders_limits_and_conclusion():
    report = {
        "kind": "docassist-offline-check", "target": "dev", "started": "2026-10-21 10:00:00",
        "finished": "2026-10-21 10:00:20", "seconds": 20.0, "interval": 0.15, "polls": 120, "ok": False,
        "model": {"used": True, "message": "판정 모델 연결됨"},
        "remote_endpoints": ["127.0.0.1:8811", "40.104.69.50:443"],
        "connections": [{"pid": 1, "process": "msedge.exe", "type": "tcp", "laddr": ["10.0.0.5", 1],
                         "raddr": ["40.104.69.50", 443], "status": "ESTABLISHED", "class": "external", "first_seen": 3.0}],
        "external_endpoints": [{}], "processes": [{"pid": 1, "name": "msedge.exe", "first_seen": 2.0, "ppid": 0,
                                                   "offline_flags": False, "type": "browser"}],
        "steps": [], "expected": [], "attempts": [], "blocked": [],
        "conclusion": "결론: 확인 필요 · 이 PC 밖 주소와의 연결 1건.",
    }
    md = oc.render_markdown(report)
    assert md.startswith("# 외부통신 시험기록")
    assert "이 PC 밖 주소와의 연결: **1건**" in md and "40.104.69.50:443" in md
    assert "DNS Client" in md and "샌드박스" in md and "150ms" in md
    assert "네트워크 차단 옵션 없음" in md
    assert md.rstrip().endswith("결론: 확인 필요 · 이 PC 밖 주소와의 연결 1건.")
