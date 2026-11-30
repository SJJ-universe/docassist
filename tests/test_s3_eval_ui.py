"""S3: the «비교평가(평가용)» block in a real browser — name, first-open beat, Korean export file name.

Starts its own `python -m docassist` on a free loopback port with a temporary data folder (stopped by its
handle at the end) and drives it with headless Chromium or Edge. Skipped without Playwright or a browser."""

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
TOKEN = "eval-ui-token"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"X-DA-Token": TOKEN})
    with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310 - loopback only
        return json.loads(r.read().decode("utf-8"))


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    home = tmp_path_factory.mktemp("evaluihome")
    port = _free_port()
    env = {**os.environ, "DOCASSIST_HOME": str(home), "DOCASSIST_PORT": str(port), "DOCASSIST_TOKEN": TOKEN,
           "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen([sys.executable, "-m", "docassist", "--no-browser"], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 40
    while time.time() < deadline:
        try:
            if _get(f"{base}/api/health")["ok"]:
                break
        except OSError:
            time.sleep(0.3)
    else:
        proc.terminate()
        pytest.fail("server did not start: " + proc.stdout.read().decode("utf-8", "replace")[-800:])
    yield base
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


def test_reviewer_block_records_first_open_and_exports(server, samples):
    base = server
    with sync_api.sync_playwright() as p:
        browser = None
        for kwargs in ({}, {"channel": "msedge"}):
            try:
                browser = p.chromium.launch(**kwargs)
                break
            except Exception:  # noqa: BLE001 - try the next browser
                continue
        if browser is None:
            pytest.skip("no Chromium or Edge available for Playwright")
        page = browser.new_page(viewport={"width": 1600, "height": 960}, accept_downloads=True)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"{base}/?t={TOKEN}")
        page.wait_for_selector("#eval-block", state="attached")
        assert not page.locator("#eval-block").is_visible()          # folded away behind «자세히»
        page.click("#advanced summary")
        assert "꺼짐" in page.inner_text("#eval-status")
        page.fill("#eval-name", "담당자UI")
        with page.expect_response(lambda r: r.url.endswith("/api/eval/reviewer") and r.request.method == "POST"):
            page.click("#eval-save")
        page.wait_for_function("document.getElementById('eval-status').textContent.includes('기록 중')")
        shots = os.environ.get("DOCASSIST_SHOT_DIR")  # optional: save screenshots for the docs
        if shots:
            page.locator("#advanced").screenshot(path=str(Path(shots) / "eval_block.png"))

        with page.expect_response(lambda r: "/api/ingest" in r.url, timeout=180_000):
            page.set_input_files("#file-input", str(samples["case_0802"]))
        page.click("#summary-detail", timeout=60_000)  # a case opens on its summary; «전체 보기» shows the table
        page.wait_for_selector(".rv-tr[data-item='B-02']", timeout=60_000)
        # the real app judges model items in the background, and the export waits until none is 판정 중
        page.wait_for_function("() => !DA.hasPending(DA.state.data)", timeout=60_000)
        deadline = time.time() + 10
        rec = None
        while time.time() < deadline:
            rec = next((c for c in _get(f"{base}/api/eval/export")["cases"] if c["case_no"] == "2026-0802"), None)
            if rec and rec["first_open"]:
                break
            time.sleep(0.5)
        assert rec and rec["first_open"], "opening the case sends the first beat"

        page.click("#home-btn")
        page.wait_for_selector(".case-item:has-text('2026-0802')")
        if not page.locator("#eval-export").is_visible():
            page.click("#advanced summary")
        with page.expect_download() as dl:
            page.click("#eval-export")
        name = dl.value.suggested_filename
        assert name.startswith("비교평가기록_담당자UI_") and name.endswith(".json")
        data = json.loads(Path(dl.value.path()).read_text(encoding="utf-8"))
        assert data["reviewer"] == "담당자UI" and data["cases"][0]["items"]
        assert errors == []
        browser.close()
