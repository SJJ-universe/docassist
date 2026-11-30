"""D12 review fixes, round 8: D-02. Each case reproduces a line of the final adversarial
confirmation review of the code (reviewer B, findings 1-4 with probes g1, g1b, g2, g3 and g6) or one of its controls,
in its expected direction, as a unit (rules.consult_kinds) and through blocks -> extract -> judge.

  K-1  an answered field is never ignored: a body block of a section whose title names the act that yields no
       statement is «unclear», quoting its first line; a parenthesis swallowed into the label that holds anything
       but another act makes an unanswered label «doubt» (an answer value there holds any answer); a «none» from the
       mark reader while the text holds «(X)», «●» beside an option or a tick without an option is «doubt»
  K-2  qualifiers are seen where J-1 and J-2 said: in a table (a non-blank line after the answer in its cell, a
       non-empty row below that is no «label:» row); by position (the nearest overlapping block below in the
       section, at any distance, and the next page's first block when only a page number lies below; «- 단, …» is
       a note); after a colon answer every following block but a «label:» line or a heading holds; a «list» line
       numbered «N)» and a heading numbered deeper than its section's title are candidates, not section titles; a
       following line numbered as a sub-item («1)», «가)», «(1)») holds the line above it
  K-3  «작성일자», «작성 일자», «신청일자» and «제출일자» give the document's date like «작성일», «신청일», «제출일»
  K-4  a lone tick paired by row is yes only under a yes token (or with nothing above it); an empty right cell beside
       a tick elsewhere in the row is doubt
Fictional data only.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from docassist import extract, judge, kordoc_bridge, llm, pipeline, rules, store

from .d12b_util import by_item, use_table
from .test_d12f_d02 import SENTENCE, SET_HWPX, SET_PDF, UNSETTLED, _check, _unit
from .test_s2a_llm import offline_client


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


# ---- documents as the review's probes build them ------------------------------------------------------------------

def P(text: str, **kw) -> dict:
    return {"text": text, **kw}


def H(text: str, **kw) -> dict:
    return {"text": text, "kind": "heading", **kw}


def T(cells: list[list[str]], **kw) -> dict:
    return {"text": kordoc_bridge._table_text(cells), "table": cells, "kind": "table", **kw}  # noqa: SLF001


def bb(x: float, y: float, w: float = 300, h: float = 12, page: int = 1) -> dict:
    return {"page": page, "x": x, "y": y, "width": w, "height": h}


HEAD = [P("행사 유형: 일반단체 야외형"), P("현장 책임자: 김민수")]
APP_YES = ("사용신청서.hwpx", "application", [P("행사 유형: 일반단체 야외형"), T([["구청장 승인 여부", "예"]])])
APP_NO = ("사용신청서.hwpx", "application", [P("행사 유형: 일반단체 야외형"), T([["구청장 승인 여부", "아니오"]])])


def _bundle(docs: list[tuple[str, str, list[dict]]]) -> dict:
    """D-02 over several documents through blocks -> extract -> judge: (file name, document type, blocks), a block
    being {"text", "kind"?, "table"?, "bbox"?, "page"?} (kordoc's kinds; a table when it has cells)."""
    use_table(keep={"D-02"})
    cid = store.create_case("2026-9878", "가상 구청 협의", "test")
    for filename, dt, blocks in docs:
        did = store.add_document(cid, filename=filename, doc_type=dt, parse_ok=1,
                                 page_count=max([b.get("page", 1) for b in blocks] or [1]),
                                 file_type=filename.rsplit(".", 1)[-1], parse_rev=pipeline.PARSE_REV)
        seqs: dict[int, int] = {}
        rows = []
        for b in blocks:
            page = b.get("page", 1)
            seqs[page] = seqs.get(page, 0) + 1
            kind = b.get("kind") or ("table" if b.get("table") else "paragraph")
            rows.append({"page": page, "seq": seqs[page], "kind": kind, "text": b["text"], "table": b.get("table"),
                         "bbox": b.get("bbox"), "styled": True})
        store.replace_blocks(did, rows)
    store.replace_fields(cid, [v.to_dict() for v in extract.extract_case(cid)])
    judge.run_case(cid)
    return by_item(cid)["D-02"]


def _plan(blocks: list[dict], ext: str | None = None) -> tuple[str, str, list[dict]]:
    ext = ext or ("pdf" if any(b.get("bbox") for b in blocks) else "hwpx")
    return f"행사계획서.{ext}", "plan", HEAD + blocks


def _unit_of(blocks: list[dict]) -> str:
    """The outcome of one document made of these blocks (rules.consult_kinds, the unit layer)."""
    return _unit([k for k, _ in _kinds(blocks)])


def _kinds(blocks: list[dict]) -> list[tuple[str, str]]:
    texts = [b["text"] for b in blocks]
    kinds = {i: b["kind"] for i, b in enumerate(blocks) if b.get("kind") and b["kind"] != "table"}
    boxes = [b.get("bbox") for b in blocks]
    table = blocks[0].get("table")
    return rules.consult_kinds(texts[0], table=table, more=texts[1:], kinds=kinds or None,
                               bboxes=boxes if any(boxes) else None)


# ---- K-1: an answered field is never ignored (finding 1, probes g1 and g1b) --------------------------------------

HELD_BUNDLES = [
    # (a) a form-(b) section whose only body says «no» or «pending» (an earlier revision read N1 as «no»: a regression)
    ("N1", [_plan([H("7. 구청 협의"), P("□ 미완료")]), APP_YES]),
    ("N2", [_plan([H("7. 구청 협의"), P("□ 협의 진행 중 (회신 대기)")]), APP_YES]),
    ("N3", [_plan([H("7. 구청장 승인"), P("□ 승인 대기")]), APP_YES]),
    ("N3b", [_plan([H("7. 구청장 승인"), P("□ 승인 받지 못함")]), APP_YES]),
    # (b) a parenthesised answer after the act
    ("N4", [_plan([P("구청장 승인 여부(□ 예 ■ 아니오)"), P(SENTENCE)])]),
    ("N5", [_plan([P("□ 구청 협의(미완료)")]), APP_YES]),
    ("N6", [_plan([P("구청장 승인 (미승인)")]), APP_YES]),
    # (c) marks the reader took for «nothing ticked»
    ("N7", [_plan([P(SENTENCE)]),
            ("사용신청서.hwpx", "application", [T([["구청장 승인 여부", "( ) 예 (X) 아니오"]])])]),
    ("N8", [_plan([P(SENTENCE)]), ("사용신청서.hwpx", "application", [P("구청장 승인 여부: ○ 예 ● 아니오")])]),
    # the mirror: an invisible yes beside a visible no gave 보완 필요
    ("M1", [_plan([P("구청장 승인: 미승인")]), ("사용신청서.hwpx", "application", [P("구청 협의 여부 (■ 예 □ 아니오)")])]),
    ("M2", [_plan([H("7. 구청 협의"), P("□ 협의 완료됨")]), APP_NO]),
    # a tick without an option is answered too, and an answer value in the label's parenthesis holds any answer
    ("tick", [_plan([P("구청 협의 여부: ■")]), ("사용신청서.hwpx", "application", [P("구청장 승인: 미승인")])]),
    ("paren", [_plan([P("구청 협의(미완료) 여부: 예")])]),
    # controls that stay held
    ("C1", [_plan([P(SENTENCE)]), APP_NO]),
    ("N1c", [_plan([H("7. 구청 협의"), P("□ 미완료")])]),
]


@pytest.mark.parametrize("name, docs", HELD_BUNDLES, ids=[n for n, _ in HELD_BUNDLES])
def test_k1_an_answered_field_is_never_ignored(home, name, docs):
    _check(_bundle(docs), "hold")


DECIDED_BUNDLES = [
    # the evaluation set's sentence and form (b), beside a yes
    ("E", [_plan([H("7. 구청 협의"), P("□ " + SENTENCE)]), APP_YES], "yes"),
    ("E-b", [_plan([H("7. 구청 협의"), P("□ 완료")]), APP_YES], "yes"),
    # a parenthesis that holds another act stays part of the label; with no answer the field is still unanswered
    ("act-paren", [_plan([P("구청 협의(구청장 승인) 여부:")]), APP_YES], "yes"),
    # boxes with nothing ticked are still no answer
    ("boxes", [_plan([P("구청 협의 여부: □ 예 □ 아니오")]), APP_YES], "yes"),
    ("brackets", [_plan([P(SENTENCE)]),
                  ("사용신청서.hwpx", "application", [T([["구청장 승인 여부", "( ) 예 ( ) 아니오"]])])], "yes"),
    # a recognised tick decides as before
    ("V-yes", [_plan([P(SENTENCE)]),
               ("사용신청서.hwpx", "application", [T([["구청장 승인 여부", "(V) 예 ( ) 아니오"]])])], "yes"),
    ("V-no", [("사용신청서.hwpx", "application", [P("행사 유형: 일반단체 야외형"), P("현장 책임자: 김민수"),
                                               T([["구청장 승인 여부", "( ) 예 (V) 아니오"]])])], "no"),
]


@pytest.mark.parametrize("name, docs, expected", DECIDED_BUNDLES, ids=[n for n, _, _ in DECIDED_BUNDLES])
def test_k1_controls_keep_their_verdicts(home, name, docs, expected):
    _check(_bundle(docs), expected)


@pytest.mark.parametrize("blocks, expected", [
    ([H("7. 구청 협의"), P("□ 미완료")], [("label", "구청 협의"), ("unclear", "7. 구청 협의 미완료")]),
    ([H("7. 구청 협의"), P("□ 협의 진행 중 (회신 대기)")],
     [("label", "구청 협의"), ("unclear", "7. 구청 협의 협의 진행 중 (회신 대기)")]),
    ([H("7. 구청장 승인"), P("□ 승인 대기")], [("label", "구청장 승인"), ("unclear", "7. 구청장 승인 승인 대기")]),
    ([H("7. 구청 협의"), P("□ 미완료"), P("□ 구청장 승인 완료")],
     [("label", "구청 협의"), ("unclear", "7. 구청 협의 미완료"), ("unclear", "구청장 승인 완료")]),
    ([H("7. 구청 협의"), T([["구분", "내용"], ["협의 일자", "미정"]])],
     [("label", "구청 협의"), ("unclear", "7. 구청 협의 구분 | 내용")]),
    ([P("구청장 승인 여부(□ 예 ■ 아니오)")], [("doubt", "구청장 승인 여부(□ 예 ■ 아니오)")]),
    ([P("□ 구청 협의(미완료)")], [("doubt", "구청 협의(미완료)")]),
    ([P("구청장 승인 (미승인)")], [("doubt", "구청장 승인 (미승인)")]),
    ([P("구청장 승인(확인) 여부:")], [("doubt", "구청장 승인(확인) 여부")]),
    ([P("구청 협의(미완료) 여부: 예")], [("doubt", "구청 협의(미완료) 여부: 예")]),
    ([T([["구청장 승인 여부", "( ) 예 (X) 아니오"]])], [("doubt", "구청장 승인 여부 ( ) 예 (X) 아니오")]),
    ([P("구청장 승인 여부: ○ 예 ● 아니오")], [("doubt", "구청장 승인 여부: ○ 예 ● 아니오")]),
    ([P("구청 협의 여부: ■")], [("doubt", "구청 협의 여부: ■")]),
    # controls: another act in the parenthesis, words in it with an answer, boxes with nothing ticked
    ([P("구청 협의(구청장 승인) 여부:")], [("label", "구청 협의(구청장 승인) 여부")]),
    ([P("구청장 승인(확인) 여부: 아니오")], [("no", "구청장 승인(확인) 여부: 아니오")]),
    ([P("구청장 승인(결재) 여부: 승인")], [("yes", "구청장 승인(결재) 여부: 승인")]),
    ([P("구청 협의 여부: □ 예 □ 아니오")], [("label", "구청 협의 여부: □ 예 □ 아니오")]),
    ([P("구청 협의 여부: ( ) 예 ( ) 아니오")], [("label", "구청 협의 여부: ( ) 예 ( ) 아니오")]),
    ([H("7. 구청 협의"), P("□ 완료")], [("label", "구청 협의"), ("yes", "7. 구청 협의 완료")]),
    ([H("7. 구청 협의"), P("□ " + SENTENCE), H("8. 안전 관리"), P("□ 안전요원 2명 배치")],
     [("label", "구청 협의"), ("yes", SENTENCE)]),
])
def test_k1_unit(blocks, expected):
    assert _kinds(blocks) == expected


def test_k1_the_held_reason_quotes_the_body_line(home):
    """N1: the reason quotes the section's body line under its heading (it was invisible: 충족 beside a yes)."""
    j = _bundle([_plan([H("7. 구청 협의"), P("□ 미완료")]), APP_YES])
    assert j["reason"] == f"현장 책임자 김●● 배치 · 7. 구청 협의 미완료 · {UNSETTLED}", j["reason"]
    assert {"□ 미완료", "7. 구청 협의"} <= {e["snippet"] for e in j["evidence"]}, j["evidence"]


def test_k1_marks_the_reader_does_not_count():
    """«none» from the mark reader is no answer only when nothing in the text may be a tick."""
    assert rules.answer_kind("( ) 예 (X) 아니오") == "doubt"
    assert rules.answer_kind("[ ] 예 [Y] 아니오") == "doubt"
    assert rules.answer_kind("○ 예 ● 아니오") == "doubt"
    assert rules.answer_kind("■") == "doubt" and rules.answer_kind("(V)") == "doubt"
    assert rules.answer_kind("( ) 예 ( ) 아니오") == "label" and rules.answer_kind("□ 예 □ 아니오") == "label"
    assert rules.answer_kind("□") == "label" and rules.answer_kind("( )") == "label"
    assert rules.answer_kind("■ 예 □ 아니오") == "yes" and rules.answer_kind("( ) 예 (V) 아니오") == "no"


# ---- K-2: qualifiers where J-1 and J-2 said (finding 2, probes g2, g3 and g6) -----------------------------------

QUALIFIED = [
    # (a) table cells and the row below
    ("Q1", [T([["구청장 승인: 완료\n- 단, 최종 결재는 행사 전 받을 예정"]])]),
    ("Q1c", [P("구청장 승인: 완료\n- 단, 최종 결재는 행사 전 받을 예정")]),
    ("Q2", [T([["구청 협의: 완료"], ["※ 회신 공문 미접수"]])]),
    ("Q3", [T([["구청 협의: 완료", ""], ["", "단, 최종 결재 전"]])]),
    ("Q3b", [T([["구청 협의: 완료"], ["미완료"]])]),
    # (b) positions: a gap of a blank line, a page footer, «- 단, …»
    ("Q13", [P("구청 협의: 완료", bbox=bb(72, 600)), P("- 단, 최종 결재 행사 전 예정", bbox=bb(72, 560))]),
    ("W1", [P("□ 구청장 승인 완료", bbox=bb(72, 600)), P("- 단, 최종 결재는 행사 전 예정", bbox=bb(72, 560))]),
    ("W1-far", [P("□ 구청장 승인 완료", bbox=bb(72, 600)), P("구청장 최종 결재는 행사 전 받을 예정", bbox=bb(72, 420))]),
    ("W1-pair", [P("구청 협의: 완료", bbox=bb(72, 600)), P("현장 책임자: 김민수", bbox=bb(72, 584, 120)),
                 P("※ 구청장 최종 결재 미완료", bbox=bb(200, 584, 170))]),   # a note beside a label on the next line
    ("Q14", [P("구청 협의: 완료", bbox=bb(72, 90)), P("- 1 -", bbox=bb(280, 30, 40)),
             P("- 단, 최종 결재 행사 전 예정", bbox=bb(72, 760, page=2), page=2)]),
    ("Q14-b", [P("□ 구청장 승인 완료", bbox=bb(72, 90)), P("1 / 2", bbox=bb(280, 30, 40)),
               P("구청장 최종 결재는 행사 전 받을 예정", bbox=bb(72, 760, page=2), page=2)]),
    ("Q14c", [P("구청 협의: 완료", bbox=bb(72, 90)), P("- 단, 최종 결재 행사 전 예정", bbox=bb(72, 760, page=2), page=2)]),
    ("W1c", [P("□ 구청장 승인 완료", bbox=bb(72, 600)), P("- 단, 최종 결재는 행사 전 예정", bbox=bb(72, 584))]),
    ("W-note", [P("- 단, 구청장 최종 결재는 행사 전"), P("□ 구청장 승인 완료")]),      # a «- 단, …» note in the section
    # (c) after a colon answer: a bullet or a number is no escape, in another block or on the next line
    ("Q7", [P("구청장 승인: 완료"), P("* 구청장 최종 결재는 행사 전 받을 예정")]),
    ("Q7b", [P("구청장 승인: 완료\n* 구청장 최종 결재는 행사 전 받을 예정")]),
    ("Q8", [P("구청 협의: 완료"), P("ㅇ 회신 공문 미접수(구두 협의만 함)")]),
    ("Q9", [P("구청 협의: 완료"), P("1) 최종 결재: 미완료")]),
    ("Q9b", [P("□ 구청장 승인 완료"), P("(1) 최종 결재: 미완료")]),
    # (d) a numbered list line or a deeper heading is no section title here
    ("S1", [H("7. 구청 협의"), P("□ 완료"), P("1) 최종 결재 행사 전 예정", kind="list")]),
    ("S1c", [H("7. 구청 협의"), P("□ 완료"), P("1) 최종 결재 행사 전 예정")]),
    ("S2", [P("□ 구청장 승인 완료"), P("2) 구청장 최종 결재 미완료", kind="list")]),
    ("S3", [P("구청 협의: 완료"), P("1) 회신 공문 미접수", kind="list")]),
    ("W3", [H("7. 구청 협의"), P("□ 완료"), H("가. 협의 내용"), P("□ 구청장 최종 결재 행사 전 예정")]),
]


@pytest.mark.parametrize("name, blocks", QUALIFIED, ids=[n for n, _ in QUALIFIED])
def test_k2_a_qualifier_holds_the_answer(home, name, blocks):
    assert _unit_of(blocks) == "hold", _kinds(blocks)
    _check(_bundle([_plan(blocks)]), "hold")


NOT_QUALIFIED = [
    # (a) a «label: answer» cell alone, or over another labelled row
    ("cell", [T([["구청 협의: 완료"]])]),
    ("cell-row", [T([["구청 협의: 완료"], ["현장 책임자: 김민수"]])]),
    ("cell-label", [T([["구청 협의: 완료", "현장 책임자: 김민수"], ["안전요원: 2명", ""]])]),
    ("cell-header", [T([["구청 협의: 완료"], ["구분", "내용"]])]),
    ("cell-numbered", [T([["1", "구청 협의: 완료"], ["2", "현장 책임자: 김민수"]])]),       # the row number is no note
    # (b) a «label:» line far below, the next section's title below, a page number and nothing on the next page,
    # the next page opening a new section
    ("far-label", [P("구청 협의: 완료", bbox=bb(72, 600)), P("현장 책임자: 김민수", bbox=bb(72, 420))]),
    ("next-title", [H("7. 구청 협의", bbox=bb(60, 630)), P("□ 완료", bbox=bb(72, 600)),
                    H("8. 안전 관리", bbox=bb(60, 500)), P("□ 안전요원 2명 배치", bbox=bb(72, 470))]),
    ("footer-only", [P("구청 협의: 완료", bbox=bb(72, 90)), P("- 1 -", bbox=bb(280, 30, 40))]),
    ("next-page-title", [P("□ 구청장 승인 완료", bbox=bb(72, 90)), P("- 1 -", bbox=bb(280, 30, 40)),
                         H("8. 기타", bbox=bb(60, 760, page=2), page=2)]),
    # (c) the next item, as test_d12g_d02.test_the_next_item_does_not_hold_the_answer, and numbered siblings
    ("label", [P("구청 협의: 완료"), P("현장 책임자: 김민수")]),
    ("bullet-label", [P("구청 협의: 완료"), P("□ 설치 위치: 무대")]),
    ("siblings", [P("1) 구청 협의: 완료"), P("2) 현장 책임자: 김민수")]),
    ("siblings-b", [P("(1) 구청장 승인: 완료\n(2) 현장 책임자: 김민수")]),
    # (d) a numbered «N.» list line is still a title, a sibling heading ends the section, the evaluation sentence
    ("N.-list", [P("구청 협의: 완료"), P("5. 설치 관리", kind="list")]),
    ("E1", [H("7. 구청 협의"), P("□ " + SENTENCE), H("8. 안전 관리"), P("□ 안전 요원 2명 배치")]),
    ("E2", [H("7. 구청장 승인"), P("□ 승인 받음"), H("8. 안전 관리")]),
    ("sibling-heading", [H("가. 구청 협의"), P("□ 완료"), H("나. 안전 관리"), P("□ 안전요원 2명 배치")]),
    ("set-pdf", [H(SET_PDF[0][0]), H(SET_PDF[0][1])]),
    ("set-hwpx", [H(SET_HWPX[0][0]), P(SET_HWPX[0][1])]),
]


@pytest.mark.parametrize("name, blocks", NOT_QUALIFIED, ids=[n for n, _ in NOT_QUALIFIED])
def test_k2_the_next_item_or_section_does_not_hold(home, name, blocks):
    assert _unit_of(blocks) == "yes", _kinds(blocks)
    _check(_bundle([_plan(blocks)]), "yes")


def test_k2_a_blank_line_still_ends_an_answer_inside_a_block():
    """J-1 for answers (test_d12g_d02.test_a_qualifying_line_after_a_colon_answer_holds_it): inside one block a blank
    line ends the answer; the next block is read by K-2 (c)."""
    assert _unit_of([P("구청 협의: 완료\n\n- 비상 연락망 별첨")]) == "yes"
    assert _unit_of([P("구청 협의: 완료"), P("- 비상 연락망 별첨")]) == "hold"


# ---- K-3: the document's own date under «…일자» (finding 3, a regression; probe g3) --------------------------------

def _d(x: date) -> str:
    return f"{x.year}. {x.month}. {x.day}."


def test_k3_date_labels_with_ja():
    def own(text: str) -> date | None:
        return rules._stated_date([{"text": text, "styled": True}])[0]  # noqa: SLF001

    assert own("작성일자: 2026. 2. 1.") == date(2026, 2, 1)
    assert own("□ 작성 일자: 2026. 2. 2.") == date(2026, 2, 2)
    assert own("신청일자: 2026. 2. 3.") == date(2026, 2, 3)
    assert own("제출 일자 2026. 2. 4.") == date(2026, 2, 4)
    assert rules._stated_date([{"text": "작성 일자 | 2026. 2. 5.", "table": [["작성 일자", "2026. 2. 5."]],  # noqa: SLF001
                                "styled": True}]) == (date(2026, 2, 5), False)
    # still anchored at the start of a line or a cell: other dates stay out
    assert own("결과보고서 제출일자: 2026. 1. 10.") is None
    assert own("참가 신청일자: 2026. 1. 11.") is None
    assert own("작성일시: 2026. 1. 12.") is None


@pytest.mark.parametrize("name, docs", [
    ("D1", lambda w, a: [_plan([P(f"작성일자: {_d(w)}"), P(f"구청장 승인일: {_d(a)}")])]),
    ("D1c", lambda w, a: [_plan([P(f"작성일: {_d(w)}"), P(f"구청장 승인일: {_d(a)}")])]),
    ("D2", lambda w, a: [_plan([T([["작성 일자", _d(w)]]), P(f"구청장 승인 및 현장 책임자 배치 협의 완료 ({_d(a)})")])]),
    ("D3", lambda w, a: [_plan([P(f"구청 협의 일자: {_d(a)}")]),
                         ("사용신청서.hwpx", "application", [P(f"신청일자: {_d(w)}")])]),
    ("D3b", lambda w, a: [_plan([P(f"제출일자: {_d(w)}"), P(f"구청 협의 일자: {_d(a)}")])]),
])
def test_k3_a_consultation_dated_after_the_document_is_a_plan(home, name, docs):
    """Probe g3: the plan written 60 days ago, the approval dated 30 days ago (the case is made today)."""
    t = date.today()
    _check(_bundle(docs(t - timedelta(days=60), t - timedelta(days=30))), "hold")


def test_k3_a_consultation_dated_before_the_document_decides(home):
    t = date.today()
    written, approval = t - timedelta(days=30), t - timedelta(days=60)
    _check(_bundle([_plan([P(f"작성일자: {_d(written)}"), P(f"구청장 승인일: {_d(approval)}")])]), "yes")
    _check(_bundle([_plan([T([["작성 일자", _d(written)]]),
                           P(f"구청장 승인 및 현장 책임자 배치 협의 완료 ({_d(approval)})")])]), "yes")


# ---- K-4: check matrices with other headers (finding 4, probe g2) -------------------------------------------------

MATRICES = [
    ([["점검 항목", "미이행", "이행"], ["구청장 승인", "○", ""]], "hold"),            # Q4
    ([["구분", "N", "Y"], ["구청 협의 여부", "○", ""]], "hold"),                       # Q5
    ([["점검 항목", "부적합", "적합"], ["구청장 승인", "○", ""]], "hold"),            # was yes
    ([["점검 항목", "적합", "부적합"], ["구청장 승인", "", "○"]], "hold"),            # was «label» (ignored)
    ([["점검 항목", "이행", "미이행"], ["구청장 승인", "", "○"]], "hold"),            # was «label» (ignored)
    ([["점검 항목", "미이행", "이행"], ["보험 가입", "○", ""], ["구청장 승인", "○", ""]], "hold"),  # ticks above a tick
    ([["항목", "확인"], ["구청장 승인", "○"]], "hold"),                                # a header that is no yes token
    ([["항목", "미확인", "확인"], ["구청장 승인", "V", ""], ["현장 책임자 배치 여부", "", "V"]], "hold"),  # Q6
    # controls: under a yes token, with nothing above, the check matrices of J-2 (T7, T8)
    ([["점검 항목", "적합", "부적합"], ["구청장 승인", "○", ""]], "yes"),
    ([["점검 항목", "완료", "미완료"], ["보험 가입", "○", ""], ["구청장 승인", "○", ""]], "yes"),
    ([["구청장 승인", "○"]], "yes"),
    ([["보험 가입", "○"], ["구청장 승인", "○"]], "yes"),
    ([["점검 항목", "미완료", "완료"], ["구청장 승인", "○", ""]], "no"),              # T7
    ([["점검 항목", "예", "아니오"], ["구청장 승인", "", "○"]], "no"),                # T8
    ([["점검 항목", "미완료", "완료"], ["구청장 승인", "", "○"]], "yes"),
]


@pytest.mark.parametrize("cells, expected", MATRICES)
def test_k4_a_tick_is_read_only_under_its_option(home, cells, expected):
    assert _unit_of([T(cells)]) == expected, _kinds([T(cells)])
    _check(_bundle([_plan([T(cells)])]), expected)
