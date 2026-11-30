"""Autofill matching: extracted values of the fictional case 2026-0731 -> fields of the mock form.

`seed_case_0731` is also used by the API and end-to-end tests. Field keys follow
models.FIELD_KEYS exactly, and the values are the ones the demo bundle of that case states
(tests/test_integration.py runs the same form on the real extraction).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from docassist import autofill, model_judge, store

DOCS_0731 = [
    # doc_type, filename, pages
    ("application", "사용신청서.hwpx", 1),
    ("plan", "행사계획서.hwpx", 1),
    ("schedule", "행사일정표.pdf", 2),
    ("staffing", "운영요원배치표.pdf", 1),
    ("insurance", "보험가입증명서.pdf", 1),
]

PERIOD = "2026. 10. 16.~10. 18.(3일간)"
COVER = "보장 기간: 2026. 9. 1.~10. 17."

# key, value, [(doc_type, page, confidence, snippet)]
VALUES_0731 = [
    ("org_name", "가상한마음시민회", [("application", 1, 0.97, "기관명 | 가상한마음시민회")]),
    ("application_kind", "변경", [("application", 1, 0.98, "신청 구분 | 변경 신청")]),
    ("event_name", "한마음 가을 축제", [("application", 1, 0.99, "행사명 | 한마음 가을 축제"),
                                       ("plan", 1, 0.99, "행사명: 한마음 가을 축제")]),
    ("event_type", "일반단체 · 야외형", [("application", 1, 0.97, "행사 유형 | 일반단체 · 야외형"),
                                        ("plan", 1, 0.97, "행사 유형: 일반단체 · 야외형")]),
    ("period_start", "2026-10-16", [("application", 1, 0.98, f"행사 기간 | {PERIOD}"),
                                   ("plan", 1, 0.98, f"행사 기간: {PERIOD}"),
                                   ("schedule", 1, 0.95, f"행사 기간: {PERIOD}")]),
    ("period_end", "2026-10-18", [("application", 1, 0.98, f"행사 기간 | {PERIOD}"),
                                 ("plan", 1, 0.98, f"행사 기간: {PERIOD}"),
                                 ("schedule", 1, 0.95, f"행사 기간: {PERIOD}")]),
    ("target", "시민 누구나", [("application", 1, 0.95, "참가 대상 | 시민 누구나"),
                             ("plan", 1, 0.95, "참가 대상: 시민 누구나")]),
    ("participants", "180", [("plan", 1, 0.98, "참가 인원: 180명"),
                             ("application", 1, 0.98, "참가 인원 | 180명")]),
    ("staffing_basis", "150", [("staffing", 1, 0.96, "참가 인원 150명 기준 · 운영요원 4명 · 안전요원 1명")]),
    ("venue", "가상시 중앙공원 잔디광장", [("application", 1, 0.96, "행사 장소 | 가상시 중앙공원 잔디광장"),
                                         ("plan", 1, 0.96, "행사 장소: 가상시 중앙공원 잔디광장")]),
    ("staff_count", "4", [("staffing", 1, 0.94, "운영요원 4명")]),
    ("manager_contact", "●●●-●●●●-●●●●", [("plan", 1, 0.90, "현장 책임자: 김●● ●●●-●●●●-●●●●"),
                                         ("staffing", 1, 0.90, "현장 책임자 연락처: ●●●-●●●●-●●●●")]),
    ("insurance_joined", "true", [("insurance", 1, 0.99, "위 내용과 같이 보험에 가입하였음을 증명합니다.")]),
    ("insurance_start", "2026-09-01", [("insurance", 1, 0.97, COVER)]),
    ("insurance_end", "2026-10-17", [("insurance", 1, 0.97, COVER)]),
]


def seed_case_0731(files_dir: Path | None = None) -> dict:
    """Fictional case 2026-0731 with documents and extracted values (no kordoc needed).

    When `files_dir` is given, small fictional placeholder files are written there and
    used as the stored copies (so file inputs can be attached in browser tests).
    """
    cid = store.create_case("2026-0731", "한마음 가을 축제", "fixture")
    docs = {}
    for doc_type, filename, pages in DOCS_0731:
        stored = ""
        if files_dir is not None:
            files_dir.mkdir(parents=True, exist_ok=True)
            p = files_dir / filename
            p.write_bytes(f"FICTIONAL test file for autofill ({filename})\n".encode("utf-8"))
            stored = str(p)
        docs[doc_type] = store.add_document(
            cid, filename=filename, rel_path=filename, stored_path=stored, sha256="", size=0,
            file_type=filename.rsplit(".", 1)[-1], doc_type=doc_type, doc_type_conf=0.95, doc_type_method="rule",
            page_count=pages, parse_ok=1, version=1,
        )
    rows = []
    for key, value, sources in VALUES_0731:
        for doc_type, page, conf, snippet in sources:
            rows.append({"key": key, "value": value, "raw": snippet.split(" ")[-1], "doc_id": docs[doc_type],
                         "page": page, "snippet": snippet, "confidence": conf, "method": "rule"})
    store.replace_fields(cid, rows)
    store.merge_case_meta(cid, missing_docs=[{"doc_type": "qualification", "label": "교육 이수 확인서"}])
    return {"case_id": cid, "docs": docs}


def _opts(*pairs):
    return [{"value": v, "text": t} for v, t in pairs]


# What content.js scan reports for /mock/apply, plus protected controls the content
# script would never report (the engine must refuse them too).
MOCK_SCAN = {
    "url": "http://127.0.0.1:8765/mock/apply#event",
    "title": "시설 사용 신청(시험용 가상 화면)",
    "signature": "mock-apply-v2",
    "fields": [
        {"selector": "#org_name", "label": "기관명", "id": "org_name", "name": "org_name", "type": "text"},
        {"selector": "#apply_kind", "label": "신청 구분", "id": "apply_kind", "name": "apply_kind", "type": "select",
         "options": _opts(("", "선택"), ("NEW", "신규"), ("CHG", "변경"))},
        {"selector": "#ev_name", "label": "행사명", "id": "ev_name", "name": "ev_name", "type": "text"},
        {"selector": "#ev_place", "label": "행사 장소", "id": "ev_place", "name": "ev_place", "type": "text"},
        {"selector": "#ev_type", "label": "행사 유형", "id": "ev_type", "name": "ev_type", "type": "select",
         "options": _opts(("", "선택"), ("A1", "일반단체 · 야외형"), ("A2", "개인 · 야외형"), ("B1", "실내형"),
                          ("C1", "거리형"))},
        {"selector": "#staff_cnt", "label": "운영요원 수", "id": "staff_cnt", "name": "staff_cnt", "type": "number"},
        {"selector": "#ev_start", "label": "행사 시작일", "id": "ev_start", "name": "ev_start", "type": "date"},
        {"selector": "#ev_end", "label": "행사 종료일", "id": "ev_end", "name": "ev_end", "type": "date"},
        {"selector": "#manager_tel", "label": "현장 책임자 연락처", "id": "manager_tel", "name": "manager_tel",
         "type": "tel", "placeholder": "010-0000-0000"},
        {"selector": "#target", "label": "참가 대상", "id": "target", "name": "target", "type": "text"},
        {"selector": 'input[name="ins_yn"]', "label": "보험 가입", "name": "ins_yn", "type": "radio",
         "options": _opts(("Y", "가입"), ("N", "미가입"))},
        {"selector": "#join_cnt", "label": "참가 인원", "id": "join_cnt", "name": "join_cnt", "type": "number"},
        {"selector": "#ins_from", "label": "보장 시작일", "id": "ins_from", "name": "ins_from", "type": "text",
         "placeholder": "2026.01.01"},
        {"selector": "#ins_to", "label": "보장 종료일", "id": "ins_to", "name": "ins_to", "type": "text",
         "placeholder": "2026.01.01"},
        {"selector": "#file_plan", "label": "행사계획서", "id": "file_plan", "name": "file_plan", "type": "file"},
        {"selector": "#file_qual", "label": "교육 이수 확인서", "id": "file_qual", "name": "file_qual", "type": "file"},
        # protected: login, password, consent
        {"selector": "#login_id", "label": "아이디", "id": "login_id", "name": "login_id", "type": "text",
         "autocomplete": "username"},
        {"selector": "#login_pw", "label": "비밀번호", "id": "login_pw", "name": "login_pw", "type": "password"},
        {"selector": "#agree_privacy", "label": "개인정보 수집·이용에 동의합니다", "id": "agree_privacy",
         "name": "agree_privacy", "type": "checkbox"},
    ],
}

# Label of a one-time-code box as a web form writes it (a code sent by text message).
CODE_LABEL = "\uc778\uc99d\ubc88\ud638"


@pytest.fixture()
def case(home):
    return seed_case_0731(home / "fixture_files")


def _by_selector(out):
    return {r["selector"]: r for r in out["results"]}


def test_field_maps_load_and_only_the_mock_form_has_one():
    maps = {m["id"]: m for m in autofill.load_fieldmaps(include_disabled=True)}
    assert list(maps) == ["mock_v2"] and maps["mock_v2"]["enabled"] is True
    assert sorted(p.name for p in autofill.FIELDMAP_DIR.iterdir()) == ["mock_v2.yaml"]
    keys = {e["key"] for e in maps["mock_v2"]["fields"] if e.get("key")}
    assert keys <= set(autofill.FIELD_KEYS), keys - set(autofill.FIELD_KEYS)
    checks = {e["check"] for e in maps["mock_v2"]["fields"] if e.get("check")}
    assert checks and checks <= set(autofill.CHECKS)
    assert autofill.find_fieldmap(MOCK_SCAN)["id"] == "mock_v2"
    assert autofill.find_fieldmap({"url": "http://127.0.0.1:8765/other", "title": "x", "signature": ""}) is None


def test_a_disabled_field_map_is_never_picked(tmp_path, monkeypatch):
    src = (autofill.FIELDMAP_DIR / "mock_v2.yaml").read_text(encoding="utf-8")
    (tmp_path / "off_v1.yaml").write_text(
        src.replace("id: mock_v2", "id: off_v1").replace("enabled: true", "enabled: false"), encoding="utf-8")
    monkeypatch.setattr(autofill, "FIELDMAP_DIR", tmp_path)
    assert autofill.load_fieldmaps() == []
    assert [m["id"] for m in autofill.load_fieldmaps(include_disabled=True)] == ["off_v1"]
    assert autofill.find_fieldmap(MOCK_SCAN) is None


def test_mock_form_matching_case_0731(case):
    out = autofill.match(case["case_id"], MOCK_SCAN)
    r = _by_selector(out)
    assert out["fieldmap"]["id"] == "mock_v2"

    # plain fills from the field map (map hit 0.99 x extraction confidence)
    assert r["#ev_name"]["action"] == "fill" and r["#ev_name"]["value"] == "한마음 가을 축제"
    assert r["#ev_name"]["method"] == "map" and r["#ev_name"]["confidence"] == pytest.approx(0.98, abs=0.01)
    assert r["#ev_name"]["evidence"]["source"] == "사용신청서 1쪽"
    assert r["#ev_place"]["value"] == "가상시 중앙공원 잔디광장"
    assert r["#org_name"]["value"] == "가상한마음시민회"
    assert r["#target"]["value"] == "시민 누구나"
    assert r["#staff_cnt"]["value"] == "4" and r["#staff_cnt"]["display"] == "4명"
    assert r["#staff_cnt"]["evidence"]["source"] == "운영요원배치표 1쪽"
    # transforms: select option by text, ISO date for <input type=date>, dotted date for text boxes, radio value
    assert r["#ev_type"]["value"] == "A1" and r["#ev_type"]["action"] == "fill"
    assert r["#apply_kind"]["value"] == "CHG"
    assert (r["#ev_start"]["value"], r["#ev_end"]["value"]) == ("2026-10-16", "2026-10-18")
    assert r["#ev_start"]["display"] == "2026. 10. 16."
    assert r['input[name="ins_yn"]']["value"] == "Y" and r['input[name="ins_yn"]']["display"] == "가입"
    assert r["#ins_from"]["value"] == "2026.09.01" and r["#ins_from"]["action"] == "fill"

    # cross-document conflict: application/plan 180 is filled and flagged against the staffing basis 150
    p = r["#join_cnt"]
    assert p["action"] == "flag" and p["value"] == "180"
    assert p["note"] == "확인 필요 · 배치표는 150명 기준"
    assert p["evidence"]["doc_type"] in ("application", "plan")

    # insurance coverage ends before the event does
    assert r["#ins_to"]["action"] == "flag" and r["#ins_to"]["value"] == "2026.10.17"
    assert r["#ins_to"]["note"] == "확인 필요 · 행사일 10. 16.~18. 미포함"

    # personal data (masked in the store) stays empty for the person to type
    t = r["#manager_tel"]
    assert t["action"] == "leave_empty" and t["value"] == ""
    assert t["note"] == "확신 낮음 → 빈칸 유지 · 직접 입력"
    assert t["confidence"] < t["min_confidence"]
    assert all(c["value"] == "" for c in t["candidates"]) and len(t["candidates"]) == 2

    # attachments: plan exists -> attach; qualification missing -> 첨부 없음
    assert r["#file_plan"]["action"] == "fill" and r["#file_plan"]["attach"]["filename"] == "행사계획서.hwpx"
    q = r["#file_qual"]
    assert q["action"] == "leave_empty" and q["missing_attachment"]
    assert q["note"] == "첨부 없음 · 교육 이수 확인서 자료 없음"

    # login, password and consent controls are never matched
    assert not {"#login_id", "#login_pw", "#agree_privacy"} & set(r)
    assert out["counts"] == {"filled": 14, "flag": 2, "empty": 1, "no_attachment": 1, "total": 16, "protected": 3}
    # the decision itself is audited
    assert store.list_audit(case["case_id"])[0]["action"] == "autofill.match"


def test_one_time_code_fields_are_never_matched(case):
    """A code box is refused by its label, its name and its autocomplete hint, on any screen."""
    extra = [
        {"selector": "#sms_code", "label": f"{CODE_LABEL} 입력", "id": "sms_code", "name": "sms_code", "type": "text"},
        {"selector": "#f_otp", "label": "확인 번호", "id": "f_otp", "name": "otp", "type": "text"},
        {"selector": "#f_code", "label": "확인 번호", "id": "f_code", "name": "f_code", "type": "text",
         "autocomplete": "one-time-code"},
    ]
    for f in extra:
        assert autofill.is_protected(f), f["selector"]
    out = autofill.match(case["case_id"], {**MOCK_SCAN, "fields": MOCK_SCAN["fields"] + extra})
    assert not {f["selector"] for f in extra} & set(_by_selector(out))
    assert out["counts"]["protected"] == 6 and out["counts"]["total"] == 16
    # the same boxes on an unknown screen, where labels decide
    page = {"url": "http://127.0.0.1:8765/other-form", "title": "다른 화면", "signature": "", "fields": extra}
    assert autofill.match(case["case_id"], page)["results"] == []
    # a neighbouring word of the example is not taken for a code box
    assert not autofill.is_protected({"label": "접수 번호", "type": "text"})
    assert not autofill.is_protected({"label": "증권 번호", "type": "text"})


def test_same_key_conflict_from_staffing_document(case):
    """The extraction may store the staffing table's 150 under `participants` itself: same note."""
    rows = [f for f in store.list_fields(case["case_id"]) if f["key"] != "staffing_basis"]
    rows.append({"key": "participants", "value": "150", "doc_id": case["docs"]["staffing"], "page": 1,
                 "snippet": "참가 인원 150명 기준", "confidence": 0.96})
    store.replace_fields(case["case_id"], rows)
    r = _by_selector(autofill.match(case["case_id"], MOCK_SCAN))
    assert r["#join_cnt"]["action"] == "flag" and r["#join_cnt"]["value"] == "180"
    assert r["#join_cnt"]["note"] == "확인 필요 · 배치표는 150명 기준"


def test_low_confidence_value_leaves_field_empty(case):
    rows = store.list_fields(case["case_id"])
    for f in rows:
        if f["key"] == "venue":
            f["confidence"] = 0.5
    store.replace_fields(case["case_id"], rows)
    v = _by_selector(autofill.match(case["case_id"], MOCK_SCAN))["#ev_place"]
    assert v["action"] == "leave_empty" and v["value"] == ""
    assert v["note"] == "확신 낮음 0.49 → 빈칸 유지 · 직접 입력"


def test_missing_value_and_unknown_option_leave_empty(case):
    rows = [f for f in store.list_fields(case["case_id"]) if f["key"] != "target"]
    for f in rows:
        if f["key"] == "event_type":
            f["value"] = "기관 자체 운영형"
    store.replace_fields(case["case_id"], rows)
    r = _by_selector(autofill.match(case["case_id"], MOCK_SCAN))
    assert r["#target"]["action"] == "leave_empty" and r["#target"]["note"] == "추출한 값 없음 · 직접 입력"
    assert r["#ev_type"]["action"] == "leave_empty" and "선택지" in r["#ev_type"]["note"]


def test_every_type_option_of_the_mock_form_is_chosen_by_its_own_text(case):
    options = next(f for f in MOCK_SCAN["fields"] if f["selector"] == "#ev_type")["options"]
    for want, value in (("A1", "일반단체 · 야외형"), ("A1", "일반단체 야외형"), ("A2", "개인 · 야외형"),
                        ("B1", "실내형"), ("C1", "거리형")):
        got, score, note = autofill.transform({"transform": "select_text"}, {"type": "select", "options": options},
                                              "event_type", value)
        assert (got, note) == (want, ""), value
        assert score >= 0.8


def test_label_similarity_on_an_unknown_screen(case):
    page = {"url": "http://127.0.0.1:8765/other-form", "title": "다른 화면", "signature": "", "fields": [
        {"selector": "#f1", "id": "f1", "label": "행사명", "type": "text"},
        {"selector": "#f2", "id": "f2", "label": "참가 인원(필수)", "type": "number"},
        {"selector": "#f3", "id": "f3", "label": "문의 받는 부서", "type": "text"},
        {"selector": "#f4", "id": "f4", "label": "보장 종료일", "type": "date"},
        {"selector": "#f5", "id": "f5", "label": "운영요원 인원", "type": "number"},
    ]}
    r = _by_selector(autofill.match(case["case_id"], page))
    assert r["#f1"]["method"] == "label" and r["#f1"]["action"] == "fill" and r["#f1"]["value"] == "한마음 가을 축제"
    assert 0.80 <= r["#f1"]["confidence"] < 0.99            # lower than a field-map hit
    # the cross-document checks hold on every screen
    assert r["#f2"]["action"] == "flag" and r["#f2"]["note"] == "확인 필요 · 배치표는 150명 기준"
    assert r["#f4"]["action"] == "flag" and r["#f4"]["value"] == "2026-10-17"
    # nothing similar and no model connected -> empty
    assert r["#f3"]["action"] == "leave_empty" and r["#f3"]["method"] == "none"
    # another wording of a label of the example
    assert r["#f5"]["field_key"] == "staff_count" and r["#f5"]["value"] == "4"


def test_model_choose_is_the_fallback(case, monkeypatch):
    asked = {}

    def fake_choose(question, choices, evidence):
        asked["q"] = question
        asked["choices"] = choices
        return "행사명", {"행사명": 0.86, "해당 없음": 0.14}

    monkeypatch.setattr(model_judge, "choose", fake_choose)
    page = {"url": "", "title": "", "signature": "", "fields": [
        {"selector": "#x", "id": "x", "label": "프로그램 제목", "type": "text"}]}
    r = autofill.match(case["case_id"], page)["results"][0]
    assert "프로그램 제목" in asked["q"] and "해당 없음" in asked["choices"]
    assert "행사명" in asked["choices"]
    assert "현장 책임자 연락처" not in asked["choices"]         # personal data keys are never offered
    assert "현장 책임자" not in asked["choices"]
    assert r["method"] == "model" and r["field_key"] == "event_name"
    assert r["confidence"] == pytest.approx(0.85, abs=0.01) and r["action"] == "fill"


def test_model_failure_never_breaks_matching(case, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("model server down")

    monkeypatch.setattr(model_judge, "choose", broken)
    page = {"url": "", "title": "", "signature": "", "fields": [{"selector": "#x", "label": "프로그램 제목"}]}
    r = autofill.match(case["case_id"], page)["results"][0]
    assert r["action"] == "leave_empty" and r["note"].startswith("맞는 항목을 찾지 못해")


def test_units_follow_the_field_vocabulary():
    assert autofill.display_value("participants", "180") == "180명"
    assert autofill.display_value("program_units", "4") == "4개"
    assert set(autofill.UNITS) <= set(autofill.FIELD_KEYS)
    assert all(autofill.FIELD_KEYS[k][1] == "int" for k in autofill.UNITS)


def test_helpers():
    assert autofill._josa("배치표") == "는" and autofill._josa("행사 계획") == "은"
    assert autofill._josa("150명") == "은"
    from datetime import date

    assert autofill._kor_range(date(2026, 10, 16), date(2026, 10, 18)) == "10. 16.~18."
    assert autofill._kor_range(date(2026, 10, 30), date(2026, 11, 2)) == "10. 30.~11. 2."
    assert autofill.clean_url("http://127.0.0.1:8765/mock/apply?name=김민준#x") == "http://127.0.0.1:8765/mock/apply"
    assert autofill.is_protected({"type": "password"}) and autofill.is_protected({"label": "약관 동의"})
    assert not autofill.is_protected({"label": "보험 가입", "type": "radio"})
