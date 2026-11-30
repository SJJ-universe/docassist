"""D12 review fixes, code guards. Each test reproduces a finding of the adversarial reviews of 29e64d2
(probes p2, p2b, p3, p5, p6, p7, p9, p10, p12, p13c, p14, p15; reviewer A 4, 5, 6, 8) and checks a nearby case it must
not break.

  C-d  OCR provenance per value: raw text inside an OCR line, and a year taken from an OCR block
  C-e  a typed copy clears a scan hold only from another document of the same type; lossy keys never
  C-f  «not found» and preconditions are tri-state: missing, image-only or OCR documents hold the item
  C-g  scope reads ticked options only, ignores negations, per-item applies_to, OCR-only type is unknown,
       label synonyms, a validated criteria table, scope recorded after the overrides
  C-i  merged PDFs hold the items that need a document found inside them; titles masked; fewer false merges
  C-l  practice cases stay out of the reviewer comparison; strict booleans for the first-use card
"""

from __future__ import annotations

import json

import pytest

from docassist import classify, extract, judge, kordoc_bridge, llm, opinion, pii, pipeline, review_log, rules, store
from docassist.models import Block, FieldValue, ParsedDoc, Verdict

from .d12b_util import add_doc, by_item, codes, decide, fv, use_table
from .test_s2a_llm import offline_client


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


def _item(item_id: str) -> dict:
    return next(i for i in judge.load_criteria()["items"] if i["id"] == item_id)


def _ctx(fields: list[FieldValue], docs: dict[str, str]) -> judge.CaseContext:
    documents = [{"id": f"d_{dt}", "doc_type": dt, "filename": fn} for dt, fn in docs.items()]
    return judge.CaseContext(case={"id": "c_x"}, documents=documents, fields=fields, criteria=judge.load_criteria())


def _f(key, value, dt, ocr=False, doc_id=None):
    return FieldValue(key=key, value=value, raw=value, doc_id=doc_id or f"d_{dt}", page=1, snippet=f"{key}: {value}",
                      confidence=0.54 if ocr else 0.9, doc_type=dt, filename=f"{dt}.pdf", ocr=ocr)


def _rule(item_id, ctx):
    item = _item(item_id)
    return rules.RULES[item["rule"]](ctx, item)


# ---- C-d: OCR provenance at value level (RB-5, RA-5) -------------------------------------------------

TYPED = "가상손해보험(주)은 아래 계약에 따라 배상책임보험 가입 사실을 증명합니다. 보장 기간: 2026. 9. 1.~10. 31. 이 증명서는 가상 사례입니다."
OCR_LINE = "대인 배상(1인당): 5천만 원"


def _partial_ocr_block() -> Block:
    b = Block(page=1, seq=1, kind="paragraph", text=TYPED + "\n" + OCR_LINE)
    kordoc_bridge._mark_ocr([b], [{"pageNumber": 1, "lines": [{"text": OCR_LINE, "confidence": 0.71}]}])
    return b


def test_value_inside_an_ocr_line_is_ocr_even_when_the_block_is_mostly_typed(home):
    """p5: the OCR line is 13 % of the block, so the block stays «typed»; the amount it holds is still OCR."""
    b = _partial_ocr_block()
    assert b.styled is True and b.ocr_spans == [[len(TYPED) + 1, len(b.text)]]
    doc = {"id": "d_ins", "doc_type": "insurance", "filename": "보험가입증명서.pdf"}
    row = {"id": 7, "page": 1, "seq": 1, "kind": "paragraph", "text": b.text, "table": None, "ocr_spans": b.ocr_spans}
    vals = {v.key: v for v in extract.extract_document(doc, [row])}
    assert vals["insurance_person_limit"].ocr is True
    assert vals["insurance_start"].ocr is False and vals["insurance_end"].ocr is False  # the typed part stays typed
    j = _rule("C-03", _ctx([vals["insurance_person_limit"]], {"insurance": "보험가입증명서.pdf"}))
    assert (j.verdict, j.guard) == (Verdict.DEFER, "scan")


def test_ocr_spans_survive_the_store_and_kordoc_ocr_font_marks_a_block(home):
    cid = store.create_case("2026-9999", "가상", "test")
    did = store.add_document(cid, filename="보험.pdf", doc_type="insurance", parse_ok=1, page_count=1)
    b = _partial_ocr_block()
    store.replace_blocks(did, [{"page": 1, "seq": 1, "kind": "paragraph", "text": b.text, "table": None, "bbox": None,
                                "styled": b.styled, "ocr_spans": b.ocr_spans}])
    assert store.list_blocks(did)[0]["ocr_spans"] == b.ocr_spans
    pd = kordoc_bridge.parse_json({"success": True, "fileType": "pdf", "pageCount": 1, "blocks": [
        {"type": "paragraph", "pageNumber": 1, "text": "대인 배상(1인당): 1억원", "style": {"fontName": "ocr"}},
        {"type": "paragraph", "pageNumber": 1, "text": "발급 가상손해보험(주)", "style": {"fontName": "g_d0_f2"}}]})
    assert [x.styled for x in pd.blocks] == [False, True]
    assert pd.blocks[0].ocr_spans == [[0, len(pd.blocks[0].text)]] and not pd.blocks[1].ocr_spans


def _year_case(ocr_year: bool):
    doc = {"id": "d_ins", "doc_type": "insurance", "filename": "보험가입증명서.pdf"}
    blocks = [{"id": 1, "page": 1, "seq": 1, "kind": "paragraph", "text": "증명서 발급일 2026. 9. 30.", "table": None},
              {"id": 2, "page": 1, "seq": 2, "kind": "paragraph", "text": "보장 기간: 10. 1.~10. 31.", "table": None}]
    vals = [v for v in extract.extract_document(doc, blocks, {(1, 1)} if ocr_year else set())
            if v.key in ("insurance_start", "insurance_end")]
    period = [_f("period_start", "2026-10-14", "plan"), _f("period_end", "2026-10-16", "plan")]
    ctx = _ctx(vals + period, {"insurance": doc["filename"], "plan": "행사계획서.pdf"})
    return vals, _rule("C-02", ctx)


def test_year_taken_from_an_ocr_block_makes_the_date_ocr(home):
    """p10: last year's certificate; the scanned issue line read 2026 and lent its year to the typed period."""
    vals, j = _year_case(ocr_year=True)
    assert [v.ocr for v in vals] == [True, True]
    assert (j.verdict, j.guard) == (Verdict.DEFER, "scan")
    vals, j = _year_case(ocr_year=False)  # the same text typed throughout: decided by code
    assert [v.ocr for v in vals] == [False, False] and (j.verdict, j.guard) == (Verdict.MET, None)


# ---- C-e: which typed copy clears a scan hold (RB-4, RA-4) ------------------------------------------

PERIOD = [_f("period_start", "2026-10-14", "plan"), _f("period_end", "2026-10-16", "plan")]
SCAN = [_f("insurance_start", "2026-09-01", "insurance", ocr=True), _f("insurance_end", "2026-10-16", "insurance", ocr=True)]


def test_the_applicants_own_claim_does_not_confirm_the_certificate(home):
    """p6 (a): the scan of the certificate really ends 10. 13.; OCR read 10. 16., which the application claims."""
    claim = [_f("insurance_start", "2026-09-01", "application"), _f("insurance_end", "2026-10-16", "application")]
    j = _rule("C-02", _ctx(SCAN + PERIOD + claim, {"insurance": "i.pdf", "plan": "p.pdf", "application": "a.pdf"}))
    assert (j.verdict, j.guard) == (Verdict.DEFER, "scan")
    # another copy of the same certificate: (D-8) it must identify the same record (policy number,
    # within the same insurer, G-4)
    copy = [_f("insurance_start", "2026-09-01", "insurance", doc_id="d_ins2"),
            _f("insurance_end", "2026-10-16", "insurance", doc_id="d_ins2"),
            _f("insurance_policy_no", "2026A0001", "insurance", doc_id="d_ins2"),
            _f("insurer", "가상화재", "insurance", doc_id="d_ins2"),
            _f("insured", "가상문화원", "insurance", doc_id="d_ins2")]  # an earlier revision (H-6): resolved insured too
    policy = [_f("insurance_policy_no", "2026A0001", "insurance", ocr=True), _f("insurer", "가상화재", "insurance", ocr=True),
              _f("insured", "가상문화원", "insurance", ocr=True)]
    j = _rule("C-02", _ctx(SCAN + PERIOD + copy + policy, {"insurance": "i.pdf", "plan": "p.pdf"}))
    assert (j.verdict, j.guard) == (Verdict.MET, None)
    assert any(e.doc_id == "d_ins2" and not e.ocr for e in j.evidence)


def test_the_compared_document_does_not_confirm_a_scanned_value(home):
    """p6 (b): A-03 compares the plan with the schedule; the typed schedule cannot vouch for the plan's scan."""
    plan = [_f("period_start", "2026-10-14", "plan", ocr=True), _f("period_end", "2026-10-16", "plan", ocr=True)]
    sched = [_f("period_start", "2026-10-14", "schedule"), _f("period_end", "2026-10-16", "schedule"),
             _f("event_type", "야외형 · 일반단체", "plan")]
    j = _rule("A-03", _ctx(plan + sched, {"plan": "p.pdf", "schedule": "s.pdf"}))
    assert (j.verdict, j.guard) == (Verdict.DEFER, "scan")


@pytest.mark.parametrize("key, a, b", [("manager_name", "김민준", "김서연"), ("participants", "120", "120"),
                                       ("program_units", "3", "3")])
def test_lossy_keys_never_clear_a_scan_hold(home, key, a, b):
    """p6 (c): masked names collide (김●● = 김●●); counts compare only a number."""
    scanned = FieldValue(key=key, value=pii.mask_value(a) if key == "manager_name" else a, raw=a, doc_id="d_p1", page=1,
                         snippet="", confidence=0.54, doc_type="plan", filename="p1.pdf", ocr=True)
    typed = FieldValue(key=key, value=pii.mask_value(b) if key == "manager_name" else b, raw=b, doc_id="d_p2", page=1,
                       snippet="", confidence=0.9, doc_type="plan", filename="p2.pdf")
    ctx = _ctx([scanned, typed], {"plan": "p1.pdf"})
    assert scanned.value == typed.value and ctx.digital_copy(scanned) is None
    # nearby: a date is not lossy; another copy of the same certificate confirms it, the application does not
    dated = _f("insurance_end", "2026-10-16", "insurance", ocr=True)
    same_type = _f("insurance_end", "2026-10-16", "insurance", doc_id="d_ins2")
    claim = _f("insurance_end", "2026-10-16", "application")
    ids = [_f("insurance_policy_no", "2026A0001", "insurance", ocr=True),  # an earlier revision (D-8): the same record
           _f("insurance_policy_no", "2026A0001", "insurance", doc_id="d_ins2"),
           _f("insurer", "가상화재", "insurance", ocr=True),  # an earlier revision (G-4): of the same insurer
           _f("insurer", "가상화재", "insurance", doc_id="d_ins2"),
           _f("insured", "가상문화원", "insurance", ocr=True),  # an earlier revision (H-6): one resolved insured on each side
           _f("insured", "가상문화원", "insurance", doc_id="d_ins2")]
    assert _ctx([dated, claim], {"insurance": "i.pdf"}).digital_copy(dated) is None
    assert _ctx([dated, claim, same_type], {"insurance": "i.pdf"}).digital_copy(dated) is None  # no record identity
    assert _ctx([dated, claim, same_type, *ids], {"insurance": "i.pdf"}).digital_copy(dated) is same_type


# ---- C-f: tri-state «not found» and preconditions (RB-3, RA-6) ----------------------------------------

PLAN_TEXT = "행사계획서 가상 · 1일차 개회 · 2일차 체험 마당 · 3일차 폐회"


def _night_case(sched):
    use_table(keep={"C-05"})
    cid = store.create_case("2026-9994", "가상 야간 사례", "test")
    add_doc(cid, "행사계획서.hwpx", "plan", [PLAN_TEXT], file_type="hwpx")
    if sched is not None:
        lines, file_type, kind = sched
        add_doc(cid, "행사일정표_사진.jpg", "schedule", lines, file_type=file_type, kind=kind)
    ctx = judge.build_context(cid)
    return judge.evaluate_item(ctx, _item("C-05"))


@pytest.mark.parametrize("label, sched, guard", [
    ("schedule not submitted", None, "missing"),
    ("photo, OCR gave no text", ([(1, "", False)], "image", "image"), "scan"),
    ("photo, OCR misread 21:00", ([(1, "2l:OO~22:3O 불빛 공연", False)], "image", "paragraph"), "scan"),
])
def test_no_night_programme_is_not_decided_when_the_schedule_was_not_read(home, label, sched, guard):
    """p12, p2: «야간 프로그램 없음 · 해당 없음» was a final 충족 with no evidence."""
    j = _night_case(sched)
    assert (j.verdict, j.guard) == (Verdict.DEFER, guard), label
    assert j.reason.startswith("야간 프로그램 여부 원문 확인 · 행사일정표"), j.reason
    if guard == "scan":
        assert j.evidence and all(e.ocr for e in j.evidence)


def test_no_night_programme_in_typed_documents_is_still_decided(home):
    j = _night_case(([(1, "10:00~12:00 체험 마당", True)], "pdf", "paragraph"))
    assert (j.verdict, j.guard, j.reason) == (Verdict.MET, None, "야간 프로그램 없음 · 해당 없음")
    j = _night_case(([(1, "21:00~22:30 불빛 공연", True)], "pdf", "paragraph"))  # a night line: the model decides
    assert j.method == "model" and j.guard is None


def test_staffing_basis_that_could_not_be_read_holds_b02(home):
    """p2b: the staffing table is a phone photo whose OCR garbled «100명 기준»; B-02 was 충족 from the plan."""
    use_table(keep={"B-02"})

    def case(staff_typed):
        cid = store.create_case("2026-9994", "가상 배치 사례", "test")
        plan = add_doc(cid, "행사계획서.hwpx", "plan", ["참가 인원: 120명 / 운영요원 5명"], file_type="hwpx")
        add_doc(cid, "운영요원배치표.jpg", "staffing", [(1, "운영요원 배치표 참가 인원 1OO멍 기준", staff_typed)],
                file_type="image")
        store.replace_fields(cid, [fv("participants", "120", plan, "plan", "행사계획서.hwpx"),
                                   fv("staff_count", "5", plan, "plan", "행사계획서.hwpx")])
        judge.run_case(cid)
        return by_item(cid)["B-02"]

    j = case(staff_typed=False)
    assert (j["verdict"], j["guard"]) == ("defer", "scan") and "원문 확인" in j["reason"]
    assert any(e["doc_type"] == "staffing" and e["ocr"] for e in j["evidence"])
    j = case(staff_typed=True)  # a typed staffing table without a basis line: nothing hidden
    assert (j["verdict"], j["guard"]) == ("met", None)


@pytest.mark.parametrize("item_id, key, value", [("C-01", "venue", "가상문화원"), ("C-01", "venue", "가상시 강변광장")])
def test_single_source_agreement_is_held_when_the_other_document_is_a_scan(home, item_id, key, value):
    use_table(keep={item_id})

    def case(app):
        cid = store.create_case("2026-9993", "가상", "test")
        plan = add_doc(cid, "행사계획서.hwpx", "plan", [f"{key}: {value}"], file_type="hwpx")
        if app is not None:
            add_doc(cid, "사용신청서.pdf", "application", [(1, "사용신청서 가상문화언 강변광징", app)])
        store.replace_fields(cid, [fv(key, value, plan, "plan", "행사계획서.hwpx")])
        judge.run_case(cid)
        return by_item(cid)[item_id]

    assert case(app=False)["guard"] == "scan"           # the application is a scan that gave no value
    assert case(app=True)["verdict"] == "met"           # typed and silent: nothing hidden
    assert case(app=None)["verdict"] == "met"           # not submitted: the plan alone decides


def test_image_only_page_holds_a_not_found_finding(home):
    use_table(keep={"D-01"})

    def case(pages, file_type):
        cid = store.create_case("2026-9992", "가상", "test")
        plan = add_doc(cid, "행사계획서.pdf", "plan", ["1. 행사 개요 가상"], page_count=pages, file_type=file_type)
        store.replace_fields(cid, [fv("event_type", "야외형 · 일반단체", plan, "plan", "행사계획서.pdf")])
        judge.run_case(cid)
        return by_item(cid)["D-01"]

    j = case(2, "pdf")  # page 2 holds no text at all: the setup plan may be an image there
    assert (j["verdict"], j["guard"]) == ("defer", "scan") and "원문 확인" in j["reason"]
    assert (case(1, "pdf")["verdict"], case(2, "hwpx")["verdict"]) == ("supplement", "supplement")


# ---- C-g: scope (RB-6, RB-11, RA-8) ---------------------------------------------------------------

@pytest.mark.parametrize("stated, office, outdoor", [
    ("야외형 · 일반단체", True, True), ("일반단체야외형", True, True), ("야외형(일반단체)", True, True),
    ("■체험형 □야외형 □거리형", False, False), ("□체험형 ■야외형 □거리형 / ■일반단체 □개인", True, True),
    ("체험형(V) 야외형( ) 거리형( )", False, False), ("체험형( ) 야외형(V) · 일반단체(V)", True, True),
    ("☑실내형 ☐야외형", False, False), ("☐실내형 ☑야외형 ☑일반단체", True, True),
    ("야외형 아님(실내형)", False, False), ("야외형 제외", False, False), ("비 야외형", False, False),
    ("비야외형", False, False), ("야외형 · 개인참가", False, True), ("가족 야외형", False, True),
])
def test_type_matching_reads_ticked_options_and_negations(stated, office, outdoor):
    """p3: every option of a box list used to match; a non-office 야외형 got the 일반단체 items."""
    assert judge.type_matches(stated, ["일반단체 야외형"]) is office
    assert judge.type_matches(stated, ["야외형"]) is outdoor


def test_ticked_options_are_what_extraction_keeps(home):
    assert extract.ticked_types("■체험형 □야외형 □거리형") == "체험형"
    assert extract.ticked_types("□체험형 □야외형") == ""
    assert extract.ticked_types("야외형 · 일반단체") == "야외형 · 일반단체"
    doc = {"id": "d", "doc_type": "application", "filename": "사용신청서.pdf"}
    blocks = [{"id": 1, "page": 1, "seq": 1, "kind": "paragraph", "text": "행사 유형: ■체험형 □야외형 □거리형", "table": None},
              {"id": 2, "page": 1, "seq": 2, "kind": "paragraph", "text": "행사 형태: 야외형 · 일반단체", "table": None},
              {"id": 3, "page": 1, "seq": 3, "kind": "paragraph", "text": "운영 형태: 실내형", "table": None},
              {"id": 4, "page": 1, "seq": 4, "kind": "paragraph", "text": "행사유형: □체험형 □야외형", "table": None}]
    vals = [v.value for v in extract.extract_document(doc, blocks) if v.key == "event_type"]
    assert vals == ["체험형", "야외형 · 일반단체", "실내형"]


def test_items_have_their_own_event_types(home):
    crit = judge.load_criteria()
    own = {i["id"]: i.get("applies_to") for i in crit["items"] if i.get("type_specific")}
    assert own == {"A-03": ["일반단체 야외형"], "D-02": ["일반단체 야외형"], "B-03": ["야외형"], "D-01": ["야외형"]}
    ctx = _ctx([_f("event_type", "야외형 · 개인참가", "plan"), _f("setup_plan", "설치 위치: 무대", "plan"),
                _f("safety_staff_count", "2", "plan")], {"plan": "p.pdf"})
    sc = ctx.scope()
    assert sc["status"] == "mismatch" and sc["held"] == ["A-03", "D-02"]
    assert "A-03" in sc["message"] and "D-02" in sc["message"] and "일반단체 야외형" in sc["message"]
    for i in ("A-03", "D-02"):
        assert judge.evaluate_item(ctx, _item(i)).guard == "scope"
    for i in ("D-01", "B-03"):
        assert judge.evaluate_item(ctx, _item(i)).guard is None


def test_event_type_read_only_by_ocr_is_unknown(home):
    scanned = _f("event_type", "야외형 · 일반단체", "plan", ocr=True)
    sc = _ctx([scanned], {"plan": "p.pdf"}).scope()
    assert sc["status"] == "unknown" and "스캔" in sc["message"] and sc["held"] == ["A-03", "B-03", "D-01", "D-02"]
    typed = _f("event_type", "야외형 · 일반단체", "application")
    assert _ctx([scanned, typed], {"plan": "p.pdf", "application": "a.pdf"}).scope()["status"] == "match"


@pytest.mark.parametrize("edit, word", [
    (lambda d: d.update(applies_to="야외형"), "applies_to"),                       # p9: scalar, iterated per character
    (lambda d: d.update(applies_to=2026), "applies_to"),                         # p15: a YAML slip
    (lambda d: [i.pop("type_specific", None) for i in d["items"]], "type_specific"),   # p13c: a an earlier revision table
    (lambda d: d["items"][0].update(applies_to=["야외형"]), "type_specific"),     # an item type without the mark
])
def test_criteria_table_shape_is_checked_on_load(home, edit, word):
    use_table(edit=edit)
    with pytest.raises(judge.CriteriaError) as e:
        judge.load_criteria()
    msg = str(e.value)
    assert word in msg and msg.endswith("하세요.") and "Error" not in msg


def test_a_bad_table_fails_before_anything_is_saved(home):
    """p15: `applies_to: 2026` raised after the new run was saved and before the overrides were carried."""
    use_table(keep={"C-03"})
    cid = store.create_case("2026-9997", "가상", "test")
    ins = add_doc(cid, "보험증명.pdf", "insurance", [(1, "대인 배상", False)])
    store.replace_fields(cid, [fv("insurance_person_limit", "100000000", ins, "insurance", "보험증명.pdf", ocr=True)])
    judge.run_case(cid)
    decide(cid, "C-03", "met")
    run = store.latest_run_id(cid)
    use_table(keep={"C-03"}, edit=lambda d: d.update(applies_to=2026))
    with pytest.raises(judge.CriteriaError):
        judge.run_case(cid)
    assert store.latest_run_id(cid) == run and by_item(cid)["C-03"]["override"]["verdict"] == "met"


def test_scope_is_recorded_after_the_overrides_are_carried(home, monkeypatch):
    use_table(keep={"C-03"})
    cid = store.create_case("2026-9997", "가상", "test")
    ins = add_doc(cid, "보험증명.pdf", "insurance", [(1, "대인 배상", False)])
    store.replace_fields(cid, [fv("insurance_person_limit", "100000000", ins, "insurance", "보험증명.pdf", ocr=True)])
    judge.run_case(cid)
    decide(cid, "C-03", "met")
    real = store.merge_case_meta

    def broken(case_id, **meta):
        if "scope" in meta:
            raise RuntimeError("simulated")
        return real(case_id, **meta)

    monkeypatch.setattr(store, "merge_case_meta", broken)
    with pytest.raises(RuntimeError):
        judge.run_case(cid)
    assert by_item(cid)["C-03"]["override"]["verdict"] == "met"  # carried before the failing step


# ---- C-i: merged PDFs (RB-9, RB-12) ------------------------------------------------------------------

def _merged_case():
    use_table(keep={"A-02", "C-02", "C-03", "D-01"})
    cid = store.create_case("2026-9996", "가상 합본 사례", "test")
    parts = [{"page": 1, "doc_type": "application", "label": "시설 사용 신청서", "title": "사용신청서"},
             {"page": 2, "doc_type": "plan", "label": "행사계획서", "title": "행사계획서"},
             {"page": 3, "doc_type": "insurance", "label": "배상책임보험 가입증명서", "title": "배상책임보험 가입증명서"}]
    did = store.add_document(cid, filename="제출서류_합본.pdf", doc_type="application", parse_ok=1, page_count=3,
                             file_type="pdf", parts_json=json.dumps(parts, ensure_ascii=False))
    pages = {1: ["사용신청서", "행사 유형: 야외형 · 일반단체", "참가 인원: 90명"],
             2: ["행사계획서", "행사 기간: 2026. 11. 10.~11. 12.(3일간)", "설치 위치: 가상무대, 천막 6동"],
             3: ["배상책임보험 가입증명서", "보장 기간: 2026. 11. 1.~11. 30.", "대인 배상(1인당): 1억 원"]}
    store.replace_blocks(did, [{"page": p, "seq": i + 1, "kind": "heading" if i == 0 else "paragraph", "text": t,
                                "table": None, "bbox": None, "styled": True}
                               for p, lines in pages.items() for i, t in enumerate(lines)])
    pipeline.refresh_case(cid)
    return cid


def test_items_needing_a_document_inside_a_merged_file_are_held(home):
    """p14: the tool located the plan and the certificate inside the merged file and still requested them."""
    cid = _merged_case()
    js = by_item(cid)
    for item, page in (("A-02", 2), ("C-02", 3), ("C-03", 3), ("D-01", 2)):
        j = js[item]
        assert (j["verdict"], j["guard"]) == ("defer", "merged"), (item, j["reason"])
        assert f"합본 파일 제출서류_합본.pdf {page}쪽에 있을 수 있음 · 원문 확인" in j["reason"]
        assert [(e["filename"], e["page"]) for e in j["evidence"]][:1] == [("제출서류_합본.pdf", page)]
    op = opinion.draft(cid)
    requests = [i["head"] for i in op["items"] if i["kind"] == "request"]
    assert requests == ["[보완 요청 1] 행사일정표", "[보완 요청 2] 운영요원 배치표", "[보완 요청 3] 교육 이수 확인서"]
    checks = {i["head"]: i for i in op["items"] if i["kind"] == "check"}
    assert {"[확인 필요] 행사계획서", "[확인 필요] 배상책임보험 가입증명서"} <= set(checks)
    assert [c["text"] for c in checks["[확인 필요] 행사계획서"]["citations"]] == ["제출서류_합본 2쪽"]
    assert codes(op) == ["undecided"]


def test_document_missing_outright_is_still_requested(home):
    use_table(keep={"C-02", "C-03"})
    cid = store.create_case("2026-9995", "가상", "test")
    add_doc(cid, "행사계획서.pdf", "plan", ["행사계획서", "행사 기간: 2026. 11. 10.~11. 12."])
    pipeline.refresh_case(cid)
    js = by_item(cid)
    assert (js["C-03"]["verdict"], js["C-03"]["guard"]) == ("supplement", None)
    assert js["C-03"]["reason"] == "배상책임보험 가입증명서 없음 · 제출 필요"


def test_merged_titles_are_masked_and_sections_of_one_plan_are_not_documents():
    """p7: titles came from the unmasked parse; a plan whose page 2 opens with «세부 일정표» was «merged»."""
    pd = ParsedDoc(ok=True, file_type="pdf", page_count=2, blocks=[
        Block(page=1, seq=1, kind="heading", text="사용신청서"),
        Block(page=2, seq=1, kind="heading", text="현장책임자 김민준 010-1234-5678 보험 가입증명서")])
    title = classify.document_parts(pd)[-1]["title"]
    assert "김민준" not in title and "1234" not in title and title == pii.mask("현장책임자 김민준 010-1234-5678 보험 가입증명서")[0]
    plan = ParsedDoc(ok=True, file_type="pdf", page_count=3, blocks=[
        Block(page=1, seq=1, kind="heading", text="가상 한마음 가을 축제 행사계획서"),
        Block(page=2, seq=1, kind="heading", text="세부 일정표"),
        Block(page=3, seq=1, kind="paragraph", text="안전관리 계획서")])
    assert classify.document_parts(plan) == []
    merged = ParsedDoc(ok=True, file_type="pdf", page_count=2, blocks=[
        Block(page=1, seq=1, kind="heading", text="행사계획서"), Block(page=2, seq=1, kind="heading", text="행사일정표")])
    assert [p["doc_type"] for p in classify.document_parts(merged)] == ["plan", "schedule"]


# ---- C-l: practice cases, strict booleans (RB-13, RB-16) ---------------------------------------------

def test_practice_cases_stay_out_of_the_reviewer_comparison(home):
    from docassist import evaluate, routes_app

    real = store.create_case("2026-1001", "실제 연습 아님", "제출서류.zip")
    practice = store.create_case("2026-0731", "가상 사례", routes_app.SAMPLE_SOURCE_PREFIX + "제출서류_2026-0731.zip")
    for cid in (real, practice):
        run = judge.begin_run(cid)
        store.save_judgments(cid, run, [{"item_id": "C-03", "title": "t", "verdict": "met", "method": "rule",
                                         "reason": "r", "evidence": []}])
        store.finish_run(run)
    out = review_log.export()
    assert [c["case_id"] for c in out["cases"]] == [real]
    old = {"reviewer": "A", "cases": [{"case_no": "2026-0731", "practice": True, "override_count": 3,
                                       "active_seconds": 600, "items": [{"item_id": "C-03", "final_verdict": "met"}]}]}
    r = evaluate.analyse_reviewers([old])
    assert r["overrides"] == 0 and r["time"]["tool_cases"] == 0


def test_first_use_flag_takes_booleans_only(client):
    assert client.post("/api/app/first-use", json={"seen": "false"}).status_code == 400
    assert client.post("/api/app/first-use", json={"seen": 1}).status_code == 400
    assert client.get("/api/app/first-use").json()["show"] is True
    assert client.post("/api/app/first-use", json={"seen": True}).json() == {"show": False}
    assert client.post("/api/app/first-use", json={"seen": False}).json() == {"show": True}
    r = client.post("/api/app/first-use", json={"seen": "false"})
    assert "Error" not in r.text and "새로 고친" in r.json()["detail"]
