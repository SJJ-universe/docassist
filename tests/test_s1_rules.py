"""S1: criteria rules on synthetic contexts (branches the fictional samples do not reach)."""

from __future__ import annotations

import pytest

from docassist import judge, rules, store
from docassist.models import FieldValue, Verdict

from .d12b_util import add_doc, by_item, use_table

DOC_IDS = {"plan": "dp", "application": "da", "schedule": "ds", "staffing": "dst", "insurance": "di",
           "qualification": "dq"}


def _ctx(values: dict[tuple[str, str], str], docs=("plan", "application", "schedule", "staffing", "insurance")):
    fields = [
        FieldValue(key=k, value=v, raw=v, doc_id=DOC_IDS[dt], page=1, snippet=f"{k}: {v}", confidence=0.9,
                   block_id=None, doc_type=dt, filename=f"{dt}.pdf")
        for (k, dt), v in values.items()
    ]
    documents = [{"id": DOC_IDS[d], "doc_type": d, "filename": f"{d}.pdf"} for d in docs]
    return judge.CaseContext(case={"id": "c_x"}, documents=documents, fields=fields, criteria=judge.load_criteria())


def _item(item_id: str) -> dict:
    return next(i for i in judge.load_criteria()["items"] if i["id"] == item_id)


def _run(item_id: str, ctx) -> tuple[Verdict, str]:
    item = _item(item_id)
    j = rules.RULES[item["rule"]](ctx, item)
    return j.verdict, j.reason


def test_every_rule_id_in_the_criteria_table_is_implemented(home):
    ids = [i["rule"] for i in judge.load_criteria()["items"] if i.get("method") == "rule"]
    assert ids and all(r in rules.RULES for r in ids)


def test_staffing_branches(home):
    base = {("participants", "plan"): "120", ("staffing_basis", "staffing"): "120"}
    # one staff member for every 50 participants: 120 people need 3
    assert _run("B-02", _ctx({**base, ("staff_count", "staffing"): "2"})) == (
        Verdict.SUPPLEMENT, "계획서 120명 · 운영요원 2명 · 기준 3명 이상 필요")
    v, reason = _run("B-02", _ctx({**base, ("staff_count", "staffing"): "3"}))
    assert v == Verdict.MET and "기준 3명 이상" in reason
    assert _item("B-02")["params"] == {"participants_per_staff": 50}
    v, reason = _run("B-02", _ctx({("participants", "plan"): "120", ("participants", "application"): "110",
                                   ("staff_count", "staffing"): "4"}))
    assert (v, reason) == (Verdict.MISMATCH, "계획서 120명 · 신청서 110명")
    assert _run("B-02", _ctx(base, docs=("plan",)))[0] == Verdict.SUPPLEMENT
    assert _run("B-02", _ctx({("staffing_basis", "staffing"): "100"}))[0] == Verdict.DEFER


def test_insurance_branches(home):
    period = {("period_start", "plan"): "2026-10-14", ("period_end", "plan"): "2026-10-16"}
    v, reason = _run("C-02", _ctx({**period, ("insurance_start", "insurance"): "2026-10-15",
                                   ("insurance_end", "insurance"): "2026-10-31"}))
    assert (v, reason) == (Verdict.SUPPLEMENT, "보장 기간 10. 15.~ · 행사일 10. 14.~16. 미포함")
    assert _run("C-02", _ctx(period, docs=("plan",))) == (Verdict.SUPPLEMENT, "배상책임보험 가입증명서 없음 · 제출 필요")
    assert _run("C-02", _ctx(period))[0] == Verdict.DEFER
    assert _run("C-03", _ctx({("insurance_person_limit", "insurance"): "50000000"})) == (
        Verdict.SUPPLEMENT, "대인 1인당 5천만 원 · 기준 1억 원 미달")
    assert _run("C-03", _ctx({("insurance_person_limit", "insurance"): "150000000"})) == (
        Verdict.MET, "대인 1인당 1억 5천만 원 · 기준 1억 원 이상")


def test_period_branches(home):
    v, reason = _run("A-03", _ctx({("period_start", "plan"): "2026-10-14", ("period_end", "plan"): "2026-10-16",
                                   ("period_start", "schedule"): "2026-10-15", ("period_end", "schedule"): "2026-10-17"}))
    assert (v, reason) == (Verdict.MISMATCH, "계획서 10. 14.~16. · 일정표 10. 15.~17.")


@pytest.mark.parametrize("papers, verdict, reason", [
    ({"application": "참가 인원: 180명", "plan": "참가 인원: 180명"}, "met", "참가 인원 180명 · 기준 300명 이하"),
    ({"application": "참가 인원: 300명"}, "met", "참가 인원 300명 · 기준 300명 이하"),
    ({"application": "참가 인원: 320명", "plan": "참가 인원: 320명"}, "supplement", "참가 인원 320명 · 기준 300명 초과"),
    ({"plan": "참여 인원: 120명"}, "met", "참가 인원 120명 · 기준 300명 이하"),             # a synonym of the label
    ({"application": "참가 예정 인원: 301명"}, "supplement", "참가 인원 301명 · 기준 300명 초과"),
    ({"application": "참가 인원: 180명", "plan": "참가 인원: 320명"}, "defer", None),      # two values: a person decides
    ({"schedule": "참가 인원: 180명"}, "supplement", None),                                # neither paper was handed in
])
def test_the_capacity_item_is_a_check_of_the_table(home, papers, verdict, reason):
    """A-04 is no Python rule: the table states a number limit (`number_at_most`, 300 people) over the application
    and the plan."""
    item = _item("A-04")
    assert (item["method"], item["check"]) == ("check", "number_at_most") and "rule" not in item
    assert item["params"] == {"label": ["참가 인원", "참여 인원", "참가 예정 인원"], "value": 300, "unit": "명"}
    use_table(keep={"A-04"})
    cid = store.create_case("2026-9990", "가상 정원 사례", "test")
    for doc_type, line in papers.items():
        add_doc(cid, f"{doc_type}.pdf", doc_type, [line])
    judge.run_case(cid, background=False)
    j = by_item(cid)["A-04"]
    assert j["verdict"] == verdict, j["reason"]
    if reason is not None:
        assert j["reason"] == reason


@pytest.mark.parametrize(
    "item_id, values, verdict",
    [
        ("B-03", {("safety_staff_count", "staffing"): "0"}, Verdict.SUPPLEMENT),
        ("B-03", {}, Verdict.SUPPLEMENT),
        ("C-01", {("venue", "plan"): "가상센터", ("venue", "application"): "다른 센터"}, Verdict.MISMATCH),
        ("C-01", {("venue", "plan"): "가상센터"}, Verdict.MET),
        ("D-01", {}, Verdict.SUPPLEMENT),
        ("B-01", {}, Verdict.SUPPLEMENT),
        ("A-02", {}, Verdict.SUPPLEMENT),
    ],
)
def test_presence_rules(home, item_id, values, verdict):
    assert _run(item_id, _ctx(values))[0] == verdict


def test_rule_judgments_carry_evidence_from_each_document(home):
    ctx = _ctx({("participants", "plan"): "120", ("staffing_basis", "staffing"): "100", ("staff_count", "staffing"): "4"})
    item = _item("B-02")
    j = rules.RULES[item["rule"]](ctx, item)
    assert j.method == "rule" and j.area == item["area"]
    assert [e.doc_type for e in j.evidence] == ["plan", "staffing"]
