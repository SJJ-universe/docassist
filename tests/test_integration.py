"""Cross-stream integration: real ingest (S1 extraction and rules) feeding the autofill engine (S2b)
and the judging run. Uses only the fictional sample bundles."""

from __future__ import annotations

from docassist import autofill, judge, pipeline, store

from .test_s2b_matching import MOCK_SCAN


def _verdicts(case_id: str) -> dict[str, str]:
    return {j["item_id"]: j["verdict"] for j in store.latest_judgments(case_id)}


def test_real_extraction_drives_autofill(home, samples):
    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    out = autofill.match(cid, MOCK_SCAN)
    by_sel = {r["selector"]: r for r in out["results"]}

    assert by_sel["#ev_name"]["action"] == "fill" and by_sel["#ev_name"]["value"] == "한마음 가을 축제"
    assert by_sel["#ev_start"]["action"] == "fill" and by_sel["#ev_start"]["value"] == "2026-10-16"
    # cross-document conflict found in the real documents: plan 180 vs staffing basis 150
    assert by_sel["#join_cnt"]["action"] == "flag"
    assert "150" in by_sel["#join_cnt"]["note"]
    # insurance does not cover the event days
    assert by_sel["#ins_to"]["action"] == "flag"
    # masked personal data is never written to the screen
    assert by_sel["#manager_tel"]["action"] == "leave_empty"
    assert "●" not in (by_sel["#manager_tel"].get("value") or "")
    # protected controls are never touched
    for sel in ("#login_id", "#login_pw", "#agree_privacy"):
        assert by_sel.get(sel, {"action": "leave_empty"})["action"] == "leave_empty"


def test_case_0731_verdicts_without_model(home, samples):
    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    v = _verdicts(cid)
    assert v["B-02"] == "mismatch" and v["C-02"] == "supplement"
    counts = judge.summarize(store.latest_judgments(cid))
    # model items stay 판단 유보 while no local model server is running
    assert counts["met"] + counts["defer"] == 12 and counts["total"] == 14


def test_supplement_resolves_rule_findings(home, samples):
    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    pipeline.add_supplement(cid, [samples["supplement_0731"]], samples["supplement_0731"].name)
    pipeline.refresh_case(cid)
    v = _verdicts(cid)
    assert v["B-02"] == "met" and v["C-02"] == "met"
    assert store.get_case(cid)["meta"]["missing_docs"] == []
    out = autofill.match(cid, MOCK_SCAN)
    by_sel = {r["selector"]: r for r in out["results"]}
    assert by_sel["#join_cnt"]["action"] == "fill"
