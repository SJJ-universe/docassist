"""D12 review fixes, round 7: D-02. Each case reproduces a line of the adversarial confirmation reviews of
the code (reviewer A 1-2; reviewer B 1 classes A-I, 2, 3 and 4 with probes p1, p2, p3, p8, p10, p11) or one of their
controls, in its expected direction, as a unit (rules.consult_kinds) and through blocks -> extract -> judge.

  J-1  a completion sentence is «yes» only in an allowed shape bound to the act («ACT PREDICATE», «ACT 및 <at most
       four neutral words> NOUN PREDICATE», «PREDICATE» alone under a heading that is exactly «[number] ACT») and
       when nothing around it holds it; everything else is 판단 유보
  J-2  a row layout only when every cell after the answer is empty; a column layout only when nothing stands beside
       the answer; an option row is read only by one tick under or beside one option; a remark or a note in the row
       below holds; a second block to the right on the same line makes the place ambiguous
  J-3  statements are found with up to two words between the office and the act noun, so a «no» beside a «yes» holds
  J-4  the reference date is the earlier of the document's own date (a whole «작성일», «신청일» or «제출일» label) and the
       day the bundle was received
  reviewer A 2  a non-empty answer is held by a following block that continues it, with that block's OCR in the evidence
Fictional data only.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from docassist import kordoc_bridge, llm, rules

from .test_d12f_d02 import SENTENCE, SET_HWPX, SET_PDF, UNSETTLED, _bb, _check, _unit, d02_case
from .test_s2a_llm import offline_client

H = {0: "heading"}


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


def _doc(texts: list[str], kinds: dict[int, str] | None = None, **kw) -> str:
    return _unit([k for k, _ in rules.consult_kinds(texts[0], more=texts[1:], kinds=kinds, **kw)])


# ---- J-1: completion sentences (reviewer A 1; reviewer B 1 classes A-I, probes p1, p10 V5, p11) -----------------------------

HELD_SENTENCES = [
    # reviewer A 1: the completion of another event, a step omitted, a condition
    (["구청 협의 자료 작성 완료"], None),
    (["구청 협의를 생략하고 안내문 작성 완료"], None),
    (["구청 협의가 끝나면 보고서 작성 완료"], None),
    (["구청 협의", "안내문 작성 완료"], H),                       # an exact heading over another event
    # reviewer B A: a heading whose parenthesis says the act did not happen, over any completion
    (["7. 구청 협의(미완료)", "□ 입주민 안내문 발송 완료"], H),
    (["7. 구청 협의(예정)", "□ 협의 자료 작성 완료"], H),
    (["7. 구청장 승인 (미실시)", "□ 소방서 보고 완료"], H),
    (["7. 구청 협의 (해당 없음)", "□ 자체 안내 계획 수립 완료"], H),
    (["7. 구청 협의(행사 전 예정)", "- 협의 일정 조율 완료"], {0: "list"}),
    # reviewer B B: a consultation heading whose only body line completes another step
    (["7. 구청 협의", "□ 협의 공문 발송 완료"], H),
    (["7. 구청 협의", "□ 구청 측에 협조 공문 발송 완료"], H),
    (["7. 구청장 승인", "□ 기안 완료"], H),
    (["7. 구청 협의 결과", "□ 천막 점검 완료"], H),
    # reviewer B C: the line names the act, the predicate completes another object
    (["□ 구청장 승인 공문 발송 완료"], None),
    (["□ 구청 협의 일정 조율 완료"], None),
    (["□ 구청 협의 담당자 지정 완료"], None),
    (["□ 구청장 승인 결재 문서 작성 완료"], None),
    (["□ 구청 협의 회의 일정 공지 완료"], None),
    # reviewer B D: negations and substitutes (p1), spaced or not (p11)
    (["□ 구청 협의 결렬로 자체 안내 배치 완료"], None),
    (["□ 구청장 승인 유보, 현장 책임자 배치 협의 완료"], None),
    (["□ 구청 협의 대신 입주민 동의 완료"], None),
    (["□ 구청 협의 생략하고 현장 책임자 배치 완료"], None),
    (["□ 구청 협의 결과 반대, 입주민 동의 완료"], None),
    (["□ 구청 협의 중단, 자체 배치 완료"], None),
    (["□ 구청 협의 면제, 현장 책임자 배치 완료"], None),
    (["□ 구청장 승인 보완 요구로 서류 재제출 완료"], None),
    (["□ 구청 협의 무응답, 자체 안내 계획 수립 완료"], None),
    (["구청 협의 안했고 현장 책임자 배치 완료"], None),
    (["구청장 승인 안받음, 현장 책임자 배치 완료"], None),
    (["구청 협의 안됐음. 현장 책임자 배치 완료"], None),
    (["구청 협의 안 했고 현장 책임자 배치 완료"], None),
    (["구청장 승인 안받았으나 배치 완료"], None),
    (["구청 협의는 안하고 자체 배치 완료"], None),
    # reviewer B E: future words
    (["□ 구청 협의 다음 주 완료"], None),
    (["□ 구청장 승인 차주 완료"], None),
    (["□ 구청 협의 곧 완료"], None),
    (["□ 구청장 승인 내일 받음"], None),
    (["□ 구청 협의 하반기 완료"], None),
    (["□ 구청 협의 월말 완료"], None),
    # reviewer B F: a milestone list under a plan heading
    (["4. 추진 계획", "ㅇ 구청장 승인 완료", "ㅇ 참가자 모집 완료", "ㅇ 보험 가입 완료"], H),
    (["4. 향후 추진 일정", "□ 구청 협의 완료", "□ 참가자 확정"], H),
    (["4. 추진 계획", "ㅇ 보험 가입 완료", "ㅇ 구청장 승인 완료"], H),     # the last line of the list too
    # reviewer B G: a sub-bullet or a note that qualifies the line
    (["□ 구청장 승인 완료", "  - 최종 결재는 행사 전 받을 예정"], None),
    (["□ 구청장 승인 완료\n※ 단, 구청장 최종 결재는 미완료"], None),
    (["5. 사전 준비 현황", "□ 구청 협의 완료", " - 회신 대기 중"], H),
    (["□ 구청장 승인 완료", "단, 최종 결재는 행사 전"], None),
    (["※ 아래 사항은 행사 전 완료 예정", "□ 보험 가입 완료", "□ 구청장 승인 완료"], None),  # a note before the list
    (["□ 구청장 승인 완료", "□ 승인 예정일: 2026. 12. 1."], None),          # a «label:» line about the act
    (["□ 구청장 승인 완료", "□ 비고: 최종 결재는 행사 전"], None),           # a remark
    (["□ 구청장 승인 완료", "여부: 미정"], None),                           # the label above, wrapped: «… 완료 여부: 미정»
    (["□ 구청장 승인 완료\n여부: 미정"], None),
    (["□ 구청장 승인 완료", "□ 일자: 2026. 12. 1."], None),
    # reviewer B H: ticks the an earlier revision reader did not see
    (["● 보험 가입 완료", "○ 구청장 승인 완료"], None),
    (["행사 유형 | ■ 야외형 □ 거리형", "□ 구청장 승인 완료", "□ 보험 가입 완료"], None),
    (["V 천막 점검 완료", "□ 구청장 승인 완료"], None),
    (["✓ 천막 점검 완료", "□ 구청장 승인 완료"], None),
    # reviewer B I (p10 V5): a picture inside the consultation section (the office's reply, scanned)
    (["7. 구청 협의", "image_001.png", "□ " + SENTENCE], {0: "heading", 1: "image"}),
    # another body line before the completion line in a section headed by the act
    (["7. 구청 협의", "□ 미완료", "□ 구청장 승인 완료"], H),
    # a heading that names the act and says more than «[number] ACT [결과]», over a line of an allowed shape
    (["7. 구청 협의(미완료)", "□ 구청장 승인 완료"], H),
    (["7. 구청장 승인(해당 없음)", "□ 구청장 승인 받음"], H),
    (["7. 구청와의 협의", "□ 구청장 승인 완료"], H),
]


@pytest.mark.parametrize("texts, kinds", HELD_SENTENCES)
def test_j1_unit(texts, kinds):
    assert _doc(texts, kinds) == "hold", (texts, rules.consult_kinds(texts[0], more=texts[1:], kinds=kinds))


@pytest.mark.parametrize("texts, kinds", HELD_SENTENCES)
def test_j1_end_to_end(home, texts, kinds):
    _check(d02_case(texts, kinds=kinds, file_type="hwpx"), "hold")


YES_SENTENCES = [
    SET_PDF, SET_HWPX,                                                 # the evaluation set's sentence, both formats
    (["구청 협의 완료"], None), (["□ 구청장 승인 완료"], None), (["- 구청장 승인 받음"], None),
    (["구청장 승인을 받음"], None), (["구청장 승인받음"], None), (["구청장 동의 받음"], None),
    (["구청과 협의함"], None), (["구청 협의하였음"], None), (["구청장 승인 득"], None), (["구청장 승인 득함"], None),
    (["구청 사전 협의 완료"], None), (["구청장 최종 승인 완료"], None), (["구청의 공식 협의 완료했음"], None),
    (["구청장 승인 및 입주민 동의 완료"], None),
    (["구청장 승인 및 협의 완료"], None),
    (["7. 구청 협의", "□ 완료"], H), (["7. 구청장 승인", "□ 승인 받음"], H), (["구청 협의 결과", "□ 협의 완료함"], H),
    (["7. 구청장 승인", "□ 승인 득"], H),
    ([SENTENCE, "□ 현장 책임자: 김민수"], None),                          # a labelled item is no qualification
    (["4. 운영요원 배치", "□ " + SENTENCE, "5. 설치 관리"], {0: "heading", 2: "heading"}),
    (["7. 구청 협의 결과", "□ 구청장 승인 완료"], H),                    # an exact heading over a form-(a) line
]


@pytest.mark.parametrize("texts, kinds", YES_SENTENCES)
def test_j1_allowed_shapes(texts, kinds):
    assert _doc(texts, kinds) == "yes", (texts, rules.consult_kinds(texts[0], more=texts[1:], kinds=kinds))


@pytest.mark.parametrize("texts, kinds", [SET_PDF, SET_HWPX, (["구청장 승인 득"], None), (["7. 구청 협의", "□ 완료"], H)])
def test_j1_allowed_shapes_end_to_end(home, texts, kinds):
    _check(d02_case(texts, kinds=kinds, file_type="hwpx"), "yes")


@pytest.mark.parametrize("line", [
    "구청장 승인 및 현장 책임자 배치 미협의 완료",       # a predicate the list does not hold
    "구청장 승인 및 행사 전 협의 완료",                  # a one-syllable word is no neutral word
    "구청장 승인 및 향후 일정 협의 완료",                # plan words are no neutral words
    "구청장 승인 및 현장 책임자 배치 입주민 설명 협의 완료",   # five words between «및» and the act noun
    "구청장 승인 및 현장 책임자 배치 협의 완료 예정",
    "구청장 승인 및 현장 책임자 배치 협의완료함함",
])
def test_j1_the_slot_and_the_ending_are_bounded(line):
    assert rules.completion_kind(line) is None, line


def test_j1_no_sentence_is_a_no():
    """J-1 has no negative shapes: the I-1a negative counterparts are other wording (판단 유보, quoting the line)."""
    for line in ["구청 협의 미완료", "구청장 승인 받지 못함", "구청 협의 없음"]:
        assert rules.consult_kinds(line) == [("unclear", line)], line


# ---- reviewer A 2: an answer and its qualification split over two blocks ------------------------------------------------

@pytest.mark.parametrize("second", ["아님", "예정입니다", "(행사 전 확정)"])
def test_a_qualification_in_the_next_block_holds_the_answer(home, second):
    """reviewer A 2: «구청 협의: 완료» / «아님» as two paragraph blocks was 충족 without a guard."""
    assert _doc(["구청 협의: 완료", second]) == "hold"
    _check(d02_case(["구청 협의: 완료", second], file_type="hwpx"), "hold")
    boxes = [_bb(72, 600, 100), _bb(72, 586, 60)]                       # PDF: the next line below
    assert _doc(["구청 협의: 완료", second], bboxes=boxes) == "hold"
    _check(d02_case(["구청 협의: 완료", second], bboxes=boxes), "hold")
    boxes = [_bb(72, 600, 100), _bb(180, 600, 60)]                      # PDF: to its right on the same line
    assert _doc(["구청 협의: 완료", second], bboxes=boxes) == "hold"


def test_an_ocr_qualification_is_shown_with_its_provenance(home):
    """reviewer A 2: the qualification read by OCR carried no OCR provenance; now its block is in the evidence, marked."""
    j = d02_case(["구청 협의: 완료", "아님"], bboxes=[_bb(72, 600, 100), _bb(72, 586, 60)], ocr={1: "아님"})
    assert (j["verdict"], j["guard"]) == ("defer", None) and j["reason"].endswith(UNSETTLED), j["reason"]
    assert any(e["ocr"] and e["snippet"] == "아님" for e in j["evidence"]), j["evidence"]


@pytest.mark.parametrize("texts, boxes", [
    (["구청 협의: 완료", "현장 책임자: 김민수"], None),                    # the next item
    (["구청 협의: 완료", "□ 설치 위치: 무대"], None),
    (["구청 협의: 완료", "입주민 동의 여부: 완료"], [_bb(72, 600, 100), _bb(72, 586, 150)]),
    (["구청 협의: 완료", "5. 설치 관리"], None),                         # a new section (a heading)
])
def test_the_next_item_does_not_hold_the_answer(home, texts, boxes):
    kinds = {1: "heading"} if texts[1].startswith("5.") else None
    assert _doc(texts, kinds, bboxes=boxes) == "yes"
    _check(d02_case(texts, bboxes=boxes, kinds=kinds), "yes")


def test_a_qualifying_line_after_a_colon_answer_holds_it():
    """J-1 context for every answer: a next line led by «-», «※» or «단» qualifies it."""
    for text in ["구청 협의: 완료\n- 단, 최종 결재는 행사 전 예정", "구청 협의: 완료\n※ 최종 결재 미완료",
                 "구청 협의: 완료\n단, 회신 대기 중", "구청 협의: 완료\n결과: 미정"]:
        assert _doc([text]) == "hold", text
    assert _doc(["구청 협의: 완료\n\n- 비상 연락망 별첨"]) == "yes"   # a blank line ends the answer


# ---- J-2: tables and positions (reviewer B 2, probes p2, p3) --------------------------------------------------------------

TABLES = [
    ([["구청 협의 여부", "예", "아니오"]], "hold"),                        # T1 an option row, nothing marked
    ([["구청 협의 여부", "예", "아니오"], ["", "", "○"]], "no"),           # T2 the mark is under «아니오»
    ([["구청장 승인", "완료", "미완료"]], "hold"),                          # T3
    ([["구청장 승인", "○", "행사 전 승인 예정"]], "hold"),                 # T4 a remark after the answer
    ([["구청장 승인", "비고"], ["완료", "행사 전 최종 승인 예정"]], "hold"),  # T5 a remark beside the answer
    ([["구분", "구청 협의", "비고"], ["결과", "완료", "단, 최종 결재 미완료"]], "hold"),  # T6
    ([["점검 항목", "미완료", "완료"], ["구청장 승인", "○", ""]], "no"),   # T7 a check matrix: ○ under «미완료»
    ([["점검 항목", "예", "아니오"], ["구청장 승인", "", "○"]], "no"),     # T8 ○ under «아니오»
    ([["구청장 승인", "완료"], ["", "단, 최종 결재는 행사 전 예정"]], "hold"),  # T9 a note in the row below
    ([["구청 협의 여부", "예", "(예정)"]], "hold"),                        # T10
    # controls, both directions
    ([["구청 협의 여부", "예"]], "yes"),                                    # T11
    ([["구청 협의 여부", "예", "아니오"], ["", "○", ""]], "yes"),           # the mark under «예»
    ([["점검 항목", "미완료", "완료"], ["구청장 승인", "", "○"]], "yes"),   # ○ under «완료»
    ([["점검 항목", "예", "아니오"], ["구청장 승인", "○", "○"]], "hold"),   # two marks
    ([["점검 항목", "예", "아니오"], ["구청장 승인", "X", ""]], "hold"),    # a mark that is no tick
    ([["구청 협의 여부", "■ 예", "□ 아니오"]], "yes"),                      # box marks inside the option cells
    ([["구청 협의 여부", "□ 예", "■ 아니오"]], "no"),
    ([["구청 협의 여부", "■ 예", "■ 아니오"]], "hold"),
    ([["구청 협의 여부", "예", "○", "아니오", ""]], "hold"),                 # a tick between the options
    ([["구청 협의 여부", "완료"], ["입주민 동의 여부", "완료"], ["비고", "구청장 결재는 행사 전 예정"]], "hold"),
    ([["구청 협의 여부", "완료"], ["비고", ""]], "yes"),                     # an empty remark
    ([["구청장 승인", "완료"], ["현장 책임자", "김민수"]], "yes"),             # the row below opens another item
]


@pytest.mark.parametrize("cells, expected", TABLES)
def test_j2_tables_unit(cells, expected):
    text = kordoc_bridge._table_text(cells)  # noqa: SLF001
    assert _unit([k for k, _ in rules.consult_kinds(text, table=cells)]) == expected, (
        cells, rules.consult_kinds(text, table=cells))


@pytest.mark.parametrize("cells, expected", TABLES)
def test_j2_tables_end_to_end(home, cells, expected):
    _check(d02_case([kordoc_bridge._table_text(cells)], tables=[cells]), expected)  # noqa: SLF001


BLOCKS = [
    (["구청 협의 여부:", "예", "아니오"], [_bb(72, 600, 100), _bb(180, 600, 20), _bb(215, 600, 40)], "hold"),  # P1
    (["구청 협의 여부:", "완료", "(행사 전 예정)"], [_bb(72, 600, 100), _bb(180, 600, 30), _bb(215, 600, 80)], "hold"),
    (["구청장 승인:", "완료", "미완료"], [_bb(72, 600, 80), _bb(160, 600, 30), _bb(200, 600, 40)], "hold"),     # P3
    (["구청 협의 여부:", "완료", "현장 책임자: 김민수"], [_bb(72, 600, 100), _bb(180, 600, 30), _bb(420, 600, 120)],
     "hold"),                                                       # a second block to the right, far away
    (["구청 협의 여부:", "완료"], [_bb(72, 600, 100), _bb(180, 600, 30)], "yes"),                               # P4
    (["구청 협의 여부:", "미완료"], [_bb(72, 600, 100), _bb(180, 600, 40)], "no"),
]


@pytest.mark.parametrize("texts, boxes, expected", BLOCKS)
def test_j2_blocks(home, texts, boxes, expected):
    assert _doc(texts, bboxes=boxes) == expected
    _check(d02_case(texts, bboxes=boxes), expected)


# ---- J-3: a «no» with a modifier is seen (reviewer B 3, probe p10) -------------------------------------------------------

@pytest.mark.parametrize("texts, expected", [
    (["구청 협의: 완료\n- 단, 구청장 최종 승인은 미완료"], "hold"),           # V1
    (["구청 협의: 완료", "구청장 사전 승인 여부: 미승인"], "hold"),            # V2
    (["구청 협의 여부 | 완료\n구청장 최종 승인 | 미승인"], "hold"),            # V3
    ([SENTENCE, "구청의 공식 협의: 미완료"], "hold"),                          # V4
    (["구청 협의: 완료", "구청장 승인: 미승인"], "hold"),                      # V6 (control, held in an earlier revision too)
    (["구청 협의: 완료", "구청장 정식 승인 여부: 미승인"], "hold"),            # another modifier: found, never decides
    (["구청장 사전 승인 여부: 미승인"], "no"),                                 # a listed modifier decides
    (["구청장 최종 승인: 완료"], "yes"),
    (["구청 정식 협의: 완료"], "hold"),                                        # another modifier never decides
    (["구청 운영 협의 여부:", "예"], "hold"),
])
def test_j3_statements_with_modifiers(home, texts, expected):
    assert _doc(texts) == expected, rules.consult_kinds(texts[0], more=texts[1:])
    _check(d02_case(texts), expected)


# ---- J-4: the reference date (reviewer B 4, probe p8) -------------------------------------------------------------------

def _d(x: date) -> str:
    return f"{x.year}. {x.month}. {x.day}."


def test_j4_a_future_deadline_is_not_the_documents_date(home):
    """reviewer B 4: «결과보고서 제출일» or «참가 신청일» in the future made a planned approval date 충족."""
    t = date.today()
    head = ["행사 유형: 일반단체 야외형", "현장 책임자: 김민수"]
    f20, f40, p20 = t + timedelta(days=20), t + timedelta(days=40), t - timedelta(days=20)
    _check(d02_case([f"구청장 승인일: {_d(f20)}"], head=head + [f"결과보고서 제출일: {_d(f40)}"]), "hold")   # R1
    _check(d02_case([f"구청 협의 일자: {_d(f20)}"], head=head + [f"참가 신청일: {_d(f40)}"]), "hold")      # R2
    _check(d02_case([f"구청장 승인 완료({_d(f20)})"], head=head + [f"결과보고서 제출일: {_d(f40)}"]), "hold")  # R3
    _check(d02_case([f"구청장 승인일: {_d(f20)}"], head=head), "hold")                                   # R4
    # a whole label of the document's own date in the future: the day received is earlier and decides
    _check(d02_case([f"구청장 승인일: {_d(f20)}"], head=head + [f"작성일: {_d(f40)}"]), "hold")
    # controls: a past date passes, under a whole label or the day received
    _check(d02_case([f"구청장 승인일: {_d(p20)}"], head=head + [f"결과보고서 제출일: {_d(f40)}"]), "yes")
    _check(d02_case([f"구청장 승인일: {_d(p20)}"], head=head + [f"제출일: {_d(t - timedelta(days=10))}"]), "yes")
    _check(d02_case([f"구청장 승인일: {_d(p20)}"], head=head + [f"작성일: {_d(t - timedelta(days=30))}"]), "hold")


def test_j4_only_a_whole_label_states_the_documents_date():
    blocks = [{"text": "결과보고서 제출일: 2026. 1. 10.", "styled": True}, {"text": "참가 신청일: 2026. 1. 11.", "styled": True}]
    assert rules._stated_date(blocks) == (None, False)  # noqa: SLF001
    blocks = [{"text": "□ 작성일: 2026. 2. 1.", "styled": True}, {"text": "신청일 | 2026. 2. 3.", "styled": True},
              {"text": "제출 일: 2026. 2. 5.", "styled": True}]
    assert rules._stated_date(blocks) == (date(2026, 2, 1), False)  # noqa: SLF001
    # an earlier revision (K-3, a regression of an earlier revision the final review found): «…일자» is the same whole label (this said None)
    blocks = [{"text": "작성일자: 2026. 2. 1.", "styled": True}]
    assert rules._stated_date(blocks) == (date(2026, 2, 1), False)  # noqa: SLF001
