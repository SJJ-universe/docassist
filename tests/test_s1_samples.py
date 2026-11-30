"""S1 acceptance on the fictional sample bundles: classification, extraction, rule verdicts,
supplement re-review, masking, evidence search and the review API."""

from __future__ import annotations

import json
import re

import pytest

from docassist import config, judge, pipeline, store

RULE_ITEMS = ["A-02", "A-03", "A-04", "B-01", "B-02", "B-03", "C-01", "C-02", "C-03", "D-01", "D-02"]
MODEL_ITEMS = ["A-01", "C-04", "C-05"]
PHONE_RE = re.compile(r"01[016789]-?\d{3,4}-?\d{4}")
REAL_NAMES = ["김민준", "박지우"]   # fictional managers in the samples; must never be stored or shown


@pytest.fixture(scope="module")
def env(tmp_path_factory, samples):
    h = tmp_path_factory.mktemp("s1home")
    s = config.Settings(home=h, token="test-token")
    config.set_settings(s)
    judge.load_criteria.cache_clear()
    store.init_db()
    ids = {
        "0731": pipeline.ingest([samples["case_0731"]], samples["case_0731"].name),
        "0802": pipeline.ingest([samples["case_0802"]], samples["case_0802"].name)[0],
        "supp": pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0],
        "mut": pipeline.ingest([samples["case_0802"]], samples["case_0802"].name)[0],
        "both": pipeline.ingest([samples["both"]], samples["both"].name),
    }
    yield s, ids
    config.set_settings(None)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _use_env(env):
    config.set_settings(env[0])
    yield


@pytest.fixture()
def ids(env):
    return env[1]


@pytest.fixture()
def client(env):
    from fastapi.testclient import TestClient

    from docassist.app import create_app

    c = TestClient(create_app())
    c.headers["X-DA-Token"] = "test-token"
    return c


def _verdicts(case_id: str) -> dict[str, dict]:
    return {j["item_id"]: j for j in store.latest_judgments(case_id)}


def _fields(case_id: str, key: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for f in store.list_fields(case_id):
        if f["key"] == key:
            out.setdefault(f["doc_type"], []).append(f["value"])
    return out


# ---- classification ---------------------------------------------------------------

def test_0731_one_case_five_typed_docs_and_missing_qualification(ids):
    assert len(ids["0731"]) == 1
    cid = ids["0731"][0]
    case = store.get_case(cid)
    assert case["case_no"] == "2026-0731"
    docs = store.list_documents(cid)
    assert sorted(d["doc_type"] for d in docs) == ["application", "insurance", "plan", "schedule", "staffing"]
    assert all(d["doc_type_method"] == "rule" and d["doc_type_conf"] >= 0.7 for d in docs)
    assert [m["doc_type"] for m in case["meta"]["missing_docs"]] == ["qualification"]


def test_bundle_splits_into_two_cases(ids):
    assert sorted(store.get_case(c)["case_no"] for c in ids["both"]) == ["2026-0731", "2026-0802"]


# ---- extraction -------------------------------------------------------------------

def test_0731_extracted_values_with_evidence(ids):
    cid = ids["0731"][0]
    assert _fields(cid, "participants") == {"application": ["180"], "plan": ["180"]}
    assert _fields(cid, "staffing_basis") == {"staffing": ["150"]}
    assert _fields(cid, "period_start")["plan"] == ["2026-10-16"]
    assert _fields(cid, "period_end")["plan"] == ["2026-10-18"]
    assert _fields(cid, "insurance_start") == {"insurance": ["2026-09-01"]}
    assert _fields(cid, "insurance_end") == {"insurance": ["2026-10-17"]}
    assert _fields(cid, "insurance_person_limit") == {"insurance": ["100000000"]}
    assert _fields(cid, "staff_count")["staffing"] == ["4"]
    assert _fields(cid, "manager_name") == {"plan": ["김●●"]}
    # every value points at the block it came from, and its raw text is in that block
    for f in store.list_fields(cid):
        blocks = {b["id"]: b for b in store.list_blocks(f["doc_id"])}
        assert f["block_id"] in blocks, f
        b = blocks[f["block_id"]]
        assert b["page"] == f["page"]
        if f["key"] not in ("program_units", "staff_count", "staff_qualifications", "night_programs"):
            assert f["raw"] in b["text"], f


# ---- rules ------------------------------------------------------------------------

def test_0731_rule_verdicts(ids):
    js = _verdicts(ids["0731"][0])
    assert len(js) == 14
    b02, c02 = js["B-02"], js["C-02"]
    assert b02["verdict"] == "mismatch" and b02["reason"] == "계획서 180명 · 배치표 150명 기준"
    assert {e["doc_type"] for e in b02["evidence"]} == {"plan", "staffing"}
    assert all(e["block_id"] and e["page"] == 1 for e in b02["evidence"])
    assert c02["verdict"] == "supplement" and c02["reason"] == "보장 기간 ~10. 17. · 행사일 10. 16.~18. 미포함"
    assert {e["doc_type"] for e in c02["evidence"]} == {"insurance", "plan"}
    others = [i for i in RULE_ITEMS if i not in ("B-02", "C-02")]
    assert {i: js[i]["verdict"] for i in others} == {i: "met" for i in others}
    assert all(js[i]["method"] == "rule" and js[i]["evidence"] for i in RULE_ITEMS)
    # model items stay 판단 유보 until the local judge model (S2a) is connected
    assert all(js[i]["method"] == "model" and js[i]["verdict"] == "defer" for i in MODEL_ITEMS)


def test_0802_all_rules_met_and_nothing_missing(ids):
    cid = ids["0802"]
    assert store.get_case(cid)["meta"]["missing_docs"] == []
    js = _verdicts(cid)
    assert {i: js[i]["verdict"] for i in RULE_ITEMS} == {i: "met" for i in RULE_ITEMS}


def test_supplement_resolves_staffing_and_insurance(ids, samples):
    cid = ids["supp"]
    new = pipeline.add_supplement(cid, [samples["supplement_0731"]], samples["supplement_0731"].name)
    pipeline.refresh_case(cid)
    assert len(new) == 3
    docs = store.list_documents(cid)
    assert sorted(d["filename"] for d in docs if d["doc_type"] in ("staffing", "insurance")) == [
        "보험가입증명서_수정.pdf", "운영요원배치표_수정.pdf"]
    assert store.get_case(cid)["meta"]["missing_docs"] == []
    js = _verdicts(cid)
    assert js["B-02"]["verdict"] == "met" and js["C-02"]["verdict"] == "met"
    assert {i: js[i]["verdict"] for i in RULE_ITEMS} == {i: "met" for i in RULE_ITEMS}


# ---- personal data ----------------------------------------------------------------

def _assert_no_pii(text: str) -> None:
    assert not PHONE_RE.search(text), PHONE_RE.search(text)
    for n in REAL_NAMES:
        assert n not in text


def test_no_personal_data_in_store_or_api(ids, client):
    case_ids = [ids["0731"][0], ids["0802"], *ids["both"]]
    for cid in case_ids:
        for d in store.list_documents(cid, include_superseded=True):
            for b in store.list_blocks(d["id"]):
                _assert_no_pii(b["text"] + json.dumps(b["table"], ensure_ascii=False))
        detail = client.get(f"/api/cases/{cid}").text
        _assert_no_pii(detail)
        for d in client.get(f"/api/cases/{cid}").json()["documents"]:
            _assert_no_pii(client.get(f"/api/docs/{d['id']}/pages").text)
        _assert_no_pii(client.get("/api/search", params={"case_id": cid, "q": "현장 책임자"}).text)
    pages = client.get(f"/api/docs/{_doc(ids['0731'][0], 'plan')['id']}/pages").text
    assert "김●●" in pages


def _doc(cid: str, doc_type: str) -> dict:
    return next(d for d in store.list_documents(cid) if d["doc_type"] == doc_type)


# ---- API ---------------------------------------------------------------------------

def test_search_api_returns_page_accurate_evidence(ids, client):
    cid = ids["0731"][0]
    r = client.get("/api/search", params={"case_id": cid, "q": "참가 인원"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["query"] == "참가 인원" and "trigram" in body["channels"]
    hits = body["results"]
    assert {h["doc_type"] for h in hits[:3]} == {"plan", "staffing", "application"}
    for h in hits:
        pages = client.get(f"/api/docs/{h['doc_id']}/pages").json()["pages"]
        page = next(p for p in pages if p["page"] == h["page"])
        block = next(b for b in page["blocks"] if b["id"] == h["block_id"])
        assert h["snippet"].strip("…")[:10] in block["text"]
    plan_hit = next(h for h in hits if h["doc_type"] == "plan")
    assert plan_hit["snippet"] == "□ 참가 인원: 180명" and plan_hit["page"] == 1


def test_search_api_errors_are_actionable(ids, client):
    r = client.get("/api/search", params={"case_id": ids["0731"][0], "q": " "})
    assert r.status_code == 400 and "입력하세요" in r.json()["detail"]
    r = client.get("/api/search", params={"case_id": "c_none", "q": "참가"})
    assert r.status_code == 404 and "Error" not in r.text


def test_override_with_note_is_audited(ids, client):
    cid = ids["0731"][0]
    j = _verdicts(cid)["C-02"]
    r = client.post(f"/api/judgments/{j['id']}/override", json={"verdict": "defer"})
    assert r.status_code == 400 and "사유" in r.json()["detail"]
    r = client.post(f"/api/judgments/{j['id']}/override", json={"verdict": "nope", "note": "확인"})
    assert r.status_code == 400
    r = client.post(f"/api/judgments/{j['id']}/override",
                    json={"verdict": "defer", "note": "보험사 연장 여부 확인 예정"})
    assert r.status_code == 200, r.text
    assert r.json()["summary"]["defer"] == 4 and r.json()["summary"]["supplement"] == 0
    detail = client.get(f"/api/cases/{cid}").json()
    c02 = next(x for x in detail["judgments"] if x["item_id"] == "C-02")
    assert c02["override"]["verdict"] == "defer" and c02["override"]["machine_verdict"] == "supplement"
    audit = client.get("/api/audit", params={"case_id": cid}).json()
    entry = next(a for a in audit if a["action"] == "judgment.override")
    # the audit keeps ids and the verdict transition; the note stays with the judgment only (C-k)
    assert entry["target"] == "C-02" and entry["detail"]["has_note"] is True and "note" not in entry["detail"]
    assert (entry["detail"]["machine_verdict"], entry["detail"]["verdict"]) == ("supplement", "defer")
    assert "보험사 연장 여부 확인 예정" not in str(audit)
    r = client.post(f"/api/judgments/{j['id']}/override", json={"verdict": None, "note": "원래대로"})
    assert r.status_code == 200 and r.json()["judgment"]["override"] is None
    assert any(a["action"] == "judgment.override_cleared" for a in client.get("/api/audit", params={"case_id": cid}).json())


def test_manual_doctype_refreshes_and_audits(ids, client):
    cid = ids["mut"]
    ins = _doc(cid, "insurance")
    b02 = _verdicts(cid)["B-02"]
    client.post(f"/api/judgments/{b02['id']}/override", json={"verdict": "defer", "note": "현장 확인 후 결정"})
    r = client.post(f"/api/docs/{ins['id']}/doctype", json={"doc_type": "other"})
    assert r.status_code == 200, r.text
    assert r.json()["document"]["doc_type_method"] == "manual"
    assert r.json()["overrides_kept"] == 1   # B-02's machine verdict did not change, so the override stays
    case = store.get_case(cid)
    assert [m["doc_type"] for m in case["meta"]["missing_docs"]] == ["insurance"]
    js = _verdicts(cid)
    assert js["C-02"]["verdict"] == "supplement" and js["C-02"]["reason"] == "배상책임보험 가입증명서 없음 · 제출 필요"
    assert js["B-02"]["override"]["verdict"] == "defer"
    assert any(a["action"] == "doc.doctype" and a["detail"]["previous"] == "insurance"
               for a in client.get("/api/audit", params={"case_id": cid}).json())
    assert client.post(f"/api/docs/{ins['id']}/doctype", json={"doc_type": "invoice"}).status_code == 400
    r = client.post(f"/api/docs/{ins['id']}/doctype", json={"doc_type": "insurance"})
    assert r.status_code == 200 and store.get_case(cid)["meta"]["missing_docs"] == []


def test_watch_api(ids, client, monkeypatch):
    from docassist import watcher

    opened = []
    monkeypatch.setattr(watcher, "open_folder", lambda path=None: opened.append(path))
    st = client.get("/api/watch").json()
    assert st["inbox"].endswith("inbox") and "running" in st
    r = client.post("/api/watch", json={"action": "open"})
    assert r.status_code == 200 and opened == [None]
    r = client.post("/api/watch", json={"action": "scan"})
    assert r.status_code == 200 and r.json()["ingested"] == []
    assert client.post("/api/watch", json={"action": "format-disk"}).status_code == 400


def test_vocab(client):
    v = client.get("/api/review/vocab").json()
    assert v["field_keys"]["participants"]["label"] == "참가 인원"
    assert {"code": "staffing", "label": "운영요원 배치표", "tag": "배치표"} in v["doc_types"]
