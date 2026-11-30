"""Autofill end to end: real server on 127.0.0.1:8773, fictional mock form, Chromium.

  1. content script injected into /mock/apply and driven with the engine's match result;
  2. the unpacked extension in a persistent Chromium context: review screen issues the pairing
     code, the side panel page (opened as a tab) connects, loads, matches and fills.
Both check: values filled, participants flagged with its note, manager contact empty,
consent, login and one-time-code boxes untouched, nothing submitted. The mock form is the only
page this test (or anything else) fills.
"""

from __future__ import annotations

import base64
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

from docassist import config, store
from tests.test_s2b_matching import CODE_LABEL, MOCK_SCAN

sync_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"
# Documentation screenshots are refreshed only on request (DOCASSIST_SAVE_SCREENS=1);
# normal test runs write them to a temp folder so the repo stays clean.
SHOTS = (ROOT / "docs" / "screens" / "v050" / "autofill" if os.environ.get("DOCASSIST_SAVE_SCREENS")
         else Path(tempfile.gettempdir()) / "docassist_screens" / "autofill")
PORT = 8773
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "e2e-token"
H = {"X-DA-Token": TOKEN}


def _port_busy(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    if _port_busy(PORT):
        pytest.skip(f"port {PORT} is in use; close the program using it and run again")
    home = tmp_path_factory.mktemp("e2e_home")

    # seed the fictional case into the server's data folder before it starts
    from tests.test_s2b_matching import seed_case_0731

    prev = config._settings
    config.set_settings(config.Settings(home=home, token=TOKEN))
    try:
        store.init_db()
        seeded = seed_case_0731(home / "fixture_files")
    finally:
        config.set_settings(prev)  # type: ignore[arg-type]

    env = {**os.environ, "DOCASSIST_HOME": str(home), "DOCASSIST_PORT": str(PORT), "DOCASSIST_TOKEN": TOKEN}
    log = open(home / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "docassist", "--no-browser"], cwd=ROOT, env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    try:
        deadline = time.time() + 40
        while True:
            try:
                if httpx.get(f"{BASE}/api/health", headers=H, timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if proc.poll() is not None or time.time() > deadline:
                log.flush()
                raise RuntimeError("server did not start: " + (home / "server.log").read_text("utf-8", "replace"))
            time.sleep(0.3)
        yield {"case_id": seeded["case_id"], "docs": seeded["docs"], "home": home}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


@pytest.fixture(scope="module")
def pw():
    with sync_api.sync_playwright() as p:
        yield p


def _shot(page, name: str, **kw) -> Path:
    SHOTS.mkdir(parents=True, exist_ok=True)
    path = SHOTS / name
    page.screenshot(path=str(path), animations="disabled", **kw)
    return path


def _value(page, sel: str) -> str:
    return page.eval_on_selector(sel, "el => el.value")


def _note(page, sel: str) -> str:
    return page.eval_on_selector(sel, "el => { const b = el.closest('.fld'); const n = b && b.querySelector('.da-af-note');"
                                      " return n ? n.textContent : ''; }")


# Two boxes a web form may carry and the mock form does not: a code sent by text message, named by its
# label, and one named only by its autocomplete hint. Added by the test, never part of the shipped page.
# They go into the application form: inside the login form every control is refused anyway.
ADD_CODE_BOXES = """label => {
  const form = document.querySelector("[data-panel=org] .form");
  const add = (id, text, hint) => {
    const fld = document.createElement("div");
    fld.className = "fld";
    const lab = document.createElement("label");
    lab.className = "lb";
    lab.setAttribute("for", id);
    lab.textContent = text;
    const box = document.createElement("input");
    box.id = id; box.name = id; box.type = "text";
    if (hint) box.setAttribute("autocomplete", hint);
    fld.append(lab, box);
    form.append(fld);
  };
  add("sms_code", label + " 입력", "");
  add("confirm_no", "확인 번호", "one-time-code");
}"""
CODE_BOXES = ("#sms_code", "#confirm_no")


def _assert_filled_mock_form(page, *, kept_org: str | None = None) -> None:
    """Shared checks for both paths."""
    assert _value(page, "#ev_name") == "한마음 가을 축제"
    assert _value(page, "#ev_place") == "가상시 중앙공원 잔디광장"
    assert _value(page, "#ev_type") == "A1"
    assert _value(page, "#staff_cnt") == "4"
    assert (_value(page, "#ev_start"), _value(page, "#ev_end")) == ("2026-10-16", "2026-10-18")
    assert _value(page, "#target") == "시민 누구나"
    assert page.is_checked('input[name="ins_yn"][value="Y"]')
    assert _value(page, "#ins_from") == "2026.09.01" and _value(page, "#ins_to") == "2026.10.17"
    assert _value(page, "#apply_kind") == "CHG"
    assert _value(page, "#org_name") == (kept_org or "가상한마음시민회")

    # participants: filled with the application/plan value and flagged with a note under it
    assert _value(page, "#join_cnt") == "180"
    assert page.get_attribute("#join_cnt", "data-da-state") == "flag"
    assert _note(page, "#join_cnt") == "확인 필요 · 배치표는 150명 기준"
    assert "확인 필요 · 행사일 10. 16.~18. 미포함" in _note(page, "#ins_to")

    # personal data stays empty for the person to type
    assert _value(page, "#manager_tel") == ""
    assert page.get_attribute("#manager_tel", "data-da-state") == "blank"
    assert _note(page, "#manager_tel") == "확신 낮음 → 빈칸 유지 · 직접 입력"

    # attachments: plan attached from the engine, qualification marked 첨부 없음
    assert page.eval_on_selector("#file_plan", "el => Array.from(el.files).map(f => f.name)") == ["행사계획서.hwpx"]
    assert page.eval_on_selector("#file_qual", "el => el.files.length") == 0
    assert _note(page, "#file_qual") == "첨부 없음 · 교육 이수 확인서 자료 없음"

    # untouched: consent, login; nothing submitted, no click events, no events on protected controls
    assert not page.is_checked("#agree_privacy")
    assert _value(page, "#login_id") == "" and _value(page, "#login_pw") == ""
    mock = page.evaluate("window.__mock")
    assert mock["submits"] == 0
    assert not [e for e in mock["events"] if e["type"] in ("click", "submit")]
    assert not [e for e in mock["events"] if e["protected"]]
    assert all(e["type"] in ("input", "change") for e in mock["events"] if not e["trusted"])
    assert page.is_hidden("#mock_msg")
    assert page.url.startswith(f"{BASE}/mock/apply")


def test_content_script_fills_mock_form(server, pw):
    try:
        browser = pw.chromium.launch(headless=True)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"Chromium for Playwright is not installed (python -m playwright install chromium): {e}")
    try:
        page = browser.new_page(viewport={"width": 1240, "height": 900})
        page.goto(f"{BASE}/mock/apply#org")
        page.fill("#org_name", "직접 입력한 기관")        # the person typed this: must be kept
        page.evaluate(ADD_CODE_BOXES, CODE_LABEL)
        page.evaluate("window.__mock.events = []")
        page.add_script_tag(path=str(EXT / "content.js"))
        scan = page.evaluate("DAFill.scan()")
        selectors = {f["selector"] for f in scan["fields"]}
        assert scan["signature"] == "mock-apply-v2"
        assert scan["title"] == MOCK_SCAN["title"]
        assert not selectors & {"#login_id", "#login_pw", "#agree_privacy", "#btn_submit", "#btn_save", *CODE_BOXES}
        for sel in CODE_BOXES:
            assert page.evaluate("sel => DAFill.isProtected(document.querySelector(sel))", sel) is True, sel
        # what the side panel reads from the page is what the engine tests and the self-test stand on
        got = {f["selector"]: f for f in scan["fields"]}
        want = {f["selector"]: f for f in MOCK_SCAN["fields"] if f["selector"] in got}
        assert len(want) == 16 and set(got) == set(want)
        for sel, f in want.items():
            assert (got[sel]["label"], got[sel]["type"]) == (f["label"], f["type"]), sel
        assert {"#ev_name", "#join_cnt", "#manager_tel", 'input[name="ins_yn"]', "#file_plan"} <= selectors
        assert page.evaluate("DAFill.isProtected(document.querySelector('#agree_privacy'))") is True

        m = httpx.post(f"{BASE}/api/autofill/match", headers=H, json={"case_id": server["case_id"], "page": scan})
        assert m.status_code == 200, m.text
        results = m.json()["results"]
        for r in results:
            if r.get("attach"):
                f = httpx.get(f"{BASE}/api/autofill/files/{r['attach']['doc_id']}", headers=H)
                r["attach_data"] = {"filename": r["attach"]["filename"], "type": "application/octet-stream",
                                    "b64": base64.b64encode(f.content).decode()}
        # a hostile plan asking for the consent box, the login and the code boxes is refused
        results.append({"selector": "#agree_privacy", "action": "fill", "value": "on", "type": "checkbox"})
        results.append({"selector": "#login_id", "action": "fill", "value": "x", "type": "text"})
        for sel in CODE_BOXES:
            results.append({"selector": sel, "action": "fill", "value": "123456", "type": "text"})

        outcome = {o["selector"]: o for o in page.evaluate("plan => DAFill.fill(plan)", {"results": results})}
        assert outcome["#org_name"]["status"] == "kept"
        assert outcome["#join_cnt"]["status"] == "filled"
        assert outcome["#manager_tel"]["status"] == "blank"
        assert outcome["#file_plan"]["status"] == "attached"
        assert outcome["#file_qual"]["status"] == "no_attachment"
        assert outcome["#agree_privacy"]["status"] == "refused" and outcome["#login_id"]["status"] == "refused"
        for sel in CODE_BOXES:
            assert outcome[sel]["status"] == "refused" and _value(page, sel) == "", sel
        _assert_filled_mock_form(page, kept_org="직접 입력한 기관")
        page.locator("#tab_event").click()             # the person switches tabs
        _shot(page, "inject-mock-event.png", full_page=True)
    finally:
        browser.close()


def test_extension_side_panel_end_to_end(server, pw, tmp_path):
    try:
        ctx = pw.chromium.launch_persistent_context(
            str(tmp_path / "profile"), channel="chromium", headless=True,
            args=[f"--disable-extensions-except={EXT}", f"--load-extension={EXT}"],
            viewport={"width": 1240, "height": 900},
        )
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"Chromium for Playwright is not installed (python -m playwright install chromium): {e}")
    try:
        sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=15000)
        ext_id = sw.url.split("/")[2]

        # 1. review screen (cookie session) issues the pairing code in «자세히 → 확장 연결»
        review = ctx.new_page()
        review.goto(f"{BASE}/?t={TOKEN}")
        review.locator("#advanced summary").click()
        review.locator("#pair-btn").click()
        review.wait_for_selector("#pair-code:not([hidden])")
        code = review.inner_text("#pair-code").strip()
        assert len(code) == 6 and code.isdigit()
        _shot(review, "review-pairing.png", full_page=True)
        review.close()

        # 2. the fictional application form
        form = ctx.new_page()
        form.goto(f"{BASE}/mock/apply#event")

        # 3. the side panel page (as a tab) connects with the code
        panel = ctx.new_page()
        panel.set_viewport_size({"width": 440, "height": 980})
        panel.goto(f"chrome-extension://{ext_id}/sidepanel.html?engine={BASE}")
        panel.wait_for_selector("#connect:not([hidden])")
        _shot(panel, "sidepanel-connect.png")
        panel.fill("#pair-code", code)
        panel.locator("#pair-btn").click()
        panel.wait_for_selector("#main-btn:not([hidden])")
        assert "2026-0731" in panel.inner_text("#case-select")

        # 4. 불러오기 -> 값 추출 -> 칸 짝짓기
        panel.locator("#main-btn").click()
        # (extension pages forbid eval, so wait on a selector, not a JS predicate)
        panel.wait_for_selector("#main-btn:has-text('화면 칸 채우기'), #err:not([hidden])", timeout=15000)
        assert panel.is_hidden("#err"), panel.inner_text("#err")
        row = panel.locator('.srow[data-selector="#join_cnt"]')
        assert row.get_attribute("data-action") == "flag" and "배치표는 150명 기준" in row.inner_text()
        tel = panel.locator('.srow[data-selector="#manager_tel"]')
        assert "확신 낮음 → 빈칸 유지" in tel.inner_text() and "후보 2개" in tel.inner_text()
        _shot(panel, "sidepanel-matched.png", full_page=True)

        # 5. 화면 칸 채우기
        panel.locator("#main-btn").click()
        panel.wait_for_selector("#sum:not([hidden])", timeout=15000)
        panel.wait_for_selector("#toast:not([hidden])", timeout=15000)
        assert panel.is_hidden("#err"), panel.inner_text("#err")
        counts = {k: panel.inner_text(f"#n-{k}") for k in ("fill", "flag", "blank", "noatt")}
        assert counts == {"fill": "14", "flag": "2", "blank": "1", "noatt": "1"}
        assert "제출 버튼은 담당자 직접" in panel.inner_text("body")
        panel_shot = _shot(panel, "sidepanel-filled.png", full_page=True)

        _assert_filled_mock_form(form)
        form.bring_to_front()
        form_shot = _shot(form, "mock-apply-filled.png", full_page=True)
        form.locator("#tab_files").click()
        _shot(form, "mock-apply-attachments.png")
        form.locator("#tab_confirm").click()
        _shot(form, "mock-apply-confirm.png")
        assert not form.is_checked("#agree_privacy") and form.evaluate("window.__mock.submits") == 0

        # 6. the input log was written by the side panel (no personal data, evidence kept)
        log = httpx.get(f"{BASE}/api/autofill/log", params={"case_id": server["case_id"]}, headers=H).json()
        assert len(log) == 16
        join = next(r for r in log if r["selector"] == "#join_cnt")
        assert join["action"] == "flag" and join["status"] == "filled" and join["value"] == "180"
        assert join["evidence_doc"] and join["evidence_page"] == 1
        tel_log = next(r for r in log if r["selector"] == "#manager_tel")
        assert tel_log["value"] == "" and tel_log["status"] == "blank"
        assert {r["page_url"] for r in log} == {f"{BASE}/mock/apply"}
        _compose(form_shot, panel_shot, SHOTS / "side-by-side.png")
    finally:
        ctx.close()


def _compose(left: Path, right: Path, out: Path) -> None:
    """Form and side panel next to each other in one picture."""
    try:
        from PIL import Image
    except ImportError:  # optional
        return
    a, b = Image.open(left), Image.open(right)
    h = max(a.height, b.height)
    canvas = Image.new("RGB", (a.width + b.width + 1, h), (247, 244, 236))
    canvas.paste(a, (0, 0))
    canvas.paste(Image.new("RGB", (1, h), (200, 194, 182)), (a.width, 0))
    canvas.paste(b, (a.width + 1, 0))
    canvas.save(out, optimize=True)
