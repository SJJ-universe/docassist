"""D12 review fixes, round 4, code guards. Each test reproduces a finding of the adversarial confirmation
review of the code (reviewer B F1, F3, F4, F7, F9, F11; probes r1, r3, r4b, r8, r9) and checks a nearby case it
must not break. Fictional data only.

  F-1  a page is blank only when nothing says it might hold unread content: kordoc's page warnings (SKIPPED_IMAGE,
       OCR_FAILED, NEEDS_OCR, PARTIAL_PARSE), a document-level OCR failure and the image cap make it «unread»
  F-3  a box list whose marks the reader does not know (symbol-font glyphs, O/X letters, lost marks) is unclear
  F-4  a document that could not be read at all is unread, not empty; the gate names the file
  F-5  a policy number needs digits (F7); typed/scanned readings are compared after normalisation (F9); the
       evidence viewer marks the OCR part of a mostly typed block (F11)
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from docassist import extract, judge, kordoc_bridge, llm, opinion, pipeline, store
from docassist.models import ParsedDoc

from .d12b_util import add_doc, by_item, codes, use_table
from .test_s2a_llm import FakeLLM, offline_client

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


def _parsed_doc(cid: str, filename: str, doc_type: str, data: dict, rev: int | None = None) -> str:
    """A document read through the real path: kordoc JSON -> parse_json -> _store_parse (blank pages)."""
    did = store.add_document(cid, filename=filename, doc_type=doc_type, parse_ok=1, file_type="pdf")
    pd = kordoc_bridge.parse_json({"success": True, "fileType": "pdf", **data})
    pipeline._store_parse(did, pd)  # noqa: SLF001
    store.update_document(did, page_count=pd.page_count, parse_rev=pipeline.PARSE_REV if rev is None else rev)
    return did


def _extract_and_judge(cid: str) -> dict[str, dict]:
    store.replace_fields(cid, [v.to_dict() for v in extract.extract_case(cid)])
    judge.run_case(cid)
    return by_item(cid)


# ---- F-1: a page is blank only when nothing says it might hold unread content (F1, probe r1) -----------------

def _bb(y: float) -> dict:
    return {"page": 1, "x": 60, "y": y, "width": 300, "height": 14}


def _schedule_json(warnings: list[dict], pages: int = 2) -> dict:
    """r1: a typed daytime schedule whose page 2 (a photo of the evening programme) produced no block at all."""
    quality = [{"page": 1, "textChars": 80, "needsOcr": False}]
    quality += [{"page": p, "textChars": 0, "needsOcr": True, "ocrReason": "low_text"} for p in range(2, pages + 1)]
    return {"pageCount": pages, "pageQuality": quality, "warnings": warnings, "blocks": [
        {"type": "paragraph", "text": "1일차 2026. 10. 14. 13:00~14:00 개회", "pageNumber": 1, "bbox": _bb(700)},
        {"type": "paragraph", "text": "2일차 2026. 10. 15. 09:00~12:00 걷기", "pageNumber": 1, "bbox": _bb(680)},
        {"type": "paragraph", "text": "3일차 2026. 10. 16. 10:00~11:00 폐회", "pageNumber": 1, "bbox": _bb(660)}]}


SKIPPED_BIG = {"page": 2, "code": "SKIPPED_IMAGE", "message": "이미지 크기 초과로 추출 생략 (8160×6120)"}
OCR_TIMEOUT = {"page": 2, "code": "OCR_FAILED", "message": "페이지 2 OCR 실패: OCR 페이지 2 타임아웃 (120초)"}


@pytest.mark.parametrize("warning", [
    SKIPPED_BIG,
    OCR_TIMEOUT,
    {"page": 2, "code": "NEEDS_OCR", "message": "텍스트가 거의 없는 페이지 (스캔/이미지 추정) — OCR 검토 필요"},
    {"page": 2, "code": "PARTIAL_PARSE", "message": "페이지 2 파싱 실패: 알 수 없는 오류"},
    {"page": 2, "code": "SKIPPED_IMAGE", "message": "1개 이미지 영역에 추출 가능한 텍스트 없음 (그림/차트/도장 내용 누락 가능)"},
    {"code": "OCR_FAILED", "message": "OCR 실행 불가: 모델을 불러오지 못했습니다"},                # document level
    {"code": "NEEDS_OCR", "message": "이미지 기반 PDF (2페이지, 텍스트 0자) — 텍스트 레이어가 없어 OCR이 필요합니다"},
    {"page": 1, "code": "SKIPPED_IMAGE", "message": "이미지 추출 상한 도달 (200개/128MB) — 이후 이미지 생략"},  # the cap
])
def test_a_page_a_kordoc_warning_names_is_never_recorded_blank(warning):
    """r1: «no block, no text, no ocrApplied» is also an image page whose OCR failed or whose image was skipped.
    The page (or the whole document) is not only kept from being blank: it is recorded unread (reviewer B: the
    test only checked «not blank»)."""
    pd = kordoc_bridge.parse_json({"success": True, "fileType": "pdf", **_schedule_json([warning])})
    assert pd.blank_pages == []
    whole = "page" not in warning or "상한" in warning["message"]
    assert pd.unread == ({"doc": [warning["code"]], "pages": {}} if whole
                         else {"doc": [], "pages": {str(warning["page"]): [warning["code"]]}})


@pytest.mark.parametrize("data", [
    # a page WITH typed text and a page-level warning (declared residual 1)
    {"fileType": "pdf", "pageCount": 2, "warnings": [OCR_TIMEOUT], "blocks": [
        {"type": "paragraph", "text": "1일차 2026. 10. 14. 13:00~14:00 개회", "pageNumber": 1},
        {"type": "paragraph", "text": "붙임 2. 저녁 일정(사진)", "pageNumber": 2}]},
    # HWP and HWPX: a lost section, an unsupported control's text (their «page» is a section: the document)
    {"fileType": "hwp", "pageCount": 2, "warnings": [{"page": 2, "code": "PARTIAL_PARSE", "message": "섹션 2 파싱 실패"}],
     "blocks": [{"type": "paragraph", "text": "1일차 2026. 10. 14. 13:00~14:00 개회", "pageNumber": 1}]},
    {"fileType": "hwpx", "pageCount": 1, "warnings": [{"page": 1, "code": "UNSUPPORTED_ELEMENT",
                                                       "message": "미지원 제어 요소의 텍스트 손실: hp:ctrl"}],
     "blocks": [{"type": "paragraph", "text": "1일차 2026. 10. 14. 13:00~14:00 개회", "pageNumber": 1}]},
])
def test_a_warning_on_a_typed_page_or_a_hwp_document_is_recorded_unread(home, data):
    """The «unread» claim of an earlier revision held only for PDF pages without text (reviewer B 3): typed pages and HWP/HWPX
    documents with a text-loss warning hold the night-programme «not found» too."""
    pd = kordoc_bridge.parse_json({"success": True, **data})
    assert pd.unread["doc"] or pd.unread["pages"]
    use_table(keep={"C-05"})
    cid = store.create_case("2026-9963", "가상 야외형 사례", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 야외형"], file_type="hwpx")
    add_doc(cid, "행사계획서.hwpx", "plan", ["행사 기간: 2026. 10. 14.~10. 16."], file_type="hwpx")
    _parsed_doc(cid, f"행사일정표.{data['fileType']}", "schedule", data)
    j = _extract_and_judge(cid)["C-05"]
    assert (j["verdict"], j["guard"]) == ("defer", "scan") and "행사일정표" in j["reason"], j["reason"]


def test_a_truly_blank_page_stays_blank():
    """RA-12 stays fixed: a blank page of a typed PDF has no warning of its own (kordoc does not even try OCR)."""
    data = _schedule_json([{"code": "OCR_APPLIED", "message": "1개 페이지에 OCR 적용 (내장 PP-OCRv5)"},
                           {"page": 1, "code": "OCR_LOW_CONF", "message": "페이지 1: 저신뢰 OCR 라인 1개 폐기"}], pages=3)
    assert kordoc_bridge.parse_json({"success": True, **data}).blank_pages == [2, 3]
    data["warnings"].append({**SKIPPED_BIG, "page": 3})  # a warning on page 3 says nothing about page 2
    assert kordoc_bridge.parse_json({"success": True, **data}).blank_pages == [2]


def _night_case(warnings: list[dict], rev: int | None = None) -> tuple[dict, dict]:
    use_table(keep={"C-05"})
    cid = store.create_case("2026-9961", "가상 야외형 사례", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 야외형"], file_type="hwpx")
    add_doc(cid, "행사계획서.pdf", "plan", ["행사 기간: 2026. 10. 14.~10. 16."])
    sch = _parsed_doc(cid, "행사일정표.pdf", "schedule", _schedule_json(warnings), rev=rev)
    return _extract_and_judge(cid)["C-05"], store.get_document(sch)


@pytest.mark.parametrize("warnings", [[SKIPPED_BIG, OCR_TIMEOUT], [OCR_TIMEOUT]])
def test_unread_photo_page_holds_the_night_programme_finding(home, warnings):
    """r1 end to end (real parse_json -> _store_parse -> extract -> judge): an earlier revision recorded page 2 as blank and gave
    C-05 a definite «해당 없음»."""
    j, doc = _night_case(warnings)
    assert json.loads(doc["blank_pages"]) == []
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]
    assert "행사일정표 2쪽 글자 없음" in j["reason"] and "원문 확인" in j["reason"]


def test_truly_blank_schedule_page_still_lets_the_finding_stand(home):
    j, doc = _night_case([])
    assert json.loads(doc["blank_pages"]) == [2]
    assert (j["verdict"], j["guard"], j["reason"]) == ("met", None, "야간 프로그램 없음 · 해당 없음")


@pytest.mark.parametrize("rev", [3, 4])
def test_blank_pages_recorded_before_the_warnings_were_read_are_not_trusted(home, rev):
    """A document read (parse revision 3) kept a blank-page record made without kordoc's warnings, one read
    (revision 4) a record made with four codes only: it is read again (PARSE_REV 5, an earlier revision: every text-loss
    code vetoes a blank page; an earlier revision: PARSE_REV 6, the blank-page record of revision 5 still trusted; an earlier revision: PARSE_REV
    7, and a revision below 5 also makes the whole unread state unknown, J-6) and, until then, its pages without text
    count as unread."""
    assert pipeline.PARSE_REV == 7 and kordoc_bridge.BLANK_PAGES_REV == 5
    j, doc = _night_case([], rev=rev)
    assert json.loads(doc["blank_pages"]) == [2]
    assert (j["verdict"], j["guard"]) == ("defer", "scan")


# ---- F-3: box marks the reader does not recognise mean «unknown» (F3, probe r3) -----------------------------

PUA_LINE = "\uf0a8 체험형  \uf0a8 야외형  \uf0fe 거리형"     # Wingdings boxes from an HWP/Word form (private use area)


@pytest.mark.parametrize("line", [
    PUA_LINE,
    "체험형  야외형  거리형",               # marks drawn as shapes: lost
    "X 야외형  O 거리형",                   # O/X letters
    "þ 야외형  ¨ 거리형",                   # Wingdings drawn as Latin-1 letters (þ checked, ¨ empty)
    "¨ 야외형  þ 거리형",
    "R 야외형  £ 거리형",                   # Wingdings 2
    "◇야외형 ◆거리형 ◇체험형",
    "þ 야외형",                             # one option, its mark unknown: ticked or not cannot be told
    "야외형(거리형 포함)",                  # two event types named without any mark
    "일반단체 야외형 · 개인",               # two participant groups
])
def test_unrecognised_marks_or_several_types_without_marks_are_unclear(line):
    state, labels = extract.read_type_list(line)
    assert (state, labels) == ("unclear", []), line
    got = extract.ticked_types(line)
    assert got.startswith(extract.TYPE_UNCLEAR) and "\uf0a8" not in got and "\uf0fe" not in got
    assert judge.type_matches(got, ["야외형"]) is False and judge.type_matches(line, ["야외형"]) is False


@pytest.mark.parametrize("line", ["일반단체 야외형", "야외형 · 일반단체", "야외형", "야외형(3일간)",
                                  "1. 야외형 / 일반단체", "야외형, 일반단체", "야외형 (일반단체 대상, 행진 없음)"])
def test_a_plain_value_naming_one_type_still_matches(line):
    state, labels = extract.read_type_list(line)
    assert state == "plain" and labels == [line]
    assert judge.type_matches(extract.ticked_types(line), ["야외형"]) is True


def _typed_application_case(type_line: str) -> dict[str, dict]:
    use_table(rules_only=True)
    cid = store.create_case("2026-9972", "가상 행사", "test")
    add_doc(cid, "사용신청서.hwp", "application", ["행사 유형: " + type_line, "참가 대상: 시민 누구나"],
            file_type="hwp")
    add_doc(cid, "행사계획서.hwpx", "plan", ["행사 기간: 2026. 10. 14.~10. 16.", "참가 인원: 60명"], file_type="hwpx")
    js = _extract_and_judge(cid)
    js["_scope"] = store.get_case(cid)["meta"]["scope"]
    return js


@pytest.mark.parametrize("type_line", [PUA_LINE, "X 야외형  O 거리형"])
def test_unreadable_marks_hold_the_outdoor_items_end_to_end(home, type_line):
    """r3: D-01 and B-03 were judged (보완 필요) for a 거리형 event whose form marks were not recognised."""
    js = _typed_application_case(type_line)
    for item in ("D-01", "B-03", "D-02", "A-03"):
        assert (js[item]["verdict"], js[item]["guard"]) == ("defer", "scope"), item
    assert js["_scope"]["status"] == "unknown" and "선택 표시" in js["_scope"]["message"]
    assert "\uf0a8" not in js["_scope"]["message"]


@pytest.mark.parametrize("type_line, shown", [
    (PUA_LINE, "선택 표시 불명확("),
    ("[V] 야외형 [V] 거리형", "여러 유형 선택(야외형 · 거리형)"),
])
def test_the_unclear_type_is_named_once_in_the_reason_and_the_banner(home, type_line, shown):
    """The stored value already carries its brackets; the reason and the banner must not wrap it again
    («행사 유형 선택 표시 불명확(선택 표시 불명확(…))» in an earlier revision before this fix)."""
    js = _typed_application_case(type_line)
    reason, banner = js["D-01"]["reason"], js["_scope"]["message"]
    assert js["D-01"]["guard"] == "scope"
    for text in (reason, banner):
        assert shown in text, text
        assert "((" not in text and "(선택 표시 불명확" not in text and "(여러 유형 선택" not in text, text
    assert reason.startswith("유형 확인 안 됨: ") and "유형 선택 표시를 읽지 못했습니다: " in banner


def test_a_plain_example_event_type_is_still_judged(home):
    js = _typed_application_case("일반단체 야외형")
    for item in ("D-01", "B-03", "D-02", "A-03"):
        assert js[item]["guard"] != "scope", item
    assert js["_scope"]["status"] == "match"


# ---- F-4: an unreadable document is unread, not empty (F4, probe r9) -----------------------------------------

def _unreadable_plan_case(monkeypatch, tmp_path, readable: bool, keep=("C-05", "D-01", "C-01")) -> tuple[str, str]:
    use_table(keep=set(keep))
    cid = store.create_case("2026-9999", "가상 야외형", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 야외형"], file_type="hwpx")
    add_doc(cid, "행사일정표.hwpx", "schedule", ["1일차 10:00~12:00 체험 마당"], file_type="hwpx")
    src = tmp_path / "행사계획서.pdf"
    src.write_bytes(b"%PDF-1.4 fictional")
    plan = store.add_document(cid, filename="행사계획서.pdf", stored_path=str(src), file_type="pdf")
    from docassist.models import Block

    def parse_many(paths, timeout=600):
        if readable:
            return {str(p): ParsedDoc(ok=True, file_type="pdf", page_count=1, blocks=[
                Block(page=1, seq=1, kind="paragraph", text="행사 기간: 2026. 10. 14.~10. 16.")]) for p in paths}
        return {str(p): ParsedDoc(ok=False, file_type="pdf", page_count=0, blocks=[], error="문서를 읽지 못했습니다.")
                for p in paths}

    monkeypatch.setattr(kordoc_bridge, "parse_many", parse_many)
    pipeline._parse_and_store([(plan, src)])  # noqa: SLF001
    return cid, plan


def test_unreadable_plan_holds_every_not_found_finding_over_it(home, monkeypatch, tmp_path):
    """r9: a plan kordoc could not read (password, damage, 배포용 HWP) counted as typed text with nothing in it:
    C-05 «해당 없음», D-01 and C-01 «… 없음» were definite and nothing named the file."""
    cid, plan = _unreadable_plan_case(monkeypatch, tmp_path, readable=False)
    d = store.get_document(plan)
    assert (d["doc_type"], d["parse_ok"], d["page_count"]) == ("plan", 0, 0)
    js = _extract_and_judge(cid)
    for item in ("C-05", "D-01", "C-01"):
        assert (js[item]["verdict"], js[item]["guard"]) == ("defer", "scan"), (item, js[item]["reason"])
        assert "행사계획서 파일을 읽지 못함" in js[item]["reason"], js[item]["reason"]
        assert "스캔·사진 부분" not in js[item]["reason"]
    assert js["D-01"]["reason"].startswith("행사계획서에 설치 관리 계획 없음")
    assert any(e["doc_id"] == plan for e in js["D-01"]["evidence"])


def test_readable_plan_keeps_its_definite_findings(home, monkeypatch, tmp_path):
    cid, _ = _unreadable_plan_case(monkeypatch, tmp_path, readable=True)
    js = _extract_and_judge(cid)
    assert (js["C-05"]["verdict"], js["C-05"]["guard"]) == ("met", None)
    assert (js["D-01"]["verdict"], js["D-01"]["guard"]) == ("supplement", None)
    assert (js["C-01"]["verdict"], js["C-01"]["guard"]) == ("supplement", None)


def test_gate_names_the_unreadable_file_until_the_reviewer_checked_the_original(client, monkeypatch, tmp_path):
    cid, plan = _unreadable_plan_case(monkeypatch, tmp_path, readable=False)
    _extract_and_judge(cid)
    case = client.get(f"/api/cases/{cid}").json()
    assert case["unreadable"] == [{"id": plan, "filename": "행사계획서.pdf"}]
    op = client.post(f"/api/cases/{cid}/opinion/draft").json()["opinion"]
    assert codes(op)[:2] == ["unreadable", "undecided"]
    msg = op["confirm_gate"]["blockers"][0]["message"]
    assert "행사계획서.pdf" in msg and msg.endswith("하세요.") and "Error" not in msg
    # the held items cite the file's first page, which resolves although the file has no text
    assert all(c["ok"] for it in op["items"] for c in it["citations"])
    # what the screen posts (reviewer B round 5: the test posted ids the UI never sent, the UI posted {}): {} names
    # nothing and acknowledges nothing; the screen sends its blocker's documents and the view's revision
    assert client.post(f"/api/cases/{cid}/documents/verify", json={}).status_code == 400
    assert judge.unreadable_documents(cid)
    blocker = op["confirm_gate"]["blockers"][0]
    r = client.post(f"/api/cases/{cid}/documents/verify", json={"doc_ids": blocker["docs"], "rev": op["input_rev"]})
    assert r.status_code == 200 and r.json()["verified"] == [plan]
    op = client.get(f"/api/cases/{cid}/opinion").json()["opinion"]
    assert "unreadable" not in codes(op) and "undecided" in codes(op)  # the held items still need a decision


def test_readable_documents_raise_no_unreadable_blocker(home, monkeypatch, tmp_path):
    cid, _ = _unreadable_plan_case(monkeypatch, tmp_path, readable=True)
    _extract_and_judge(cid)
    assert judge.unreadable_documents(cid) == []
    assert "unreadable" not in codes(opinion.draft(cid))


@pytest.mark.parametrize("readable, expected", [(False, ("defer", "scan")), (True, ("supplement", None))])
def test_model_finding_of_missing_content_over_an_unreadable_document_is_held(home, monkeypatch, tmp_path,
                                                                                readable, expected):
    """A-01 reads the plan: with the plan unreadable the model's «보완 필요» rests on text nobody read."""
    cid, _ = _unreadable_plan_case(monkeypatch, tmp_path, readable=readable, keep=("A-01",))
    store.replace_fields(cid, [v.to_dict() for v in extract.extract_case(cid)])
    with llm.use_client(FakeLLM({"C": math.log(0.95), "A": math.log(0.05)}).client()):
        judge.run_case(cid, background=False)
    j = by_item(cid)["A-01"]
    assert (j["verdict"], j["guard"]) == expected, j["reason"]
    if not readable:
        assert "행사계획서 파일을 읽지 못함" in j["reason"] and j["probability"] is not None


def test_citation_of_an_unreadable_file_resolves_only_for_its_first_page(home, monkeypatch, tmp_path):
    cid, _ = _unreadable_plan_case(monkeypatch, tmp_path, readable=False)
    items = [{"kind": "check", "head": "[확인 필요] 설치 관리", "body": "원본 확인 (행사계획서 1쪽)"},
             {"kind": "check", "head": "[확인 필요] 설치 관리", "body": "원본 확인 (행사계획서 2쪽)"}]
    res = opinion.check_citations(cid, items, judgments=[])
    assert [it["citations"][0]["ok"] for it in res["items"]] == [True, False]


# ---- F-5 (F7): a placeholder word is not a policy number -----------------------------------------------------

@pytest.mark.parametrize("line, expected", [
    ("증권번호: 별첨 참조", None), ("증권번호: 해당 없음", None), ("증권번호: 단체", None), ("증권번호: 12", None),
    ("증권번호: A-1", None), ("증권번호: 2026-A-0001 (단체)", None), ("증권번호: N/A", None), ("증권번호: -", None),
    ("증권번호: 0000-0000", None),
    ("증권번호: 2026-A-0001", "2026A0001"), ("증권번호: 제2026-0001호", "20260001"),
    ("증명서 번호: L2026 B77", "L2026B77"), ("증권번호: A1B2", "A1B2"),
])
def test_policy_number_needs_digits_and_no_hangul_word(line, expected):
    doc = {"id": "d", "doc_type": "insurance", "filename": "보험가입증명.pdf"}
    blocks = [{"id": 1, "page": 1, "seq": 1, "kind": "paragraph", "text": line, "table": None}]
    got = [v.value for v in extract.extract_document(doc, blocks) if v.key == "insurance_policy_no"]
    assert got == ([expected] if expected else [])


def _two_certificates(policy_line: str, insurers: tuple[str, str] = ("가상화재", "가상화재(주)"),
                      insured: tuple[str, str] | None = None) -> dict:
    use_table(keep={"C-03"})
    cid = store.create_case("2026-9982", "가상 보험", "test")
    for i, (name, typed) in enumerate((("보험증명_스캔.pdf", False), ("다른_보험증명.pdf", True))):
        lines = [(1, policy_line, typed), (1, "대인 배상(1인당): 1억 원", typed)]
        if insurers[i]:
            lines.append((1, f"보험사: {insurers[i]}", typed))
        if insured:
            lines.append((1, f"피보험자: {insured[i]}", typed))
        add_doc(cid, name, "insurance", lines)
    return _extract_and_judge(cid)["C-03"]


@pytest.mark.parametrize("policy_line", ["증권번호: 별첨 참조", "증권번호: N/A", "증권번호: 해당 없음"])
def test_two_certificates_with_placeholder_numbers_are_not_the_same_record(home, policy_line):
    """r4 (b), RA-4: «별첨 참조» or «N/A» on a scanned and on another typed certificate made them «the same
    record», so the typed one cleared the scan hold."""
    j = _two_certificates(policy_line)
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]


def test_a_real_number_of_the_same_insurer_is_the_same_record(home):
    # «가상화재» and «가상화재(주)» are one insurer; (H-6) both name one, equal insured party too
    j = _two_certificates("증권번호: 2026-A-0001", insured=("가상문화원 참가자", "가상문화원 참가자"))
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]
    j = _two_certificates("증권번호: 2026-A-0001")  # nearby: no insured party on either side: not resolved
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]


@pytest.mark.parametrize("insurers, insured", [
    (("가상화재", "다른화재"), None),                                 # one number, two insurers (RA-4)
    (("가상화재", ""), None),                                         # the number without its insurer on one side
    (("가상화재", "가상화재"), ("가상문화원 참가자", "다른문화원 참가자")),  # contradictory insured
])
def test_the_same_number_is_no_record_identity_across_insurers_or_insured(home, insurers, insured):
    """RA-4 / G-4: a number is an identity only within its insurer; contradictory identity fields mean
    another record, whatever the number."""
    j = _two_certificates("증권번호: 2026-A-0001", insurers=insurers, insured=insured)
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]


# ---- F-5 (F9): typed and scanned readings are compared after normalisation ------------------------------------

def _typed_and_scanned_plan(key_item: str, typed: str, scanned: str) -> dict:
    use_table(rules_only=True, keep={key_item})
    cid = store.create_case("2026-9998", "가상", "test")
    add_doc(cid, "행사계획서.pdf", "plan", [(1, typed, True), (2, scanned, False)], page_count=2)
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 야외형", typed], file_type="hwpx")
    return _extract_and_judge(cid)[key_item]


@pytest.mark.parametrize("item, typed, scanned", [
    ("C-01", "행사 장소: 가상시민문화회관", "행사 장소: 가상 시민문화회관"),
    ("C-01", "행사 장소: 중앙공원 1~3구역", "행사 장소: 중앙공원 1-3구역"),
    ("C-01", "행사 장소: 중앙공원 1~3구역", "행사 장소 : 중앙공원 1 ~ 3구역"),
    ("C-01", "행사 장소: 중앙공원 1~3구역", "행사 장소: 중앙공원 1–3구역"),
    ("C-01", "행사 장소: 중앙공원 2구역", "행사 장소: 중앙공원2구역"),               # RA-9
    # the section against a line (reviewer B round 5): a typed setup section and a scanned page repeating its place
    ("D-01", "설치 위치: 가상A시설 무대 · 2인 1실 · 철거 22:30", "설치 위치: 가상A시설 무대"),
])
def test_spacing_and_dash_variants_are_not_a_contradiction(home, item, typed, scanned):
    """r8: the same fact read with other spacing or dashes held the item («입력 값과 스캔 인식 값이 서로 다름»)."""
    j = _typed_and_scanned_plan(item, typed, scanned)
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]


@pytest.mark.parametrize("item, typed, scanned", [
    ("C-01", "행사 장소: 가상시민문화회관", "행사 장소: 다른시민문화회관"),
    ("C-01", "행사 장소: 중앙공원 1~3구역", "행사 장소: 강변광장 1~3구역"),
    ("C-01", "행사 장소: 제1.2교육관", "행사 장소: 제12교육관"),                  # reviewer A round 5 (H-7)
    ("D-01", "설치 위치: 가상A시설 무대 · 2인 1실 · 철거 22:30", "설치 위치: 가상B시설 무대"),
])
def test_a_real_contradiction_still_holds(home, item, typed, scanned):
    j = _typed_and_scanned_plan(item, typed, scanned)
    assert (j["verdict"], j["guard"]) == ("defer", "scan") and "서로 다름" in j["reason"], j["reason"]


# ---- F-5 (F11): the evidence viewer marks the OCR part of a mostly typed block --------------------------------

def test_document_view_marks_blocks_with_ocr_spans_and_sends_the_spans(client):
    cid = store.create_case("2026-9965", "가상", "test")
    did = store.add_document(cid, filename="행사계획서.pdf", doc_type="plan", parse_ok=1, page_count=1, file_type="pdf")
    text = "안전관리 계획: 응급 조치 담당 2명 상주 · 비상 연락망 운영"
    store.replace_blocks(did, [
        {"page": 1, "seq": 1, "kind": "paragraph", "text": text, "table": None, "bbox": None, "styled": True,
         "ocr_spans": [[9, 22]]},
        {"page": 1, "seq": 2, "kind": "paragraph", "text": "참가 인원: 60명", "table": None, "bbox": None,
         "styled": True},
        {"page": 1, "seq": 3, "kind": "paragraph", "text": "스캔 문단", "table": None, "bbox": None, "styled": False}])
    blocks = client.get(f"/api/docs/{did}/pages").json()["pages"][0]["blocks"]
    assert [(b["ocr"], b["ocr_spans"]) for b in blocks] == [(True, [[9, 22]]), (False, []), (True, [])]


def test_viewer_underlines_the_ocr_spans():
    """The viewer's helper is executed (reviewer A round 5: the test only searched for strings): the span the server
    sends for a mostly typed block underlines exactly that part, in a text block and in a table cell."""
    from .test_d12e_guards import _run_text_js, _underlined

    css = (ROOT / "docassist" / "web" / "css" / "review.css").read_text(encoding="utf-8")
    assert ".rv-ocrspan" in css
    text = "안전관리 계획: 응급 조치 담당 2명 상주 · 비상 연락망 운영"
    i = text.index("응급")
    out = _run_text_js([["markRanges", text, [], [[i, i + 13]]]])[0]
    assert _underlined(out["html"]) == [text[i:i + 13]]
    cells = [["구분", "인원"], ["안전요원", "2명"]]
    block = kordoc_bridge._table_text(cells)  # noqa: SLF001
    per_cell = _run_text_js([["cellSpans", cells, [[block.index("2명"), block.index("2명") + 2]]]])[0]
    assert per_cell == [[[], []], [[], [[0, 2]]]]


# ---- G-1 (RA-1): OCR lines of any length are placed by position; an unplaced line leaves a marker -------------

def _px_box(x_pt, y_pt, w_pt, h_pt, page_h=842.0, scale=3.0):
    """An OCR line box in raster px (top-left origin) for a rectangle given in PDF points (bottom-left origin)."""
    return {"x": x_pt * scale, "y": (page_h - (y_pt + h_pt)) * scale, "w": w_pt * scale, "h": h_pt * scale}


def _ocr_page(lines: list[dict]) -> list[dict]:
    return [{"pageNumber": 1, "width": 1785, "height": 2526, "scale": 3, "deskewAngle": 0, "regionsOnly": True,
             "lines": lines}]


def _staffing_case(ocr_digit: bool) -> dict:
    """RA-1: a typed «안전요원 수: _ 명» whose digit was written by hand and read by OCR (a one-character line)."""
    use_table(keep={"B-03"})
    cid = store.create_case("2026-9973", "가상 안전 인력", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 야외형"], file_type="hwpx")
    block = {"type": "paragraph", "pageNumber": 1, "text": "안전요원 수: 1 명",
             "bbox": {"page": 1, "x": 72, "y": 700, "width": 200, "height": 12}, "style": {"fontName": "g_d0_f2"}}
    data = {"pageCount": 1, "blocks": [block],
            "ocrLines": _ocr_page([{"text": "1", "box": _px_box(140, 700, 8, 12), "confidence": 0.81}])
            if ocr_digit else []}
    _parsed_doc(cid, "운영요원배치표.pdf", "staffing", data)
    return _extract_and_judge(cid)["B-03"]


def test_one_character_ocr_line_is_placed_by_its_position(home):
    """RA-1: the one-character line was skipped before its position was looked at; B-03 was met, unguarded."""
    j = _staffing_case(ocr_digit=True)
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]
    j = _staffing_case(ocr_digit=False)  # nearby: the same typed line
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]


def test_one_character_line_elsewhere_on_the_page_does_not_mark_typed_text():
    typed = {"type": "paragraph", "pageNumber": 1, "text": "안전요원 수: 1 명",
             "bbox": {"page": 1, "x": 72, "y": 700, "width": 200, "height": 12}}
    stamp = {"type": "paragraph", "pageNumber": 1, "text": "1",
             "bbox": {"page": 1, "x": 400, "y": 300, "width": 8, "height": 12}}
    pd = kordoc_bridge.parse_json({"success": True, "pageCount": 1, "blocks": [typed, stamp],
                                   "ocrLines": _ocr_page([{"text": "1", "box": _px_box(400, 300, 8, 12),
                                                           "confidence": 0.9}])})
    assert not pd.blocks[0].ocr_spans and pd.blocks[1].styled is False and pd.ocr_unplaced == []


SPLIT_TABLE = {"type": "table", "pageNumber": 1, "table": {"cells": [
    [{"text": "구분"}, {"text": "갱신 전"}, {"text": "갱신 후"}],
    [{"text": "대인 배상(1인당)"}, {"text": "5천만 원"}, {"text": "1억 원"}]]}}
SPLIT_LINE = [{"pageNumber": 1, "lines": [{"text": "대인 배상(1인당) 1억 원", "confidence": 0.7}]}]


def test_line_split_across_table_cells_with_a_column_between_marks_the_table(home):
    """RA-1 (second probe): the line «대인 배상(1인당) 1억 원» spans two cells with another column between; its
    text was not found contiguously and, without boxes, the line silently vanished from provenance."""
    pd = kordoc_bridge.parse_json({"success": True, "pageCount": 1, "blocks": [SPLIT_TABLE], "ocrLines": SPLIT_LINE})
    t = pd.blocks[0]
    assert t.ocr_spans == [[0, len(t.text)]] and pd.ocr_unplaced == []
    use_table(keep={"C-03"})
    cid = store.create_case("2026-9974", "가상 보험", "test")
    _parsed_doc(cid, "보험가입증명.pdf", "insurance", {"pageCount": 1, "blocks": [SPLIT_TABLE], "ocrLines": SPLIT_LINE})
    j = _extract_and_judge(cid)["C-03"]
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]


def test_table_without_ocr_lines_stays_typed(home):
    use_table(keep={"C-03"})
    cid = store.create_case("2026-9975", "가상 보험", "test")
    _parsed_doc(cid, "보험가입증명.pdf", "insurance", {"pageCount": 1, "blocks": [SPLIT_TABLE]})
    j = _extract_and_judge(cid)["C-03"]
    assert (j["verdict"], j["guard"]) == ("supplement", None), j["reason"]


def _setup_case(unplaced: bool) -> dict:
    use_table(keep={"D-01"})
    cid = store.create_case("2026-9976", "가상 설치", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 야외형"], file_type="hwpx")
    typed = {"type": "paragraph", "pageNumber": 1, "text": "행사 기간: 2026. 10. 14.~10. 16.",
             "bbox": {"page": 1, "x": 72, "y": 700, "width": 300, "height": 12}}
    lines = [{"text": "설치 위치: 가상무대 2층", "box": _px_box(72, 60, 200, 12), "confidence": 0.8}] if unplaced else []
    did = _parsed_doc(cid, "행사계획서.pdf", "plan", {"pageCount": 1, "blocks": [typed], "ocrLines": _ocr_page(lines)})
    js = _extract_and_judge(cid)
    js["_doc"] = store.get_document(did)
    return js


def test_ocr_line_placed_in_no_block_leaves_its_page_unverified(home):
    """G-1: a kept OCR line whose box lies under no block (e.g. kordoc dropped it as a running header) is in no
    text the rules read; a «not found» over that page is held instead of trusted."""
    js = _setup_case(unplaced=True)
    assert json.loads(js["_doc"]["ocr_unplaced"]) == [1]
    assert (js["D-01"]["verdict"], js["D-01"]["guard"]) == ("defer", "scan"), js["D-01"]["reason"]
    assert "행사계획서 스캔·사진 부분 원문 확인" in js["D-01"]["reason"]
    js = _setup_case(unplaced=False)  # nearby: nothing unplaced, the absence is a finding
    assert (js["D-01"]["verdict"], js["D-01"]["guard"]) == ("supplement", None)


# ---- G-2 (RA-2): an assertion is its label, answer and negation; the answer carries the provenance ---------

def _consult_case(line: str, ocr_from: str | None = None, extra: list[str] | None = None) -> dict:
    use_table(keep={"D-02"})
    cid = store.create_case("2026-9977", "가상 구청 협의", "test")
    did = store.add_document(cid, filename="행사계획서.pdf", doc_type="plan", parse_ok=1, page_count=1,
                             file_type="pdf", parse_rev=pipeline.PARSE_REV)
    texts = ["행사 유형: 일반단체 야외형", "현장 책임자: 김민수", *(extra or []), line]
    blocks = []
    for i, t in enumerate(texts):
        spans = [[t.index(ocr_from), len(t)]] if (ocr_from and t == line) else None
        blocks.append({"page": 1, "seq": i + 1, "kind": "paragraph", "text": t, "table": None, "bbox": None,
                       "styled": True, "ocr_spans": spans})
    store.replace_blocks(did, blocks)
    return _extract_and_judge(cid)["D-02"]


@pytest.mark.parametrize("line, answer, guard", [
    ("구청 협의: 완료", "완료", "scan"), ("구청 협의: 미완료", "미완료", "scan"),
    # an earlier revision (reviewer B round 5): labels with a field suffix, negation after the done word, and box answers; since an earlier revision
    # (I-1) a negative sentence or a pending word is 판단 유보 in itself, so there is no definite verdict to hold
    ("구청 협의 완료 여부: 미정", "미정", None), ("구청장 승인일: 2026. 9. 1.", "2026. 9. 1.", "scan"),
    ("구청 협의: 완료하지 않음", "않음", None), ("구청 협의: □완료 ■미완료", "■미완료", "scan"),
])
def test_typed_label_with_an_ocr_answer_is_held(home, line, answer, guard):
    """RA-2: «구청 협의:» typed and its answer read by OCR: the label alone made D-02 met, unguarded. Any OCR
    inside the whole answer holds a definite verdict; the evidence shows the OCR part either way."""
    j = _consult_case(line, ocr_from=answer)
    assert (j["verdict"], j["guard"]) == ("defer", guard), j["reason"]
    assert any(e["ocr"] for e in j["evidence"])


@pytest.mark.parametrize("line, verdict", [
    ("구청 협의: 완료", "met"),
    ("구청장 승인 및 현장 책임자 배치 협의 완료", "met"),          # I-1a: the evaluation set's completion sentence
    ("구청장과 협의하여 승인 받음", "defer"),                    # I-1a: met; an earlier revision (J-1): no allowed shape
    ("구청 협의: O", "met"),
    ("구청 협의: 미완료", "supplement"),
    ("구청장 승인 예정", "defer"),                                 # an earlier revision: supplement; a pending sentence
    ("구청 협의 완료 예정", "defer"),
    ("구청 협의: X", "supplement"),
    ("구청 협의 없음", "defer"),                       # an earlier revision and I-1a: supplement; an earlier revision (J-1): no sentence is «no»
    ("구청 협의: 없음", "supplement"),
    ("구청 협의:", "defer"),                                       # a label without an answer is no statement
    # the complete answer (reviewer A and reviewer B round 5) and the whole answer (I-1); the full tables of the
    # reviews are in test_d12e_guards (H-1) and test_d12f_d02 (I-1)
    ("구청 협의: 완료하지 않음", "defer"),
    ("구청 협의 완료 여부: 미정", "defer"),
    ("구청 협의: □완료 ■미완료", "supplement"),
    ("구청 협의 여부: ■예 □아니오", "met"),
    ("구청 협의 완료 여부 | 미완료", "supplement"),
    ("구청 협의 완료 여부:", "defer"),
])
def test_the_whole_assertion_decides(home, line, verdict):
    j = _consult_case(line)
    assert (j["verdict"], j["guard"]) == (verdict, None), j["reason"]
    if verdict == "supplement":
        assert "구청 협의 안 됨" in j["reason"]
    if verdict == "defer":
        assert j["reason"].endswith("구청 협의 답을 확정하지 못함 · 원문 확인"), j["reason"]


def test_a_section_title_is_no_statement(home):
    """A title («7. 구청 협의») states nothing; under it a recognised answer or a completion sentence decides (I-1a:
    the evaluation set's sentence names the act and ends with «완료»)."""
    j = _consult_case("구청 협의: 완료", extra=["7. 구청 협의"])
    assert (j["verdict"], j["guard"]) == ("met", None)
    j = _consult_case("구청장 승인 및 현장 책임자 배치 협의 완료", extra=["7. 구청 협의"])
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]
    j = _consult_case("구청장 승인 및 현장 책임자 배치 협의 완료 예정", extra=["7. 구청 협의"])  # nearby: pending
    assert (j["verdict"], j["guard"]) == ("defer", None), j["reason"]
    j = _consult_case("현장 책임자 2명 배치 예정", extra=["7. 구청 협의"])  # the title alone
    assert (j["verdict"], j["guard"]) == ("defer", None) and "구청 협의 답을 확정하지 못함" in j["reason"]


def test_statements_that_contradict_each_other_are_held(home):
    j = _consult_case("구청 협의: 미완료", extra=["구청장 승인: 완료"])
    assert (j["verdict"], j["guard"]) == ("defer", None) and "구청 협의 답을 확정하지 못함" in j["reason"]
    assert "미완료" in j["reason"]  # the quoted statement is the one that is not a yes


# ---- G-5 (RA-5): extraction keeps a scanned reading that contradicts the typed one ---------------------------

def _setup_readings(scanned: str | None) -> tuple[dict, list]:
    use_table(keep={"D-01"})
    cid = store.create_case("2026-9978", "가상 설치", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 야외형"], file_type="hwpx")
    lines = [(1, "설치 위치: 가상A시설 무대", True)]
    if scanned:
        lines.append((2, f"설치 위치: {scanned}", False))
    add_doc(cid, "행사계획서.pdf", "plan", lines, page_count=2)
    js = _extract_and_judge(cid)
    return js["D-01"], [f for f in store.list_fields(cid) if f["key"] == "setup_plan"]


def test_scanned_setup_reading_that_contradicts_the_typed_one_is_kept_and_held(home):
    """RA-5: one value per document for setup kept the typed «가상A시설» and deleted the scanned «가상B시설»
    before the contradiction guard could see it; D-01 was met."""
    j, vals = _setup_readings("가상B시설 무대")
    assert {(v["value"], bool(v["ocr"])) for v in vals} == {("가상A시설 무대", False), ("가상B시설 무대", True)}
    assert (j["verdict"], j["guard"]) == ("defer", "scan") and "서로 다름" in j["reason"], j["reason"]


@pytest.mark.parametrize("scanned", [None, "가상A시설 무대"])
def test_an_agreeing_or_absent_scan_leaves_the_setup_finding(home, scanned):
    j, _ = _setup_readings(scanned)
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]


def test_single_key_keeps_one_typed_reading_and_every_distinct_scan():
    """Typed text still gives one value per document (the section, not also the label's own line: the full suite's
    test_s3_eval_fixes), while no scanned reading is dropped for it, even next to a scan that agrees."""
    from docassist.models import FieldValue

    def fv(value: str, confidence: float, ocr: bool) -> FieldValue:
        return FieldValue(key="setup_plan", value=value, raw=value, doc_id="d1", page=1, snippet=value,
                          confidence=confidence, doc_type="plan", filename="행사계획서.pdf", ocr=ocr)

    out = extract._dedupe([fv("설치 위치: A동 · 철거 22:30", 0.95, False), fv("A동", 0.9, False),  # noqa: SLF001
                           fv("A동", 0.6, True), fv("B동", 0.6, True), fv("B동", 0.5, True)])
    assert sorted((v.value, v.ocr, v.confidence) for v in out) == [
        ("A동", True, 0.6), ("B동", True, 0.6), ("설치 위치: A동 · 철거 22:30", False, 0.95)]


def test_model_input_keeps_one_value_per_document_for_single_keys(home):
    from docassist import model_judge
    from docassist.models import FieldValue

    cid = store.create_case("2026-9979", "가상", "test")
    did = add_doc(cid, "행사계획서.hwpx", "plan", ["설치 위치: 가상A시설", "참가 인원: 60명"], file_type="hwpx")
    two = [FieldValue(key="setup_plan", value=v, raw=v, doc_id=did, page=1, snippet=v, confidence=c,
                      doc_type="plan", filename="행사계획서.hwpx") for v, c in (("가상A시설", 0.9), ("A동", 0.85))]
    ctx = judge.CaseContext(case={"id": cid}, documents=store.list_documents(cid), fields=two, criteria={})
    lines = model_judge._field_lines(ctx, {"docs": ["plan"]})  # noqa: SLF001
    assert lines == ["- 시설물 설치 (행사계획서 1쪽): 가상A시설"]


# ---- G-6 (RA-6): image presence is kept apart from extracted text ---------------------------------------------

@pytest.mark.parametrize("heading", [False, True])
def test_textless_image_block_is_content_not_a_blank_page(home, heading):
    """RA-6: an explicit image block without text on page 2 (needsOcr, OCR not applied) was dropped with the
    empty text, and page 2 was recorded blank. reviewer A (round 5): the same page WITH a typed heading and kordoc's
    OCR failure on it gave no marker at all; it is recorded unread at parse."""
    data = _schedule_json([])
    data["blocks"].append({"type": "image", "pageNumber": 2, "text": ""})
    if heading:
        data["blocks"].append({"type": "paragraph", "text": "붙임 2. 저녁 일정(사진)", "pageNumber": 2})
        data["pageQuality"][1].update(textChars=12, needsOcr=False)
        data["warnings"] = [{"page": 2, "code": "OCR_FAILED", "message": "페이지 2 OCR 결과 없음"}]
    pd = kordoc_bridge.parse_json({"success": True, "fileType": "pdf", **data})
    assert pd.blank_pages == [] and "image" in [b.kind for b in pd.blocks if b.page == 2]
    if heading:
        assert pd.unread == {"doc": [], "pages": {"2": ["OCR_FAILED", "IMAGE"]}}
    use_table(keep={"C-05"})
    cid = store.create_case("2026-9962", "가상 야외형 사례", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 야외형"], file_type="hwpx")
    add_doc(cid, "행사계획서.pdf", "plan", ["행사 기간: 2026. 10. 14.~10. 16."])
    _parsed_doc(cid, "행사일정표.pdf", "schedule", data)
    j = _extract_and_judge(cid)["C-05"]
    assert (j["verdict"], j["guard"]) == ("defer", "scan") and "행사일정표" in j["reason"], j["reason"]


def test_page_kordoc_wanted_to_ocr_for_another_reason_is_not_blank():
    data = _schedule_json([])
    data["pageQuality"][1].update(ocrReason="vector_text")  # glyphs drawn as paths: content, not emptiness
    assert kordoc_bridge.parse_json({"success": True, **data}).blank_pages == []
