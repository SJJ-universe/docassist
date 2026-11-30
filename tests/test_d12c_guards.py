"""D12 review fixes, round 3, code guards. Each test reproduces a finding of the adversarial reviews of
the code (reviewer A 1, 7, 10, 12; reviewer B F1, F4, F6, F7, F10; probes q1, q2, q4b, q5, q7, q10) and checks a
nearby case it must not break. Fictional data only.

  D-3  provenance reaches every consumer (rule evidence, model passages, model inputs); OCR origin comes from
       positions (kordoc OCR line boxes, lines split across paragraphs), not from page-wide string equality;
       a blank page is not unread image content
  D-6  event type: complete selected labels, the mark side decided by position, qualifiers kept; several
       selected types, unclear marks or a typed/scanned contradiction -> unknown; type_specific needs applies_to
  D-8  a typed copy clears a scan hold only when it identifies the same record; a typed value that disagrees
       with a scanned one holds the item and shows both readings
"""

from __future__ import annotations

import json
import math

import pytest

from docassist import extract, judge, kordoc_bridge, llm, model_judge, pipeline, rules, store
from docassist.models import Evidence, FieldValue, Verdict

from .d12b_util import add_doc, by_item, fv, use_table
from .test_s2a_llm import FakeLLM, offline_client


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


def _item(item_id: str) -> dict:
    return next(i for i in judge.load_criteria()["items"] if i["id"] == item_id)


def _ctx(fields: list[FieldValue], docs: dict[str, str]) -> judge.CaseContext:
    documents = [{"id": f"d_{dt}", "doc_type": dt, "filename": fn} for dt, fn in docs.items()]
    return judge.CaseContext(case={"id": "c_x"}, documents=documents, fields=fields, criteria=judge.load_criteria())


def _f(key, value, dt, ocr=False, doc_id=None, raw=None):
    return FieldValue(key=key, value=value, raw=raw or value, doc_id=doc_id or f"d_{dt}", page=1,
                      snippet=f"{key}: {raw or value}", confidence=0.54 if ocr else 0.9, doc_type=dt,
                      filename=f"{doc_id or dt}.pdf", ocr=ocr)


def _rule(item_id, ctx):
    item = _item(item_id)
    return rules.RULES[item["rule"]](ctx, item)


def _parsed_doc(cid: str, filename: str, doc_type: str, data: dict) -> str:
    """A document read through the real path: kordoc JSON -> parse_json/_mark_ocr -> _store_parse (masking,
    spans, blank pages). The JSON is written here (fictional), so no document engine is needed."""
    did = store.add_document(cid, filename=filename, doc_type=doc_type, parse_ok=1, file_type="pdf")
    pd = kordoc_bridge.parse_json({"success": True, "fileType": "pdf", **data})
    pipeline._store_parse(did, pd)  # noqa: SLF001
    store.update_document(did, page_count=pd.page_count, parse_rev=pipeline.PARSE_REV)
    return did


def _extract_and_judge(cid: str) -> dict[str, dict]:
    store.replace_fields(cid, [v.to_dict() for v in extract.extract_case(cid)])
    judge.run_case(cid)
    return by_item(cid)


# ---- D-6: event type read as complete selected labels (reviewer B F1, F6, F7; RA-7) -----------------------

@pytest.mark.parametrize("text, selected", [
    ("■체험형 □야외형 □거리형", "체험형"),             # symbol before
    ("체험형(V) 야외형( ) 거리형( )", "체험형"),        # paren after
    ("[V]야외형 [ ]체험형", "야외형"),                 # bracket before, tick first (the docstring's own example)
    ("[ ]체험형 [V]야외형", "야외형"),                 # bracket before, tick second
    ("[ ] 체험형  [V] 야외형  [ ] 거리형", "야외형"),   # the standard Korean form layout (q1)
    ("[ ] 체험형  [ ] 야외형  [V] 거리형", "거리형"),
    ("[ ] 야외형  [V] 체험형", "체험형"),
    ("( ) 체험형 (V) 야외형", "야외형"),               # paren before
    ("체험형 ■ 야외형 □", "체험형"),                   # symbol after
    ("[√] 야외형 [ ] 체험형", "야외형"),
    ("■일반단체 야외형 □체험형", "일반단체 야외형"),     # a complete label (RA-7)
    ("■야외형 아님 □체험형", "야외형 아님"),             # the qualifier stays with its label (RA-7)
    ("야외형(V) 체험형( ) 3일간 운영", "야외형"),          # text after the list is not an option
    ("□체험형 ■야외형 □거리형 / ■일반단체 □개인", "야외형 · 일반단체"),
])
def test_box_list_mark_side_is_decided_by_position(text, selected):
    """q1: with the mark BEFORE each option the mark was read as the AFTER mark of the previous option."""
    assert extract.ticked_types(text) == selected


@pytest.mark.parametrize("text", ["■체험형 ■야외형", "☑실내형 ☑야외형 □거리형"])
def test_several_ticked_event_types_are_not_a_type(text):
    got = extract.ticked_types(text)
    assert got.startswith(extract.TYPE_SEVERAL)
    assert judge.type_matches(got, ["야외형"]) is False and judge.type_matches(got, ["체험형"]) is False


@pytest.mark.parametrize("text", ["■체험형 □야외형 □", "체험형 ■ 야외형"])
def test_marks_on_both_sides_or_between_options_are_unclear(text):
    got = extract.ticked_types(text)
    assert got.startswith(extract.TYPE_UNCLEAR)
    assert judge.type_matches(got, ["야외형"]) is False


def _typed_application_case(type_line: str) -> dict[str, dict]:
    """q2: a typed application on a box-list form -> extraction -> scope -> verdicts (rules-only table)."""
    use_table(rules_only=True)
    cid = store.create_case("2026-9971", "가상 행사", "test")
    add_doc(cid, "사용신청서.hwpx", "application", [type_line, "참가 대상: 시민 누구나"], file_type="hwpx")
    add_doc(cid, "행사계획서.hwpx", "plan", ["행사 기간: 2026. 10. 14.~10. 16.", "참가 인원: 60명"], file_type="hwpx")
    return _extract_and_judge(cid)


@pytest.mark.parametrize("type_line", ["행사 유형: [ ] 체험형  [ ] 야외형  [V] 거리형",
                                       "행사 유형: [ ] 야외형  [V] 체험형"])
def test_moving_or_basic_event_on_a_bracket_form_gets_no_outdoor_verdict(home, type_line):
    """q2: an 거리형/체험형 event got definite 야외형 verdicts (D-01, B-03 보완 필요) with the gate open."""
    js = _typed_application_case(type_line)
    for item in ("D-01", "B-03", "D-02", "A-03"):
        assert (js[item]["verdict"], js[item]["guard"]) == ("defer", "scope"), item


def test_outdoor_event_on_a_bracket_form_is_judged(home):
    js = _typed_application_case("행사 유형: [ ] 체험형  [V] 야외형  [ ] 거리형")
    for item in ("D-01", "B-03"):  # 야외형 items are judged (not held by scope)
        assert js[item]["guard"] != "scope", item
    assert js["D-02"]["guard"] == "scope"  # 일반단체 is not stated: the office items stay held


def test_several_ticked_types_hold_the_type_items(home):
    js = _typed_application_case("행사 유형: ■체험형 ■야외형")
    assert all(js[i]["guard"] == "scope" for i in ("D-01", "B-03", "D-02", "A-03"))
    assert "여러 유형" in js["D-01"]["reason"] or "불명확" in js["D-01"]["reason"]


def _scope_case(app_value: str, app_ocr: bool) -> dict:
    use_table(rules_only=True)
    cid = store.create_case("2026-9931", "가상 유형", "test")
    plan = add_doc(cid, "행사계획서.hwpx", "plan", ["행사 유형: 야외형 · 일반단체"], file_type="hwpx")
    app = add_doc(cid, "사용신청서_스캔.pdf", "application", [(1, f"행사 유형: {app_value}", not app_ocr)])
    store.replace_fields(cid, [fv("event_type", "야외형 · 일반단체", plan, "plan", "행사계획서.hwpx"),
                               fv("event_type", app_value, app, "application", "사용신청서_스캔.pdf", ocr=app_ocr)])
    judge.run_case(cid)
    return store.get_case(cid)["meta"]["scope"] | {"js": by_item(cid)}


def test_scanned_type_that_contradicts_the_typed_one_holds_the_type_items(home):
    """q7 (a), reviewer B F6: the scanned application says 체험형, the typed plan 야외형 · 일반단체; the scanned type
    was dropped silently and D-01 judged."""
    sc = _scope_case("체험형", app_ocr=True)
    assert sc["status"] == "unknown" and "체험형" in sc["message"] and "스캔" in sc["message"]
    assert all(sc["js"][i]["guard"] == "scope" for i in ("D-01", "B-03", "D-02", "A-03"))
    assert "체험형" in sc["js"]["D-01"]["reason"]


@pytest.mark.parametrize("app_value", ["야외형", "일반단체 야외형"])
def test_scanned_type_that_agrees_is_not_a_contradiction(home, app_value):
    sc = _scope_case(app_value, app_ocr=True)
    assert sc["status"] == "match" and not sc["message"]


def test_type_specific_item_without_any_applies_to_stops_judging(home):
    """q7 (b), reviewer B F7: the guard was silently off for every event type."""
    def strip(d):
        d.pop("applies_to", None)
        for it in d["items"]:
            it.pop("applies_to", None)

    use_table(edit=strip)
    with pytest.raises(judge.CriteriaError) as e:
        judge.load_criteria()
    msg = str(e.value)
    assert "applies_to" in msg and "type_specific" in msg and msg.endswith("하세요.") and "Error" not in msg
    # nearby: items naming their own types need no table-level list
    use_table(edit=lambda d: d.pop("applies_to", None))
    assert judge.load_criteria()["items"]


# ---- D-3: provenance reaches every consumer (RA-1, RA-12, reviewer B F4) ----------------------------------

TYPED_HEAD = "가상손해보험(주)은 아래 계약 내용에 따라 배상책임보험 가입 사실을 증명합니다. 계약자 가상문화원."


def _insurance_parsed(blocks: list[dict], ocr_lines: list[dict] | None, quality: list[dict] | None = None):
    use_table(keep={"C-03"})
    cid = store.create_case("2026-9961", "가상 보험", "test")
    data = {"pageCount": 1, "blocks": [{"type": "paragraph", "pageNumber": 1, **b} for b in blocks]}
    if ocr_lines is not None:
        data["ocrLines"] = ocr_lines
    if quality is not None:
        data["pageQuality"] = quality
    _parsed_doc(cid, "보험가입증명.pdf", "insurance", data)
    return cid


def _lines(*texts, page=1):
    return [{"pageNumber": page, "lines": [{"text": t, "confidence": 0.7} for t in texts]}]


@pytest.mark.parametrize("blocks", [
    [TYPED_HEAD + "\n대인 배상(1인당): 5천만 원", "대물 배상: 1천만 원"],   # one OCR line split over two paragraphs
    [TYPED_HEAD + "\n대인 배상(1인당): 5천만 원 대물 배상: 1천만 원"],      # control: the same line in one paragraph
])
def test_ocr_line_split_over_two_paragraphs_still_marks_its_values(home, blocks):
    """q4b, reviewer B F4: a line kordoc split over two blocks was matched by neither, so its amount read as typed."""
    cid = _insurance_parsed([{"text": t} for t in blocks], _lines("대인 배상(1인당): 5천만 원 대물 배상: 1천만 원"))
    vals = [v for v in extract.extract_case(cid) if v.key == "insurance_person_limit"]
    assert [(v.value, v.ocr) for v in vals] == [("50000000", True)]
    js = _extract_and_judge(cid)
    assert (js["C-03"]["verdict"], js["C-03"]["guard"]) == ("defer", "scan")


def _box(x_pt, y_pt, w_pt, h_pt, page_h=842.0, scale=3.0):
    """An OCR line box in raster px (top-left origin) for a rectangle given in PDF points (bottom-left origin)."""
    return {"x": x_pt * scale, "y": (page_h - (y_pt + h_pt)) * scale, "w": w_pt * scale, "h": h_pt * scale}


def test_typed_value_is_not_ocr_because_unrelated_ocr_text_on_the_page_repeats_it(home):
    """RA-12: a typed «1억 원» became OCR-derived because an OCR'd advertisement on the same page held it."""
    typed = {"text": "대인 배상(1인당): 1억 원", "bbox": {"page": 1, "x": 72, "y": 700, "width": 150, "height": 12},
             "style": {"fontName": "g_d0_f2"}}
    advert = {"text": "1억 원 보장 상품 안내", "bbox": {"page": 1, "x": 72, "y": 500, "width": 200, "height": 12}}
    lines = [{"pageNumber": 1, "width": 1785, "height": 2526, "scale": 3, "deskewAngle": 0, "regionsOnly": True,
              "lines": [{"text": "1억 원 보장 상품 안내", "box": _box(72, 500, 200, 12), "confidence": 0.9}]}]
    cid = _insurance_parsed([typed, advert], lines)
    blocks = store.list_blocks(store.list_documents(cid)[0]["id"])
    assert [b["styled"] for b in blocks] == [1, 0] and not blocks[0]["ocr_spans"]
    js = _extract_and_judge(cid)
    assert (js["C-03"]["verdict"], js["C-03"]["guard"]) == ("met", None)


def test_short_ocr_line_marks_only_the_block_under_its_box(home):
    """Position decides which block holds an OCR line that also occurs in typed text elsewhere on the page."""
    typed = {"text": "대인 배상(1인당): 1억 원", "bbox": {"page": 1, "x": 72, "y": 700, "width": 150, "height": 12},
             "style": {"fontName": "g_d0_f2"}}
    stamp = {"text": "1억 원", "bbox": {"page": 1, "x": 400, "y": 300, "width": 40, "height": 12}}
    lines = [{"pageNumber": 1, "width": 1785, "height": 2526, "scale": 3, "deskewAngle": 0,
              "lines": [{"text": "1억 원", "box": _box(400, 300, 40, 12), "confidence": 0.9}]}]
    cid = _insurance_parsed([typed, stamp], lines)
    blocks = store.list_blocks(store.list_documents(cid)[0]["id"])
    assert not blocks[0]["ocr_spans"] and blocks[1]["styled"] == 0


def _office_case(consult_ocr: bool) -> dict:
    """RA-1: a mostly typed plan paragraph holding an OCR-only «구청 협의 완료»."""
    use_table(keep={"D-02"})
    cid = store.create_case("2026-9962", "가상 구청 협의", "test")
    did = store.add_document(cid, filename="행사계획서.pdf", doc_type="plan", parse_ok=1, page_count=1,
                             file_type="pdf", parse_rev=pipeline.PARSE_REV)
    head = "행사 유형: 야외형 · 일반단체 / 현장 책임자: 김●● / 운영 일정과 프로그램은 계획대로 진행합니다. "
    tail = "구청 협의: 완료"  # an earlier revision (I-1): a recognised answer, so the typed control is met
    text = head + tail
    store.replace_blocks(did, [{"page": 1, "seq": 1, "kind": "paragraph", "text": text, "table": None, "bbox": None,
                                "styled": True, "ocr_spans": [[len(head), len(text)]] if consult_ocr else None}])
    store.replace_fields(cid, [fv("event_type", "야외형 · 일반단체", did, "plan", "행사계획서.pdf"),
                               fv("manager_name", "김●●", did, "plan", "행사계획서.pdf")])
    judge.run_case(cid)
    return by_item(cid)["D-02"]


def test_rule_evidence_read_by_ocr_inside_a_typed_block_holds_the_item(home):
    j = _office_case(consult_ocr=True)
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]
    assert any(e["ocr"] for e in j["evidence"])
    j = _office_case(consult_ocr=False)  # nearby: typed throughout -> decided by code
    assert (j["verdict"], j["guard"]) == ("met", None)


SAFETY_ITEM = {"id": "C-04", "area": "장소·안전", "basis": "제8조(안전관리)", "title": "안전관리 계획의 구체성", "method": "model",
               "question": "안전관리 계획이 구체적으로 수립되어 있는가?", "evidence": ["안전관리 계획"],
               "docs": ["plan", "safety"]}


def _model_on_partial_ocr(ocr: bool):
    cid = store.create_case("2026-9963", "가상 안전 계획", "test")
    did = store.add_document(cid, filename="행사계획서.pdf", doc_type="plan", parse_ok=1, page_count=1,
                             file_type="pdf", parse_rev=pipeline.PARSE_REV)
    line = "안전관리 계획: 응급 조치 담당 2명 상주 · 비상 연락망 운영"
    store.replace_blocks(did, [{"page": 1, "seq": 1, "kind": "paragraph", "text": line, "table": None, "bbox": None,
                                "styled": True, "ocr_spans": [[10, len(line)]] if ocr else None}])
    b = store.list_blocks(did)[0]
    ev = Evidence(doc_id=did, filename="행사계획서.pdf", page=1, snippet=line, block_id=b["id"], doc_type="plan")
    ctx = judge.CaseContext(case={"id": cid}, documents=store.list_documents(cid), fields=[],
                            criteria={"default_threshold": 0.8}, search_fn=lambda q, k: [ev])
    fake = FakeLLM({"A": math.log(0.95), "D": math.log(0.05)})
    with llm.use_client(fake.client()):
        return model_judge.evaluate(ctx, SAFETY_ITEM), b


def test_model_passage_marks_ocr_text_inside_a_typed_block(home):
    """RA-1: the passage builder only looked at block styles, so a partial OCR line was accepted as met."""
    j, b = _model_on_partial_ocr(ocr=True)
    assert model_judge.OCR_TAG in model_judge._block_line(b)  # noqa: SLF001
    assert j.verdict is Verdict.DEFER and j.reason.startswith("근거에 스캔본 글자 인식 포함")
    j, b = _model_on_partial_ocr(ocr=False)
    assert j.verdict is Verdict.MET and model_judge.OCR_TAG not in model_judge._block_line(b)  # noqa: SLF001


def test_model_inputs_leave_out_values_read_by_ocr(home):
    """RA-1: `_field_from_scan` ignored FieldValue.ocr (value-level provenance)."""
    cid = store.create_case("2026-9964", "가상", "test")
    did = add_doc(cid, "행사계획서.pdf", "plan", ["참가 대상: 시민 누구나", "참가 인원: 60명"])
    scanned = _f("target", "시민 누구나", "plan", ocr=True, doc_id=did)
    typed = _f("participants", "60", "plan", doc_id=did)
    ctx = judge.CaseContext(case={"id": cid}, documents=store.list_documents(cid), fields=[scanned, typed],
                            criteria={})
    lines = model_judge._field_lines(ctx, {"docs": ["plan"]})  # noqa: SLF001
    assert len(lines) == 1 and "60" in lines[0]


def test_search_evidence_carries_ocr_spans_of_its_block(home):
    from docassist import index

    cid = store.create_case("2026-9965", "가상", "test")
    did = store.add_document(cid, filename="행사계획서.pdf", doc_type="plan", parse_ok=1, page_count=1, file_type="pdf")
    text = "안전관리 계획 가상 문단 비상 연락망 운영"
    store.replace_blocks(did, [{"page": 1, "seq": 1, "kind": "paragraph", "text": text, "table": None, "bbox": None,
                                "styled": True, "ocr_spans": [[8, len(text)]]}])
    index.index_case(cid)
    hits = index.search(cid, "비상 연락망", 3)
    assert hits and hits[0].ocr is True


def _night_plan_case(pages: int, blank: list[int], photo_page: int | None):
    """q5, RA-12: a typed daytime schedule and a typed PDF plan whose later pages are blank or a photo."""
    use_table(keep={"C-05"})
    cid = store.create_case("2026-9951", "가상 야외형", "test")
    blocks = [{"type": "paragraph", "pageNumber": 1, "text": "행사계획서 · 1일차 개회 · 2일차 체험 마당 · 3일차 폐회",
               "style": {"fontName": "g_d0_f2"}}]
    quality = [{"page": 1, "textChars": 30, "needsOcr": False}]
    for p in range(2, pages + 1):
        q = {"page": p, "textChars": 0, "needsOcr": True, "ocrReason": "low_text"}
        if p == photo_page:
            blocks.append({"type": "image", "pageNumber": p, "text": f"image_00{p}.png"})
            q["ocrApplied"] = True
        quality.append(q)
    _parsed_doc(cid, "행사계획서.pdf", "plan", {"pageCount": pages, "blocks": blocks, "pageQuality": quality,
                                              "ocrLines": [{"pageNumber": photo_page, "lines": []}] if photo_page else []})
    sched = store.add_document(cid, filename="행사일정표.pdf", doc_type="schedule", parse_ok=1, page_count=1,
                               file_type="pdf", parse_rev=pipeline.PARSE_REV)
    store.replace_blocks(sched, [{"page": 1, "seq": 1, "kind": "paragraph", "text": "10:00~12:00 체험 마당",
                                  "table": None, "bbox": None, "styled": True}])
    doc = next(d for d in store.list_documents(cid) if d["doc_type"] == "plan")
    assert json.loads(doc["blank_pages"] or "[]") == blank
    ctx = judge.build_context(cid)
    return judge.evaluate_item(ctx, _item("C-05"))


def test_blank_page_is_not_unread_image_content(home):
    j = _night_plan_case(pages=2, blank=[2], photo_page=None)
    assert (j.verdict, j.guard, j.reason) == (Verdict.MET, None, "야간 프로그램 없음 · 해당 없음")
    j = _night_plan_case(pages=3, blank=[2], photo_page=3)  # nearby: a photo page is still unread content
    assert (j.verdict, j.guard) == (Verdict.DEFER, "scan") and "3쪽" in j.reason


# ---- D-8: same-type copies need the same record (RA-10, reviewer B F10) -------------------------------------

def _cert(doc_id, amount, ocr, policy=None, insurer=None, insured=None, period=None):
    out = [_f("insurance_person_limit", str(amount), "insurance", ocr=ocr, doc_id=doc_id)]
    if policy:
        out.append(_f("insurance_policy_no", policy, "insurance", ocr=ocr, doc_id=doc_id))
    if insurer:
        out.append(_f("insurer", insurer, "insurance", ocr=ocr, doc_id=doc_id))
    if insured:
        out.append(_f("insured", insured, "insurance", ocr=ocr, doc_id=doc_id))
    if period:
        out += [_f("insurance_start", period[0], "insurance", ocr=ocr, doc_id=doc_id),
                _f("insurance_end", period[1], "insurance", ocr=ocr, doc_id=doc_id)]
    return out


def _c03(fields, docs=("d_scan", "d_typed")):
    documents = [{"id": d, "doc_type": "insurance", "filename": f"{d}.pdf"} for d in docs]
    ctx = judge.CaseContext(case={"id": "c_x"}, documents=documents, fields=fields, criteria=judge.load_criteria())
    return _rule("C-03", ctx)


def test_typed_certificate_of_another_policy_does_not_clear_or_displace_a_scan(home):
    """RA-10: an unrelated typed certificate qualified as a copy by key, value and document type alone."""
    scan = _cert("d_scan", 100_000_000, True, policy="2026-A-0001", insurer="가상화재", insured="가상문화원")
    other = _cert("d_typed", 100_000_000, False, policy="2026-B-0777", insurer="가상화재", insured="가상문화원")
    j = _c03(scan + other)
    assert (j.verdict, j.guard) == (Verdict.DEFER, "scan"), j.reason
    # nearby: the same policy of the same insurer, typed (G-4: a number is an identity within its insurer;
    # an earlier revision, H-6: one resolved insurer and insured on each side)
    same = _cert("d_typed", 100_000_000, False, policy="2026-A-0001", insurer="가상화재(주)", insured="가상문화원")
    j = _c03(scan + same)
    assert (j.verdict, j.guard) == (Verdict.MET, None)


@pytest.mark.parametrize("insured, cleared", [("가상문화원 참가자 전원", True), ("다른문화원 참가자", False)])
def test_insurer_insured_and_period_identify_a_record_without_a_policy_number(home, insured, cleared):
    period = ("2026-09-01", "2026-10-31")
    scan = _cert("d_scan", 100_000_000, True, insurer="가상화재", insured="가상문화원 참가자 전원", period=period)
    typed = _cert("d_typed", 100_000_000, False, insurer="가상화재", insured=insured, period=period)
    j = _c03(scan + typed)
    assert (j.verdict is Verdict.MET) is cleared


def test_scan_hold_without_any_typed_copy_identity_stays(home):
    """The an earlier revision copy rule (same key, value and document type) no longer clears a hold by itself."""
    j = _c03(_cert("d_scan", 100_000_000, True) + _cert("d_typed", 100_000_000, False), )
    assert (j.verdict, j.guard) == (Verdict.DEFER, "scan")


@pytest.mark.parametrize("same_file", [True, False])
def test_typed_value_that_disagrees_with_a_scan_holds_and_shows_both(home, same_file):
    """q10, reviewer B F10: a typed «1억» silently won over a scanned certificate read (correctly) as 5천만."""
    typed = _cert("d_cover", 100_000_000, False, policy="2026-A-0001", insurer="가상화재", insured="가상문화원")
    scan = _cert("d_cover" if same_file else "d_scan", 50_000_000, True, policy="2026-A-0001", insurer="가상화재",
                 insured="가상문화원")
    j = _c03(typed + scan, docs=("d_cover",) if same_file else ("d_cover", "d_scan"))
    assert (j.verdict, j.guard) == (Verdict.DEFER, "scan"), j.reason
    assert "1억 원" in j.reason and "5천만 원" in j.reason and "원본" in j.reason
    assert {e.ocr for e in j.evidence} == {True, False}
    agree = _cert("d_cover" if same_file else "d_scan", 100_000_000, True, policy="2026-A-0001", insurer="가상화재",
                  insured="가상문화원")
    j = _c03(typed + agree, docs=("d_cover",) if same_file else ("d_cover", "d_scan"))
    assert (j.verdict, j.guard) == (Verdict.MET, None)  # nearby: the readings agree on the same policy


@pytest.mark.parametrize("scanned, held", [("가상시 강변광장", True), ("가상시 중앙공원", False)])
def test_any_typed_value_contradicted_by_a_scan_of_the_same_document_type_is_held(home, scanned, held):
    """D-8 beyond insurance: the typed value decided by its higher confidence and the scanned reading was never
    looked at. Now both are shown and a person compares them; an agreeing scan changes nothing."""
    typed = _f("venue", "가상시 중앙공원", "plan")
    scan = _f("venue", scanned, "plan", ocr=True, doc_id="d_plan_scan")
    j = _rule("C-01", _ctx([typed, scan], {"plan": "p.pdf"}))
    if held:
        assert (j.verdict, j.guard) == (Verdict.DEFER, "scan")
        assert "가상시 중앙공원" in j.reason and "가상시 강변광장" in j.reason and "원본" in j.reason
        assert {e.ocr for e in j.evidence} == {True, False}
    else:
        assert (j.verdict, j.guard) == (Verdict.MET, None)


def test_insurance_identity_values_are_extracted(home):
    doc = {"id": "d", "doc_type": "insurance", "filename": "보험가입증명.pdf"}
    blocks = [{"id": i + 1, "page": 1, "seq": i + 1, "kind": "paragraph", "text": t, "table": None}
              for i, t in enumerate(["증권번호: 2026-A-0001", "보험사: 가상화재(주)", "피보험자: 가상문화원 참가자 전원"])]
    vals = {v.key: v.value for v in extract.extract_document(doc, blocks)}
    assert vals["insurance_policy_no"] == "2026A0001"
    assert vals["insurer"] == "가상화재(주)" and vals["insured"] == "가상문화원 참가자 전원"
