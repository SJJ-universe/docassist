"""A criteria pack applied to cases: the fictional case 2026-0731 judged against the fictional «거리형» standards,
back to the built-in table with the an earlier revision results, the confirm gate's «검수 전 기준» blocker, the opinion's words for
pack items, and an applied pack whose folder went missing."""

from __future__ import annotations

import shutil

import pytest

from docassist import criteria_pack, judge, opinion, pipeline, store

from .d12b_util import codes, decide
from .pack_util import by_item, check, doc, judged, make_pack


@pytest.fixture(scope="session")
def template_path(tmp_path_factory):
    from samples import make_standards

    return make_standards.xlsx(tmp_path_factory.mktemp("std") / "거리형_확인기준_서식.xlsx")


def _rows(cid: str) -> dict[str, tuple[str, str, str | None]]:
    return {j["item_id"]: (j["verdict"], j["reason"], j.get("guard")) for j in store.latest_judgments(cid)}


def test_case_0731_against_the_pack_and_back_to_the_builtin_table(home, samples, template_path):
    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    before = _rows(cid)
    missing_before = store.get_case(cid)["meta"]["missing_docs"]
    assert len(before) == 14 and judge.freshness(cid)["ok"]

    pid = criteria_pack.build_draft([template_path], "거리형 가상 기준")["pack"]["id"]
    applied = criteria_pack.apply(pid)
    assert applied == {"active": pid, "outdated_cases": 1, "unreviewed": 7}
    assert judge.criteria_path() == criteria_pack.packs_dir() / pid / "table.yaml"
    assert judge.freshness(cid) == {"ok": False, "why": "criteria", "message": judge.OUTDATED_MSG}

    pipeline.refresh_case(cid, background=False)
    got = _rows(cid)
    assert got == {
        # the schedule holds a scanned picture: «not found» there is held, never a request
        "A-01": ("defer", "행진 경로와 구간 일정 내용 없음 · 행사일정표 스캔·사진 부분 원문 확인", "scan"),
        "B-01": ("met", "참가 인원 150명 · 운영요원 4명(기준 3명 이상)", None),
        "C-01": ("met", "배상책임보험 가입증명서 제출됨 · 보험가입증명서.pdf", None),
        "C-02": ("met", "대인 배상 1억 원 · 기준 1억 원 이상", None),
        "C-03": ("met", "행사계획서 1쪽에 «안전교육» 있음", None),
        # a paper the pack names is known by a file name or a page title: «없음» over the scanned picture is held too
        "C-04": ("defer", "입주민 동의서 없음 · 제출 필요 · 행사일정표 스캔·사진 부분 원문 확인", "scan"),
        "C-05": ("defer", "판정 모델 미연결 · 근거를 보고 담당자가 판단", None),
    }
    js = store.latest_judgments(cid)
    assert all(j["unreviewed"] for j in js) and judge.freshness(cid)["ok"]
    # the pack asks for the papers it names; the built-in list (이수 확인 …) is not this pack's
    assert store.get_case(cid)["meta"]["missing_docs"] == [{"doc_type": "named_1", "label": "입주민 동의서",
                                                            "unread": True}]

    # the opinion: a pack item uses its own words; the held paper is one «확인 필요», never also a request
    view = opinion.draft(cid)
    heads = [it["head"] for it in view["items"]]
    assert heads.count("[확인 필요] 입주민 동의서 제출") == 1 and not any("보완 요청" in h for h in heads)
    held = next(it for it in view["items"] if it["head"] == "[확인 필요] 입주민 동의서 제출")
    assert held["missing"] == ["named_1"] and "누락" not in held["body"]
    assert "unreviewed_criteria" in codes(view)
    gate = next(b for b in view["confirm_gate"]["blockers"] if b["code"] == "unreviewed_criteria")
    assert gate["message"].startswith("검수 전 기준 4건(B-01 참가 인원 대비 운영요원 배치 외 3건) · «검토 기준» 화면에서 확인하세요.")

    # back to the built-in table: exactly the an earlier revision results
    assert criteria_pack.apply("builtin")["active"] is None
    assert judge.criteria_path() == judge.criteria_path("example_event_v0.yaml")
    assert judge.freshness(cid)["why"] == "criteria"
    pipeline.refresh_case(cid, background=False)
    assert _rows(cid) == before
    assert store.get_case(cid)["meta"]["missing_docs"] == missing_before
    assert not any(j["unreviewed"] for j in store.latest_judgments(cid))


def test_the_gate_names_unreviewed_criteria_until_reviewed_or_decided(home):
    pid = make_pack([check("D-01", "doc_present", {"doc": "plan"}, reviewed=False, title="계획서 제출"),
                     check("D-02", "doc_present", {"doc": "insurance"}, reviewed=False, title="보험 증빙 제출"),
                     check("D-03", "doc_present", {"doc": "schedule"}, title="일정표 제출")])
    cid = store.create_case("2026-9301", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["행사계획서"])
    doc(cid, "보험증명.pdf", "insurance", ["보험 가입 증명서"])
    doc(cid, "행사일정표.pdf", "schedule", ["행사일정표"])
    judged(cid)
    view = opinion.draft(cid)
    assert codes(view) == ["unreviewed_criteria"]
    b = view["confirm_gate"]["blockers"][0]
    assert b["message"] == ("검수 전 기준 2건(D-01 계획서 제출 외 1건) · «검토 기준» 화면에서 확인하세요. 항목을 검수하고 다시 판정하거나, "
                            "기준 판정 표의 «수정»에서 담당자 판단을 넣은 뒤 확정하세요.")
    with pytest.raises(opinion.OpinionError) as e:
        opinion.confirm(cid, view["version"], export_files=False)
    assert e.value.code == "unreviewed_criteria"
    # a reviewer decision on one item: that item is no longer the machine's alone
    decide(cid, "D-01", "met", "계획서 원본 확인")
    view = opinion.draft(cid)
    assert [x["code"] for x in view["confirm_gate"]["blockers"]] == ["unreviewed_criteria"]
    assert "검수 전 기준 1건(D-02 보험 증빙 제출)" in view["confirm_gate"]["blockers"][0]["message"]
    # reviewed on the criteria screen: the table changed, so the case is judged again, then the gate is clear
    criteria_pack.review_all(pid)
    assert codes(opinion.view(cid)) == ["outdated", "unreviewed_criteria"]  # the rows are still the old run's
    judged(cid)
    view = opinion.draft(cid)
    assert codes(view) == []
    assert opinion.confirm(cid, view["version"], export_files=False)["opinion"]["status"] == "confirmed"


def test_an_applied_pack_whose_folder_is_gone_stops_judging_with_a_next_step(home):
    pid = make_pack([check("D-01", "doc_present", {"doc": "plan"})])
    cid = store.create_case("2026-9302", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["행사계획서"])
    judged(cid)
    shutil.rmtree(criteria_pack.packs_dir() / pid)
    judge.load_criteria.cache_clear()
    with pytest.raises(judge.CriteriaError) as e:
        judge.load_criteria()
    assert str(e.value) == judge.PACK_GONE_MSG and "Error" not in str(e.value)
    f = judge.freshness(cid)
    assert f == {"ok": False, "why": "criteria", "message": judge.PACK_GONE_MSG}
    with pytest.raises(judge.CriteriaError):
        judge.run_case(cid, background=False)
    # going back to the built-in table always works
    assert criteria_pack.apply("builtin")["active"] is None
    assert len(judge.load_criteria()["items"]) == 14


def test_a_reviewed_table_in_the_data_folder_still_applies_without_a_pack(home):
    from .d12b_util import use_table

    path = use_table(keep={"C-01", "C-03"})
    assert judge.criteria_path() == path
    pid = make_pack([check("D-01", "doc_present", {"doc": "plan"})])
    assert judge.criteria_path() == criteria_pack.packs_dir() / pid / "table.yaml"
    criteria_pack.apply("builtin")
    assert judge.criteria_path() == path and [i["id"] for i in judge.load_criteria()["items"]] == ["C-01", "C-03"]
    # the criteria screen's «기본 기준표» is that table
    assert criteria_pack.list_packs()["builtin"]["items"] == 2


def test_pack_items_use_their_own_topic_and_request_never_the_builtin_ones(home):
    make_pack([check("A-01", "text_present", {"any": ["행진 경로"], "docs": ["schedule"]}, title="행진 경로 수립"),
               check("B-02", "text_present", {"any": ["안전 장비"], "docs": ["plan"]}, title="안전 장비 확인",
                     topic="안전 장비", request="안전 장비 목록")])
    cid = store.create_case("2026-9303", "가상", "test")
    doc(cid, "행사일정표.pdf", "schedule", ["1일차 개회"])
    doc(cid, "행사계획서.pdf", "plan", ["운영 목표"])
    j = judged(cid)
    assert j["A-01"]["verdict"] == "supplement" and j["B-02"]["verdict"] == "supplement"
    heads = {it["head"]: it["body"] for it in opinion.build_items(cid)}
    # the built-in table's «A-01 행사 목적·내용» and «B-02 운영요원 배치» mean other items: never borrowed
    assert heads["[보완 요청 1] 행진 경로 수립"] == "행진 경로 수립 내용 없음 → 행진 경로 수립 확인 자료 제출"
    assert heads["[보완 요청 2] 안전 장비"] == "안전 장비 확인 내용 없음 → 안전 장비 목록 제출"


def test_no_active_pack_judges_exactly_as_before(home):
    assert judge.criteria_path() == judge.criteria_path("example_event_v0.yaml")
    cid = store.create_case("2026-9304", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["참가 인원: 120명"])
    j = judged(cid)
    assert len(j) == 14 and not any(x["unreviewed"] for x in j.values())
    assert by_item(cid)["A-02"]["method"] == "rule"
    assert not criteria_pack.packs_dir().exists()
