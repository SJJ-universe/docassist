"""OCR guard for rule items: a definite rule verdict whose deciding value was read from a scan or photo becomes
판단 유보 «스캔에서 읽은 값으로 판정이 갈립니다. 원본과 대조해 판단하세요», with the value marked as OCR. Another
typed copy of the same evidence (same key and value in another document of the same type that identifies the same
record, an earlier revision D-8) clears the guard; the applicant's own form, the document the value is compared with, another
record and lossy keys never do (C-e). Fixtures
(samples/make_fixtures.py): a scanned insurance certificate, a phone photo of it, a legacy .hwp application that
types the same values, a merged PDF."""

from __future__ import annotations

import pytest

from docassist import extract, judge, rules, store
from docassist.models import Evidence, FieldValue, Verdict

SCAN = rules.SCAN_REASON
assert SCAN == "스캔에서 읽은 값으로 판정이 갈립니다. 원본과 대조해 판단하세요"


def _fv(key, value, doc_type, ocr=False, doc_id=None):
    return FieldValue(key=key, value=value, raw=value, doc_id=doc_id or f"d_{doc_type}", page=1, snippet=f"{key}: {value}",
                      confidence=0.54 if ocr else 0.9, doc_type=doc_type, filename=f"{doc_type}.pdf", ocr=ocr)


def _ctx(fields, docs=("plan", "application", "insurance", "staffing", "qualification")):
    documents = [{"id": f"d_{d}", "doc_type": d, "filename": f"{d}.pdf"} for d in docs]
    return judge.CaseContext(case={"id": "c_x"}, documents=documents, fields=fields, criteria=judge.load_criteria())


def _run(item_id, ctx):
    item = next(i for i in judge.load_criteria()["items"] if i["id"] == item_id)
    return rules.RULES[item["rule"]](ctx, item)


PERIOD = [_fv("period_start", "2026-10-14", "plan"), _fv("period_end", "2026-10-16", "plan")]


# ---- unit: both directions -------------------------------------------------------------------

def test_amount_read_from_a_scan_is_held(home):
    j = _run("C-03", _ctx([_fv("insurance_person_limit", "100000000", "insurance", ocr=True)]))
    assert (j.verdict, j.guard) == (Verdict.DEFER, "scan")
    assert j.reason == f"{SCAN} · 스캔 인식 대인 1인당 1억 원 · 기준 1억 원 이상"
    assert [e.ocr for e in j.evidence] == [True]
    # a finding the scan would make is held the same way (a misread 5천만 could be 1억 5천만)
    j = _run("C-03", _ctx([_fv("insurance_person_limit", "50000000", "insurance", ocr=True)]))
    assert j.verdict == Verdict.DEFER and "미달" in j.reason


def test_only_another_copy_of_the_certificate_clears_the_guard(home):
    """The applicant's typed claim is what the certificate is meant to verify: it never confirms the scan."""
    scanned = _fv("insurance_person_limit", "100000000", "insurance", ocr=True)
    claim = _fv("insurance_person_limit", "100000000", "application")
    assert _run("C-03", _ctx([scanned, claim])).guard == "scan"
    copy = _fv("insurance_person_limit", "100000000", "insurance", doc_id="d_ins_typed")  # a typed copy of it
    # an earlier revision (D-8): a copy counts only when it identifies the same record (here the same policy number)
    assert _run("C-03", _ctx([scanned, copy])).guard == "scan"
    same = [_fv("insurance_policy_no", "2026A0001", "insurance", ocr=True),
            _fv("insurance_policy_no", "2026A0001", "insurance", doc_id="d_ins_typed"),
            _fv("insurer", "가상화재", "insurance", ocr=True),  # an earlier revision (G-4): the number within its insurer
            _fv("insurer", "가상화재", "insurance", doc_id="d_ins_typed"),
            _fv("insured", "가상문화원", "insurance", ocr=True),  # an earlier revision (H-6): one resolved insured on each side
            _fv("insured", "가상문화원", "insurance", doc_id="d_ins_typed")]
    j = _run("C-03", _ctx([scanned, copy, *same]))
    assert (j.verdict, j.guard) == (Verdict.MET, None)
    assert ("insurance", False) in [(e.doc_type, e.ocr) for e in j.evidence]
    # a typed value that differs from the scan no longer decides by itself: both readings are shown, held
    other = _fv("insurance_person_limit", "150000000", "insurance", doc_id="d_ins_typed")
    j = _run("C-03", _ctx([_fv("insurance_person_limit", "100000000", "insurance", ocr=True), other, *same]))
    assert (j.verdict, j.guard) == (Verdict.DEFER, "scan") and "1억 5천만 원" in j.reason and "스캔 인식 1억 원" in j.reason
    assert _run("C-03", _ctx([scanned])).guard == "scan"


def test_insurance_period_needs_every_deciding_date(home):
    dates = [_fv("insurance_start", "2026-09-01", "insurance", ocr=True), _fv("insurance_end", "2026-10-13", "insurance", ocr=True)]
    j = _run("C-02", _ctx(dates + PERIOD))
    assert j.verdict == Verdict.DEFER and j.reason == f"{SCAN} · 스캔 인식 보장 기간 ~10. 13. · 행사일 10. 14.~16. 미포함"
    claimed = [_fv("insurance_start", "2026-09-01", "application"), _fv("insurance_end", "2026-10-13", "application")]
    assert _run("C-02", _ctx(dates + PERIOD + claimed)).guard == "scan"  # the application is no copy of it
    j = _run("C-02", _ctx([dates[0], dates[1], *PERIOD, _fv("insurance_end", "2026-10-13", "insurance", ocr=False,
                                                          doc_id="d_ins_copy")]))
    assert j.guard == "scan"  # the start date is still only scanned
    copies = [_fv("insurance_start", "2026-09-01", "insurance", doc_id="d_ins_copy"),
              _fv("insurance_end", "2026-10-13", "insurance", doc_id="d_ins_copy")]
    assert _run("C-02", _ctx(dates + PERIOD + copies)).guard == "scan"  # an earlier revision (D-8): which policy is unknown
    same = [_fv("insurance_policy_no", "2026A0001", "insurance", ocr=True),
            _fv("insurance_policy_no", "2026A0001", "insurance", doc_id="d_ins_copy"),
            _fv("insurer", "가상화재", "insurance", ocr=True),  # an earlier revision (G-4): the number within its insurer
            _fv("insurer", "가상화재", "insurance", doc_id="d_ins_copy"),
            _fv("insured", "가상문화원", "insurance", ocr=True),  # an earlier revision (H-6): one resolved insured on each side
            _fv("insured", "가상문화원", "insurance", doc_id="d_ins_copy")]
    j = _run("C-02", _ctx(dates + PERIOD + copies + same))
    assert (j.verdict, j.guard) == (Verdict.SUPPLEMENT, None)


def test_a_scanned_value_that_does_not_decide_is_not_held(home):
    """B-01 rests on the staffing table's qualifications; the scanned certificate's list only supports it."""
    q = _fv("staff_qualifications", "응급처치 교육 이수", "staffing")
    cert = _fv("staff_qualifications", "응급처치 교육 이수", "qualification", ocr=True)
    j = _run("B-01", _ctx([q, cert]))
    assert (j.verdict, j.guard) == (Verdict.MET, None) and "이수 확인 제출" in j.reason


def test_typed_values_are_judged_as_before(home):
    j = _run("C-03", _ctx([_fv("insurance_person_limit", "50000000", "insurance")]))
    assert (j.verdict, j.guard) == (Verdict.SUPPLEMENT, None)


def _case_with_plan_block(styled: bool) -> judge.CaseContext:
    """A plan whose only text block came from OCR (styled False, as the parser reports it) or was typed."""
    cid = store.create_case("2026-9999", "가상", "test")
    did = store.add_document(cid, filename="행사계획서.pdf", doc_type="plan", parse_ok=1, page_count=1)
    store.replace_blocks(did, [{"page": 1, "seq": 1, "kind": "paragraph", "text": "설치 위치 무대 전기 설비 배정", "table": None,
                                "bbox": None, "styled": styled}])
    return judge.CaseContext(case={"id": cid}, documents=store.list_documents(cid), fields=[], criteria=judge.load_criteria())


def test_not_found_in_a_scanned_document_is_held(home):
    j = _run("D-01", _case_with_plan_block(styled=False))  # «no setup plan» may only mean the scan was misread
    assert j.verdict == Verdict.DEFER and j.guard == "scan"
    assert j.reason == "행사계획서에 설치 관리 계획 없음 · 행사계획서 스캔·사진 부분 원문 확인"
    assert j.evidence and j.evidence[0].ocr


def test_not_found_in_a_typed_document_stays_a_finding(home):
    j = _run("D-01", _case_with_plan_block(styled=True))
    assert (j.verdict, j.guard) == (Verdict.SUPPLEMENT, None)


def test_section_value_counts_as_scanned_when_any_joined_line_is(home):
    doc = {"id": "d1", "doc_type": "plan", "filename": "plan.pdf"}
    blocks = [{"id": 1, "page": 1, "seq": 1, "kind": "heading", "text": "5. 설치 관리", "table": None},
              {"id": 2, "page": 1, "seq": 2, "kind": "paragraph", "text": "□ 무대 천막 6동", "table": None},
              {"id": 3, "page": 1, "seq": 3, "kind": "paragraph", "text": "□ 철거 22:30 순찰", "table": None}]
    typed = [v for v in extract.extract_document(doc, blocks) if v.key == "setup_plan"]
    scanned = [v for v in extract.extract_document(doc, blocks, {(1, 3)}) if v.key == "setup_plan"]
    assert typed[0].ocr is False and scanned[0].ocr is True and scanned[0].block_id == 2


def test_ocr_flag_survives_the_store(home):
    cid = store.create_case("2026-9999", "가상", "test")
    did = store.add_document(cid, filename="보험.pdf", doc_type="insurance", parse_ok=1)
    v = _fv("insurance_person_limit", "100000000", "insurance", ocr=True, doc_id=did)
    store.replace_fields(cid, [v.to_dict()])
    back = judge.field_from_row(store.list_fields(cid)[0])
    assert back.ocr is True and back.value == "100000000"


def test_case_judged_by_an_older_version_is_judged_again_before_confirm(home):
    """RA-7 / RB-2 (p13): a data folder written, with the certificate read by OCR. Its fields
    carry no OCR mark (the column defaults to 0) and its run predates the run records: the gate refuses until
    «다시 판정» re-reads the values, which holds the scanned amount."""
    from docassist import opinion, pipeline

    cid = store.create_case("2026-9995", "가상 옛 자료 사례", "probe-old-data")
    did = store.add_document(cid, filename="보험증명_스캔.pdf", doc_type="insurance", parse_ok=1, page_count=1,
                             file_type="pdf")
    store.replace_blocks(did, [{"page": 1, "seq": 1, "kind": "paragraph", "text": "대인 배상(1인당): 1억 원", "table": None,
                                "bbox": None, "styled": False}])
    extract.record_block_styles(did, [extract.Block(page=1, seq=1, kind="paragraph", text="", styled=False)])
    # what an earlier revision left: a typed-looking value, a 충족 without guard, a run without record columns
    store.replace_fields(cid, [{**_fv("insurance_person_limit", "100000000", "insurance", doc_id=did).to_dict(),
                                "ocr": False}])
    run = store.start_run(cid, "judge")  # no input revision, no version, no table fingerprint
    store.save_judgments(cid, run, [{"item_id": "C-03", "title": "보험 보장 금액 기준", "verdict": "met", "method": "rule",
                                     "reason": "대인 1인당 1억 원 · 기준 1억 원 이상", "evidence": []}])
    store.finish_run(run)
    store.init_db()  # opening the folder with an earlier revision: idempotent migration
    assert {"input_rev", "app_version", "criteria_fp"} <= {r["name"] for r in store.rows("PRAGMA table_info(runs)")}
    assert "snapshot_json" in {r["name"] for r in store.rows("PRAGMA table_info(opinions)")}
    op = opinion.draft(cid)
    assert [b["code"] for b in op["confirm_gate"]["blockers"]][0] == "outdated"
    with pytest.raises(opinion.OpinionError):
        opinion.confirm(cid, op["version"], export_files=False)
    pipeline.refresh_case(cid)  # «다시 판정»: values read again, judged again
    assert store.list_fields(cid)[0]["ocr"] == 1
    j = {x["item_id"]: x for x in store.latest_judgments(cid)}["C-03"]
    assert (j["verdict"], j["guard"]) == ("defer", "scan")


def test_evidence_wire_format_carries_the_mark():
    assert Evidence(doc_id="d", filename="f.pdf", page=1, snippet="s", ocr=True).to_dict()["ocr"] is True


# ---- end to end on the fictional fixtures -----------------------------------------------------

def _judgments(cid):
    return {j["item_id"]: j for j in store.latest_judgments(cid)}


def test_scanned_insurance_certificate_is_held(edge_cases):
    js = _judgments(edge_cases["2026-7101"])
    for item in ("C-02", "C-03"):
        j = js[item]
        assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]
        assert j["reason"].startswith(SCAN)
        ins = [e for e in j["evidence"] if e["doc_type"] == "insurance"]
        assert ins and all(e["ocr"] for e in ins)
    # what the machine read stays visible: C-02 would be 보완 필요 (ends 10. 13.)
    assert "보장 기간 ~10. 17." in js["C-02"]["reason"] and "미포함" in js["C-02"]["reason"]
    vals = [f for f in store.list_fields(edge_cases["2026-7101"]) if f["key"].startswith("insurance_")]
    assert vals and all(f["ocr"] == 1 for f in vals)


def test_legacy_hwp_application_does_not_vouch_for_the_scanned_certificate(edge_cases):
    """7102: the applicant's .hwp form types the same coverage the scanned certificate shows. The form is the
    claim the certificate verifies, so the scan stays held for the reviewer (C-e)."""
    cid = edge_cases["2026-7102"]
    hwp = next(d for d in store.list_documents(cid) if d["filename"] == "사용신청서.hwp")
    assert hwp["parse_ok"] and hwp["doc_type"] == "application" and hwp["file_type"] == "hwp"
    typed = [f for f in store.list_fields(cid) if f["doc_id"] == hwp["id"]]
    assert {"insurance_start", "insurance_end", "insurance_person_limit"} <= {f["key"] for f in typed}
    assert all(f["ocr"] == 0 for f in typed)
    js = _judgments(cid)
    for item in ("C-02", "C-03"):
        assert (js[item]["verdict"], js[item]["guard"]) == ("defer", "scan"), js[item]["reason"]
        assert all(e["ocr"] for e in js[item]["evidence"] if e["doc_type"] == "insurance")
    assert "보장 기간 ~10. 17." in js["C-02"]["reason"]  # what the machine read stays visible


def test_phone_photo_is_read_by_ocr_and_held(edge_cases):
    cid = edge_cases["2026-7103"]
    photo = next(d for d in store.list_documents(cid) if d["filename"].endswith(".jpg"))
    assert photo["parse_ok"] and photo["doc_type"] == "insurance"
    assert any(b["styled"] == 0 for b in store.list_blocks(photo["id"]))
    js = _judgments(cid)
    for item in ("C-02", "C-03"):
        assert js[item]["verdict"] == "defer", js[item]["reason"]
    assert js["C-03"]["guard"] == "scan"


def test_merged_pdf_holds_its_documents_and_the_opinion_asks_to_check_them(edge_cases):
    """7104: the plan and the certificate sit on pages 2 and 3 of one PDF. Their items are 판단 유보 (guard
    «merged») citing those pages, and the draft checks them instead of requesting them (C-i)."""
    from docassist import opinion
    from docassist.routes_core import _doc_view

    cid = edge_cases["2026-7104"]
    doc = store.list_documents(cid)[0]
    assert doc["filename"] == "제출서류_합본.pdf" and doc["doc_type"] == "application"
    parts = _doc_view(doc)["parts"]
    assert [(p["page"], p["doc_type"]) for p in parts] == [(1, "application"), (2, "plan"), (3, "insurance")]
    missing = {m["doc_type"]: m for m in store.get_case(cid)["meta"]["missing_docs"]}
    assert missing["plan"]["in_file"] == "제출서류_합본.pdf" and missing["plan"]["page"] == 2
    assert missing["insurance"]["page"] == 3 and "in_file" not in missing["schedule"]
    assert any(a["action"] == "doc.merged_file" for a in store.list_audit(cid))
    js = _judgments(cid)
    for item, page in (("A-02", 2), ("C-02", 3), ("C-03", 3)):
        assert (js[item]["verdict"], js[item]["guard"]) == ("defer", "merged"), js[item]["reason"]
        assert f"합본 파일 제출서류_합본.pdf {page}쪽에 있을 수 있음 · 원문 확인" in js[item]["reason"]
    assert (js["C-05"]["verdict"], js["C-05"]["guard"]) == ("defer", "missing")  # no schedule: not «해당 없음»
    items = opinion.build_items(cid)
    heads = [i["head"] for i in items]
    assert not any(h.startswith("[보완 요청") and ("행사계획서" in h or "보험" in h) for h in heads), heads
    assert "[확인 필요] 행사계획서" in heads and "[확인 필요] 배상책임보험 가입증명서" in heads
    plan_check = next(i for i in items if i["head"] == "[확인 필요] 행사계획서")
    assert plan_check["body"].endswith("(제출서류_합본 2쪽)")


def test_single_documents_are_not_flagged_as_merged(edge_cases):
    for no in ("2026-7101", "2026-7102", "2026-7103"):
        assert all(not d.get("parts_json") for d in store.list_documents(edge_cases[no])), no


def test_screen_marks_scanned_values_and_blocks(edge_cases):
    from fastapi.testclient import TestClient

    from docassist.app import create_app

    c = TestClient(create_app())
    c.headers["X-DA-Token"] = "test-token"
    data = c.get(f"/api/cases/{edge_cases['2026-7101']}").json()
    assert any(f["ocr"] for f in data["fields"])
    ins = next(d for d in data["documents"] if d["doc_type"] == "insurance")
    pages = c.get(f"/api/docs/{ins['id']}/pages").json()["pages"]
    assert any(b["ocr"] for p in pages for b in p["blocks"])
    assert c.get("/api/review/vocab").json()["ocr_mark"] == "스캔 인식"


@pytest.mark.parametrize("name", ["review.js", "core.js"])
def test_ocr_mark_is_drawn_on_screen(name):
    from docassist.config import APP_ROOT

    js = (APP_ROOT / "docassist" / "web" / "js" / name).read_text(encoding="utf-8")
    assert "ocrMark" in js or "OCR_MARK" in js
