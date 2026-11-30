"""Criteria scope guard: the table's `applies_to` against the event type the documents state. A case outside
the table's types (or stating none) gets a banner, and the items the table marks `type_specific` are 판단 유보
with the scope reason instead of being judged (e.g. 보완 필요 for a setup plan a day event never needs)."""

from __future__ import annotations

import copy

import pytest

from docassist import judge, llm, store
from docassist.models import FieldValue, Verdict

from .test_s2a_llm import offline_client

TABLE = "일반단체 야외형"


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


def _ctx(values: dict[tuple[str, str], str], criteria: dict | None = None) -> judge.CaseContext:
    ids = {"plan": "dp", "application": "da"}
    fields = [FieldValue(key=k, value=v, raw=v, doc_id=ids[dt], page=1, snippet=f"{k}: {v}", confidence=0.9,
                         doc_type=dt, filename=f"{dt}.pdf") for (k, dt), v in values.items()]
    docs = [{"id": i, "doc_type": dt, "filename": f"{dt}.pdf"} for dt, i in ids.items()]
    return judge.CaseContext(case={"id": "c_x"}, documents=docs, fields=fields, criteria=criteria or judge.load_criteria())


def _item(item_id: str, criteria: dict | None = None) -> dict:
    return next(i for i in (criteria or judge.load_criteria())["items"] if i["id"] == item_id)


SETUP = {("setup_plan", "plan"): "설치 위치: 무대, 천막 6동", ("event_type", "plan"): "야외형 · 일반단체"}


def test_type_specific_items_come_from_the_table(home):
    crit = judge.load_criteria()
    assert crit["applies_to"][0] == TABLE
    assert {i["id"] for i in crit["items"] if i.get("type_specific")} == {"A-03", "B-03", "D-01", "D-02"}
    # the flag is the table's own: an item for some types names them (or takes the table's list); the others do not
    for i in crit["items"]:
        assert ("applies_to" in i) == bool(i.get("type_specific")), i["id"]
    assert {i["id"]: i["applies_to"] for i in crit["items"] if i.get("type_specific")} == {
        "A-03": [TABLE], "B-03": ["야외형"], "D-01": ["야외형"], "D-02": [TABLE]}


@pytest.mark.parametrize("stated, office, outdoor", [
    ("야외형 · 일반단체", True, True), ("일반단체 야외형", True, True), ("일반단체야외형", True, True),
    ("야외형(일반단체)", True, True), ("야외형", False, True), ("실내형 · 일반단체", False, False),
    ("거리형", False, False), ("비야외형", False, False), ("체험형", False, False),
    # box lists: only the ticked option is stated (p3); negations never match
    ("■체험형 □야외형 □거리형", False, False), ("■야외형 □체험형 · ■일반단체", True, True),
    ("야외형 아님(실내형)", False, False),
])
def test_type_matches(stated, office, outdoor):
    """«야외형» alone is an outdoor type but not a 일반단체 one: the office items (A-03, D-02) need both."""
    assert judge.type_matches(stated, [TABLE]) is office
    assert judge.type_matches(stated, ["야외형"]) is outdoor


def test_match_judges_type_specific_items(home):
    ctx = _ctx(SETUP)
    assert ctx.scope()["status"] == "match" and ctx.scope()["message"] == ""
    j = judge.evaluate_item(ctx, _item("D-01"))
    assert j.verdict == Verdict.MET and j.guard is None


def test_mismatch_holds_type_specific_items_and_states_the_banner(home):
    ctx = _ctx({**SETUP, ("event_type", "plan"): "실내형 · 일반단체"})
    sc = ctx.scope()
    assert sc["status"] == "mismatch" and sc["types"] == ["실내형 · 일반단체"]
    assert sc["message"] == ("이 사례의 유형(실내형 · 일반단체)은 현재 기준표(일반단체 야외형) 대상이 아닙니다. "
                             "유형 전용 항목 4건(A-03, B-03, D-01, D-02)은 판정하지 않았습니다")
    held = judge.evaluate_item(ctx, _item("D-01"))  # would be 충족 (or 보완 필요 without a setup plan)
    assert (held.verdict, held.guard, held.method) == (Verdict.DEFER, "scope", "rule")
    assert held.reason == "유형(실내형 · 일반단체)이 야외형 대상 아님 · 유형 전용 항목 판정 안 함"
    # items for every type are judged as always
    assert judge.evaluate_item(ctx, _item("C-01")).guard is None


def test_one_stated_type_outside_the_table_is_enough(home):
    sc = _ctx({**SETUP, ("event_type", "application"): "거리형"}).scope()
    assert sc["status"] == "mismatch" and sc["types"] == ["거리형"] and sc["stated"] == ["야외형 · 일반단체", "거리형"]


def test_unknown_type_holds_type_specific_items(home):
    ctx = _ctx({("setup_plan", "plan"): "설치 위치: 무대"})
    sc = ctx.scope()
    assert sc["status"] == "unknown" and sc["stated"] == []
    assert "유형을 서류에서 찾지 못해" in sc["message"] and "유형 전용 항목 4건" in sc["message"]
    j = judge.evaluate_item(ctx, _item("D-02"))
    assert j.verdict == Verdict.DEFER and j.guard == "scope" and j.reason.startswith("유형 확인 안 됨")


def test_which_items_are_held_follows_the_table_not_the_code(home):
    crit = copy.deepcopy(judge.load_criteria())
    for i in crit["items"]:
        i["type_specific"] = i["id"] == "C-01"  # a reviewed table could mark other items
    ctx = _ctx({("event_type", "plan"): "실내형", ("venue", "plan"): "가상센터"}, crit)
    assert judge.evaluate_item(ctx, _item("C-01", crit)).guard == "scope"
    assert judge.evaluate_item(ctx, _item("D-01", crit)).guard is None
    no_scope = {**crit, "applies_to": []}  # a table for every event type
    assert _ctx({("event_type", "plan"): "실내형"}, no_scope).scope()["status"] == "match"


def test_day_event_case_end_to_end(edge_cases):
    cid = edge_cases["2026-7105"]
    js = {j["item_id"]: j for j in store.latest_judgments(cid)}
    assert {i for i, j in js.items() if j.get("guard") == "scope"} == {"A-03", "B-03", "D-01", "D-02"}
    assert all(js[i]["verdict"] == "defer" for i in ("A-03", "B-03", "D-01", "D-02"))
    assert js["C-02"]["verdict"] == "supplement"  # an item for every type: still judged (insurance certificate missing)
    scope = store.get_case(cid)["meta"]["scope"]
    assert scope["status"] == "mismatch" and "일반단체 · 실내형" in scope["message"]


def test_case_view_carries_the_banner(edge_cases):
    from fastapi.testclient import TestClient

    from docassist.app import create_app

    c = TestClient(create_app())
    c.headers["X-DA-Token"] = "test-token"
    day = c.get(f"/api/cases/{edge_cases['2026-7105']}").json()
    assert day["scope"]["status"] == "mismatch" and day["scope"]["table"] == TABLE
    unknown = c.get(f"/api/cases/{edge_cases['2026-7106']}").json()
    assert unknown["scope"]["status"] == "unknown" and unknown["scope"]["message"]
    assert {j["item_id"] for j in unknown["judgments"] if j["guard"] == "scope"} == {"A-03", "B-03", "D-01", "D-02"}
    matched = c.get(f"/api/cases/{edge_cases['2026-7101']}").json()
    assert matched["scope"]["status"] == "match" and matched["scope"]["message"] == ""


def test_banner_markup():
    from docassist.config import APP_ROOT

    web = APP_ROOT / "docassist" / "web"
    assert 'id="case-banner"' in (web / "index.html").read_text(encoding="utf-8")
    core = (web / "js" / "core.js").read_text(encoding="utf-8")
    assert "sc.message" in core and 'j.guard === "scope"' in core
