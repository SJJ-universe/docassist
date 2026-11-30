"""Shared helpers of the browser tests: an own server process on a free loopback port with a private data folder,
a headless page, and the «one filled button per screen» count. No judgment model is started; fictional data only."""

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

ROOT = Path(__file__).resolve().parent.parent
# decorative pictographs: none may be drawn on any screen
EMOJI = r"[\U0001F000-\U0001FAFF☀-➿⬀-⯿️]"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base: str, path: str, token: str, method: str = "GET", body: dict | None = None, timeout: float = 300) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"X-DA-Token": token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - loopback only
        return json.loads(r.read().decode("utf-8"))


def start_server(home: Path, token: str, extra_env: dict | None = None) -> tuple[subprocess.Popen, str]:
    """`python -m docassist --no-browser` with its own data folder. The caller stops the process it got."""
    port = free_port()
    env = {**os.environ, "DOCASSIST_HOME": str(home), "DOCASSIST_PORT": str(port), "DOCASSIST_TOKEN": token,
           "PYTHONUNBUFFERED": "1", **(extra_env or {})}
    proc = subprocess.Popen([sys.executable, "-m", "docassist", "--no-browser"], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 40
    while time.time() < deadline:
        try:
            if call(base, "/api/health", token, timeout=5)["ok"]:
                return proc, base
        except OSError:
            time.sleep(0.3)
    proc.terminate()
    pytest.fail("server did not start: " + proc.stdout.read().decode("utf-8", "replace")[-800:])


def stop_server(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


def launch(playwright):
    """Headless Chromium, else the installed Edge; the test is skipped when neither starts."""
    for kwargs in ({}, {"channel": "msedge"}):
        try:
            return playwright.chromium.launch(**kwargs)
        except Exception:  # noqa: BLE001 - try the next browser
            continue
    pytest.skip("no Chromium or Edge available for Playwright")


def new_page(browser, width: int = 1600, height: int = 960):
    pg = browser.new_page(viewport={"width": width, "height": height})
    errors: list[str] = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.errors = errors  # type: ignore[attr-defined]
    return pg


def filled_buttons(page) -> list[str]:
    """The filled buttons the screen shows now (class `btn primary`; `btn solid` is the retired dark fill).
    Each screen has exactly one."""
    return page.evaluate("""() => [...document.querySelectorAll('.btn.primary, .btn.solid')]
        .filter((b) => b.offsetParent !== null && getComputedStyle(b).visibility !== 'hidden')
        .map((b) => b.textContent.trim())""")


def settled(base: str, token: str, case_id: str, timeout: float = 180) -> dict:
    """The case once no model item is 판정 중 any more."""
    end = time.time() + timeout
    while True:
        data = call(base, f"/api/cases/{case_id}", token)
        if not data["summary"]["unfinished"]:
            return data
        assert time.time() < end, "model items still pending"
        time.sleep(0.5)
