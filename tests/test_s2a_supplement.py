"""S2a: supplement re-review (보완자료 전후 비교) on the fictional sample 2026-0731.

Without S1's rules the rule verdicts stay 판단 유보 in this worktree, so the end-to-end test checks
the mechanics (pairs, kordoc compare, refresh, missing-document diff, redraft, storage, API);
the verdict classification is checked with synthetic before/after judgments.
"""

from __future__ import annotations

import pytest

from docassist import compare, llm, opinion, pipeline, store

from .test_s2a_llm import offline_client
from .test_s2a_opinion import seed_0731


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    """Pipeline runs here must not reach a model server that happens to run on this PC."""
    monkeypatch.setattr(llm, "_override", offline_client())


def _j(item_id, verdict, title="t", reason="r", evidence=None, override=None):
    return {"item_id": item_id, "title": title, "verdict": verdict, "reason": reason, "evidence": evidence or [],
            "override": override}


def test_judgment_diff_classifies_items():
    before = [_j("B-02", "mismatch"), _j("C-02", "supplement"), _j("C-05", "defer"), _j("A-01", "met"),
              _j("C-03", "met"), _j("D-01", "met", override={"verdict": "supplement"})]
    after = [_j("B-02", "met"), _j("C-02", "met"), _j("C-05", "defer"), _j("A-01", "met"),
             _j("C-03", "supplement"), _j("D-01", "met")]
    d = compare.judgment_diff(before, after)
    assert [e["item_id"] for e in d["resolved"]] == ["B-02", "C-02"]
    # D-01: the override counts as «before» (보완 필요); the re-run dropped it, so the reviewer decides again: still
    # open «담당자 판단 다시 필요», never «resolved» (F8)
    assert [e["item_id"] for e in d["still_open"]] == ["C-05", "D-01"] and d["still_open"][0]["changed"] is False
    d01 = d["still_open"][1]
    assert d01["before"] == "supplement" and d01["override_dropped"] and d01["note"] == compare.REDECIDE_NOTE
    assert [e["item_id"] for e in d["new"]] == ["C-03"]
    assert d["met"] == 1
    assert d["resolved"][0]["before_label"] == "불일치" and d["resolved"][0]["after_label"] == "충족"


def test_focus_cuts_to_the_change():
    a, b = compare.focus("피보험자: 한마음 가을 축제 참가 시민 및 운영요원 보장 기간: 2026. 9. 1.~10. 17.",
                         "피보험자: 한마음 가을 축제 참가 시민 및 운영요원 보장 기간: 2026. 9. 1.~10. 18.")
    assert (a, b) == ("…2026. 9. 1.~10. 17.", "…2026. 9. 1.~10. 18.")
    row = "성명 | 역할 / 윤은하 | 안전 운영요원 | 행사 안전 교육 이수"
    a, b = compare.focus(row, row + " / 오성운 | 프로그램 운영요원")
    assert a.endswith("행사 안전 교육 이수") and b.endswith("/ 오성운 | 프로그램 운영요원") and a.startswith("…")
    assert compare.focus("", "새 문단") == ("", "새 문단")


def test_missing_diff():
    before = [{"doc_type": "qualification", "label": "교육 이수 확인서"}]
    new_docs = [{"id": "d9", "filename": "교육이수확인서.pdf", "doc_type": "qualification"}]
    d = compare.missing_diff(before, [], new_docs)
    assert d["resolved"] == [{"doc_type": "qualification", "label": "교육 이수 확인서",
                              "documents": [{"id": "d9", "filename": "교육이수확인서.pdf"}]}]
    assert d["still_missing"] == [] and d["new"] == []


def test_supplement_end_to_end(home, samples):
    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    seed_0731(cid)
    v1 = opinion.draft(cid)
    assert v1["items"][0]["head"] == "[보완 요청 1] 운영요원 배치·이수 확인"
    note = {"kind": "note", "head": "[참고] 담당자 의견", "body": "야간 공연 장소 출입 통제 확인 (행사일정표 2쪽)"}
    opinion.edit(cid, [dict(i) for i in v1["items"]] + [note], 1)

    res = compare.run_supplement(cid, [samples["supplement_0731"]], samples["supplement_0731"].name)

    # new documents supersede the old ones of the same type; the missing one is simply added
    by_type = {d["doc_type"]: d for d in res["documents"]}
    assert set(by_type) == {"staffing", "insurance", "qualification"}
    assert by_type["staffing"]["supersedes"] and by_type["insurance"]["supersedes"]
    assert by_type["qualification"]["supersedes"] is None
    current = {d["doc_type"]: d["filename"] for d in store.list_documents(cid)}
    assert current["staffing"] == "운영요원배치표_수정.pdf" and current["insurance"] == "보험가입증명서_수정.pdf"

    # kordoc compare per superseded pair, masked snippets only
    pairs = {p["doc_type"]: p for p in res["pairs"]}
    assert set(pairs) == {"staffing", "insurance"}
    st = pairs["staffing"]
    assert st["error"] is None and st["stats"]["modified"] >= 1
    assert any("150명" in c["before"] and "180명" in c["after"] for c in st["changes"])
    assert any("10. 17." in c["before"] and "10. 18." in c["after"] for c in pairs["insurance"]["changes"])
    assert all("010-2345-6789" not in (c["before"] + c["after"]) for p in res["pairs"] for c in p["changes"])

    # refreshed: the missing qualification is resolved; the diff structure is complete
    assert store.get_case(cid)["meta"]["missing_docs"] == []
    assert [m["doc_type"] for m in res["missing"]["resolved"]] == ["qualification"]
    for k in ("resolved", "still_open", "new", "met"):
        assert k in res["judgments"]
    assert res["counts"]["missing_resolved"] == 1

    # redraft notes what was resolved and cites the new document
    op = opinion.view(cid)
    assert op["version"] == res["opinion_version"] == 3 and op["kind"] == "redraft"
    assert op["items"][-1]["head"] == "[참고] 담당자 의견"  # the reviewer's own note is carried over
    notes = [i for i in op["items"] if i["kind"] == "resolved"]
    assert notes[-1]["head"] == "[보완 확인] 교육 이수 확인서"
    assert notes[-1]["body"] == "빠진 서류 제출됨 (교육이수확인서 1쪽)"
    assert op["check"]["ok"]
    assert "이수 확인 누락" not in " ".join(i["body"] for i in op["items"])

    # stored and audited
    assert compare.list_reviews(cid)[0]["counts"] == res["counts"]
    assert "supplement.reviewed" in [a["action"] for a in store.list_audit(cid)]


def test_redraft_notes_resolved_items(home, samples):
    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    docs = seed_0731(cid)
    ev = [{"doc_id": docs["staffing"]["id"], "filename": "운영요원배치표_수정.pdf", "page": 1}]
    resolved = [{"item_id": "B-02", "title": "참가 인원 대비 운영요원 배치", "before": "mismatch", "after": "met",
                 "evidence": ev}]
    items = opinion.resolved_items(cid, resolved, [])
    assert items == [{"kind": "resolved", "head": "[보완 확인] 운영요원 배치",
                      "body": "보완자료로 해소 · 불일치 → 충족 (운영요원배치표_수정 1쪽)", "item_ids": ["B-02"],
                      "missing": []}]


def test_supplement_api(client, samples):
    with open(samples["case_0731"], "rb") as f:
        cid = client.post("/api/ingest", files=[("files", (samples["case_0731"].name, f, "application/zip"))]).json()["case_ids"][0]
    with open(samples["supplement_0731"], "rb") as f:
        r = client.post(f"/api/cases/{cid}/supplement",
                        files=[("files", (samples["supplement_0731"].name, f, "application/zip"))])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["counts"]["missing_resolved"] == 1 and len(body["pairs"]) == 2
    assert client.get("/api/model/status").status_code == 200
    assert client.get(f"/api/cases/{cid}/supplements").json()[0]["id"] == body["id"]
    assert client.get(f"/api/cases/{cid}/opinion").json()["opinion"]["kind"] == "redraft"
    assert client.post("/api/cases/nope/supplement", files=[("files", ("a.pdf", b"x", "application/pdf"))]).status_code == 404
    bad = client.post(f"/api/cases/{cid}/supplement", files=[("files", ("broken.zip", b"PK\x03\x04broken", "application/zip"))])
    assert bad.status_code == 400 and "다시 넣으세요" in bad.json()["error"]
