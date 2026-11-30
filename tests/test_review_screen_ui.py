"""The screens' share («검토 기준», the case summary, the opinion pane) in a real browser.

Starts `python -m docassist` on a free loopback port with a temporary data folder and drives it with headless
Chromium (or the installed Edge), like tests/test_s1_ui.py. Skipped when Playwright or a browser is not available.
Fictional data only."""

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
import yaml

sync_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "docassist" / "web" / "js"
TOKEN = "review-screen-token"
OFFLINE = "프로그램에 연결하지 못했습니다. 서류 검토 보조가 켜져 있는지 확인한 뒤 다시 누르세요."


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _call(url: str, method: str = "GET", body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"X-DA-Token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 - loopback only
        return json.loads(r.read().decode("utf-8"))


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    home = tmp_path_factory.mktemp("reviewhome")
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
    yield base
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(scope="module")
def page(server):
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
        pg.goto(f"{server}/?t={TOKEN}")
        pg.wait_for_selector("#drop")
        yield pg
        browser.close()


def _upload_pack(page, base: str, name: str, body: bytes, title: str) -> dict:
    r = page.request.post(f"{base}/api/packs", headers={"X-DA-Token": TOKEN},
                          multipart={"files": {"name": name, "mimeType": "application/octet-stream", "buffer": body},
                                     "title": title})
    assert r.status == 200, r.text()
    return r.json()


TABLE = {"id": "x", "version": "1", "title": "가상 표", "items": [
    {"id": "A-02", "area": "행사 내용", "title": "세부 프로그램 구성", "method": "rule", "rule": "program_units_listed"},
    {"id": "N-01", "area": "운영 인력", "title": "참가 인원 기준", "method": "check", "check": "number_at_least",
     "params": {"label": ["참가 인원"], "value": 20, "unit": "명"}},
    {"id": "M-01", "area": "운영 인력", "title": "안전 계획", "method": "model", "question": "안전 계획이 있는가?",
     "evidence": ["안전"]},
]}


@pytest.fixture(scope="module")
def packs(server, page):
    """Three drafts: a table (a rule item, a number item, a model item), a draft with an item-level problem, and a
    draft nothing was drawn from."""
    table = _upload_pack(page, server, "표.yaml", yaml.safe_dump(TABLE, allow_unicode=True).encode("utf-8"), "가상 표")
    csv = "영역,확인 항목\n운영 인력,참가자 20명 이상인 경우 안전요원 2명 이상을 배치하여야 한다\n".encode("utf-8")
    doubt = _upload_pack(page, server, "조건.csv", csv, "조건 기준")
    empty = _upload_pack(page, server, "메모.txt", "회의 메모\n다음 주에 다시 논의\n".encode("utf-8"), "빈 기준")
    return {"table": table["pack"]["id"], "doubt": doubt["pack"]["id"], "empty": empty["pack"]["id"]}


def _open_pack(page, pid: str) -> None:
    page.evaluate("DA.openPacks()")
    page.wait_for_selector(f".pk-row[data-pack='{pid}'] [data-act=open]")
    page.click(f".pk-row[data-pack='{pid}'] [data-act=open]")
    page.wait_for_selector(f".pk-row.open[data-pack='{pid}']")
    page.wait_for_selector(".pk-editor")


def _item(base: str, pid: str, item_id: str) -> dict:
    return next(i for i in _call(f"{base}/api/packs/{pid}")["items"] if i["id"] == item_id)


def test_the_picker_shows_every_kind_of_file_the_route_reads(page, packs):
    page.evaluate("DA.openPacks()")
    page.wait_for_selector("#pk-input", state="attached")
    accept = page.get_attribute("#pk-input", "accept").split(",")
    assert {".zip", ".docx", ".png", ".jpg", ".hwp", ".hwpx", ".pdf", ".xlsx", ".yaml"} <= set(accept)
    assert "워드" in page.inner_text("#pk-drop") and "zip" in page.inner_text("#pk-drop")


def test_a_rule_item_keeps_its_rule_when_its_title_is_edited(server, page, packs):
    _open_pack(page, packs["table"])
    row = page.locator(".pk-item[data-item='A-02']")
    row.locator("[data-act=edit]").click()
    form = row.locator(".pk-edit")
    assert form.locator("select[name=way]").count() == 0 and form.locator(".pk-fixed-way").inner_text() == "정해진 규칙"
    form.locator("input[name=title]").fill("단위 프로그램 구성 확인")
    with page.expect_response(lambda r: "/items/A-02" in r.url and r.request.method == "PUT") as put:
        form.locator("button[type=submit]").click()
    assert put.value.status == 200 and "method" not in json.loads(put.value.request.post_data)
    page.wait_for_selector(".pk-item[data-item='A-02'] .pk-edit", state="detached")
    got = _item(server, packs["table"], "A-02")
    assert (got["method"], got["rule"], got["title"], got["reviewed"]) == (
        "rule", "program_units_listed", "단위 프로그램 구성 확인", True)
    assert not page.errors


def test_an_empty_limit_is_never_saved_as_zero_and_typed_values_stay(server, page, packs):
    _open_pack(page, packs["table"])
    row = page.locator(".pk-item[data-item='N-01']")
    row.locator("[data-act=edit]").click()
    form = row.locator(".pk-edit")
    assert form.locator("input[name=value]").get_attribute("required") is not None
    form.locator("input[name=title]").fill("새 제목")
    form.locator("select[name=kind]").select_option("number_at_most")   # a repaint: the typed title stays
    assert form.locator("input[name=title]").input_value() == "새 제목"
    form.locator("input[name=value]").fill("")
    sent: list[str] = []
    page.on("request", lambda r: sent.append(r.url) if r.method == "PUT" else None)
    form.evaluate("f => { f.noValidate = true; }")
    form.locator("button[type=submit]").click()
    page.wait_for_selector(".pk-item[data-item='N-01'] .pk-err")
    assert "«기준값»에 숫자를 적어 주세요" in row.locator(".pk-err").inner_text()
    assert form.locator("input[name=title]").input_value() == "새 제목" and not sent
    assert _item(server, packs["table"], "N-01")["params"]["value"] == 20
    # a save the program refuses: everything typed is still in the form
    form.locator("select[name=kind]").select_option("ratio_at_least")
    form.locator("input[name=of]").fill("운영요원")
    form.locator("input[name=per]").fill("참가자")
    form.locator("input[name=per_count]").fill("30")
    page.route("**/api/packs/*/items/N-01", lambda r: r.fulfill(
        status=400, content_type="application/json", body=json.dumps({"error": "가상 거부입니다. 다시 적으세요.", "code": "invalid"})))
    form.locator("button[type=submit]").click()
    page.wait_for_selector(".pk-item[data-item='N-01'] .pk-err:has-text('가상 거부')")
    page.unroute("**/api/packs/*/items/N-01")
    assert [form.locator(f"input[name={n}]").input_value() for n in ("title", "of", "per", "per_count")] == [
        "새 제목", "운영요원", "참가자", "30"]
    assert _item(server, packs["table"], "N-01")["check"] == "number_at_least"
    form.locator("[data-act=cancel-edit]").click()
    assert not page.errors


def test_what_the_builder_was_unsure_of_stands_on_the_item(page, packs):
    _open_pack(page, packs["doubt"])
    note = page.locator(".pk-item .pk-note")
    assert note.count() == 1 and "숫자 기준을 정하지 못해 AI 판단으로 넣었습니다" in note.inner_text()
    assert page.locator(".pk-problems").count() == 0  # nothing is listed as «읽지 못한 부분»: the item is there


def test_a_draft_without_items_says_so_and_cannot_be_applied(page, packs):
    _open_pack(page, packs["empty"])
    assert page.inner_text("#pk-ed-title") == "확인항목을 찾지 못했습니다"
    assert "적용할 확인항목이 없습니다" in page.inner_text(".pk-apply-text")
    assert "모든 항목을 확인했습니다" not in page.inner_text(".pk-editor")
    assert page.locator("[data-act=apply]").is_disabled() and page.locator("[data-act=review-all]").count() == 0
    assert page.locator(".pk-problems").count() == 1


def test_delete_keeps_the_keyboard_focus_for_the_second_press(page, packs):
    page.evaluate("DA.openPacks()")
    sel = f".pk-row[data-pack='{packs['empty']}'] [data-act=delete]"
    page.wait_for_selector(sel)
    page.focus(sel)
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.activeElement && document.activeElement.textContent.includes('한 번 더 누르면 지웁니다')")
    page.focus(f".pk-row[data-pack='{packs['doubt']}'] [data-act=open]")
    page.keyboard.press("Enter")
    page.wait_for_selector(".pk-editor")
    assert page.evaluate("document.activeElement.dataset.act") == "open"


def test_a_late_refresh_does_not_take_the_criteria_screen_away(page, packs):
    _open_pack(page, packs["table"])
    page.evaluate("DA.refresh()")   # what a «다시 판정» that ends after the reviewer left its case does
    page.wait_for_timeout(400)
    assert page.evaluate("document.getElementById('view-packs').hidden") is False
    assert page.evaluate("document.getElementById('view-home').hidden") is True
    assert page.locator(".pk-editor").count() == 1


def test_the_browsers_own_error_text_never_reaches_the_screen(page, packs):
    page.route("**/api/packs/unreachable", lambda r: r.abort())
    got = page.evaluate("DA.api('/api/packs/unreachable').catch((e) => [e.message, e.status, e.code])")
    page.unroute("**/api/packs/unreachable")
    assert got == [OFFLINE, 0, "offline"]


def test_switched_off_items_are_not_counted_as_check_items(server, page, packs):
    pid = packs["table"]
    _call(f"{server}/api/packs/{pid}/items/M-01", "PUT", {"enabled": False})
    _call(f"{server}/api/packs/{pid}/apply", "POST")
    try:
        page.evaluate("DA.openPacks()")
        page.wait_for_function("() => { const b = document.querySelector('.pk-active');"
                               " return b && b.textContent.includes('기준 묶음'); }")
        band = page.inner_text(".pk-active")
        assert "확인항목 2개" in band.replace("\n", " ") and "사용 안 함 1개" in band
        page.click("#home-btn")
        page.wait_for_function("() => /확인항목\\s*2\\s*개/.test(document.getElementById('criteria-count').textContent)")
    finally:
        _call(f"{server}/api/packs/builtin/apply", "POST")
        _call(f"{server}/api/packs/{pid}/items/M-01", "PUT", {"enabled": True})


def test_a_second_upload_is_answered_and_a_lost_connection_is_said_in_korean(page, tmp_path):
    page.click("#home-btn")
    page.wait_for_selector("#drop")
    held: list = []
    page.route("**/api/ingest*", lambda r: held.append(r))
    first = tmp_path / "가상자료.txt"
    first.write_text("가상", encoding="utf-8")
    page.set_input_files("#file-input", str(first))
    page.wait_for_function("() => DA.uploading()")
    page.click("#home-btn")   # the reviewer leaves the stage; the drop zone is there again
    page.evaluate("DA.upload([new File(['x'], 'b.txt')])")
    page.wait_for_function("() => document.getElementById('toast').textContent.includes('앞서 넣은 자료를 정리하는 중입니다')")
    # the connection breaks: the first upload ends with the program's own words
    for _ in range(50):
        if held:
            break
        page.wait_for_timeout(100)
    held[0].abort()
    page.unroute("**/api/ingest*")
    page.wait_for_function("() => !DA.uploading()")
    page.wait_for_function(f"() => document.getElementById('toast').textContent.includes({json.dumps(OFFLINE)})")
    assert "Failed to fetch" not in page.inner_text("body")


# ---- the case summary and the opinion pane --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def cases(server, page, samples):
    """Two fictional cases, judged with the built-in table; the model items end as 판단 유보 (no model server)."""
    with open(samples["both"], "rb") as f:
        r = page.request.post(f"{server}/api/ingest", headers={"X-DA-Token": TOKEN}, timeout=300_000,
                              multipart={"files": {"name": "제출서류_묶음.zip", "mimeType": "application/zip",
                                                   "buffer": f.read()}})
    assert r.status == 200, r.text()
    ids = r.json()["case_ids"]
    assert len(ids) == 2
    deadline = time.time() + 120
    while time.time() < deadline:
        if all(not _call(f"{server}/api/cases/{i}")["summary"]["unfinished"] for i in ids):
            break
        time.sleep(0.5)
    else:
        pytest.fail("the background judge did not finish")
    return ids


def _open_case(page, cid: str) -> None:
    page.evaluate("id => DA.openCase(id)", cid)
    page.wait_for_selector("#summary-go")
    page.wait_for_function("id => DA.state.data && DA.state.data.case.id === id", arg=cid)


def test_opening_another_case_after_step_05_writes_no_draft(server, page, cases):
    a, b = cases
    _open_case(page, a)
    with page.expect_response(lambda r: "/opinion/draft" in r.url):
        page.evaluate("DA.setStep('opinion')")
    page.click("#home-btn")
    drafts: list[str] = []
    page.on("request", lambda r: drafts.append(r.url) if "/opinion/draft" in r.url else None)
    _open_case(page, b)
    page.wait_for_timeout(1500)
    assert not drafts and _call(f"{server}/api/cases/{b}/opinion")["opinion"] is None
    # looking at step 05 still writes the first draft
    with page.expect_response(lambda r: "/opinion/draft" in r.url):
        page.evaluate("DA.setStep('opinion')")


def test_the_gates_button_lands_on_the_items_to_decide_whatever_tile_was_pressed(page, cases):
    _open_case(page, cases[0])
    page.click(".sm-tile.met")
    page.wait_for_function("() => document.getElementById('sm-list-title').textContent.includes('충족')")
    page.evaluate("DA.setStep('opinion')")
    page.wait_for_selector(".op-tosummary", timeout=30_000)
    page.click(".op-tosummary")
    page.wait_for_function("() => document.getElementById('sm-list-title')"
                           " && document.getElementById('sm-list-title').textContent.trim().startsWith('확인할 항목')")
    page.wait_for_function("() => document.activeElement && !!document.activeElement.closest('.sm-row.need')")


def _redraw(page, script: str) -> None:
    """Draw the summary of the open case from its data changed by `script` (a function body over `d`)."""
    page.evaluate("""(body) => {
        const d = JSON.parse(JSON.stringify(DA.state.data));
        new Function('d', body)(d);
        DA.emit('judgments:update', d);
    }""", script)


def test_summary_words_follow_what_the_judgments_say(page, cases):
    _open_case(page, cases[0])
    # «서류가 없습니다» only for a paper the case lists as missing, never for content missing in a submitted paper
    _redraw(page, """
        const [x, y] = d.judgments;
        Object.assign(x, {verdict: 'supplement', reason: '행사계획서에 설치 관리 계획 없음', evidence: [], absent: [],
                          override: null, pending: false, reask: null});
        Object.assign(y, {verdict: 'supplement', reason: '안전관리 계획서 없음 · 제출 필요', evidence: [], absent: ['safety'],
                          override: null, pending: false, reask: null});
        d.missing_docs = [{doc_type: 'safety', label: '안전관리 계획서'}];
        d.marks = [x.item_id, y.item_id];
    """)
    ids = page.evaluate("DA.state.data.judgments.slice(0, 2).map((j) => j.item_id)")
    assert page.inner_text(f".sm-row[data-row='{ids[0]}'] .sm-noev").strip() == "근거 쪽 없음"
    assert page.inner_text(f".sm-row[data-row='{ids[1]}'] .sm-noev").strip() == "근거 쪽 없음 · 서류가 없습니다"

    # the headline and the one primary button speak of the same items
    _redraw(page, """
        d.judgments.forEach((j, i) => Object.assign(j, {verdict: i < 2 ? 'mismatch' : 'met', override: null,
                                                         pending: false, reask: null, unreviewed: false}));
        d.summary = {...d.summary, met: d.judgments.length - 2, mismatch: 2, supplement: 0, defer: 0, pending: 0,
                     unfinished: 0, total: d.judgments.length};
    """)
    assert page.inner_text("#sm-head") == "확인할 항목 2건이 있습니다"
    assert page.inner_text("#summary-go").strip() == "확인할 항목부터 보기"
    assert page.inner_text("#summary-opinion").strip() == "의견 초안 보기"

    # «검수 전 기준»: counted like the confirm gate, and the way out by a reviewer decision is said
    _redraw(page, """
        d.judgments.forEach((j, i) => Object.assign(j, {verdict: 'met', pending: false, reask: null, unreviewed: i < 2,
            override: i === 0 ? {verdict: 'met', note: '원본 확인'} : null}));
    """)
    banner = page.inner_text(".sm-unrev")
    assert "항목이 1건 있습니다" in banner and "담당자 판단을 넣으면 의견을 확정할 수 있습니다" in banner
    _redraw(page, """
        d.judgments.forEach((j, i) => Object.assign(j, {verdict: 'met', pending: false, reask: null, unreviewed: i < 2,
            override: i < 2 ? {verdict: 'met', note: '원본 확인'} : null}));
    """)
    assert page.locator(".sm-unrev").count() == 0
    assert not page.errors


def test_new_screen_text_uses_plain_verbs_and_the_shared_messages():
    summary = (JS / "summary.js").read_text(encoding="utf-8")
    assert not re.search(r"남습니다|남겼습니다|남깁니다", summary)
    core = (JS / "core.js").read_text(encoding="utf-8")
    assert OFFLINE in core and "앞서 넣은 자료를 정리하는 중입니다. 끝난 뒤 다시 넣으세요." in core
