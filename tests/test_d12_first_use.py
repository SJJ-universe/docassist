"""First-use card: shown once on first open (and again from the «처음 사용 안내» link), one action
(«가상 사례 불러오기» opens a bundled fictional case; not filled, the one filled button of the home screen is
«파일 선택»), a legend of the marks with the app's own labels,
dismissible, remembered in the data folder on this PC. The browser test also checks that the opinion pane shows
why «확정» waits, right where the button is."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from docassist import routes_app

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "docassist" / "web"
TOKEN = "first-use-token"


def test_first_use_state_is_remembered(client):
    assert client.get("/api/app/first-use").json()["show"] is True
    assert client.post("/api/app/first-use", json={"seen": True}).json() == {"show": False}
    assert client.get("/api/app/first-use").json()["show"] is False
    assert client.post("/api/app/first-use", json={"seen": False}).json() == {"show": True}
    assert client.get("/api/app/first-use").json()["show"] is True


@pytest.mark.kordoc
def test_card_loads_one_fictional_case(client, samples, monkeypatch):
    monkeypatch.setattr(routes_app, "samples_dir", lambda: samples["case_0731"].parent)
    r = client.post("/api/app/load-samples?first=1")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["case_ids"]) == 1 and body["open"] == body["case_ids"][0]
    case = client.get(f"/api/cases/{body['open']}").json()
    assert case["case"]["case_no"] == "2026-0731" and len(case["judgments"]) == 14
    again = client.post("/api/app/load-samples?first=1").json()
    assert again["case_ids"] == [] and again["open"] == body["open"]  # loaded once, opened again
    assert len(client.get("/api/cases").json()) == 1


def test_card_markup_has_one_action_and_the_legend():
    js = (WEB / "js" / "app.js").read_text(encoding="utf-8")
    for text in ("처음 사용 안내", "가상 사례 불러오기", "/api/app/first-use", "/api/app/load-samples?first=1",
                 "/api/review/vocab", "fu-legend", "ocr_mark"):
        assert text in js, text
    card = js[js.index("card.innerHTML"):js.index("home.insertBefore(card")]
    assert card.count('id="fu-load"') == 1 and "btn primary" not in card  # one action, and it is not filled
    home = (WEB / "index.html").read_text(encoding="utf-8")
    home = home[home.index('id="view-home"'):home.index('id="view-process"')]
    assert home.count("btn primary") == 1 and 'class="btn primary btn-lg" id="pick-btn"' in home
    assert 'id="guide-btn"' in (WEB / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", js)  # no decorative emoji


# ---- in a real browser ----------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"X-DA-Token": TOKEN})
    with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310 - loopback only
        return json.loads(r.read().decode("utf-8"))


@pytest.fixture(scope="module")
def server_home(tmp_path_factory):
    return tmp_path_factory.mktemp("firstusehome")


@pytest.fixture(scope="module")
def server(server_home, samples):
    home = server_home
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


@pytest.fixture(scope="module")
def page(server):
    sync_api = pytest.importorskip("playwright.sync_api")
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
        pg = browser.new_page(viewport={"width": 1600, "height": 960})
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.errors = errors  # type: ignore[attr-defined]
        yield pg
        browser.close()


def test_card_appears_once_and_loads_the_sample(server, page):
    vocab = _get(f"{server}/api/review/vocab")
    page.goto(f"{server}/?t={TOKEN}")
    card = page.wait_for_selector("#first-use", timeout=20_000)
    assert card.is_visible()
    assert page.locator("#first-use .btn.primary").count() == 0 and page.locator("#fu-load").is_visible()
    assert page.locator("#view-home .btn.primary:visible").all_inner_texts() == ["파일 선택"]
    page.wait_for_selector("#first-use .fu-legend .chip")
    chips = page.locator("#first-use .fu-legend .chip").all_inner_texts()
    assert chips[:4] == [v["label"] for v in vocab["verdicts"]]  # the app's own labels
    assert page.inner_text("#first-use .fu-legend .ocr-mark") == vocab["ocr_mark"]

    page.click("#fu-load")
    page.click("#summary-detail", timeout=180_000)  # a case opens on its summary; «전체 보기» shows the table
    page.wait_for_selector(".rv-tr[data-item='B-02']", timeout=180_000)
    assert "2026-0731" in page.inner_text("#case-title")
    assert _get(f"{server}/api/app/first-use")["show"] is False

    # no model here: the model items end 판단 유보, so the opinion pane says what «확정» waits for, by the button
    page.wait_for_function("() => !DA.hasPending(DA.state.data)", timeout=120_000)
    page.click("#steps button[data-step=opinion]")
    gate = page.wait_for_selector(".op-foot .op-gate", timeout=60_000)
    held = [j for j in page.evaluate("DA.state.data.judgments") if j["verdict"] == "defer" and not j["override"]]
    assert held, "without a model the model items are held"
    assert f"판단 유보 {len(held)}건" in gate.inner_text() and "담당자 판단을 넣은 뒤 확정하세요" in gate.inner_text()
    assert page.locator(".op-foot .op-confirm").is_disabled()

    # back home and on the next open: the card stays away
    page.click("#home-btn")
    page.wait_for_selector(".case-item")
    assert page.locator("#first-use").count() == 0
    page.goto(f"{server}/")
    page.wait_for_selector(".case-item")
    page.wait_for_load_state("networkidle")
    assert page.locator("#first-use").count() == 0

    # the small link brings it back
    page.click("#guide-btn")
    page.wait_for_selector("#first-use .fu-legend", timeout=10_000)
    page.click("#fu-close")
    assert page.locator("#first-use").count() == 0
    assert page.errors == []  # type: ignore[attr-defined]


# ---- what the screen draws, in a real browser ------------ ------------------------------------

def _upload(server: str, path: Path) -> list[str]:
    import httpx

    with open(path, "rb") as f:
        r = httpx.post(f"{server}/api/ingest", files=[("files", (path.name, f, "application/zip"))],
                       headers={"X-DA-Token": TOKEN}, timeout=600)
    assert r.status_code == 200, r.text
    return r.json()["case_ids"]


def _call(server: str, method: str, path: str, body: dict | None = None) -> dict:
    import httpx

    r = httpx.request(method, f"{server}{path}", json=body, headers={"X-DA-Token": TOKEN}, timeout=300)
    assert r.status_code == 200, r.text
    return r.json()


def _settled(server: str, cid: str, timeout: float = 180) -> dict:
    end = time.time() + timeout
    while True:
        data = _get(f"{server}/api/cases/{cid}")
        if not data["summary"]["unfinished"]:
            return data
        assert time.time() < end, "model items still pending"
        time.sleep(0.5)


def test_scanned_values_are_marked_on_screen(server, page, edge_bundle):
    """RB-15: the OCR mark was only looked for in the JavaScript source. Here it is drawn: on the evidence
    link of the held item, on the value list and on the block of the scanned certificate (fixture 2026-7101)."""
    ids = _upload(server, edge_bundle)
    cid = next(c for c in ids if _get(f"{server}/api/cases/{c}")["case"]["case_no"] == "2026-7101")
    data = _settled(server, cid)
    ins = next(d for d in data["documents"] if d["doc_type"] == "insurance")
    page.goto(f"{server}/?t={TOKEN}#case={cid}")
    page.click("#summary-detail", timeout=60_000)  # a case opens on its summary; «전체 보기» shows the table
    row = page.wait_for_selector(".rv-tr[data-item='C-03']", timeout=60_000)
    assert "스캔 값 대조 필요" in row.inner_text()
    assert page.locator(".rv-tr[data-item='C-03'] .rv-ev .ocr-mark").count() >= 1
    page.click(f".rv-file[data-doc='{ins['id']}']")
    page.wait_for_selector(".rv-blk.ocr .ocr-mark", timeout=30_000)
    marked = page.locator(".rv-val.ocr .ocr-mark")
    marked.first.wait_for(timeout=30_000)
    assert marked.count() >= 1 and marked.first.inner_text() == _get(f"{server}/api/review/vocab")["ocr_mark"]
    assert page.errors == []  # type: ignore[attr-defined]


def test_outdated_case_is_judged_again_and_old_notes_are_acknowledged_on_screen(server, server_home, page, samples):
    """C-b and C-h from the screen: a replaced criteria table makes the case outdated; the banner and the gate
    offer «다시 판정»; a note written before that needs «문구 확인함»; then «확정» opens."""
    import yaml

    cid = _upload(server, samples["case_0802"])[0]
    data = _settled(server, cid)
    for j in data["judgments"]:
        if j["verdict"] == "defer" and not j["override"]:
            _call(server, "POST", f"/api/judgments/{j['id']}/override", {"verdict": "defer", "note": "원문 확인 · 유보 유지"})
    v1 = _call(server, "POST", f"/api/cases/{cid}/opinion/draft")["opinion"]
    items = [{k: it.get(k) for k in ("kind", "head", "body", "item_ids", "missing")} for it in v1["items"]]
    items.append({"kind": "note", "head": "[참고]", "body": "기관 담당자와 통화함", "item_ids": [], "missing": []})
    v2 = _call(server, "PUT", f"/api/cases/{cid}/opinion", {"items": items, "base_version": v1["version"]})["opinion"]
    assert v2["confirm_gate"]["ok"], v2["confirm_gate"]
    src = ROOT / "docassist" / "criteria" / "example_event_v0.yaml"
    table = yaml.safe_load(src.read_text(encoding="utf-8"))
    table["version"] = "0-dev-reviewed"
    override = server_home / "criteria" / src.name
    override.parent.mkdir(exist_ok=True)
    override.write_text(yaml.safe_dump(table, allow_unicode=True, sort_keys=False), encoding="utf-8")
    try:
        assert _get(f"{server}/api/cases/{cid}")["freshness"]["ok"] is False
        page.goto(f"{server}/?t={TOKEN}#case={cid}")
        banner = page.wait_for_selector("#case-banner [data-act=rejudge]", timeout=60_000)
        assert banner.is_visible() and "이전 기준표" in page.inner_text("#case-banner")
        page.click("#steps button[data-step=opinion]")
        page.wait_for_selector(".op-gate .op-rejudge", timeout=60_000)
        assert page.locator(".op-foot .op-confirm").is_disabled()
        page.click(".op-gate .op-rejudge")
        page.wait_for_selector(".op-gate .op-rejudge", state="detached", timeout=120_000)
        ack = page.wait_for_selector(".op-gate .op-ack", timeout=120_000)
        assert "[참고]" in page.inner_text(".op-gate")
        assert page.locator("#case-banner [data-act=rejudge]").count() == 0
        ack.click()
        page.wait_for_selector(".op-foot .op-confirm:not([disabled])", timeout=60_000)
        assert _get(f"{server}/api/cases/{cid}/opinion")["opinion"]["confirm_gate"]["ok"] is True
    finally:
        override.unlink()
    assert page.errors == []  # type: ignore[attr-defined]


# ---- what the reviewer saw is what gets confirmed ------------------------ -----------------------

def test_confirm_from_a_screen_drawn_before_a_change_is_refused_and_the_screen_reloads(server, page, samples):
    """D-1 (RA-4) in a real browser: the opinion pane sends the fingerprint of the judgments it shows. Another
    window records a decision after the screen was drawn (verdict and draft text unchanged, so nothing is stale);
    «확정» is refused with «화면을 연 뒤 판정이 바뀌었습니다 …», the screen reloads, and «확정» then succeeds."""
    cid = _upload(server, samples["case_0802"])[0]
    data = _settled(server, cid)
    for j in data["judgments"]:
        if j["verdict"] == "defer" and not j["override"]:
            _call(server, "POST", f"/api/judgments/{j['id']}/override", {"verdict": "defer", "note": "원문 확인 · 유보 유지"})
    v1 = _call(server, "POST", f"/api/cases/{cid}/opinion/draft")["opinion"]
    items = [{k: it.get(k) for k in ("kind", "head", "body", "item_ids", "missing")} for it in v1["items"]]
    items.append({"kind": "note", "head": "[참고]", "body": "기관 담당자와 통화함", "item_ids": [], "missing": []})
    v2 = _call(server, "PUT", f"/api/cases/{cid}/opinion", {"items": items, "base_version": v1["version"]})["opinion"]
    assert v2["confirm_gate"]["ok"], v2["confirm_gate"]
    page.goto(f"{server}/?t={TOKEN}#case={cid}")
    page.click("#summary-detail", timeout=60_000)  # a case opens on its summary; «전체 보기» shows the table
    page.wait_for_selector(".rv-table", timeout=60_000)
    page.click("#steps button[data-step=opinion]")
    page.wait_for_selector(".op-foot .op-confirm:not([disabled])", timeout=60_000)
    met = next(j for j in _get(f"{server}/api/cases/{cid}")["judgments"] if j["verdict"] == "met")
    _call(server, "POST", f"/api/judgments/{met['id']}/override", {"verdict": "met", "note": "다른 창: 원문 대조 확인"})
    now = _get(f"{server}/api/cases/{cid}")["seen"]
    page.click(".op-foot .op-confirm")
    page.wait_for_selector("#toast:has-text('화면을 연 뒤 판정이 바뀌었습니다')", timeout=30_000)
    assert _get(f"{server}/api/cases/{cid}/opinion")["opinion"]["status"] == "draft"
    refused = [a for a in _get(f"{server}/api/audit?case_id={cid}") if a["action"] == "opinion.confirm_refused"]
    assert refused and refused[0]["detail"]["reasons"] == ["changed"]
    page.wait_for_function(f"window.DA && DA.state.data && DA.state.data.seen === '{now}'", timeout=30_000)
    page.wait_for_selector(".op-foot .op-confirm:not([disabled])", timeout=60_000)
    page.click(".op-foot .op-confirm")  # nearby: the reloaded screen confirms
    page.wait_for_selector(".op-foot .op-confirm:has-text('확정됨')", timeout=120_000)
    assert _get(f"{server}/api/cases/{cid}/opinion")["opinion"]["status"] == "confirmed"
    assert page.errors == []  # type: ignore[attr-defined]
