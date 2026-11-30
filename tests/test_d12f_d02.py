"""D12 review fixes, round 6: I-1, D-02 inverts its default. Each case reproduces a line of the adversarial
confirmation reviews of the code (reviewer A 1 table; reviewer B 1 a-d with probes s1, s2, s3) or one of their
controls, in its expected direction, as a unit (rules.consult_kinds) and through blocks -> extract -> judge.

  yes      only a WHOLE recognised answer in an unambiguous place: one affirmative token after the colon, in the
           table cell a confirmed layout pairs with the label, or (for an empty label) on the next line / next block /
           block to the right within 150 pt / block on the next line; exactly one tick on the affirmative option; a
           full date under a «…일/일자» label on or before the document's own date
  no       one negative token, or exactly one tick on the negative option
  판단 유보 everything else («구청 협의 답을 확정하지 못함 · 원문 확인»)
Lead decision I-1a relaxed this for completion sentences (the section «7. 구청 협의» whose only line is «□ 구청장
승인 및 현장 책임자 배치 협의 완료», and such a line that names the act anywhere): the section at the end. Round 7
replaced I-1a's word lists by an allowlist of shapes bound to the act (lead decision J-1), made table and positioned
answers stricter (J-2) and the reference date the earlier of the document's own date and the day received (J-4);
the expectations those decisions changed say so where they stand, and tests/test_d12g_d02.py holds the round-7 lines.
Fictional data only.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from docassist import extract, judge, kordoc_bridge, llm, pipeline, rules, store

from .d12b_util import by_item, use_table
from .test_s2a_llm import offline_client

UNSETTLED = "구청 협의 답을 확정하지 못함 · 원문 확인"


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


def _bb(x: float, y: float, w: float = 120, h: float = 12) -> dict:
    return {"page": 1, "x": x, "y": y, "width": w, "height": h}


def _t(cells: list[list[str]]) -> tuple[str, list[list[str]]]:
    return kordoc_bridge._table_text(cells), cells  # noqa: SLF001 - the block text kordoc_bridge builds


def d02_case(texts: list[str] | str, tables: list | None = None, bboxes: list | None = None, file_type: str = "pdf",
             ocr: dict[int, str] | None = None, head: list[str] | None = None,
             kinds: dict[int, str] | None = None) -> dict:
    """D-02 through blocks -> extract -> judge: a plan with «행사 유형» and a typed manager, then the given blocks
    (`ocr`: block index -> the text of that block read by OCR; `kinds`: block index -> kordoc block kind)."""
    use_table(keep={"D-02"})
    cid = store.create_case("2026-9877", "가상 구청 협의", "test")
    did = store.add_document(cid, filename=f"행사계획서.{file_type}", doc_type="plan", parse_ok=1, page_count=1,
                             file_type=file_type, parse_rev=pipeline.PARSE_REV)
    lines = [texts] if isinstance(texts, str) else list(texts)
    head = ["행사 유형: 일반단체 야외형", "현장 책임자: 김민수"] if head is None else head
    blocks = [{"page": 1, "seq": i + 1, "kind": "paragraph", "text": t, "table": None, "bbox": None, "styled": True}
              for i, t in enumerate(head)]
    for j, t in enumerate(lines):
        table = (tables or [None] * len(lines))[j]
        part = (ocr or {}).get(j)
        spans = [[t.index(part), t.index(part) + len(part)]] if part else None
        kind = (kinds or {}).get(j) or ("table" if (table or " | " in t) else "paragraph")
        blocks.append({"page": 1, "seq": len(head) + j + 1, "kind": kind,
                       "text": t, "table": table, "bbox": (bboxes or [None] * len(lines))[j], "styled": True,
                       "ocr_spans": spans})
    store.replace_blocks(did, blocks)
    store.replace_fields(cid, [v.to_dict() for v in extract.extract_case(cid)])
    judge.run_case(cid)
    return by_item(cid)["D-02"]


VERDICT = {"yes": ("met", None), "no": ("supplement", None), "hold": ("defer", None)}


def _check(j: dict, expected: str) -> None:
    assert (j["verdict"], j["guard"]) == VERDICT[expected], j["reason"]
    if expected == "hold":
        assert j["reason"].endswith(UNSETTLED), j["reason"]
    elif expected == "no":
        assert "구청 협의 안 됨" in j["reason"]


# ---- the lines of both reviews, one block each ------------------------------------------------------------------

LINES = [
    # reviewer A 1 (rows 3-6): wrapped or long negatives, pending wording, another subject
    ("구청 협의: 완료\n아직 최종 승인은 받지 못한 상태임", "hold"),
    ("구청 협의: 완료 " + "가상 구청 측과 일정과 인원을 여러 차례 조율하였으며 세부 사항은 추후 정리 예정이고 " * 2
     + "최종 승인 못 받음", "hold"),
    ("구청 협의: 아직 승인 전", "hold"),
    ("구청 협의: 승인서 양식 확인", "hold"),
    # reviewer B 1 (b): an empty answer never borrows another field's words
    ("구청 협의 여부:\n입주민 동의서 제출", "hold"),
    ("구청 협의 완료 여부:\n천막 점검 완료", "hold"),
    ("구청장 승인 여부:\n안전 교육 실시 완료", "hold"),
    ("구청 협의 여부:\n보험 가입 확인", "hold"),
    ("구청 협의 여부(구청장 승인): 미기재", "hold"),
    ("구청 협의(구청장 승인) 여부: -", "hold"),
    ("구청 협의 여부(구청장 승인):", "hold"),
    # reviewer B 1 (c): planned, conditional or future answers
    ("구청 협의: 9월 중 완료", "hold"),
    ("구청 협의: 행사 2주 전까지 완료", "hold"),
    ("구청 협의: 완료할 계획임", "hold"),
    ("구청 협의: 행사 전 구청장 승인 받을 계획", "hold"),
    ("구청장 승인: 승인 후 시행", "hold"),
    ("구청 협의: 완료될 것임", "hold"),
    ("구청 협의: 완료 시 제출", "hold"),
    ("구청장 승인: 결재 상신 후 승인 받을 것", "hold"),
    # reviewer B 1 (d): words about another subject
    ("구청 협의: 입주민 동의서 첨부", "hold"),
    ("구청 협의 미완료 시 조치: 승인 후 개최", "hold"),
    # probe s1 (the remaining shapes)
    ("구청 협의 여부: 미기재 (구청장 승인 완료 후 제출)", "hold"),
    ("구청 협의 여부:(미기재)보험가입:완료", "hold"),
    ("구청장 승인일: 02-123-4567", "hold"),
    ("구청 협의 일자: 9. 1. 이후", "hold"),
    # probe s3 (label words, mixed answers, lexicon checks)
    ("구청장 승인 및 동의 여부:", "hold"),
    ("구청 협의 결과 확인: 미정", "hold"),
    ("구청 협의 여부: 해당 없음", "hold"),
    ("구청 협의 여부: 무", "hold"),
    ("구청 협의 여부: 유", "hold"),
    ("구청장 승인: 有", "hold"),
    ("구청 협의: 불필요", "hold"),
    ("구청 협의 여부: 예 (단, 구청장 승인은 미완료)", "hold"),
    ("구청 협의 여부: 완료 / 구청장 승인 여부: 미정", "hold"),
    ("구청 협의: 완료(예정)", "hold"),
    ("구청 협의: 완료 아님", "hold"),
    ("구청 협의: 완료하지 않음", "hold"),          # a negative sentence, not a whole negative token
    ("구청 협의: 완료 예정일: 9. 1.", "hold"),       # «완료» is not the whole answer up to the end of the line
    ("[ ] 구청 협의 완료", "hold"),                   # a box mark, not a bullet: no completion sentence (I-1a)
    ("구청 측과 협의 완료", "hold"),                  # an earlier revision J-1: «구청 측과» is no act of the allowlist (was yes)
    ("구청과 협의 완료", "yes"),                      # ... «구청과 협의» is
    ("천막 협의 완료 여부: 예", "hold"),             # a consultation of another subject is no office label
    # controls: whole answers in their place, both directions
    ("구청 협의: 완료", "yes"),
    ("구청 협의 여부: 예", "yes"),
    ("구청장 승인 여부: 승인 완료", "yes"),
    ("구청 협의 결과: 협의 완료", "yes"),
    ("구청장 승인(확인) 여부: 아니오", "no"),
    ("구청 협의: 미완료", "no"),
    ("구청 협의 완료 여부: X", "no"),
    ("구청 협의 여부: □예 ■아니오", "no"),
    ("구청 협의 여부: ■예 □아니오", "yes"),
    ("구청 협의 여부:\n예", "yes"),                  # the next line holds nothing but an answer token
    ("구청 협의 여부:\n예\n현장 책임자: 김민수", "yes"),  # ... and the line after it opens a new item
    ("구청 협의 여부:\n예\n(구청장 결재 대기)", "hold"),   # ... unless the next line continues it
    ("구청 협의: 완료\n현장 책임자: 김민수", "yes"),
    ("구청 협의 여부 | 미완료", "no"),
    ("구청 협의 여부 | 예", "yes"),
]


def _kinds(text: str, **kw) -> list[str]:
    return [k for k, _ in rules.consult_kinds(text, **kw)]


def _unit(kinds: list[str]) -> str:
    """The item's outcome from the statements of one block (the rule's aggregation)."""
    answered = [k for k in kinds if k != "label"]
    if answered and all(k == "yes" for k in answered):
        return "yes"
    if answered and all(k == "no" for k in answered):
        return "no"
    return "hold"


@pytest.mark.parametrize("line, expected", LINES)
def test_d02_unit(line, expected):
    assert _unit(_kinds(line)) == expected, (line, rules.consult_kinds(line))


@pytest.mark.parametrize("line, expected", LINES)
def test_d02_end_to_end(home, line, expected):
    _check(d02_case(line), expected)


# ---- tables: the answer cell paired by a confirmed layout (reviewer A 1 rows 1-2; reviewer B 1 a, b; probe s2) ---------------

TABLES = [
    # reviewer A 1 row 1: a column layout; the neighbouring header's «동의» is no answer. (J-2) a column layout
    # holds only when nothing else stands beside the answer: the neighbouring «완료» holds it (was «no»)
    ([["구청 협의 여부", "대표자 동의 여부"], ["미완료", "완료"]], "hold"),
    # reviewer A 1 row 2: the consultation's answer is blank; the neighbouring «승인» header and its «완료» do not answer it
    ([["구분", "구청 협의 여부", "차량 승인 여부"], ["결과", "-", "완료"]], "hold"),
    # reviewer B 1 (a): label in the first column, a neighbouring header with an affirmative word (J-2: held, was no / yes)
    ([["구청장 승인", "입주민 동의"], ["미승인", "완료"]], "hold"),
    ([["구청장 승인", "입주민 동의"], ["승인", "완료"]], "hold"),         # the same table, answered yes
    # reviewer B 1 (b): an empty answer cell; the next row's label or the next header never answers
    ([["구청 협의 여부", ""], ["입주민 동의 여부", "완료"]], "hold"),
    ([["구청장 승인", "입주민 동의", "보험 가입"], ["", "완료", "완료"]], "hold"),
    # probe s2
    ([["구청장 승인 여부", ""], ["보험 가입 확인", "미가입"]], "hold"),
    ([["구청 협의 여부", ""], ["서약서 제출", "예"]], "hold"),
    ([["구분", "구청 협의", "입주민 동의"], ["여부", "", "완료"]], "hold"),
    ([["구청 협의", "보험"], ["", "가입 완료"]], "hold"),
    ([["구청 협의 여부", "", "팀장 확인 필요 없음"]], "hold"),
    # controls, both directions
    ([["구청 협의 여부", "미완료"], ["입주민 동의 여부", "완료"]], "no"),     # row layout
    ([["구청 협의 여부", "완료"], ["입주민 동의 여부", "미완료"]], "yes"),
    # a column layout with a cell beside the answer: held (J-2), these were yes / no
    ([["구분", "구청 협의", "현장 책임자"], ["여부", "완료", "김민수"]], "hold"),  # behind a «구분» column
    ([["구청 협의", "현장 책임자"], ["완료", "김민수"]], "hold"),               # ... and with the label in column 0
    ([["구청 협의", "현장 책임자"], ["미완료", "김민수"]], "hold"),
    ([["구분", "구청 협의"], ["1반", "완료"], ["2반", "미완료"]], "hold"),      # two answer rows that disagree
    ([["구청 협의", "보험 가입"], ["완료", "완료"], ["현장 책임자", "안전요원"], ["김민수", "2명"]], "hold"),
    ([["구청 협의", "완료"], ["미완료", "비고"]], "hold"),                    # right and below both answer values
    ([["구청 협의 여부", "보험 가입 여부"], ["완료", "-"]], "hold"),
    # ... and the column layouts that stay: nothing beside the answer
    ([["구청 협의"], ["완료"]], "yes"),
    ([["구청 협의", "현장 책임자"], ["완료", ""]], "yes"),
    ([["구청 협의 여부", ""], ["미완료", ""]], "no"),
]


@pytest.mark.parametrize("cells, expected", TABLES)
def test_d02_tables_unit(cells, expected):
    text, table = _t(cells)
    assert _unit(_kinds(text, table=table)) == expected, (cells, rules.consult_kinds(text, table=table))


@pytest.mark.parametrize("cells, expected", TABLES)
def test_d02_tables_end_to_end(home, cells, expected):
    text, table = _t(cells)
    _check(d02_case([text], tables=[table]), expected)


# ---- separate blocks: positions and reading order (reviewer B 1 b; probe s2) ---------------------------------------------

BLOCKS = [
    # reviewer B 1 (b): the next HWPX paragraph is another item
    (["구청 협의 여부:", "입주민 동의서 제출"], None, "hwpx", "hold"),
    (["구청 협의 여부:", "현장 책임자: 김민수"], None, "hwpx", "hold"),
    # a block far to the right on the same line (another column), and the next form line below
    (["구청 협의 여부:", "(인) 확인"], [_bb(72, 600, 100), _bb(470, 600, 50)], "pdf", "hold"),
    (["구청장 승인 여부:", "완료"], [_bb(72, 600, 110), _bb(500, 601, 30)], "pdf", "hold"),
    (["구청 협의 여부:", "천막 안전 점검 완료"], [_bb(72, 600, 100), _bb(72, 584, 140)], "pdf", "hold"),
    # a block two lines down is not the next line
    (["구청 협의 여부:", "완료"], [_bb(72, 600, 100), _bb(72, 560, 40)], "pdf", "hold"),
    # an answer to the right AND a note below it: which one answers is not told
    (["구청 협의 여부:", "완료", "(구청장 결재 후 확정)"], [_bb(72, 600, 100), _bb(180, 600, 40), _bb(72, 586, 150)],
     "pdf", "hold"),
    # controls, both directions
    (["구청 협의 여부:", "미완료"], [_bb(72, 600, 100), _bb(180, 600, 40)], "pdf", "no"),
    (["구청 협의 여부:", "완료"], [_bb(72, 600, 100), _bb(180, 600, 40)], "pdf", "yes"),
    (["구청 협의 여부:", "완료"], [_bb(72, 600, 100), _bb(80, 586, 40)], "pdf", "yes"),
    (["구청 협의 여부:", "완료", "입주민 동의 여부: 완료"], [_bb(72, 600, 100), _bb(180, 600, 40), _bb(72, 586, 150)],
     "pdf", "yes"),                                              # the next form line is another item
    (["구청 협의 여부:", "예"], None, "hwpx", "yes"),
    (["구청 협의 여부:", "아니오"], None, "hwpx", "no"),
]


@pytest.mark.parametrize("texts, boxes, ftype, expected", BLOCKS)
def test_d02_blocks_unit(texts, boxes, ftype, expected):
    kinds = _kinds(texts[0], more=texts[1:], bboxes=boxes)
    assert _unit(kinds) == expected, (texts, kinds)


@pytest.mark.parametrize("texts, boxes, ftype, expected", BLOCKS)
def test_d02_blocks_end_to_end(home, texts, boxes, ftype, expected):
    _check(d02_case(texts, bboxes=boxes, file_type=ftype), expected)


def test_a_section_title_never_takes_an_answer(home):
    """«7. 구청 협의» (a heading block, as kordoc gives it) is a title, not a field: it never takes an answer from the
    blocks below. Since I-1a the ONLY body line of its section is read as a completion sentence (form b): «완료»
    alone under it is yes, with a second body line it is not."""
    _check(d02_case(["7. 구청 협의", "완료"], file_type="hwpx", kinds={0: "heading"}), "yes")
    _check(d02_case(["7. 구청 협의", "완료", "□ 현장 책임자: 김민수"], file_type="hwpx", kinds={0: "heading"}), "hold")
    _check(d02_case(["7. 구청 협의", "현장 책임자 2명 배치 예정"], file_type="hwpx", kinds={0: "heading"}), "hold")
    _check(d02_case(["7. 구청 협의", "구청 협의: 완료"], file_type="hwpx", kinds={0: "heading"}), "yes")


# ---- dates under a «…일/일자» label: on or before the document's own date ------------------------------------------

def test_a_date_answer_is_yes_only_on_or_before_the_documents_date(home):
    past = (date.today() - timedelta(days=30))
    future = (date.today() + timedelta(days=30))
    _check(d02_case(f"구청장 승인일: {past.year}. {past.month}. {past.day}."), "yes")
    _check(d02_case(f"구청 협의 일자: {future.year}. {future.month}. {future.day}."), "hold")   # a planned date
    _check(d02_case("구청장 승인일: 9. 1."), "hold")                                       # no year: undatable
    _check(d02_case("구청 협의 완료: 2026. 9. 1."), "hold")                                 # not a «…일/일자» label
    _check(d02_case("구청 협의: 2026. 9. 1."), "hold")
    # the document's own date decides: written on 2026-08-30, a consultation dated 9. 1. is a plan
    head = ["행사 유형: 일반단체 야외형", "현장 책임자: 김민수", "작성일: 2026. 8. 30."]
    _check(d02_case("구청장 승인일: 2026. 9. 1.", head=head), "hold")
    _check(d02_case("구청장 승인일: 2026. 8. 20.", head=head), "yes")


def test_the_reference_date():
    assert rules.answer_kind("2026. 9. 1.", date_label=True, ref=date(2026, 9, 1)) == "yes"
    assert rules.answer_kind("2026-09-02", date_label=True, ref=date(2026, 9, 1)) == "doubt"
    assert rules.answer_kind("2026년 9월 1일(화)", date_label=True, ref=date(2026, 10, 1)) == "yes"
    assert rules.answer_kind("2026. 9. 1.", date_label=True, ref=None) == "doubt"
    assert rules.answer_kind("2026. 9. 1.", date_label=False, ref=date(2026, 10, 1)) == "unclear"
    assert rules.answer_kind("2026. 9. 1. 완료", date_label=True, ref=date(2026, 10, 1)) == "unclear"


# ---- OCR anywhere in the evidence span holds the item (scan guard) -------------------------------------------------

@pytest.mark.parametrize("texts, tables, ocr, ftype", [
    (["구청 협의 여부 | 미완료"], None, {0: "미완료"}, "pdf"),
    ([_t([["구청장 승인 여부"], ["예"]])[0]], [[["구청장 승인 여부"], ["예"]]], {0: "예"}, "pdf"),  # the cell below
    (["구청 협의 여부:\n예"], None, {0: "예"}, "pdf"),                             # the borrowed next line
    (["구청 협의 여부:", "예"], None, {1: "예"}, "hwpx"),                          # the borrowed next block
    (["구청 협의: 완료"], None, {0: "완료"}, "pdf"),
])
def test_ocr_in_the_answer_holds(home, texts, tables, ocr, ftype):
    j = d02_case(texts, tables=tables, ocr=ocr, file_type=ftype)
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]
    j = d02_case(texts, tables=tables, file_type=ftype)  # nearby: typed throughout
    assert j["verdict"] in ("met", "supplement") and j["guard"] is None, j["reason"]


def test_mixed_statements_hold_and_empty_fields_do_not():
    """A yes beside other wording or a no is mixed (판단 유보); an empty field elsewhere does not undo a yes. Since an earlier revision
    a «※» line right after a yes holds it whatever it says (J-1 context: «※ 구청장 승인일:» was yes)."""
    assert _unit(_kinds("구청 협의: 완료\n※ 구청장 승인: 행사 전 받을 계획")) == "hold"
    assert _unit(_kinds("구청 협의: 완료\n※ 구청장 승인: 미승인")) == "hold"
    assert _unit(_kinds("구청 협의: 완료\n※ 구청장 승인일:")) == "hold"
    assert _unit(_kinds("구청 협의: 완료\n구청장 승인일:")) == "yes"
    assert _unit(_kinds("구청장 승인 및 현장 책임자 배치 협의 완료")) == "yes"    # the set's sentence (I-1a)
    assert _unit(_kinds("구청 협의: 완료\n구청장 승인 및 현장 책임자 배치 협의 미완료")) == "hold"  # yes beside no


def test_the_held_reason_quotes_the_statement(home):
    j = d02_case("구청 협의: 9월 중 완료")
    assert j["reason"] == f"현장 책임자 김●● 배치 · 구청 협의: 9월 중 완료 · {UNSETTLED}"


def test_nothing_about_the_consultation_is_still_a_request(home):
    j = d02_case("안전요원 2명 배치")
    assert (j["verdict"], j["reason"]) == ("supplement", "현장 책임자 김●● 기재 · 구청 협의 내용 없음")
    j = d02_case("현장 책임자 배치 협의 완료")  # named without the office: other wording, held instead of requested
    _check(j, "hold")


# ---- I-1a / J-1: completion sentences --------------------------------------------------------------------------
#
# The evaluation set and the samples state the consultation as a section «7. 구청 협의» whose only line is «□ 구청장
# 승인 및 현장 책임자 배치 협의 완료». Lead decision I-1a read such a sentence as «yes» by word lists; lead decision
# J-1 replaced the lists by an allowlist of shapes bound to the act («ACT PREDICATE», «ACT 및 <at most four
# neutral words> NOUN PREDICATE», and «PREDICATE» alone under a heading that is exactly «[number] ACT»), with the
# context that holds such a line (a plan heading, a qualifying next line, ticks, notes or pictures in the section, a
# following line that is no heading or label, another body line in a section headed by the act). No sentence is
# «no» any more: a negative sentence is other wording (판단 유보). The entries J-1 changed say «an earlier revision»;
# tests/test_d12g_d02.py holds the round-7 review lines.

SET_PDF = (["7. 구청 협의", "□ 구청장 승인 및 현장 책임자 배치 협의 완료"], {0: "heading", 1: "heading"})  # kordoc on the PDF
SET_HWPX = (["구청 협의", "□ 구청장 승인 및 현장 책임자 배치 협의 완료"], {0: "heading"})               # kordoc on the HWPX
SENTENCE = "구청장 승인 및 현장 책임자 배치 협의 완료"


def _doc(texts: list[str], kinds: dict[int, str] | None = None, decoration: list[str] | None = None) -> str:
    """The item's outcome from a document made of these blocks (the unit layer: rules.consult_kinds)."""
    return _unit([k for k, _ in rules.consult_kinds(texts[0], more=texts[1:], kinds=kinds, decoration=decoration)])


COMPLETION = [
    # the set's exact form, as kordoc gives it for the PDF and the HWPX, and its other bullets and endings
    (*SET_PDF, "yes"),
    (*SET_HWPX, "yes"),
    (["구청 협의", "□\t" + SENTENCE], {0: "heading"}, "yes"),
    (["7. 구청 협의", "- " + SENTENCE + "."], {0: "heading"}, "yes"),
    (["7. 구청 협의", "ㅇ " + SENTENCE + "함"], {0: "heading"}, "yes"),
    (["7. 구청 협의", "ㅇ 구청장 승인 및 현장 책임자 배치 협의함"], {0: "heading"}, "yes"),
    (["7. 구청 협의", "1) 구청장과 협의하여 승인 받음"], {0: "heading"}, "hold"),  # an earlier revision: no allowed shape (was yes)
    (["7. 구청 협의", "□ 구청 측과 협의하였음"], {0: "heading"}, "hold"),       # an earlier revision: «구청 측과» is no ACT (was yes)
    (["7. 구청 협의", "□ 구청과 협의하였음"], {0: "heading"}, "yes"),
    # form (b): the section's only line names no act itself, the heading does
    (["7. 구청 협의", "□ 현장 책임자 배치 협의 완료"], {0: "heading"}, "hold"),   # an earlier revision: no form-(b) body (was yes)
    (["7. 구청 협의", "□ 완료"], {0: "heading"}, "yes"),
    (["7. 구청와의 협의", "□ 구청장 결재 완료"], {0: "heading"}, "hold"),     # an earlier revision: neither heading nor body (was yes)
    # form (a) without a heading, and inside a section that is about something else
    ([SENTENCE], None, "yes"),
    (["□ " + SENTENCE], None, "yes"),
    (["구청장 승인 받음"], None, "yes"),
    (["4. 운영요원 배치", "□ 운영요원 2명, 안전요원 1명", "□ " + SENTENCE, "5. 설치 관리", "□ 설치 위치: 무대"],
     {0: "heading", 3: "heading"}, "yes"),
    # the same with a pending, future, negative or conditional word: held
    (["7. 구청 협의", "□ " + SENTENCE + " 예정"], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ 구청장 승인 후 현장 책임자 배치 협의 완료"], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ 구청장 승인 요청 및 현장 책임자 배치 협의 완료"], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ 구청장 승인은 받지 못했으나 현장 책임자 배치 협의 완료"], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ 행사 전까지 " + SENTENCE], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ 9월 중 " + SENTENCE], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ 아직 " + SENTENCE], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ 구청장 승인 시 현장 책임자 배치 협의 완료"], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ 구청장 승인 필요 여부 협의 완료"], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ 구청장 승인되면 현장 책임자 배치 협의 완료"], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ " + SENTENCE + "할 것"], {0: "heading"}, "hold"),
    # a second body line (another block or another line of the block), a table, or a line that continues it: held
    (["7. 구청 협의", "□ " + SENTENCE, "□ 현장 책임자: 김민수"], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ " + SENTENCE + "\n□ 입주민 안내문 발송"], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ " + SENTENCE, "구분 | 내용"], {0: "heading"}, "hold"),
    ([SENTENCE, "및 입주민 설명회 개최"], None, "hold"),
    ([SENTENCE + "\n및 입주민 설명회 개최"], None, "hold"),
    # ... but the next labelled item or the next section does not
    ([SENTENCE, "□ 설치 위치: 무대"], None, "yes"),
    (["7. 구청 협의", "□ " + SENTENCE, "8. 기타"], {0: "heading", 2: "heading"}, "yes"),
    ([SENTENCE + "\n\n비상 연락망은 별첨"], None, "hold"),  # an earlier revision: a following paragraph holds (was yes)
    # a picture in the section (kordoc names its image file in the text) holds unless the parse found it to be
    # decoration (J-6); without a position no picture is (these were yes)
    (["구청 협의", "□ " + SENTENCE, "image_001.png"], {0: "heading", 2: "image"}, "hold"),
    (["7. 구청 협의", "image_001.png", "□ " + SENTENCE], {0: "heading", 1: "image"}, "hold"),
    ([SENTENCE, "image_002.png"], {1: "image"}, "hold"),
    (["7. 구청 협의", "image_001.png"], {0: "heading", 1: "image"}, "hold"),     # a picture alone states nothing
    # the ending: an allowed predicate, sentence-final
    (["7. 구청 협의", "□ " + SENTENCE + "(별첨 3)"], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ 구청장 동의서 첨부"], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ 구청장 승인 득"], {0: "heading"}, "yes"),           # an earlier revision: «득» directly after 승인 (was hold)
    (["7. 구청 협의", "□ 구청장 승인 완료, 현장 책임자 배치 협의 완료"], {0: "heading"}, "hold"),  # two acts, two answers
    # no box or mark left after the bullet: a tick list or a mark is no sentence
    (["[ ] 구청 협의 완료"], None, "hold"),
    (["□ 구청 협의 완료 □ 미완료"], None, "hold"),
    (["X " + SENTENCE], None, "hold"),
    # no colon: a «label: answer» line keeps I-1 (the whole answer must be a token)
    (["구청 협의: " + SENTENCE], None, "hold"),
    (["7. 구청 협의", "□ 구청 협의: 구청장 승인 완료"], {0: "heading"}, "hold"),
    # a heading that names no act makes no consultation section; a section title is never a sentence itself
    (["7. 협의 사항", "□ 현장 책임자 배치 협의 완료"], {0: "heading"}, "hold"),
    (["7. 구청 협의 완료"], {0: "heading"}, "hold"),
    (["현장 책임자 배치 협의 완료"], None, "hold"),
    (["□ 현장 책임자 배치 협의 완료"], None, "hold"),          # a bulleted mention is other wording, no tick list
    # an empty box leading the line in a document that ticks other lines is an unticked checklist item
    (["■ 보험 가입 완료", "□ " + SENTENCE], None, "hold"),
    (["☑ 보험 가입 완료", "□ " + SENTENCE], None, "hold"),
    (["- 보험 가입 완료", "□ " + SENTENCE], None, "yes"),
    # an earlier revision: no sentence is «no» (J-1 has no negative shapes): the I-1a negative counterparts are held (were no)
    (["구청 협의 미완료"], None, "hold"),
    (["구청장 승인 받지 못함"], None, "hold"),
    (["□ 구청장 승인 못 받음"], None, "hold"),
    (["구청 협의 완료되지 않음"], None, "hold"),
    (["구청 협의 없음"], None, "hold"),
    (["7. 구청 협의", "□ 미완료"], {0: "heading"}, "hold"),
    (["7. 구청 협의", "□ 구청장 승인 및 현장 책임자 배치 협의 미완료"], {0: "heading"}, "hold"),
    # ... and anything mixed or pending stays held
    (["구청장 승인 받지 못함(9월 중 예정)"], None, "hold"),
    (["구청장 승인 완료, 구청 협의 미완료"], None, "hold"),
    (["구청 협의 미완료 시 재협의"], None, "hold"),
    (["구청 협의 해당 없음"], None, "hold"),
    (["7. 구청 협의", "□ 미완료", "□ 구청장 승인 완료"], {0: "heading"}, "hold"),
    (["구청 협의: 미완료하지 않음"], None, "hold"),
]


@pytest.mark.parametrize("texts, kinds, expected", COMPLETION)
def test_i1a_completion_unit(texts, kinds, expected):
    assert _doc(texts, kinds) == expected, (texts, rules.consult_kinds(texts[0], more=texts[1:], kinds=kinds))


@pytest.mark.parametrize("texts, kinds, expected", COMPLETION)
def test_i1a_completion_end_to_end(home, texts, kinds, expected):
    _check(d02_case(texts, kinds=kinds, file_type="hwpx"), expected)


@pytest.mark.parametrize("texts, kinds", [
    (["구청 협의", "□ " + SENTENCE, "image_001.png"], {0: "heading", 2: "image"}),
    (["7. 구청 협의", "image_001.png", "□ " + SENTENCE], {0: "heading", 1: "image"}),
    ([SENTENCE, "image_001.png"], {1: "image"}),
])
def test_a_picture_the_parse_found_to_be_decoration_holds_nothing(texts, kinds):
    """The pictures above, recorded as decoration at parse (a header logo, J-6): the sentence is yes again."""
    assert _doc(texts, kinds, decoration=["image_001.png"]) == "yes"
    assert _doc(texts, kinds, decoration=["image_009.png"]) == "hold"


def test_i1a_the_evidence_covers_the_line_and_the_heading(home):
    """The evidence of a completion sentence is the whole line (bullet included) and, inside a consultation section,
    its heading; a negative sentence is held quoting itself (it was 보완 필요)."""
    texts, kinds = SET_PDF
    j = d02_case(texts, kinds=kinds)
    assert (j["verdict"], j["guard"]) == ("met", None) and j["reason"] == "현장 책임자 김●● 배치 · 구청장 협의 기재"
    snippets = [e["snippet"] for e in j["evidence"]]
    assert SENTENCE in snippets and "7. 구청 협의" in snippets, snippets
    j = d02_case(["구청장 승인 받지 못함"])
    assert j["verdict"] == "defer" and j["reason"] == f"현장 책임자 김●● 배치 · 구청장 승인 받지 못함 · {UNSETTLED}"
    j = d02_case(["7. 구청 협의", "□ 미완료"], kinds={0: "heading"})  # an earlier revision: held (was «구청 협의 안 됨(…)»)
    assert j["verdict"] == "defer" and j["reason"].endswith(UNSETTLED), j["reason"]
    j = d02_case(["7. 구청 협의", "□ 완료"], kinds={0: "heading"})  # form (b): the heading is evidence too
    assert j["verdict"] == "met" and {"7. 구청 협의", "완료"} <= {e["snippet"] for e in j["evidence"]}, j


def test_i1a_a_heading_that_names_no_act_makes_no_consultation_section(home):
    """Form (b) needs a heading that is exactly the act: under «7. 협의 사항» a bare «□ 완료» states no consultation."""
    j = d02_case(["7. 협의 사항", "□ 완료"], kinds={0: "heading"})
    assert (j["verdict"], j["reason"]) == ("supplement", "현장 책임자 김●● 기재 · 구청 협의 내용 없음"), j["reason"]
    _check(d02_case(["7. 구청 협의", "□ 완료"], kinds={0: "heading"}), "yes")


@pytest.mark.parametrize("ocr", [{1: "구청장 승인"}, {1: "완료"}, {0: "구청 협의"}])
def test_i1a_ocr_in_the_line_or_the_heading_holds(home, ocr):
    """OCR anywhere in the line, or in the heading of its section, holds the item (scan guard)."""
    texts, kinds = SET_PDF
    j = d02_case(texts, kinds=kinds, ocr=ocr)
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]
    assert any(e["ocr"] for e in j["evidence"])
    j = d02_case(["구청장 승인 받지 못함"], ocr={0: "못함"})  # the negative sentence: held whether read by OCR or not
    assert j["verdict"] == "defer" and j["reason"].endswith(UNSETTLED), j["reason"]  # an earlier revision: no «no» to guard


def test_i1a_dates_in_a_sentence(home):
    """A date after the predicate must be one parenthesised full date on or before the reference date (an earlier revision J-1; a
    date before the act is no allowed shape: «2026. 8. 20. 구청장 승인 완료» was yes)."""
    head = ["행사 유형: 일반단체 야외형", "현장 책임자: 김민수", "작성일: 2026. 8. 30."]
    _check(d02_case(["구청장 승인 완료(2026. 8. 20.)"], head=head), "yes")
    _check(d02_case(["구청장 승인 완료(2026. 9. 1.)"], head=head), "hold")      # after the document's date
    _check(d02_case(["구청장 승인 완료(8. 20.)"], head=head), "hold")           # no year
    _check(d02_case(["2026. 8. 20. 구청장 승인 완료"], head=head), "hold")      # an earlier revision: no allowed shape
    _check(d02_case(["8월 구청장 승인 완료"], head=head), "hold")


def test_i1a_completion_kind_words():
    """The words alone (the place is `_completion`'s): only the shapes of J-1 are «yes»; no sentence is «no»."""
    ok = ["구청장 승인 및 현장 책임자 배치 협의 완료", "구청 협의 완료함.", "구청 협의 완료하였음", "구청장 승인을 받음",
          "구청장 동의 받음", "구청과 협의함", "구청장 승인 득함", "구청 사전 협의 완료", "구청장 최종 승인받음",
          "□ 구청의 공식 협의 완료했음", "1) 구청장 승인 완료(2026. 9. 1.)"]
    assert [rules.completion_kind(s, date(2026, 10, 1)) for s in ok] == ["yes"] * len(ok)
    neg = ["구청 협의 미완료", "구청장 승인 받지 못함", "구청 협의 하지 않음", "구청장 승인 못함", "구청 협의 없음",
           "구청 협의 완료 아님", "구청 협의 안 됨"]
    assert [rules.completion_kind(s) for s in neg] == [None] * len(neg)   # an earlier revision: no sentence is «no» (were «no»)
    held = ["구청 협의 완료 예정", "구청 협의 진행 중", "구청 협의중 완료", "승인 후 완료", "구청 협의 일부 완료",
            "구청장 승인 받아야 함", "구청장 승인을 위해 협의 완료", "구청 협의 완료?", "구청 협의 완료하겠음",
            "구청 협의 완료(예정)", "구청 협의 완료 및 구청장 승인 받음", "구청 협의 완료하지 않음 및 승인 완료",
            "안전 교육 후 구청 협의 완료", "구청 협의 완료 여부", "구청 협의: 완료", "구청 협의 미정",
            # an earlier revision: wordings the I-1a lists let through and J-1's shapes do not
            "구청 협의를 완료하였습니다", "구청장 승인을 받았음", "구청 협의 완료됨", "구청 협의 미완료",
            "구청장 승인 받지 못함", "구청 협의 없음", "구청 측과 협의 완료", "구청장과 협의 완료",
            "구청장 정식 승인 완료"]
    assert [rules.completion_kind(s, date(2026, 10, 1)) for s in held] == [None] * len(held)
    # an earlier revision: a sentence that does not begin with the act has no allowed shape (this was «yes»)
    assert rules.completion_kind("안전 관리 및 현장 책임자 배치 구청 협의 완료") is None
    assert rules.completion_kind("실시 계획 구청 협의 완료") is None
