"""D12 review fixes, round 9: D-02 table reading. Each case reproduces a line of the second final adversarial
review (reviewer A, findings A-1 and A-2) or one of its controls, in its expected direction, as a unit
(rules.consult_kinds) and through blocks -> extract -> judge.

  A-1  a check matrix is read only under its own header: walking up from the answer row, rows that hold nothing but
       marks right of the label are answer rows; the first other row is the matrix's header, and when it is no
       recognised option header while a recognised one stands further up, the place is ambiguous (판단 유보)
  A-2  a row below a «label: answer» cell, a cell to its right, or the row below a label cell, whose label is about
       the act itself («승인 여부», «협의 여부», «동의 여부», «결재», «구청장 결재», «최종 승인일») holds the answer
       (판단 유보) unless it is a consultation statement of its own (read on its own, as before); an unrelated field
       («현장 책임자», «참가 인원») and another item («입주민 동의 여부») do not
Fictional data only.
"""

from __future__ import annotations

import pytest

from docassist import llm, rules

from .test_d12f_d02 import _check, _unit
from .test_d12h_d02 import T, _bundle, _plan
from .test_s2a_llm import offline_client


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


def _kinds(cells: list[list[str]]) -> list[tuple[str, str]]:
    b = T(cells)
    return rules.consult_kinds(b["text"], table=cells)


CASES = [
    # A-1: an older recognised header above a nearer unrecognised one (the review's four-row table: ○ under 미이행)
    ([["점검 항목", "완료", "미완료"], ["보험 가입", "○", ""], ["점검 항목", "미이행", "이행"], ["구청장 승인", "○", ""]],
     "hold"),
    ([["점검 항목", "완료", "미완료"], ["보험 가입", "○", ""], ["점검 항목", "미이행", "이행"], ["구청장 승인", "", "○"]],
     "hold"),
    ([["점검 항목", "예", "아니오"], ["구분", "N", "Y"], ["구청 협의 여부", "○", ""]], "hold"),
    ([["점검 항목", "완료", "미완료"], ["보험 가입", "○", ""], ["비고", "회신 대기", ""], ["구청장 승인", "○", ""]],
     "hold"),                                                        # a row of words between header and answer
    # A-1 controls: the nearest header read, tick rows between, the single-header matrices T7, T8, Q4, Q5
    ([["점검 항목", "완료", "미완료"], ["보험 가입", "○", ""], ["점검 항목", "미완료", "완료"], ["구청장 승인", "○", ""]],
     "no"),                                                          # the nearer header is recognised: ○ under 미완료
    ([["점검 항목", "완료", "미완료"], ["보험 가입", "○", ""], ["구청장 승인", "○", ""]], "yes"),
    ([["점검 항목", "완료", "미완료"], ["보험 가입", "", "X"], ["구청장 승인", "○", ""]], "yes"),   # a mark row between
    ([["점검 항목", "미완료", "완료"], ["구청장 승인", "○", ""]], "no"),                             # T7
    ([["점검 항목", "예", "아니오"], ["구청장 승인", "", "○"]], "no"),                               # T8
    ([["점검 항목", "미이행", "이행"], ["구청장 승인", "○", ""]], "hold"),                           # Q4
    ([["구분", "N", "Y"], ["구청 협의 여부", "○", ""]], "hold"),                                     # Q5
    # A-2: an act-related field below or beside a completed «label: answer» cell
    ([["구청장 승인: 완료"], ["승인 여부: 미승인"]], "hold"),                                         # the review's table
    ([["구청 협의: 완료"], ["결재: 미완료"]], "hold"),
    ([["구청 협의: 완료"], ["구청장 결재: 행사 전 예정"]], "hold"),
    ([["구청장 승인: 완료"], ["- 최종 승인일: 미정"]], "hold"),
    ([["구청 협의: 완료", "승인 여부: 미승인"]], "hold"),                                             # the cell to the right
    ([["구청장 승인: 완료", "협의 결과: 미정"]], "hold"),
    # A-2 in the label-cell layout (J-2): the same field in the row below
    ([["구청장 승인", "완료"], ["승인 여부", "미승인"]], "hold"),
    ([["구청 협의 여부", "완료"], ["결재", "미완료"]], "hold"),
    # A-2 controls: unrelated fields, another item, a consultation statement of its own (read on its own)
    ([["구청장 승인: 완료"], ["현장 책임자: 김민수"]], "yes"),
    ([["구청장 승인: 완료"], ["참가 인원: 30명"]], "yes"),
    ([["구청 협의: 완료", "현장 책임자: 김민수"]], "yes"),
    ([["구청 협의: 완료"], ["입주민 동의 여부: 완료"]], "yes"),
    ([["구청 협의: 완료"], ["구청장 승인: 완료"]], "yes"),
    ([["구청 협의: 완료"], ["구청장 승인: 미승인"]], "hold"),                                       # yes beside no
    ([["구청장 승인", "완료"], ["현장 책임자", "김민수"]], "yes"),
    ([["구청 협의 여부", "완료"], ["입주민 동의 여부", "미완료"]], "yes"),                          # as before
    ([["구청 협의 완료 여부", "완료"], ["구청장 승인 여부", "미완료"]], "hold"),                    # yes and no, each read
]


@pytest.mark.parametrize("cells, expected", CASES)
def test_tables_read_their_own_header_and_act_fields(home, cells, expected):
    assert _unit([k for k, _ in _kinds(cells)]) == expected, _kinds(cells)
    _check(_bundle([_plan([T(cells)])]), expected)


def test_a2_the_held_answer_shows_the_field_that_holds_it():
    """The review's table: the approval field below is quoted with the answer it holds."""
    assert _kinds([["구청장 승인: 완료"], ["승인 여부: 미승인"]]) == [("doubt", "구청장 승인: 완료 승인 여부: 미승인")]
    assert _kinds([["구청장 승인", "완료"], ["승인 여부", "미승인"]]) == [("doubt", "구청장 승인 완료 승인 여부 미승인")]


def test_a2_act_fields():
    act = ["승인 여부: 미승인", "협의 여부", "동의 여부: 아니오", "결재: 미완료", "□ 최종 결재: 행사 전", "구청장 결재 여부",
           "구청장 결재: 미완료", "최종 승인일: 미정", "협의 결과: 미정"]
    other = ["현장 책임자: 김민수", "참가 인원: 30명", "입주민 동의 여부: 완료", "비고", "구분", "구청장 승인: 미승인",
             "구청 협의 여부", "구청장 승인 여부: 예"]
    assert [rules._act_field(t) for t in act] == [True] * len(act)  # noqa: SLF001
    assert [rules._act_field(t) for t in other] == [False] * len(other)  # noqa: SLF001
