"""S1: the review screen in a real browser.

Starts `python -m docassist` on a free loopback port with a temporary data folder, then
drives it with headless Chromium (or the installed Edge when Playwright's Chromium is missing).
Skipped when Playwright or a browser is not available.

The screen is compared with what the API says about the same case (paper tags, missing papers, verdicts,
reasons, units), so the test follows the example data instead of repeating it.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from tests import ui_util

sync_api = pytest.importorskip("playwright.sync_api")

TOKEN = "ui-test-token"


def _get(base: str, path: str) -> dict:
    return ui_util.call(base, path, TOKEN)


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    home = tmp_path_factory.mktemp("uihome")
    proc, base = ui_util.start_server(home, TOKEN, {"DOCASSIST_WATCH_DEBOUNCE": "1"})
    yield base, home
    ui_util.stop_server(proc)


@pytest.fixture(scope="module")
def page(server):
    with sync_api.sync_playwright() as p:
        browser = ui_util.launch(p)
        yield ui_util.new_page(browser)
        browser.close()


def test_review_flow_in_browser(server, page, samples):
    base, home = server
    page.goto(f"{base}/?t={TOKEN}")
    page.wait_for_selector("#rv-home-inbox .rv-path")
    assert page.inner_text("#rv-home-inbox .rv-path").endswith("inbox")
    with page.expect_response(lambda r: "/api/ingest" in r.url, timeout=180_000) as ingest:
        page.set_input_files("#file-input", str(samples["case_0731"]))
    page.click("#summary-detail", timeout=60_000)  # a case opens on its summary; «전체 보기» shows the table
    page.wait_for_selector(".rv-tr[data-item='B-02']", timeout=60_000)
    # the real app judges model items in the background: the case opens with them 판정 중 and the
    # screen fills them in place without a reload (no model server here: 판단 유보 «판정 모델 미연결»)
    assert ingest.value.json()["pending"] >= 1
    page.wait_for_function("() => !DA.hasPending(DA.state.data) && !document.querySelector('.chip.pending')",
                           timeout=60_000)
    assert "모델 판정 중" not in page.inner_text(".rv-sum")

    case_id = page.evaluate("DA.state.caseId")
    data = _get(base, f"/api/cases/{case_id}")
    vocab = _get(base, "/api/review/vocab")
    verdict = {v["code"]: v["label"] for v in vocab["verdicts"]}
    js = {j["item_id"]: j for j in data["judgments"]}
    replaced = {d["supersedes"] for d in data["documents"] if d.get("supersedes")}
    docs = [d for d in data["documents"] if d["id"] not in replaced]
    held_by_model = [j for j in data["judgments"] if j["method"] == "model" and "판정 모델 미연결" in j["reason"]]
    assert held_by_model, "no model server: a model item says so"

    # left pane: one chip per paper with the tag the server gives its type, in the server's paper order,
    # and a dashed chip per missing paper
    tags = page.locator(".pane-docs .rv-file:not(.miss) .ty").all_inner_texts()
    assert sorted(tags) == sorted(d["doc_type_tag"] for d in docs)
    assert set(tags) <= {t["tag"] for t in vocab["doc_types"]}
    order = vocab.get("doc_order") or [t["code"] for t in vocab["doc_types"]]
    shown = page.locator(".pane-docs .rv-file[data-doc]").evaluate_all("els => els.map((e) => e.dataset.doc)")
    ranks = [order.index(next(d for d in docs if d["id"] == i)["doc_type"]) for i in shown]
    assert ranks == sorted(ranks)
    assert data["missing_docs"], "the first fictional case lacks a required paper"
    assert page.locator(".rv-file.miss .nm").all_inner_texts() == [m["label"] for m in data["missing_docs"]]
    assert set(page.locator(".rv-file.miss .ty").all_inner_texts()) == {"빠진 서류"}

    # judgment table: every row shows the server's verdict word and reason
    rows = page.locator(".rv-tr[data-item]")
    assert rows.count() == len(js)
    for item_id, j in js.items():
        row = page.locator(f".rv-tr[data-item='{item_id}']")
        assert row.locator(".chip").first.inner_text() == verdict[j["verdict"]], item_id
        assert j["reason"] in row.inner_text(), item_id
    assert {j["verdict"] for j in js.values()} >= {"met", "defer"}  # the case is not all of one kind

    # evidence link opens the page with the block highlighted and the item's judgment above it
    with_block = next(j for j in data["judgments"] if j["evidence"] and j["evidence"][0].get("block_id") is not None)
    ev = with_block["evidence"][0]
    row = page.locator(f".rv-tr[data-item='{with_block['item_id']}']")
    row.locator(".rv-ev", has_text=ev["filename"]).first.click()
    page.wait_for_selector(".rv-blk.focus")
    assert page.get_attribute(".rv-blk.focus", "data-block") == str(ev["block_id"])
    assert with_block["item_id"] in page.inner_text(".rv-ctx")
    page.click("[data-act=back]")

    # reviewer override with a note goes to the audit log
    target = next(j for j in data["judgments"] if j["method"] == "rule" and j["verdict"] in ("supplement", "mismatch"))
    tid = target["item_id"]
    page.click(f".rv-tr[data-item='{tid}'] [data-edit]")
    assert ui_util.filled_buttons(page) == ["확정 · 이력 기록"]  # the form's own button is not a second filled one
    page.check("[data-ovform] input[value=defer]")
    page.fill("[data-ovform] input[name=note]", "보험사 확인 예정")
    with page.expect_response(lambda r: "/override" in r.url):
        page.click("[data-ovform] button[type=submit]")
    page.wait_for_selector(f".rv-tr[data-item='{tid}'] .rv-ovnote")
    assert page.locator(f".rv-tr[data-item='{tid}'] .chip").first.inner_text() == verdict["defer"]
    audit = _get(base, f"/api/audit?case_id={case_id}")
    # audited with ids and the verdict transition; the note itself stays with the judgment
    assert any(a["action"] == "judgment.override" and a["detail"]["has_note"] for a in audit)
    assert "보험사 확인 예정" not in str(audit)

    # 02: document view highlights values, writes numbers with the server's unit and hides personal data
    page.click("#steps button[data-step=extract]")
    page.wait_for_selector(".rv-blk")
    page.wait_for_selector(".rv-val")
    open_doc = page.evaluate("DA.review.state.viewer.docId")
    fields = [f for f in data["fields"] if f["doc_id"] == open_doc]
    numbers = [f for f in fields if vocab["field_keys"][f["key"]]["kind"] == "int"
               and vocab["field_keys"][f["key"]].get("unit") not in (None, "", "원")]
    assert numbers, "the plan states at least one counted value"
    values = " ".join(page.locator(".rv-val .v").all_inner_texts())
    for f in numbers:
        assert f"{f['value']}{vocab['field_keys'][f['key']]['unit']}" in values, f["key"]
    marks = page.locator(".rv-blk mark").all_inner_texts()
    assert any((f.get("raw") or f["value"]) in marks for f in numbers)
    if any(vocab["field_keys"][f["key"]]["kind"] == "pii" for f in fields):
        assert page.locator(".rv-mask").count() >= 1
    assert not re.search(r"01\d-\d{3,4}-\d{4}", page.content())  # no phone number reaches the page

    # 03: evidence search, with words offered from the table in force
    page.click("#steps button[data-step=index]")
    page.wait_for_selector(".rv-suggest .rv-mini")
    table = _get(base, "/api/criteria")
    offered = page.locator(".rv-suggest .rv-mini").all_inner_texts()
    assert 1 <= len(offered) <= 6 and set(offered) <= {w for it in table["items"] for w in it.get("evidence", [])}
    page.fill(".rv-search input", offered[0])
    page.click(".rv-search button[type=submit]")
    page.wait_for_selector(".rv-hit")
    assert page.locator(".rv-hit").count() >= 1
    page.locator(".rv-hit").first.click()
    page.wait_for_selector(".rv-blk.focus")

    # 01: classification table with a type selector per file
    page.click("#steps button[data-step=classify]")
    page.wait_for_selector("[data-doctype]")
    assert page.locator("[data-doctype]").count() == len(docs)
    assert page.errors == []  # type: ignore[attr-defined]


def test_inbox_drop_shows_up_on_home(server, page, samples):
    base, home = server
    page.click("#home-btn")
    page.wait_for_selector(".case-item:has-text('2026-0731')")
    assert page.locator("#rv-home-inbox .rv-path").is_visible()
    shutil.copyfile(samples["case_0802"], Path(home) / "inbox" / samples["case_0802"].name)
    page.wait_for_selector(".case-item:has-text('2026-0802')", timeout=90_000)
    assert page.errors == []  # type: ignore[attr-defined]
