"""Review round 1 (criteria packs): one test per confirmed defect of the judge side — how a check reads a
number, the named papers of a pack, reviewer decisions across a table change, the draft builder and the pack API.
Store-level fictional cases and files written in the test (no document engine). The screens' share of the round is
in tests/test_review_screen_ui.py."""

from __future__ import annotations

import json
import shutil

import pytest
import yaml

from docassist import checks, compare, criteria_pack, judge, model_queue, opinion, pipeline, store

from .d12b_util import codes, decide
from .pack_util import check, doc, judged, make_pack

CONSENT = {"consent": {"label": "입주민 동의서", "keywords": ["입주민 동의서", "대표자 확인서"]}}


def _one(lines, kind, params, doc_type="plan", case_no="2026-9500"):
    make_pack([check("N-01", kind, params)])
    cid = store.create_case(case_no, "가상", "test")
    doc(cid, "행사계획서.pdf", doc_type, lines)
    return judged(cid)["N-01"]


# ---- checks: the number next to a label ----------------------------------------------------------------------------

@pytest.mark.parametrize("text, unit, want", [
    ("은 60명으로 운영요원 4명 배치", "명", (60.0, "60명")),      # a particle after the unit is still the value
    (" 2회를 실시하고 평가 1회", "회", (2.0, "2회")),
    (" 60명이며 운영요원 4명", "명", (60.0, "60명")),
    (" 60명, 운영요원 4명", "명", (60.0, "60명")),                # the later number has a label of its own
    (" 1인당 참가자 30명", "명", None),                          # ratio wording is no head count
    (" 50명당 운영요원 1명", "명", None),
    (" 배치 기준: 시민 50명당 운영요원 1명", "명", None),
    (": 남 30명, 여 30명 (총 60명)", "명", None),                # other words stand before the first number
    ("(운영요원 4명 포함) 64명", "명", None),
    (" | 어린이 20명 | 성인 40명 | 계 60명", "명", None),
    (" 4인용", "명", None), (" 3회차", "회", None),
    (": 10월 14일~16일", "일", None), (": 10월 14일", "일", None),   # a calendar day is no number of days
    (": 2026년 10월 14일 ~ 10월 16일 (3일간)", "일", None),
    (": 2박 3일", "일", (3.0, "3일")), (": 3일간", "일", (3.0, "3일")),
    (": 2천5백만원", "원", (25_000_000.0, "2천5백만원")),          # money by position
    (": 5천5백만 원", "원", (55_000_000.0, "5천5백만 원")),
    (": 1억 2천 5백만 원", "원", (125_000_000.0, "1억 2천 5백만 원")),
    (": 3천5백원", "원", (3_500.0, "3천5백원")), (": 2,500만원", "원", (25_000_000.0, "2,500만원")),
    (": 1만5천원", "원", (15_000.0, "1만5천원")),
    (": 2026.10.14 만료", "원", None), (": 1천명 이상", "원", None),  # a date, a head count: no money
])
def test_value_after_takes_only_the_value_that_follows_the_label(text, unit, want):
    assert checks.value_after(text, unit) == want


@pytest.mark.parametrize("text, unit", [
    (": 20~30명", "명"), (": 20 ~ 30명", "명"), (" 80~90%", "%"), (": 20명 내외", "명"), (": 2시간 30분", "시간"),
    (": 60명, 총 64명", "명"), (" | 1 | 100,000,000원", "원"), (": 30명 이상", "명"),
])
def test_a_range_an_estimate_or_two_numbers_are_no_single_value(text, unit):
    assert isinstance(checks.read_after(text, unit), checks.Doubt)
    assert checks.value_after(text, unit) is None


def test_a_number_with_a_particle_is_read_not_the_next_number(home):
    j = _one(["참가 인원은 60명으로 운영요원 4명 배치"], "number_at_least", {"label": ["참가 인원"], "value": 30, "unit": "명"})
    assert (j["verdict"], j["reason"]) == ("met", "참가 인원 60명 · 기준 30명 이상")


def test_a_range_or_sub_totals_hold_the_item(home):
    j = _one(["참가 인원: 20~30명"], "number_at_least", {"label": ["참가 인원"], "value": 30, "unit": "명"})
    assert j["verdict"] == "defer" and j["reason"] == "참가 인원 값을 하나로 정하지 못함 · 20~30명 · 원문 확인"
    j = _one(["참가 인원: 남 30명, 여 30명 (총 60명)"], "number_at_least",
             {"label": ["참가 인원"], "value": 50, "unit": "명"}, case_no="2026-9501")
    assert (j["verdict"], j["reason"]) == ("defer", "참가 인원 값을 찾지 못함 · 원문 확인")
    j = _one(["소요 시간: 2시간 30분"], "number_at_most", {"label": ["소요 시간"], "value": 2, "unit": "시간"},
             case_no="2026-9502")
    assert j["verdict"] == "defer" and "2시간 30분" in j["reason"]


def test_ratio_wording_is_not_the_count_of_the_label(home):
    make_pack([check("R-01", "ratio_at_least", {"of": ["운영요원"], "per": ["참가 인원"], "per_count": 30})])
    cid = store.create_case("2026-9503", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["참가 인원 90명", "운영요원 1인당 참가자 30명"])
    j = judged(cid)["R-01"]
    assert (j["verdict"], j["reason"]) == ("defer", "운영요원 값을 찾지 못함 · 원문 확인")


def test_money_written_with_cheon_and_baek_is_read_by_position(home):
    j = _one(["보험 가입금액: 2천5백만원"], "number_at_least", {"label": ["보험 가입금액"], "value": 20_000_000, "unit": "원"},
             doc_type="insurance")
    assert (j["verdict"], j["reason"]) == ("met", "보험 가입금액 2,500만 원 · 기준 2천만 원 이상")
    j = _one(["보험 기간: 2026.10.14 만료"], "number_at_least", {"label": ["보험"], "value": 100_000, "unit": "원"},
             doc_type="insurance", case_no="2026-9504")
    assert j["verdict"] == "defer"


def test_a_bare_table_number_takes_the_unit_the_table_states(home):
    make_pack([check("N-01", "number_at_least", {"label": ["보험금액"], "value": 100_000_000, "unit": "원"}),
               check("N-02", "number_at_least", {"label": ["예산"], "value": 5_000_000, "unit": "원"}),
               check("N-03", "number_at_least", {"label": ["가입금액"], "value": 100_000_000, "unit": "원"}),
               check("N-04", "number_at_least", {"label": ["배상 한도"], "value": 100_000_000, "unit": "원"})])
    cid = store.create_case("2026-9505", "가상", "test")
    doc(cid, "보험증명.pdf", "insurance", [
        {"table": [["보험금액(만원)", "10,000"]]},
        {"table": [["예산 (단위: 천원)", "5,000"]]},
        {"table": [["가입금액", "1", "100,000,000원"]]},
        {"table": [["구분", "금액(만원)"], ["배상 한도", "10,000"]]}])
    j = judged(cid)
    assert (j["N-01"]["verdict"], j["N-01"]["reason"]) == ("met", "보험금액 1억 원 · 기준 1억 원 이상")
    assert (j["N-02"]["verdict"], j["N-02"]["reason"]) == ("met", "예산 500만 원 · 기준 500만 원 이상")
    assert j["N-03"]["verdict"] == "defer" and "값을 하나로 정하지 못함" in j["N-03"]["reason"]  # a count beside the amount
    assert j["N-04"]["verdict"] == "met"  # the unit stands in the column header


def test_a_calendar_day_is_not_a_number_of_days(home):
    for n, line in enumerate(["행사 기간: 10월 14일~16일", "행사 기간: 10월 14일"]):
        j = _one([line], "number_at_least", {"label": ["행사 기간"], "value": 3, "unit": "일"}, case_no=f"2026-951{n}")
        assert (j["verdict"], j["reason"]) == ("defer", "행사 기간 값을 찾지 못함 · 원문 확인")
    j = _one(["행사 기간: 2박 3일"], "number_at_most", {"label": ["행사 기간"], "value": 5, "unit": "일"},
             case_no="2026-9513")
    assert j["verdict"] == "met"


# ---- checks: «없음» over merged files, named papers and unread content ---------------------------------------------

def test_text_not_found_is_held_when_a_merged_file_holds_a_searched_paper(home):
    make_pack([check("T-01", "text_present", {"any": ["비상연락망"], "docs": ["plan", "safety"]}, title="비상연락망")])
    cid = store.create_case("2026-9520", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["운영 목표"])
    doc(cid, "신청서_합본.pdf", "application", [(1, "사용신청서", True), (5, "비상연락망: 가상 담당자", True)], page_count=5,
        parts=[{"page": 1, "doc_type": "application", "label": "시설 사용 신청서", "title": "사용신청서"},
               {"page": 5, "doc_type": "safety", "label": "안전관리계획서", "title": "안전관리 계획서"}])
    j = judged(cid)["T-01"]
    assert j["verdict"] == "defer" and j["guard"] == "merged" and j["absent"] == ["safety"]
    assert "합본 파일 신청서_합본.pdf 5쪽에 있을 수 있음" in j["reason"]


NAMED_ITEMS = [
    check("D-01", "doc_present", {"doc": "consent"}, docs=["consent"]),
    check("T-01", "text_present", {"any": ["서명"], "docs": ["consent"]}),
    check("N-01", "number_at_least", {"label": ["서명"], "value": 1, "unit": "명", "docs": ["consent"]}),
    check("R-01", "ratio_at_least", {"of": ["대표자"], "per": ["참가자"], "per_count": 1, "docs": ["consent"]}),
    {"id": "M-01", "title": "동의 내용", "method": "model", "question": "대표자가 확인하였는가?", "evidence": ["동의"],
     "docs": ["consent"]},
]


def test_every_item_holds_a_named_paper_a_merged_file_seems_to_hold(home):
    make_pack(NAMED_ITEMS, doc_names=CONSENT)
    cid = store.create_case("2026-9521", "가상", "test")
    doc(cid, "신청서류_합본.pdf", "plan", [(1, "행사계획서", True), (4, "대표자 확인서", True)], page_count=4)
    j = judged(cid)
    for k in ("D-01", "T-01", "N-01", "R-01", "M-01"):
        assert (j[k]["verdict"], j[k]["guard"]) == ("defer", "merged"), k
        assert j[k]["reason"] == "입주민 동의서 없음 · 합본 파일 신청서류_합본.pdf 4쪽에 있을 수 있음 · 원문 확인"


def test_every_item_holds_a_named_paper_not_found_over_unread_content(home):
    make_pack(NAMED_ITEMS, doc_names=CONSENT)
    # a scanned file whose title the OCR misread, a later page nobody read, a file the engine could not read
    for n, extra in enumerate([lambda c: doc(c, "스캔001.pdf", "other", [(1, "입주믄 등의서", False)]),
                               lambda c: doc(c, "첨부.pdf", "other", ["표지"], page_count=5),
                               lambda c: doc(c, "첨부2.pdf", "other", [], parse_ok=0)]):
        cid = store.create_case(f"2026-953{n}", "가상", "test")
        doc(cid, "행사계획서.pdf", "plan", ["행사계획서"])
        extra(cid)
        j = judged(cid)
        for k in ("D-01", "T-01", "N-01", "R-01", "M-01"):
            assert (j[k]["verdict"], j[k]["guard"]) == ("defer", "scan"), (n, k, j[k]["reason"])
            assert j[k]["reason"].startswith("입주민 동의서 없음 · 제출 필요 · ")


def test_a_named_paper_under_a_running_header_is_found_on_its_page(home):
    make_pack([check("D-01", "doc_present", {"doc": "consent"}, docs=["consent"])], doc_names=CONSENT)
    cid = store.create_case("2026-9540", "가상", "test")
    doc(cid, "신청서류.pdf", "plan", [(1, "행사계획서", True), (2, "가상시민문화회관", True), (2, "대표자 확인서", True)],
        page_count=2)
    j = judged(cid)["D-01"]
    assert (j["verdict"], j["guard"]) == ("defer", "merged") and "2쪽에 있을 수 있음" in j["reason"]


def test_the_opinion_does_not_ask_for_a_named_paper_the_judge_holds_or_the_reviewer_found(home):
    make_pack([check("D-01", "doc_present", {"doc": "consent"}, docs=["consent"], title="동의서 제출")], doc_names=CONSENT)
    # held by a scan: one «확인 필요», no request; decided 충족 by the reviewer: nothing about the paper
    cid = store.create_case("2026-9541", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["행사계획서"])
    doc(cid, "스캔001.pdf", "other", [(1, "입주믄 등의서", False)])
    pipeline.refresh_case(cid, background=False)
    assert store.get_case(cid)["meta"]["missing_docs"] == [{"doc_type": "consent", "label": "입주민 동의서", "unread": True}]
    heads = [it["head"] for it in opinion.build_items(cid)]
    assert heads == ["[확인 필요] 동의서 제출"]
    decide(cid, "D-01", "met", "스캔 원본이 입주민 동의서임")
    assert opinion.build_items(cid) == []
    # a merged file: where it may be is recorded, and it is one check
    cid2 = store.create_case("2026-9542", "가상", "test")
    doc(cid2, "합본.pdf", "plan", [(1, "행사계획서", True), (2, "입주민 동의서", True)], page_count=2)
    pipeline.refresh_case(cid2, background=False)
    assert store.get_case(cid2)["meta"]["missing_docs"] == [
        {"doc_type": "consent", "label": "입주민 동의서", "in_file": "합본.pdf", "page": 2}]
    items = opinion.build_items(cid2)
    assert [it["head"] for it in items] == ["[확인 필요] 동의서 제출"] and items[0]["missing"] == ["consent"]
    # plainly absent (every document typed): the request, once
    cid3 = store.create_case("2026-9543", "가상", "test")
    doc(cid3, "행사계획서.pdf", "plan", ["행사계획서"])
    pipeline.refresh_case(cid3, background=False)
    items = opinion.build_items(cid3)
    assert [(it["head"], it["body"]) for it in items] == [
        ("[보완 요청 1] 동의서 제출", "입주민 동의서 없음 · 제출 필요 → 입주민 동의서 제출")]


@pytest.mark.parametrize("line", ["안전교육 미실시(사유: 일정 부족)", "안전교육 실시 여부: □ 예 ■ 아니오", "안전교육 해당 없음"])
def test_words_in_a_negated_line_do_not_settle_text_present(home, line):
    j = _one([line], "text_present", {"any": ["안전교육", "안전 교육"], "docs": ["plan"]})
    assert j["verdict"] == "defer" and j["reason"] == "행사계획서 1쪽 «안전교육» 줄에 부정·선택 표현이 있음 · 원문 확인"
    assert j["evidence"]


def test_a_plain_mention_elsewhere_still_settles_text_present(home):
    j = _one(["안전교육 미실시 시 불이익", "행사 전 안전교육 실시"], "text_present", {"any": ["안전교육"], "docs": ["plan"]})
    assert j["verdict"] == "met"


# ---- reviewer decisions and the table they were made under ---------------------------------------------------------

def test_a_decision_is_not_carried_onto_another_tables_item_of_the_same_id(home):
    cid = store.create_case("2026-9550", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["행사계획서"])
    before = judged(cid)["C-03"]
    assert before["verdict"] == "supplement" and before["reason"] == "배상책임보험 가입증명서 없음 · 제출 필요"
    assert "defn" not in before  # the built-in table: rows as before
    decide(cid, "C-03", "met", "별도 확인")
    make_pack([check("C-03", "number_at_least", {"label": ["대인 배상"], "value": 100_000_000, "unit": "원",
                                                 "docs": ["insurance"]}, title="대인 배상 1억 이상", reviewed=False)])
    row = judged(cid)["C-03"]
    assert row["reason"] == before["reason"] and row["unreviewed"] is True  # the same words, another standard
    assert row["override"] is None and row["reask"]["changed"] == ["criteria"]
    # and back: the pack's decision is not the built-in item's either
    decide(cid, "C-03", "met", "별도 확인")
    criteria_pack.apply("builtin")
    back = judged(cid)["C-03"]
    assert back["override"] is None and back["reask"]["changed"] == ["criteria"]
    decide(cid, "C-03", "met", "별도 확인")
    assert judged(cid)["C-03"]["override"]["verdict"] == "met"  # the same table again: carried as before


def test_a_decision_does_not_survive_an_edit_of_its_item(home):
    pid = make_pack([check("B-01", "number_at_least", {"label": ["참가 인원"], "value": 20, "unit": "명", "docs": ["plan"]}),
                     check("T-01", "text_present", {"any": ["안전교육"], "docs": ["plan"]}, title="안전 교육")])
    cid = store.create_case("2026-9551", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["참가 인원은 별지 참조"])
    j = judged(cid)
    assert j["B-01"]["verdict"] == "defer" and j["T-01"]["verdict"] == "supplement"
    decide(cid, "B-01", "met", "원본 별지 확인: 25명, 기준 20명 이상")
    decide(cid, "T-01", "met", "별지에 있음")
    assert all(x["override"]["verdict"] == "met" for x in judged(cid).values())  # nothing changed: both carried
    criteria_pack.update_item(pid, "B-01", {"params": {"label": ["참가 인원"], "value": 30, "unit": "명",
                                                        "docs": ["plan"]}})
    criteria_pack.update_item(pid, "T-01", {"reviewed": True})  # marking it reviewed changes nothing that is judged
    j = judged(cid)
    assert j["B-01"]["override"] is None and j["B-01"]["reask"]["changed"] == ["criteria"]
    assert j["T-01"]["override"]["verdict"] == "met"
    assert "undecided" in codes(opinion.draft(cid))


def test_the_background_worker_never_fills_a_run_with_another_tables_item(home, monkeypatch):
    from .test_bg_model_queue import Queue

    q = Queue(monkeypatch)
    try:
        q.hold()
        make_pack([{"id": "A-01", "title": "행사 목적", "method": "model", "question": "목표가 있는가?",
                    "evidence": ["목표"], "docs": ["plan"]}])
        cid = store.create_case("2026-9552", "가상", "test")
        doc(cid, "행사계획서.pdf", "plan", ["행사 목적: 가상"])
        judge.run_case(cid)
        row = store.latest_judgments(cid)[0]
        run_fp = store.get_run(row["run_id"])["criteria_fp"]
        assert row["pending"] and row["title"] == "행사 목적"
        make_pack([{"id": "A-01", "title": "행진 경로 안전 대책", "method": "model", "question": "대책이 있는가?",
                    "evidence": ["경로"], "docs": ["plan"], "reviewed": False}])
        assert judge.criteria_fingerprint() != run_fp
        q.start()
        assert model_queue.wait_idle(20)
        after = store.latest_judgments(cid)[0]
        assert after["run_id"] == row["run_id"] and not after["pending"]
        assert after["title"] == "행사 목적" and after["verdict"] == "defer" and after["unreviewed"] is False
        assert after["reason"] == judge.OUTDATED_RUN_REASON
    finally:
        q.stop()


def test_decide_pending_refuses_an_item_that_is_not_the_rows(home):
    make_pack([{"id": "A-01", "title": "행사 목적", "method": "model", "question": "목표가 있는가?", "evidence": ["목표"],
                "docs": ["plan"]}])
    cid = store.create_case("2026-9553", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["행사 목적: 가상"])
    ctx = judge.build_context(cid)
    row = judge.pending_judgment(ctx, ctx.criteria["items"][0]).to_dict()
    assert row["defn"].startswith("p:")
    make_pack([{"id": "A-01", "title": "다른 기준", "method": "model", "question": "다른가?", "evidence": ["다른"],
                "docs": ["plan"]}])
    got = judge.decide_pending(judge.build_context(cid), row)
    assert got["title"] == "행사 목적" and got["reason"] == judge.OUTDATED_RUN_REASON


def test_a_supplement_is_refused_until_the_case_is_judged_with_the_current_criteria(home, tmp_path):
    cid = store.create_case("2026-9554", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["행사계획서"])
    judged(cid)
    make_pack([check("A-01", "doc_present", {"doc": "plan"})])
    note = tmp_path / "메모.txt"
    note.write_text("가상 메모", encoding="utf-8")
    rev = store.input_rev(cid)
    with pytest.raises(opinion.OpinionError) as e:
        compare.run_supplement(cid, [note], "메모.txt")
    assert str(e.value) == compare.CRITERIA_CHANGED_MSG and e.value.status == 409
    assert store.input_rev(cid) == rev and len(store.list_documents(cid)) == 1  # nothing changed


def test_refresh_records_the_missing_papers_of_the_table_the_run_was_judged_with(home, monkeypatch):
    from docassist import index

    cid = store.create_case("2026-9555", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["행사계획서"])
    pid = make_pack([check("D-01", "doc_present", {"doc": "consent"}, docs=["consent"])], doc_names=CONSENT,
                    apply=False, required_docs=["plan"])
    real = index.index_case

    def apply_meanwhile(case_id):
        criteria_pack.apply(pid)  # «적용» pressed while the case is being read
        return real(case_id)

    monkeypatch.setattr(index, "index_case", apply_meanwhile)
    pipeline.refresh_case(cid, background=False)
    assert judge.freshness(cid)["ok"] and [j["item_id"] for j in store.latest_judgments(cid)] == ["D-01"]
    assert store.get_case(cid)["meta"]["missing_docs"] == [{"doc_type": "consent", "label": "입주민 동의서"}]


def test_switching_off_the_only_type_specific_item_is_refused(home):
    pid = make_pack([check("K-01", "doc_present", {"doc": "plan"}),
                     check("D-01", "doc_present", {"doc": "schedule"}, type_specific=True)], applies_to=["거리형"])
    with pytest.raises(criteria_pack.PackError) as e:
        criteria_pack.update_item(pid, "D-01", {"enabled": False})
    assert "유형 전용 항목을 하나 이상 사용으로 두세요" in str(e.value)
    assert [i["id"] for i in judge.load_criteria()["items"]] == ["K-01", "D-01"]


# ---- the pack store ---------------------------------------------------------------------------------------------

def test_apply_changes_nothing_when_a_later_step_fails(home):
    pid = make_pack([check("D-01", "doc_present", {"doc": "plan"})], apply=False)
    (criteria_pack.packs_dir() / pid / "pack.json").unlink()
    with pytest.raises(criteria_pack.PackError):
        criteria_pack.apply(pid)
    assert criteria_pack.active_id() is None
    assert not store.rows("SELECT 1 FROM audit WHERE action='pack.applied'")
    # back to the built-in table while the data folder's table is broken: the pack stays applied
    pid2 = make_pack([check("D-01", "doc_present", {"doc": "plan"})])
    from docassist.config import get_settings

    folder = get_settings().home / "criteria"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / get_settings().criteria_file).write_text("items: 3\n", encoding="utf-8")
    judge.load_criteria.cache_clear()
    with pytest.raises(criteria_pack.PackError) as e:
        criteria_pack.apply("builtin")
    assert e.value.status == 400 and "Error" not in str(e.value)
    assert criteria_pack.active_id() == pid2
    assert len(store.rows("SELECT 1 FROM audit WHERE action='pack.applied'")) == 1


def test_an_applied_pack_is_not_forgotten_when_the_packs_folder_is_gone(home):
    make_pack([check("D-01", "doc_present", {"doc": "plan"})])
    shutil.rmtree(criteria_pack.packs_dir())
    judge.load_criteria.cache_clear()
    assert criteria_pack.active_id() is not None
    with pytest.raises(judge.CriteriaError) as e:
        judge.criteria_fingerprint()
    assert str(e.value) == judge.PACK_GONE_MSG


def test_a_number_of_hundreds_of_digits_is_refused_in_korean(home):
    pid = make_pack([check("N-01", "number_at_least", {"label": ["인원"], "value": 1, "unit": "명"})])
    for huge in (10 ** 400, "1" + "0" * 400):
        with pytest.raises(criteria_pack.PackError) as e:
            criteria_pack.update_item(pid, "N-01", {"params": {"label": ["인원"], "unit": "명", "value": huge}})
        assert "숫자만 적으세요" in str(e.value)
    assert checks.problem(check("N-01", "number_at_least", {"label": ["인원"], "value": 10 ** 400, "unit": "명"}))


def test_upload_names_the_file_system_cannot_hold(client, home):
    body = "# 가상 확인 기준\n1. 참가자 전원은 배상책임보험에 가입하여야 한다.\n".encode("utf-8")
    for name in ("..", "a/..", "NUL", "x<y>.md", "CON"):
        r = client.post("/api/packs", files=[("files", (name, body, "text/plain"))], data={"title": "이름 시험"})
        assert r.status_code in (200, 400), (name, r.status_code)
        assert "error" not in r.json() or any("가" <= ch <= "힣" for ch in r.json()["error"])
    r = client.post("/api/packs", files=[("files", ("x<y>.md", body, "text/plain"))], data={"title": "이름 시험"})
    assert r.status_code == 200 and r.json()["pack"]["items"] == 1


# ---- the draft builder --------------------------------------------------------------------------------------------

def _csv_draft(tmp_path, rows, name="기준.csv", title="가상"):
    path = tmp_path / name
    path.write_text("\n".join(",".join(r) for r in rows) + "\n", encoding="utf-8")
    got = criteria_pack.build_draft([path], title)
    return got, criteria_pack.read_table(got["pack"]["id"])["items"]


def test_a_title_line_above_the_header_is_not_the_header(home, tmp_path):
    got, items = _csv_draft(tmp_path, [["거리형 행사 사용 검토 기준", "", "", ""],
                                       ["영역", "근거", "확인 항목", "제출 서류"],
                                       ["운영 인력", "제4조", "참가자 50명당 운영요원 1명 이상 배치", "운영요원 배치표"],
                                       ["환경", "제5조", "참가자 전원 배상책임보험 가입", "보험 가입 증명"]])
    assert [(i["area"], i["source"]["text"]) for i in items] == [
        ("운영 인력", "참가자 50명당 운영요원 1명 이상 배치"), ("환경", "참가자 전원 배상책임보험 가입")]
    assert got["problems"] == []


def test_a_second_item_column_and_merged_item_cells_are_kept(home, tmp_path):
    _, items = _csv_draft(tmp_path, [["영역", "확인 항목", "기준", "제출 서류"],
                                     ["운영 인력", "운영요원 배치", "참가자 50명당 1명 이상", "운영요원 배치표"]])
    assert items[0]["source"]["text"] == "운영요원 배치: 참가자 50명당 1명 이상"
    assert items[0]["check"] == "ratio_at_least" and items[0]["params"]["of"] == ["운영요원 수", "운영요원"]
    assert items[0]["params"]["per_count"] == 50
    _, items = _csv_draft(tmp_path, [["영역", "평가항목", "평가지표"],
                                     ["안전", "안전 관리", "비상 연락망을 갖출 것"],
                                     ["", "", "구급약품을 비치할 것"]], name="지표.csv")
    assert [i["source"]["text"] for i in items] == ["안전 관리: 비상 연락망을 갖출 것", "안전 관리: 구급약품을 비치할 것"]


def test_a_row_without_item_text_is_reported(home, tmp_path):
    got, items = _csv_draft(tmp_path, [criteria_pack.TEMPLATE_HEADER,
                                       ["안전", "제1조", "", "내용 있음", "비상 연락망", "", "안전관리 계획서"],
                                       ["안전", "제2조", "보험 가입", "AI 판단", "", "", ""]])
    assert len(items) == 1
    assert [p["why"] for p in got["problems"]] == [
        "시트 2행은 확인 항목 칸이 비어 있어 넣지 못했습니다 · 확인 항목을 적은 뒤 다시 넣으세요"] or \
        any("확인 항목 칸이 비어 있어 넣지 못했습니다" in p["why"] for p in got["problems"])


@pytest.mark.parametrize("clause", [
    "참가자 20명 이상인 경우 안전요원 2명 이상을 배치하여야 한다",       # a condition
    "연 2회 이상 안전교육을 실시하여야 한다",                          # a word of time is no label
    "변경일로부터 7일 이내에 보고하여야 한다", "행사 개시 14일 이내에 보험 가입",   # deadlines
    "최근 3년 이내 2회 이상 사용 취소를 받은 기관은 신청할 수 없다",     # a prohibition
    "참가자 1인당 1억 원 이상 보장",                                  # whose amount it is cannot be told
    "운영요원 2명 이상 또는 참가자 15명당 1명 이상을 배치하여야 한다.",     # an alternative
    "참가자 50명당 1명 이상 둔다.",                                   # the counted person is not named
    "정원은 10명 미만이어야 한다",
])
def test_a_number_clause_that_needs_a_guess_stays_a_question_with_a_problem(clause):
    assert criteria_pack._number_plan(clause) == (None, criteria_pack.NUMBER_WHY)  # noqa: SLF001
    item, why = criteria_pack.clause_item(criteria_pack.Clause(text=clause, file="기준.txt", page=1),
                                          criteria_pack.Draft(known={}))
    assert item["method"] == "model" and why == criteria_pack.NUMBER_WHY


@pytest.mark.parametrize("clause, spec", [
    ("운영요원은 참가자 50명당 1명 이상 배치하여야 한다.",
     ("ratio_at_least", {"of": ["운영요원 수", "운영요원"], "per": ["참가 인원", "참가자"], "per_count": 50})),
    ("운영요원 배치: 참가자 50명당 1명 이상",
     ("ratio_at_least", {"of": ["운영요원 수", "운영요원"], "per": ["참가 인원", "참가자"], "per_count": 50})),
    ("참가자 1인당 1억 원 이상의 배상책임보험에 가입하여야 한다",
     ("number_at_least", {"label": ["배상책임보험"], "value": 100_000_000, "unit": "원"})),
    ("보험 가입금액은 2천5백만 원 이상이어야 한다",
     ("number_at_least", {"label": ["보험 가입금액"], "value": 25_000_000, "unit": "원"})),
])
def test_number_clauses_read_without_a_guess(clause, spec):
    assert criteria_pack._number_spec(clause) == spec  # noqa: SLF001


@pytest.mark.parametrize("value, kind", [("10명 미만", None), ("5만 원 초과 금지", None), ("10명", None),
                                         ("최대 8시간", "number_at_most"), ("최소 2명", "number_at_least"),
                                         ("20명 이상", "number_at_least"), ("3일 이내", "number_at_most")])
def test_a_template_limit_is_never_read_the_wrong_way_round(value, kind):
    c = criteria_pack.Clause(text="정원 확인", file="서식.xlsx", page=1, method="숫자 기준", words="정원", value=value,
                             template=True)
    item, why = criteria_pack.clause_item(c, criteria_pack.Draft(known={}))
    if kind is None:
        assert item["method"] == "model" and "이상·이하를 함께" in why
    else:
        assert item["check"] == kind and why is None


def test_a_cross_reference_is_not_a_new_article(home, tmp_path):
    path = tmp_path / "기준.txt"
    path.write_text("# 가상 확인 기준\n제8조(보험 가입)\n① 운영기관은 보험에 가입하여야 한다.\n"
                    "② 제5조에 따른 운영요원은 응급처치 교육을 이수하여야 한다.\n③ 보험 가입 증명을 제출하여야 한다.\n",
                    encoding="utf-8")
    items = criteria_pack.read_table(criteria_pack.build_draft([path], "")["pack"]["id"])["items"]
    assert [(i["area"], i["basis"]) for i in items] == [("보험 가입", "기준 제8조 ①"), ("보험 가입", "기준 제8조 ②"),
                                                       ("보험 가입", "기준 제8조 ③")]
    assert items[1]["source"]["text"] == "제5조에 따른 운영요원은 응급처치 교육을 이수하여야 한다."
    assert {i["id"][0] for i in items} == {"C"}


@pytest.mark.parametrize("title", ["거리형 행사 검토 기준", "거리형 운영 규정"])
def test_list_entries_under_a_clause_do_not_end_the_article(home, tmp_path, title):
    path = tmp_path / "기준.txt"
    path.write_text(f"{title}\n제5조(운영요원 배치)\n① 운영요원의 자격은 다음 각 호와 같다.\n1. 응급처치 교육 이수\n"
                    "2. 응급처치 교육 이수자\n② 참가자 50명당 운영요원 1명 이상을 배치하여야 한다.\n"
                    "③ 운영요원 배치표를 제출하여야 한다.\n", encoding="utf-8")
    items = criteria_pack.read_table(criteria_pack.build_draft([path], "")["pack"]["id"])["items"]
    assert [(i["area"], i["basis"]) for i in items] == [("운영요원 배치", "기준 제5조 ②"), ("운영요원 배치", "기준 제5조 ③")]


@pytest.mark.parametrize("clause, title", [
    ("야간에는 행진하지 아니하여야 한다.", "야간에 행진 금지"),
    ("야간 행진을 하지 아니할 것", "야간 행진 금지"),
    ("운영요원은 음주를 하지 않아야 한다.", "운영요원 음주 금지"),
    ("행사 중 음주를 하여서는 아니 된다.", "행사 중 음주 금지"),
    ("비상 연락망 포함", "비상 연락망 포함"), ("운영요원 명함", "운영요원 명함"), ("소화기 보관함", "소화기 보관함"),
    ("참가자 전원은 배상책임보험에 가입함.", "참가자 전원 배상책임보험 가입"),
])
def test_titles_are_not_cut_inside_a_word_or_a_negation(clause, title):
    assert criteria_pack.make_title(clause) == title


@pytest.mark.parametrize("clause, paper", [
    ("구급약품은 행사 장소에서 비치하여야 한다.", ""), ("보험 가입 내역은 운영 기관에서 제출하여야 한다.", ""),
    ("운영 기관은 행사 종료 후 그 결과를 문서로서 제출하여야 한다.", ""), ("운영요원은 현장에서 비치된 소화기를 확인한다.", ""),
    ("안전관리 계획서를 제출하여야 한다.", "안전관리 계획서"), ("운영 기관은 참가자 명단을 제출하여야 한다.", "참가자 명단"),
    ("운영요원 배치표를 제출하여야 한다.", "운영요원 배치표"),
])
def test_only_a_noun_is_a_paper_to_submit(clause, paper):
    assert criteria_pack._paper_phrase(clause) == paper  # noqa: SLF001
    item, _ = criteria_pack.clause_item(criteria_pack.Clause(text=clause, file="기준.txt", page=1),
                                        criteria_pack.Draft(known={}))
    assert (item.get("check") == "doc_present") is bool(paper)


def _yaml(tmp_path, items, name="표.yaml", **table):
    path = tmp_path / name
    path.write_text(yaml.safe_dump({"id": "x", "version": "1", "title": "가상 표", "items": items, **table},
                                   allow_unicode=True), encoding="utf-8")
    return path


GOOD = {"id": "A-01", "title": "계획서 제출", "method": "check", "check": "doc_present", "params": {"doc": "plan"}}


@pytest.mark.parametrize("bad, words", [
    ({"title": "번호 없음", "method": "model"}, "1번째 항목의 번호(id)"),
    ("그냥 글", "1번째 항목을"),
    ({"id": "A 01/../x and a very long identifier", "title": "x", "method": "model"}, "번호(id)"),
    ({"id": "../../x y", "title": "x", "method": "model"}, "번호(id)"),
    ({"id": 7, "title": "x", "method": "model"}, "번호(id)"),
    ({"id": "A-02", "method": "model", "question": "q"}, "A-02 항목의 확인 항목 이름(title)"),
    ({"id": "A-02", "title": ["a", "b"], "method": "model"}, "A-02 항목의 확인 항목 이름(title)"),
    ({"id": "A-02", "title": "x", "method": "model", "evidence": "보험"}, "A-02 항목의 evidence"),
    ({"id": "A-02", "title": "x", "method": "model", "docs": 5}, "A-02 항목의 docs"),
    ({"id": "A-02", "title": "x", "method": "model", "source": "운영규정 3쪽"}, "A-02 항목의 source"),
    ({"id": "A-02", "title": "x", "method": "guess"}, "A-02 항목의 판정 방식(method)"),
])
def test_a_yaml_table_with_a_wrong_shape_is_refused_naming_the_item(home, tmp_path, bad, words):
    with pytest.raises(criteria_pack.PackError) as e:
        criteria_pack.build_draft([_yaml(tmp_path, [bad, GOOD])], "x")
    msg = str(e.value)
    assert e.value.code == "invalid" and words in msg and msg.endswith("파일을 고친 뒤 다시 넣으세요.") and "Error" not in msg
    assert criteria_pack.list_ids() == []


@pytest.mark.parametrize("table, words", [({"doc_names": ["a", "b"]}, "doc_names"), ({"required_docs": 3}, "required_docs")])
def test_a_yaml_table_with_wrong_table_fields_is_refused(home, tmp_path, table, words):
    with pytest.raises(criteria_pack.PackError) as e:
        criteria_pack.build_draft([_yaml(tmp_path, [GOOD], **table)], "x")
    assert words in str(e.value)


def test_a_table_on_disk_with_odd_shapes_breaks_neither_the_screen_nor_later_uploads(home, tmp_path):
    pid = make_pack([{"id": "A-01", "title": "x", "method": "model", "question": "q", "source": "운영규정 3쪽",
                      "evidence": 5, "docs": "plan"}], apply=False)
    view = criteria_pack.detail(pid)["items"][0]
    assert view["evidence"] == [] and view["docs"] == [] and view["source"] is None
    assert criteria_pack.build_draft([_yaml(tmp_path, [GOOD])], "다음")["pack"]["items"] == 1


def test_contact_data_in_a_yaml_table_is_masked(home, tmp_path):
    item = {"id": "A-01", "title": "담당 확인", "method": "model", "evidence": ["hong@example.com"],
            "question": "담당 010-1234-5678 hong@example.com 에게 확인", "source": {"text": "연락 010-1234-5678"}}
    pid = criteria_pack.build_draft([_yaml(tmp_path, [item])], "x")["pack"]["id"]
    stored = (criteria_pack.packs_dir() / pid / "table.yaml").read_text(encoding="utf-8")
    assert "010-1234-5678" not in stored and "hong@example.com" not in stored


def test_a_csv_the_reader_cannot_split_is_a_problem_not_an_error(home, tmp_path):
    good = tmp_path / "좋은.csv"
    good.write_text("영역,확인 항목\n안전,보험에 가입할 것\n", encoding="utf-8")
    big = tmp_path / "큰칸.csv"
    big.write_text("영역,확인 항목\n안전," + "가" * 140_000 + "\n", encoding="utf-8")
    got = criteria_pack.build_draft([good, big], "x")
    assert got["pack"]["items"] == 1
    assert any(p["file"] == "큰칸.csv" and "xlsx로 저장한 뒤 넣으세요" in p["why"] for p in got["problems"])
    # Excel's «유니코드 텍스트»: UTF-16, tab separated
    u16 = tmp_path / "유니코드.csv"
    u16.write_bytes("영역\t확인 항목\n안전\t구급약품을 비치할 것\n".encode("utf-16"))
    assert criteria_pack.build_draft([u16], "y")["pack"]["items"] == 1


def test_rows_past_the_limit_are_reported(home, tmp_path):
    rows = [["영역", "확인 항목"]] + [["안전", f"가상 항목 {n}을 갖출 것"] for n in range(1, 2101)]
    path = tmp_path / "긴표.xlsx"
    path.write_bytes(criteria_pack.write_xlsx([criteria_pack.Sheet("기준", rows)]))
    got = criteria_pack.build_draft([path], "x")
    assert got["pack"]["items"] == 1999
    assert any("기준 시트는 2000행·40열까지만 읽었습니다" in p["why"] for p in got["problems"])


@pytest.mark.parametrize("encoding", ["cp949", "utf-16", "utf-8"])
def test_a_text_file_saved_in_the_korean_code_page_is_read(home, tmp_path, encoding):
    path = tmp_path / "기준.txt"
    path.write_bytes("가상 확인 기준\n제5조(보험)\n① 참가자 전원은 배상책임보험에 가입하여야 한다.\n".encode(encoding))
    got = criteria_pack.build_draft([path], "x")
    assert got["pack"]["items"] == 1 and got["problems"] == []


def test_the_id_of_a_dropped_clause_is_not_given_to_another_clause(home, tmp_path):
    v1 = [["영역", "확인 항목"], ["보험", "참가자 배상책임보험 가입"], ["보험", "보험 가입 증명서 제출"],
          ["보험", "보험 기간 행사 기간 포함"]]
    _, first = _csv_draft(tmp_path, v1, name="v1.csv")
    assert [i["id"] for i in first] == ["C-01", "C-02", "C-03"]
    v2 = v1[:3] + [["보험", "운영요원도 상해보험에 가입하여야 한다"]]
    _, second = _csv_draft(tmp_path, v2, name="v2.csv")
    assert [i["id"] for i in second] == ["C-01", "C-02", "C-04"]
    long = "참가자 전원은 " + "가상의 조건을 지키고 " * 50 + "배상책임보험에 가입하여야 한다"
    assert len(long) > criteria_pack.MAX_SOURCE
    _, a = _csv_draft(tmp_path, [["영역", "확인 항목"], ["운영 인력", "운영요원을 둘 것"], ["운영 인력", long]], name="a.csv")
    _, b = _csv_draft(tmp_path, [["영역", "확인 항목"], ["운영 인력", "새 조항을 둘 것"], ["운영 인력", long]], name="b.csv")
    assert a[1]["id"] == b[1]["id"]  # a clause longer than «기준 원문» keeps its id too


def test_an_empty_draft_says_what_to_do_when_applied(home, tmp_path):
    path = tmp_path / "메모.txt"
    path.write_text("회의 메모\n다음 주에 다시 논의\n", encoding="utf-8")
    pid = criteria_pack.build_draft([path], "메모")["pack"]["id"]
    with pytest.raises(criteria_pack.PackError) as e:
        criteria_pack.apply(pid)
    assert "확인 항목이 하나도 없습니다" in str(e.value) and "다시 넣으세요" in str(e.value)
    assert "사용으로 바꾸세요" not in str(e.value)


def test_the_template_guide_names_the_screens_own_controls():
    guide = "\n".join(r[0] for r in criteria_pack.TEMPLATE_GUIDE)
    assert "검수 완료" not in guide and "«검토 기준» 화면" in guide
    assert "«확인»" in guide and "«모두 확인함»" in guide and "«이 기준으로 검토하기»" in guide


def test_the_bundled_font_is_named_in_the_licence_scan():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    src = (root / "tools" / "build_dist.py").read_text(encoding="utf-8")
    assert 'Component("data", "Pretendard"' in src and "Pretendard-OFL-1.1.txt" in src
    allow = json.loads((root / "packaging" / "license_allowlist.json").read_text(encoding="utf-8"))
    assert "data:Pretendard" in json.dumps(allow, ensure_ascii=False)
    assert (root / "packaging" / "licenses" / "Pretendard-OFL-1.1.txt").is_file()
    assert (root / "docassist" / "web" / "fonts" / "PretendardVariable.woff2").is_file()


def test_contact_data_typed_on_the_criteria_screen_is_masked(home):
    pid = make_pack([{"id": "M-01", "title": "담당 확인", "method": "model", "question": "확인되는가?"}], apply=False)
    criteria_pack.update_item(pid, "M-01", {"question": "담당 010-1234-5678 에게 확인되는가?", "evidence": ["hong@example.com"]})
    stored = (criteria_pack.packs_dir() / pid / "table.yaml").read_text(encoding="utf-8")
    assert "010-1234-5678" not in stored and "hong@example.com" not in stored
