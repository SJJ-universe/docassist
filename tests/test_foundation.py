"""Foundation smoke tests: ingest the fictional case end to end and check the contracts."""

from __future__ import annotations

from docassist import pipeline, store


def test_ingest_case_0731(home, samples):
    case_ids = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)
    assert len(case_ids) == 1
    case = store.get_case(case_ids[0])
    assert case["case_no"] == "2026-0731"
    assert case["status"] == "ready"
    docs = store.list_documents(case_ids[0])
    types = sorted(d["doc_type"] for d in docs)
    assert types == ["application", "insurance", "plan", "schedule", "staffing"]
    assert all(d["parse_ok"] for d in docs)
    missing = [m["doc_type"] for m in case["meta"]["missing_docs"]]
    assert missing == ["qualification"]
    # personal data never reaches stored text
    for d in docs:
        for b in store.list_blocks(d["id"]):
            assert "010-2345-6789" not in b["text"]
    # every criteria item produces a judgment, even before rules/model exist
    js = store.latest_judgments(case_ids[0])
    assert len(js) == 14


def test_bundle_splits_into_cases(home, samples):
    case_ids = pipeline.ingest([samples["both"]], samples["both"].name)
    nos = sorted(store.get_case(c)["case_no"] for c in case_ids)
    assert nos == ["2026-0731", "2026-0802"]


def test_api_requires_token(home):
    from fastapi.testclient import TestClient

    from docassist.app import create_app

    c = TestClient(create_app())
    assert c.get("/api/cases").status_code == 401
    assert c.get("/api/cases", headers={"X-DA-Token": "wrong"}).status_code == 401
    assert c.get("/api/cases", headers={"X-DA-Token": "test-token"}).status_code == 200
    # token in the launch URL becomes an http-only cookie
    r = c.get("/?t=test-token", follow_redirects=False)
    assert r.status_code == 303 and "da_token" in r.headers.get("set-cookie", "")


def test_rejects_foreign_host(home):
    from fastapi.testclient import TestClient

    from docassist.app import create_app

    c = TestClient(create_app(), base_url="http://evil.example")
    assert c.get("/api/health", headers={"X-DA-Token": "test-token"}).status_code == 403


def test_upload_api(client, samples):
    with open(samples["case_0802"], "rb") as f:
        r = client.post("/api/ingest", files=[("files", (samples["case_0802"].name, f, "application/zip"))])
    assert r.status_code == 200, r.text
    cid = r.json()["case_ids"][0]
    detail = client.get(f"/api/cases/{cid}").json()
    assert detail["case"]["case_no"] == "2026-0802"
    assert detail["missing_docs"] == []
    doc = detail["documents"][0]
    pages = client.get(f"/api/docs/{doc['id']}/pages").json()
    assert pages["pages"] and pages["pages"][0]["blocks"]


def test_fresh_server_has_all_tables(tmp_path):
    """create_app in a fresh interpreter must create every module's tables (e.g. the FTS index).
    Runs in a subprocess because this test process has already imported every module."""
    import subprocess
    import sys

    code = "\n".join([
        "from docassist import config, store",
        f"config.set_settings(config.Settings(home=r'{tmp_path / 'fresh'}', token='t'))",
        "from docassist.app import create_app",
        "create_app()",
        "print(sorted(r['name'] for r in store.rows(\"SELECT name FROM sqlite_master WHERE type='table'\")))",
    ])
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert "fts_blocks" in out


def test_criteria_queries_are_strings():
    """YAML 1.1 reads bare 21:00 as an int; every evidence query must stay a string."""
    from docassist import judge

    judge.load_criteria.cache_clear()
    for item in judge.load_criteria()["items"]:
        assert all(isinstance(q, str) for q in item.get("evidence", [])), item["id"]


def test_upload_of_unreadable_zip_says_what_to_do(client, tmp_path):
    bad = tmp_path / "broken.zip"
    bad.write_bytes(b"not a zip")
    with open(bad, "rb") as f:
        r = client.post("/api/ingest", files=[("files", (bad.name, f, "application/zip"))])
    assert r.status_code == 422
    msg = r.json()["detail"]
    assert "다시 받아" in msg and "Error" not in msg


def test_override_survives_rejudge_only_while_machine_verdict_holds(home, samples):
    from docassist import judge, pipeline, store

    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    js = {j["item_id"]: j for j in store.latest_judgments(cid)}
    store.set_judgment_override(js["A-02"]["id"], {"verdict": "supplement", "note": "현장 확인 필요", "actor": "reviewer"})
    store.set_judgment_override(js["B-02"]["id"], {"verdict": "met", "note": "전화 확인", "actor": "reviewer"})
    judge.run_case(cid)  # same documents: both overrides carried over
    js = {j["item_id"]: j for j in store.latest_judgments(cid)}
    assert js["A-02"]["override"]["note"] == "현장 확인 필요" and js["B-02"]["override"]["note"] == "전화 확인"
    # the supplement changes B-02's machine verdict -> that override is dropped, A-02 stays
    pipeline.add_supplement(cid, [samples["supplement_0731"]], samples["supplement_0731"].name)
    pipeline.refresh_case(cid)
    js = {j["item_id"]: j for j in store.latest_judgments(cid)}
    assert js["A-02"]["override"] is not None and js["B-02"]["override"] is None
    assert any(a["action"] == "judgment.override_dropped" for a in store.list_audit(cid))
