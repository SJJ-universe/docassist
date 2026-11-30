"""S3-net: the live offline chip and the «외부 접속 차단 기록» list, in a real browser, against a real
`python -m docassist` server whose own guard refuses the deliberate attempts (POST /api/netguard/probe)."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "net-ui-token"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _call(url: str, method: str = "GET") -> dict:
    req = urllib.request.Request(url, method=method, headers={"X-DA-Token": TOKEN}, data=b"" if method == "POST" else None)
    with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - loopback only
        return json.loads(r.read().decode("utf-8"))


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    home = tmp_path_factory.mktemp("netuihome")
    port = _free_port()
    env = {**os.environ, "DOCASSIST_HOME": str(home), "DOCASSIST_PORT": str(port), "DOCASSIST_TOKEN": TOKEN,
           "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen([sys.executable, "-m", "docassist", "--no-browser"], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 40
    while time.time() < deadline:
        try:
            if _call(f"{base}/api/health")["ok"]:
                break
        except OSError:
            time.sleep(0.3)
    else:
        proc.terminate()
        pytest.fail("server did not start: " + proc.stdout.read().decode("utf-8", "replace")[-800:])
    yield base, home
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        b = None
        for kwargs in ({}, {"channel": "msedge"}):
            try:
                b = p.chromium.launch(**kwargs)
                break
            except Exception:  # noqa: BLE001 - try the next browser
                continue
        if b is None:
            pytest.skip("no Chromium or Edge available for Playwright")
        yield b
        b.close()


def test_chip_is_live_and_lists_blocked_attempts(server, browser):
    base, home = server
    st = _call(f"{base}/api/netguard")
    assert st["installed"] and st["blocked_total"] == 0 and st["proactor_patched"]

    pg = browser.new_page(viewport={"width": 1400, "height": 900})
    pg.goto(f"{base}/?t={TOKEN}")
    chip = pg.locator("#offline-chip")
    sync_api.expect(chip).to_have_text("오프라인 · 외부 전송 0건")

    res = _call(f"{base}/api/netguard/probe", "POST")  # deliberate attempts inside the server process
    assert res["ok"], res["results"]
    n = res["status"]["blocked_total"]
    assert n >= 10

    pg.reload()
    sync_api.expect(chip).to_have_text(f"오프라인 · 외부 전송 0건 · 외부 접속 시도 {n}건 차단")
    title = chip.get_attribute("title") or ""
    assert "최근 차단" in title and ("1.1.1.1:443" in title or "example.com" in title)
    pg.locator("#advanced summary").click()
    items = pg.locator("#net-log li")
    sync_api.expect(items.first).to_be_visible()
    assert items.count() == 10
    assert "프로그램 안에서 막았습니다" in pg.locator("#net-log").inner_text()
    pg.close()

    log = home / "logs" / "netguard.log"
    lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert sum(1 for x in lines if x.get("result") == "blocked") >= n
