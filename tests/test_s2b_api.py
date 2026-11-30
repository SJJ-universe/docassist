"""Autofill API: mock form, field maps, match, input log, pairing, CORS for the extension only."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from docassist import autofill, store
from docassist.app import create_app
from tests.test_s2b_matching import MOCK_SCAN, seed_case_0731

EXT_ORIGIN = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"


@pytest.fixture()
def app(home):
    return create_app()


@pytest.fixture()
def api(app):
    c = TestClient(app)
    c.headers["X-DA-Token"] = "test-token"
    return c


@pytest.fixture()
def anon(app):
    """No token: what a web page or a fresh side panel looks like to the server."""
    return TestClient(app)


@pytest.fixture()
def case(home):
    return seed_case_0731(home / "fixture_files")


def _pair(anon, code, origin=EXT_ORIGIN):
    headers = {"Origin": origin} if origin else {}
    return anon.post("/pair", json={"code": code}, headers=headers)


# ---- mock form ----------------------------------------------------------------------

def test_mock_form_is_served_without_token_and_is_clearly_fictional(anon):
    r = anon.get("/mock/apply")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    html = r.text
    assert "시설 사용 신청(시험용 가상 화면)" in html
    assert '<meta name="da-form" content="mock-apply-v2">' in html
    for tab in ("기관 정보", "행사 정보", "첨부 서류", "확인·제출"):
        assert tab in html
    for control in ('id="login_id"', 'id="agree_privacy"', 'id="btn_submit"', 'type="file"', 'name="ins_yn"'):
        assert control in html
    # no external resources; every organisation named on the page is marked fictional
    assert not re.search(r"(src|href)=\"https?://", html)
    assert "공단" not in html and "구청" not in html
    for label in ("행사명", "행사 장소", "행사 유형", "운영요원 수", "현장 책임자 연락처", "참가 인원", "행사계획서",
                  "교육 이수 확인서", "일반단체 · 야외형", "개인 · 야외형", "실내형", "거리형"):
        assert label in html, label
    assert anon.get("/mock/mock.js").status_code == 200
    assert anon.get("/mock/mock.css").status_code == 200
    assert anon.get("/mock/..%2F..%2Fapp.py").status_code == 404
    assert anon.get("/mock/nothing.js").status_code == 404


def test_autofill_api_needs_the_token(anon, case):
    assert anon.get("/api/autofill/cases").status_code == 401
    assert anon.post("/api/autofill/match", json={"case_id": case["case_id"], "page": MOCK_SCAN}).status_code == 401
    assert anon.post("/api/autofill/pair-code").status_code == 401


# ---- engine endpoints ---------------------------------------------------------------------

def test_cases_detail_and_fieldmaps(api, case):
    cases = api.get("/api/autofill/cases").json()
    assert [c["case_no"] for c in cases] == ["2026-0731"] and cases[0]["value_count"] > 10
    d = api.get(f"/api/autofill/cases/{case['case_id']}").json()
    assert [x["filename"] for x in d["documents"]][:1] and d["missing_docs"][0]["doc_type"] == "qualification"
    vals = {v["key"]: v for v in d["values"]}
    assert vals["participants"]["display"] == "180명" and vals["participants"]["count"] == 2
    assert vals["manager_contact"]["masked"] and vals["manager_contact"]["value"] == ""
    assert api.get("/api/autofill/cases/nope").status_code == 404

    maps = {m["id"]: m for m in api.get("/api/autofill/fieldmaps").json()}
    assert list(maps) == ["mock_v2"]
    assert maps["mock_v2"]["enabled"] and maps["mock_v2"]["field_count"] == 16
    assert "#agree_privacy" in maps["mock_v2"]["never_touch"]


def test_match_then_log_roundtrip(api, case):
    m = api.post("/api/autofill/match", json={"case_id": case["case_id"], "page": MOCK_SCAN})
    assert m.status_code == 200, m.text
    results = m.json()["results"]
    assert m.json()["counts"]["flag"] == 2

    # what the content script reports back after filling
    entries = []
    for r in results:
        status = {"fill": "filled", "flag": "filled"}.get(r["action"], "blank")
        if r["type"] == "file":
            status = "attached" if r["attach"] else "no_attachment"
        entries.append({**{k: r[k] for k in ("selector", "field_key", "label", "action", "note", "confidence", "evidence")},
                        "value": r["value"], "status": status})
    # a misbehaving client must not get personal data into the log
    entries.append({"selector": "#manager_tel", "field_key": "manager_contact", "value": "010-2345-6789",
                    "action": "leave_empty", "status": "blank"})
    w = api.post("/api/autofill/log", json={"case_id": case["case_id"],
                                            "page_url": "http://127.0.0.1:8765/mock/apply?who=김민준#event",
                                            "fieldmap": "mock_v2", "entries": entries})
    assert w.status_code == 200, w.text
    assert w.json()["summary"] == {"filled": 14, "flag": 2, "empty": 2, "no_attachment": 1, "refused": 0}

    log = api.get(f"/api/autofill/log?case_id={case['case_id']}").json()
    assert len(log) == len(entries)
    assert {row["page_url"] for row in log} == {"http://127.0.0.1:8765/mock/apply"}
    assert all("010-2345" not in (row["value"] or "") for row in log)
    join = next(row for row in log if row["selector"] == "#join_cnt")
    assert join["value"] == "180" and join["action"] == "flag" and join["evidence_page"] == 1
    assert join["evidence_doc"] in ("사용신청서.hwpx", "행사계획서.hwpx") and join["confidence"] > 0.9
    assert "배치표는 150명 기준" in join["note"] and join["ts"] > 0
    actions = [a["action"] for a in store.list_audit(case["case_id"])]
    assert "autofill.fill" in actions and "autofill.match" in actions


def test_attachment_file_endpoint(api, case):
    r = api.get(f"/api/autofill/files/{case['docs']['plan']}")
    assert r.status_code == 200 and b"FICTIONAL" in r.content
    assert api.get("/api/autofill/files/d_missing").status_code == 404


# ---- pairing ----------------------------------------------------------------------------------

def test_pairing_issue_exchange_and_token_works(app, anon):
    review = TestClient(app)
    assert review.get("/?t=test-token", follow_redirects=False).status_code == 303   # cookie session
    issued = review.post("/api/autofill/pair-code").json()
    assert re.fullmatch(r"\d{6}", issued["code"]) and issued["ttl"] == 300

    r = _pair(anon, issued["code"])
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    assert token == "test-token" and r.json()["engine"].startswith("http://127.0.0.1:")
    assert r.headers["access-control-allow-origin"] == EXT_ORIGIN
    side = TestClient(app)
    assert side.get("/api/autofill/cases", headers={"X-DA-Token": token}).status_code == 200

    # single use
    again = _pair(anon, issued["code"])
    assert again.status_code == 401 and "새 번호" in again.json()["error"]
    actions = [a["action"] for a in store.list_audit()]
    assert "autofill.pair_code" in actions and "autofill.paired" in actions and "autofill.pair_refused" in actions


def test_pairing_code_expires_after_five_minutes(app, api, anon):
    now = [1000.0]
    app.state.da_pairing = autofill.Pairing(clock=lambda: now[0])
    code = api.post("/api/autofill/pair-code").json()["code"]
    now[0] += 299
    assert _pair(anon, "000000" if code != "000000" else "111111").status_code == 401
    now[0] += 2                                             # 301 s after issue
    assert _pair(anon, code).status_code == 401
    # a fresh code works again
    code2 = api.post("/api/autofill/pair-code").json()["code"]
    assert _pair(anon, code2).status_code == 200


def test_pairing_withdraws_code_after_wrong_guesses_and_rate_limits(app, api, anon):
    now = [0.0]
    app.state.da_pairing = autofill.Pairing(clock=lambda: now[0])
    code = api.post("/api/autofill/pair-code").json()["code"]
    wrong = "123456" if code != "123456" else "654321"
    codes = [_pair(anon, wrong).status_code for _ in range(5)]
    assert codes == [401] * 5
    assert _pair(anon, code).status_code == 401              # withdrawn after 5 wrong codes
    # 10 attempts per minute, then 429 even for a good code
    code = api.post("/api/autofill/pair-code").json()["code"]
    for _ in range(4):
        _pair(anon, wrong)
    limited = _pair(anon, code)
    assert limited.status_code == 429 and "1분 뒤" in limited.json()["error"]
    now[0] += 61
    code = api.post("/api/autofill/pair-code").json()["code"]
    assert _pair(anon, code).status_code == 200


def test_pair_refuses_web_pages_and_non_json(api, anon):
    code = api.post("/api/autofill/pair-code").json()["code"]
    assert _pair(anon, code, origin="https://evil.example").status_code == 403
    assert _pair(anon, code, origin="http://127.0.0.1:8765").status_code == 403
    form = anon.post("/pair", content=f"code={code}", headers={"Content-Type": "text/plain", "Origin": EXT_ORIGIN})
    assert form.status_code == 415
    # the code survives those refusals
    assert _pair(anon, code).status_code == 200


# ---- CORS ---------------------------------------------------------------------------------------

def test_cors_preflight_only_for_extension_origins(anon):
    pre = {"Origin": EXT_ORIGIN, "Access-Control-Request-Method": "POST",
           "Access-Control-Request-Headers": "content-type,x-da-token"}
    r = anon.options("/api/autofill/match", headers=pre)
    assert r.status_code == 204
    assert r.headers["access-control-allow-origin"] == EXT_ORIGIN
    assert "X-DA-Token" in r.headers["access-control-allow-headers"]
    assert anon.options("/pair", headers=pre).status_code == 204

    evil = {**pre, "Origin": "https://evil.example"}
    r = anon.options("/api/autofill/match", headers=evil)
    assert "access-control-allow-origin" not in r.headers
    # other API paths never get CORS, even for the extension
    r = anon.options("/api/cases", headers=pre)
    assert "access-control-allow-origin" not in r.headers


def test_cors_header_on_extension_requests(api):
    r = api.get("/api/autofill/fieldmaps", headers={"Origin": EXT_ORIGIN})
    assert r.headers["access-control-allow-origin"] == EXT_ORIGIN
    r = api.get("/api/autofill/fieldmaps", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers
    r = api.get("/api/cases", headers={"Origin": EXT_ORIGIN})
    assert "access-control-allow-origin" not in r.headers
