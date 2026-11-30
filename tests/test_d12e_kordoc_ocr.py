"""H-12: OCR placement validated on REAL kordoc 4.22.16 output, not on authored JSON (declared residual 2 of
an earlier revision, reviewer A round 5). tests/fixtures/kordoc_ocr/*.json are kordoc's results for fictional scanned PDFs (text
rendered to images) made by tools/make_ocr_fixtures.py with the app's own call (kordoc_bridge.parse_args): pages
turned 90 and 180 degrees by the viewer, a sideways image, two columns, a table, and typed pages with a scanned
column, table or region. For every shape: every OCR line kordoc kept is in OCR-marked text (or its page is marked
unverified), nothing kordoc read by OCR is treated as typed, typed text stays typed, values read from the scans are
OCR values, and «not found» over a page with unread content is held.

What kordoc does on each shape (recorded in the fixtures):
  scan_rot90 / scan_rot180   whole-page OCR of the turned view: wrong orientation, garbage lines, many low-confidence
                             lines dropped (OCR_LOW_CONF); OCR tables carry no «ocr» font, only OCR line boxes
  scan_sideways              no OCR line at all (none kept, none dropped): an image block only; the page has no
                             text, which the rules treat as a page they could not read (rules._blank_page)
  scan_two_column            whole-page OCR; both columns end up in ONE table block (no «ocr» font)
  scan_table                 whole-page OCR; one table block (no «ocr» font)
  mixed_table                little typed text beside a large image: the WHOLE page is OCR'd, the typed heading
                             comes back as OCR text (over-marking, safe)
  mixed_two_column           a scanned column of 4.8% of the page: below kordoc's 5% «large image» cut, neither OCR'd
                             nor reported; its text is simply missing (an image block remains)
  mixed_rot90                a typed line and a scanned region on a turned page: whole-page OCR in the wrong
                             orientation (garbage), low-confidence lines dropped
  mixed_regions      a typed page with a scanned table (about 9% of the page) and a small scanned line (under
                             1%): kordoc OCRs only the table region (`regionsOnly`), the small line is neither read nor
                             reported; the page must count as unread (I-6, reviewer A residual 3)

Every fixture carries a `_fixture` stamp written by the generator: the version of the vendored kordoc package
that made it and the app's own flags (kordoc_bridge.parse_args); regenerating them reproduces the JSON exactly.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from docassist import extract, kordoc_bridge, rules

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "kordoc_ocr"
NAMES = sorted(p.stem for p in FIXTURES.glob("*.json"))
TYPED = {  # text the fixture generator typed (a text layer); everything else on these pages was read by OCR
    "mixed_two_column": ["1일차 13:00 개회 및 안전 안내", "1일차 15:00 체험 마당", "1일차 18:00 저녁 식사"],
    "mixed_regions": ["가상 야외형 행사계획서(가상 사례)", "1. 행사 개요: 가상한마음시민회 3일간 가을 축제",
                      "2. 참가 대상: 시민 누구나 60명, 현장 책임자 2명", "3. 운영 일정: 1일차 개회, 2일차 걷기, 3일차 폐회",
                      "4. 시설물 설치: 무대 1동, 천막 6동, 철거 22:00",
                      "5. 안전 관리: 행사 전 안전 교육, 비상 연락망 운영, 응급 조치 담당 지정"],
}
VENDORED = Path(__file__).resolve().parent.parent / "vendor" / "kordoc" / "node_modules" / "kordoc" / "package.json"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _squash(s: str) -> str:
    return kordoc_bridge._squash(s)  # noqa: SLF001


def _ocr_and_typed(block) -> tuple[str, str]:
    """(the block's text read by OCR, the rest), squashed: by `styled` False, else by its OCR spans."""
    text = block.text or ""
    if block.styled is False:
        return _squash(text), ""
    spans = block.ocr_spans or []
    ocr = "".join(ch for i, ch in enumerate(text) if any(s <= i < e for s, e in spans))
    typed = "".join(ch for i, ch in enumerate(text) if not any(s <= i < e for s, e in spans))
    return _squash(ocr), _squash(typed)


def test_the_fixtures_are_there_and_made_by_the_pinned_engine():
    """reviewer A (tests that do not test): the round-5 check read fixture names and basic fields only. Each fixture now
    carries the stamp the generator writes: the vendored kordoc's version and the app's own kordoc flags."""
    assert set(NAMES) == {"scan_rot90", "scan_rot180", "scan_sideways", "scan_two_column", "scan_table",
                          "mixed_table", "mixed_two_column", "mixed_rot90", "mixed_regions"}
    flags = [a for a in kordoc_bridge.parse_args([], Path("OUT")) if a != "OUT"]
    assert flags == ["--format", "json", "--ocr-lines", "-d"]
    pinned = json.loads(VENDORED.read_text(encoding="utf-8"))["version"] if VENDORED.is_file() else "4.22.16"
    for name in NAMES:
        data = _load(name)
        assert data["success"] and data["fileType"] == "pdf" and "images" not in data
        stamp = data["_fixture"]
        assert stamp["kordoc"] == pinned == "4.22.16" and stamp["flags"] == flags, (name, stamp)
        assert re.fullmatch(r"[0-9a-f]{64}", stamp["pdf_sha256"])


@pytest.mark.parametrize("name", NAMES)
def test_every_kept_ocr_line_has_ocr_provenance(name):
    """Every OCR line kordoc kept is found in OCR-marked text of its page (in order, gaps allowed: kordoc joins and
    splits lines when it builds blocks and tables), or its page is recorded unverified (`ocr_unplaced`)."""
    data = _load(name)
    pd = kordoc_bridge.parse_json(data)
    for page in data.get("ocrLines") or []:
        no = int(page.get("pageNumber") or 1)
        ocr_text = "".join(_ocr_and_typed(b)[0] for b in pd.blocks if b.page == no)
        for ln in page.get("lines") or []:
            if ln.get("dropped"):
                continue
            t = _squash(ln.get("text") or "")
            if not t:
                continue
            assert kordoc_bridge._in_order(t, ocr_text) or no in pd.ocr_unplaced, (name, ln.get("text"))  # noqa: SLF001


@pytest.mark.parametrize("name", NAMES)
def test_nothing_read_by_ocr_is_treated_as_typed(name):
    """The text left unmarked is only text the generator typed: on the scanned shapes nothing at all."""
    pd = kordoc_bridge.parse_json(_load(name))
    typed_truth = "".join(_squash(t) for t in TYPED.get(name, []))
    for b in pd.blocks:
        if b.kind == "image":  # its «text» is kordoc's file name for the picture («image_001.png»), not document text
            continue
        _, typed = _ocr_and_typed(b)
        rest = typed
        for t in TYPED.get(name, []):
            rest = rest.replace(_squash(t), "")
        assert not rest or kordoc_bridge._in_order(rest, typed_truth), (name, b.kind, b.text[:60], rest)  # noqa: SLF001


def test_typed_text_stays_typed():
    pd = kordoc_bridge.parse_json(_load("mixed_two_column"))
    typed = [b for b in pd.blocks if b.kind != "image"]
    assert typed and all(b.styled is not False and not b.ocr_spans for b in typed)


@pytest.mark.parametrize("name", ["scan_table", "mixed_table"])
def test_values_read_from_a_scanned_table_are_ocr_values(name):
    """«안전요원 | 1명» in kordoc's OCR table block (no «ocr» font of its own): extracted as an OCR value."""
    pd = kordoc_bridge.parse_json(_load(name))
    blocks = [{"id": i, "page": b.page, "seq": b.seq, "kind": b.kind, "text": b.text, "table": b.table,
               "styled": 0 if b.styled is False else 1, "ocr_spans": b.ocr_spans} for i, b in enumerate(pd.blocks)]
    doc = {"id": "d", "doc_type": "staffing", "filename": f"{name}.pdf"}
    vals = [v for v in extract.extract_document(doc, blocks) if v.key == "safety_staff_count"]
    assert vals and all(v.ocr for v in vals), [(v.value, v.ocr) for v in vals]


@pytest.mark.parametrize("name, unread", [
    ("mixed_two_column", True),     # the scanned column kordoc neither read nor reported: the page counts unread
    ("mixed_regions", True),        # OCR read the table region only; the small scanned line was skipped
    ("scan_sideways", False),       # nothing read and nothing reported: the page without text is what holds it
    ("scan_rot90", True), ("scan_rot180", True), ("mixed_rot90", True),   # low-confidence lines dropped
    ("scan_table", False), ("scan_two_column", False), ("mixed_table", False),  # read in full by OCR
])
def test_pages_with_unread_content_are_recorded(name, unread):
    pd = kordoc_bridge.parse_json(_load(name))
    assert bool(pd.unread["doc"] or pd.unread["pages"]) is unread, pd.unread
    if name in ("mixed_two_column", "mixed_regions"):
        assert pd.unread["pages"] == {"1": ["IMAGE"]}
    if name == "scan_sideways":  # no text on the page and no record that it is empty: the rules hold «not found»
        blocks = [{"page": b.page, "kind": b.kind, "text": b.text} for b in pd.blocks]
        row = {"file_type": "pdf", "page_count": pd.page_count, "blank_pages": json.dumps(pd.blank_pages),
               "parse_rev": kordoc_bridge.BLANK_PAGES_REV}
        assert pd.blank_pages == [] and rules._blank_page(row, blocks) == 1  # noqa: SLF001


def test_a_page_ocrd_in_regions_is_recorded_as_kordoc_reports_it():
    """mixed_regions on real kordoc output: region-only OCR (`regionsOnly`), two pictures, no warning about the small
    one; the OCR'd table is OCR text, the typed lines stay typed, and the small line's text is nowhere."""
    data = _load("mixed_regions")
    assert [e.get("regionsOnly") for e in data["ocrLines"]] == [True]
    assert sum(1 for b in data["blocks"] if b["type"] == "image") == 2
    assert {w.get("code") for w in data.get("warnings") or []} == {"OCR_APPLIED"}
    pd = kordoc_bridge.parse_json(data)
    text = "".join(_squash(b.text) for b in pd.blocks)
    assert "불빛 공연" not in text
    table = next(b for b in pd.blocks if b.kind == "table")
    assert _ocr_and_typed(table)[0] and not _ocr_and_typed(table)[1]


def test_garbage_from_a_turned_page_never_reads_as_a_typed_value():
    """The wrong-orientation OCR of a turned page gives no typed value at all (and no value of a known label)."""
    for name in ("scan_rot90", "scan_rot180", "mixed_rot90"):
        pd = kordoc_bridge.parse_json(_load(name))
        blocks = [{"id": i, "page": b.page, "seq": b.seq, "kind": b.kind, "text": b.text, "table": b.table,
                   "styled": 0 if b.styled is False else 1, "ocr_spans": b.ocr_spans} for i, b in enumerate(pd.blocks)]
        vals = extract.extract_document({"id": "d", "doc_type": "plan", "filename": "x.pdf"}, blocks)
        assert all(v.ocr for v in vals), [(v.key, v.value) for v in vals if not v.ocr]
        assert not re.search(r"[가-힣]", "".join(_ocr_and_typed(b)[1] for b in pd.blocks))
