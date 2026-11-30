"""The screens in a real browser: the two-step home, the first-time path with the example papers,
the mark «예시 기준(가상)» wherever the example standard is in force, one filled button per screen, and the layout
of a model-judged row on a laptop screen.

Starts `python -m docassist` on a free loopback port with a fresh data folder (no judgment model: the model items
end as 판단 유보 and the walk decides them by hand). Skipped when Playwright or a browser is not available.
Texts that belong to the example (paper names, item titles, case names) are read from the API, never repeated here.
"""

from __future__ import annotations

import io
import re
import zipfile

import pytest
import yaml

from tests import ui_util

sync_api = pytest.importorskip("playwright.sync_api")

TOKEN = "home-steps-token"
MARK = "예시 기준(가상)"

# A user's own standard: one rule of the program, one number check, one question for the model.
OWN_TABLE = {"id": "own", "version": "1", "title": "우리 기관 검토 기준", "items": [
    {"id": "A-02", "area": "행사 내용", "title": "세부 프로그램 구성", "method": "rule", "rule": "program_units_listed"},
    {"id": "N-01", "area": "운영 인력", "title": "참가 인원 하한", "method": "check", "check": "number_at_least",
     "params": {"label": ["참가 인원"], "value": 20, "unit": "명"}},
    {"id": "M-01", "area": "장소·안전", "title": "안전 계획", "method": "model", "question": "안전 계획이 있는가?",
     "evidence": ["안전"]},
]}


def _api(base: str, path: str, method: str = "GET", body: dict | None = None) -> dict:
    return ui_util.call(base, path, TOKEN, method, body)


@pytest.fixture(scope="module")
def server(tmp_path_factory, samples):  # `samples`: the bundled example papers exist before the server reads them
    proc, base = ui_util.start_server(tmp_path_factory.mktemp("homesteps"), TOKEN)
    yield base
    ui_util.stop_server(proc)


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        b = ui_util.launch(p)
        yield b
        b.close()


@pytest.fixture(scope="module")
def page(server, browser):
    pg = ui_util.new_page(browser, 1920, 1080)
    pg.goto(f"{server}/?t={TOKEN}")
    pg.wait_for_selector("#drop")
    yield pg
    pg.close()


def _home(page) -> None:
    page.click("#home-btn")
    page.wait_for_function("() => !document.getElementById('view-home').hidden"
                           " && document.getElementById('criteria-title').textContent !== '불러오는 중'")


def _top(page, sel: str) -> float:
    return page.evaluate("s => document.querySelector(s).getBoundingClientRect().top", sel)


# ---- 1. home: two numbered steps, first use ----------------------------------------------------------------

def test_home_shows_two_numbered_steps_and_the_example_standard(server, page):
    _home(page)
    builtin = _api(server, "/api/packs")["builtin"]
    assert builtin["example"] is True, "the built-in table says it is the fictional example"

    # step 1 above step 2 above the list of cases
    assert _top(page, "#step-criteria") < _top(page, "#step-papers") < _top(page, "#case-list")
    assert page.inner_text("#step-criteria .step-n") == "1" and page.inner_text("#step-papers .step-n") == "2"
    # the number is drawn as a badge and read out with the heading
    assert page.text_content("#step-criteria-title").strip() == "1 기준 문서 넣기"
    assert page.text_content("#step-papers-title").strip() == "2 검토할 서류 넣기"
    assert page.locator("#step-criteria #criteria-strip #criteria-title").count() == 1
    assert page.locator("#step-papers #drop #file-input").count() == 1

    # step 1: one line with the standard in force, marked as the example from the server's flag (the dot
    # before the count is drawn by the style sheet)
    line = re.sub(r"\s+", " ", page.inner_text("#criteria-strip")).strip()
    assert re.fullmatch(rf"적용 기준 {re.escape(MARK)} .+ 확인항목 {builtin['items']}개", line), line
    assert page.locator("#criteria-example").is_visible()
    shown = page.inner_text("#criteria-title")
    assert shown and shown in builtin["title"] and "가상" not in shown  # the mark is not said twice
    assert page.inner_text("#criteria-note") == "기준 문서가 아직 없습니다. 예시 기준으로 바로 써 볼 수 있습니다."

    # step 2: the drop zone with the one filled button, and the text button for the example papers
    assert page.inner_text("#drop-title") == "검토할 서류를 여기에 놓으세요"
    assert ui_util.filled_buttons(page) == ["파일 선택"]
    assert page.locator("#try-example").is_visible() and page.inner_text("#try-example").strip() == "예시 서류로 써 보기"
    assert "primary" not in page.get_attribute("#try-example", "class")
    assert "primary" not in page.get_attribute("#criteria-add", "class")

    # expert parts are folded away, nothing decorative is drawn, icons are drawn from the sprite
    assert not page.locator("#advanced-body").is_visible()
    assert not re.search(ui_util.EMOJI, page.inner_text("body"))
    assert page.locator("#view-home svg.ic use").count() >= 6
    assert page.errors == []  # type: ignore[attr-defined]


def test_step_one_opens_the_standards_screen_at_its_drop_zone(server, page):
    _home(page)
    page.click("#criteria-add")
    page.wait_for_selector("#pk-drop")
    page.wait_for_function("() => document.activeElement && document.activeElement.id === 'pk-drop'")
    assert page.inner_text("#view-packs h1") == "검토 기준"
    assert ui_util.filled_buttons(page) == ["파일 선택"]
    assert MARK in page.inner_text(".pk-active")
    assert page.locator(".pk-row[data-pack=builtin] .mark-example").count() == 1

    # a standards file dropped on step 1 goes to the same place and is read at once
    _home(page)
    body = yaml.safe_dump({**OWN_TABLE, "title": "놓아서 넣은 기준"}, allow_unicode=True)
    page.evaluate("""(text) => {
        const dt = new DataTransfer();
        dt.items.add(new File([text], '놓은기준.yaml', {type: 'application/octet-stream'}));
        document.getElementById('step-criteria').dispatchEvent(new DragEvent('drop', {dataTransfer: dt, bubbles: true, cancelable: true}));
    }""", body)
    page.wait_for_selector(".pk-editor")
    assert "확인항목 3개를 찾았습니다" in page.inner_text("#pk-ed-title")
    assert ui_util.filled_buttons(page) == ["이 기준으로 검토하기"]
    dropped = next(p for p in _api(server, "/api/packs")["packs"] if p["title"].startswith("놓은기준"))
    _api(server, f"/api/packs/{dropped['id']}", "DELETE")  # a draft only: the example stays in force
    assert _api(server, "/api/packs")["active"] is None
    assert page.errors == []  # type: ignore[attr-defined]


# ---- 2. the first-time path -------------------------------------------------------------------------------

@pytest.mark.kordoc
def test_first_time_path_from_the_example_papers_to_a_confirmed_opinion(server, page):
    """home → «예시 서류로 써 보기» → summary → «근거 보기» → opinion → «확정», with nothing but the screen: every
    press is on a control the screen offers, and each screen on the way has exactly one filled button."""
    _home(page)
    page.click("#try-example")
    page.wait_for_selector("#summary-go", timeout=180_000)
    page.wait_for_function("() => !DA.hasPending(DA.state.data)", timeout=120_000)
    cid = page.evaluate("DA.state.caseId")
    data = _api(server, f"/api/cases/{cid}")
    assert data["criteria"]["example"] is True

    # summary: the heading carries the mark, one filled button
    assert page.inner_text(".sm-case .mark-example") == MARK
    assert data["case"]["title"] in page.inner_text(".sm-case")
    assert ui_util.filled_buttons(page) == ["확인할 항목부터 보기"]
    page.click("#summary-go")

    # «근거 보기» opens the evidence page with the passage marked; «요약으로 돌아가기» goes back
    page.locator(".sm-row .sm-ev").first.click()
    page.wait_for_selector(".rv-pages .rv-blk")
    page.wait_for_selector(".rv-ctx")
    assert len(ui_util.filled_buttons(page)) == 1
    page.click("[data-act=back]")
    page.wait_for_selector("#summary-go")

    # the held items get a decision from the person, with a reason, right on the summary
    for _ in range(len(data["judgments"])):
        need = page.locator(".sm-row.need")
        if not need.count():
            break
        row = need.first
        jid = row.get_attribute("data-jid")
        row.locator(".sm-dv.defer").click()
        page.fill(f"[data-note-for='{jid}'] input[name=note]", "원문을 읽고 유보로 둠")
        assert ui_util.filled_buttons(page) == ["확인할 항목부터 보기"]  # «판단 저장» is not a second filled button
        with page.expect_response(lambda r: "/override" in r.url):
            page.click(f"[data-note-for='{jid}'] button[type=submit]")
        page.wait_for_selector(f".sm-row[data-jid='{jid}'].decided")
    assert page.locator(".sm-row.need").count() == 0

    # opinion: the head says which standard made the draft; «확정» saves the opinion file
    page.click(".sm-next [data-act=opinion]")
    page.wait_for_selector(".op-foot .op-confirm:not([disabled])", timeout=120_000)
    head = re.sub(r"\s+", "", page.inner_text(".op-example"))
    assert head == re.sub(r"\s+", "", f"{MARK}으로 만든 초안입니다")
    assert ui_util.filled_buttons(page) == ["확정 · 이력 기록"]
    page.click(".op-foot .op-confirm")
    page.wait_for_selector(".op-foot .op-confirm:has-text('확정됨')", timeout=180_000)
    op = _api(server, f"/api/cases/{cid}/opinion")["opinion"]
    assert op["status"] == "confirmed"
    assert re.sub(r"\s+", "", page.inner_text(".op-example")) == re.sub(r"\s+", "", f"{MARK}으로 만든 의견입니다")

    # the opinion file carries the line too
    assert op["exports"]["hwpx"], "the confirmed opinion was saved as HWPX"
    got = page.request.get(server + op["exports"]["hwpx"]["url"], headers={"X-DA-Token": TOKEN})
    assert got.status == 200
    with zipfile.ZipFile(io.BytesIO(got.body())) as z:
        text = "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith(".xml"))
    assert f"적용 기준: {MARK}" in re.sub(r"<[^>]+>", "", text)
    assert page.errors == []  # type: ignore[attr-defined]


# ---- 3. the mark goes when an own standard is applied -------------------------------------------------------

@pytest.mark.kordoc
def test_the_example_mark_goes_when_an_own_standard_is_applied(server, page):
    _home(page)
    cases = _api(server, "/api/cases")
    cid = cases[0]["id"] if cases else _api(server, "/api/app/load-samples?first=1", "POST")["open"]
    r = page.request.post(f"{server}/api/packs", headers={"X-DA-Token": TOKEN}, multipart={
        "files": {"name": "우리기준.yaml", "mimeType": "application/octet-stream",
                  "buffer": yaml.safe_dump(OWN_TABLE, allow_unicode=True).encode("utf-8")},
        "title": OWN_TABLE["title"]})
    assert r.status == 200, r.text()
    pid = r.json()["pack"]["id"]
    try:
        # applied on the standards screen with its one filled button
        page.click("#packs-btn")
        page.click(f".pk-row[data-pack='{pid}'] [data-act=open]")
        page.wait_for_selector(".pk-editor [data-act=apply]:not([disabled])")
        assert ui_util.filled_buttons(page) == ["이 기준으로 검토하기"]
        assert page.inner_text(".pk-editor [data-act=revert]").strip() == "예시 기준으로 되돌리기"
        page.locator(".pk-item [data-act=edit]").first.click()   # an open «고치기» form adds no filled button
        page.wait_for_selector(".pk-edit")
        assert ui_util.filled_buttons(page) == ["이 기준으로 검토하기"]
        page.click(".pk-edit [data-act=cancel-edit]")
        with page.expect_response(lambda x: x.url.endswith(f"/api/packs/{pid}/apply")):
            page.click(".pk-editor [data-act=apply]")
        page.wait_for_function("() => /검토하고 있습니다/.test(document.querySelector('.pk-apply-text').textContent)")
        assert MARK not in page.inner_text(".pk-active")

        # home: no mark, no note, no example papers offered
        _home(page)
        page.wait_for_function("() => document.getElementById('criteria-example').hidden")
        assert page.inner_text("#criteria-title") == OWN_TABLE["title"]
        assert not page.locator("#criteria-note").is_visible() and not page.locator("#try-example").is_visible()
        assert MARK not in page.inner_text("#step-criteria")

        # the case judged again with the own standard: no mark in the summary heading or the opinion head
        _api(server, f"/api/cases/{cid}/refresh", "POST")
        ui_util.settled(server, TOKEN, cid)
        # an opinion written now stands on the own standard (one confirmed earlier with the example keeps saying
        # so: the mark of an opinion follows the table it was made with)
        ver = _api(server, f"/api/cases/{cid}/opinion/draft", "POST")["opinion"]["version"]
        page.evaluate("id => DA.openCase(id)", cid)
        page.wait_for_selector("#summary-go")
        page.wait_for_function("id => DA.state.data && DA.state.data.case.id === id && DA.state.data.criteria", arg=cid)
        assert page.evaluate("DA.state.data.criteria.example") is False
        assert page.locator(".sm-case .mark-example").count() == 0
        page.evaluate("DA.setStep('opinion')")
        page.wait_for_selector(".op-foot .op-btns")
        page.wait_for_timeout(600)
        assert page.locator(".op-example").count() == 0

        # a draft exported now does not carry the line of the example
        out = _api(server, f"/api/cases/{cid}/opinion/export", "POST", {"version": ver})
        hwpx = (out["opinion"]["exports"] or {}).get("hwpx")
        assert hwpx, out.get("export")
        got = page.request.get(server + hwpx["url"], headers={"X-DA-Token": TOKEN})
        with zipfile.ZipFile(io.BytesIO(got.body())) as z:
            text = "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith(".xml"))
        assert MARK not in re.sub(r"<[^>]+>", "", text)
    finally:
        _api(server, "/api/packs/builtin/apply", "POST")
        _api(server, f"/api/packs/{pid}", "DELETE")
    # back on the example: the mark is there again, and the note says a standard may be put in
    _home(page)
    page.wait_for_function("() => !document.getElementById('criteria-example').hidden")
    assert page.locator("#try-example").is_visible()
    assert page.errors == []  # type: ignore[attr-defined]


# ---- 4. one filled button on every screen -------------------------------------------------------------------

@pytest.mark.kordoc
def test_every_screen_has_exactly_one_filled_button(server, page):
    cases = _api(server, "/api/cases")
    cid = cases[0]["id"] if cases else _api(server, "/api/app/load-samples?first=1", "POST")["open"]
    ui_util.settled(server, TOKEN, cid)
    seen: dict[str, list[str]] = {}

    _home(page)
    seen["home"] = ui_util.filled_buttons(page)
    page.click("#guide-btn")                      # the first-use card adds none
    page.wait_for_selector("#first-use #fu-load")
    seen["home with the first-use card"] = ui_util.filled_buttons(page)
    page.click("#fu-close")
    page.click("#advanced summary")               # nor do the expert parts
    page.wait_for_selector("#app-block")
    seen["home with «자세히» open"] = ui_util.filled_buttons(page)
    page.click("#advanced summary")

    page.evaluate("id => DA.openCase(id)", cid)
    page.wait_for_selector("#summary-go")
    seen["summary"] = ui_util.filled_buttons(page)
    for step in ("classify", "extract", "index", "judge", "opinion"):
        page.click(f"#steps button[data-step={step}]")
        page.wait_for_selector(".op-foot .op-btns")
        page.wait_for_timeout(300)
        seen[f"detail {step}"] = ui_util.filled_buttons(page)
    page.click("#steps button[data-step=judge]")
    page.locator(".rv-tr [data-edit]").first.click()
    page.wait_for_selector("[data-ovform]")
    seen["detail judge with the «수정» form"] = ui_util.filled_buttons(page)
    page.click("[data-ovform] [data-act=cancel]")
    if page.locator(".op-edit-btn:not([disabled])").count():
        page.click(".op-edit-btn")
        page.wait_for_selector(".op-edit")
        seen["opinion being edited"] = ui_util.filled_buttons(page)
        page.click(".op-cancel")

    page.click("#packs-btn")
    page.wait_for_selector("#pk-drop")
    seen["standards"] = ui_util.filled_buttons(page)
    page.click(".pk-row[data-pack=builtin] [data-act=open]")
    page.wait_for_selector(".pk-editor")
    seen["standards with the example open"] = ui_util.filled_buttons(page)

    # a bundle that cannot be read: the stage says what to do next and offers one filled button
    _home(page)
    page.route("**/api/ingest*", lambda r: r.fulfill(status=422, content_type="application/json",
               body='{"detail": "넣은 파일에서 읽을 수 있는 서류를 찾지 못했습니다. 원본 파일을 다시 받아 넣으세요."}'))
    page.evaluate("DA.upload([new File(['x'], '빈파일.txt')])")
    page.wait_for_selector(".stage.failed [data-act=again]")
    seen["stage after a failure"] = ui_util.filled_buttons(page)
    assert "다시 받아 넣으세요" in page.inner_text(".stage-error")
    page.unroute("**/api/ingest*")
    page.click(".stage.failed [data-act=again]")

    wrong = {k: v for k, v in seen.items() if len(v) != 1}
    assert not wrong, wrong
    assert page.errors == []  # type: ignore[attr-defined]


# ---- 5. laptop screen: a model-judged row -------------------------------------------------------------------

@pytest.mark.kordoc
@pytest.mark.parametrize("size", [(1366, 768), (1920, 1080)])
def test_threshold_label_keeps_clear_of_the_probability_number(server, browser, size):
    """At 1366x768 the label «문턱 0.80» touched the probability number of a model-judged row. The label now sits
    under the track; it must not meet the number or the reason, and stays inside its cell, at any threshold."""
    cases = _api(server, "/api/cases")
    cid = cases[0]["id"] if cases else _api(server, "/api/app/load-samples?first=1", "POST")["open"]
    ui_util.settled(server, TOKEN, cid)
    pg = ui_util.new_page(browser, *size)
    try:
        pg.goto(f"{server}/?t={TOKEN}#case={cid}&view=detail&step=judge")
        pg.wait_for_selector(".rv-table .rv-tr[data-item]")
        for prob, thr in ((0.93, 0.80), (0.41, 0.80), (0.99, 0.97), (0.50, 0.05)):
            # drawn by the page's own code from a changed copy of the case (no model runs in this test)
            pg.evaluate("""([p, t]) => {
                const d = JSON.parse(JSON.stringify(DA.state.data));
                const j = d.judgments.find((x) => x.method === 'model');
                Object.assign(j, {pending: false, probability: p, threshold: t, guard: null, override: null});
                DA.state.data = d;
                DA.setStep('judge');
            }""", [prob, thr])
            pg.wait_for_selector(".rv-model .thrl")
            box = pg.evaluate("""() => {
                const m = document.querySelector('.rv-model .thrl').closest('.rv-model');
                const r = (e) => { const b = e.getBoundingClientRect(); return {l: b.left, t: b.top, r: b.right, b: b.bottom}; };
                return {cell: r(m), label: r(m.querySelector('.thrl')), num: r(m.querySelector('.lab b')),
                        reason: r(m.querySelector('.rv-reason')), text: m.querySelector('.thrl').textContent};
            }""")
            lab, num, reason, cell = box["label"], box["num"], box["reason"], box["cell"]
            assert box["text"] == f"문턱 {thr:.2f}"

            def apart(a, b, gap=2.0):
                return a["r"] + gap <= b["l"] or b["r"] + gap <= a["l"] or a["b"] + gap <= b["t"] or b["b"] + gap <= a["t"]

            assert apart(lab, num), (size, prob, thr, box)
            assert lab["b"] <= reason["t"] + 0.5, (size, prob, thr, box)
            assert cell["l"] - 0.5 <= lab["l"] and lab["r"] <= cell["r"] + 0.5, (size, prob, thr, box)
        assert pg.errors == []  # type: ignore[attr-defined]
    finally:
        pg.close()
