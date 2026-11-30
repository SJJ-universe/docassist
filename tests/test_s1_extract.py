"""S1: Korean value normalisation and per-document extraction rules (synthetic blocks)."""

from __future__ import annotations

import pytest

from docassist import extract
from docassist.models import Block


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2026. 10. 14.~10. 16.(3일간)", ("2026-10-14", "2026-10-16")),
        ("2026. 9. 1.~10. 13.", ("2026-09-01", "2026-10-13")),
        ("2026. 11. 4.~5.", ("2026-11-04", "2026-11-05")),
        ("2026-10-14 ~ 2026-10-16", ("2026-10-14", "2026-10-16")),
        ("2026년 10월 14일 ~ 16일", ("2026-10-14", "2026-10-16")),
        ("2026. 12. 30.~1. 2.", ("2026-12-30", "2027-01-02")),
        ("2026. 10. 14.", ("2026-10-14", "2026-10-14")),
    ],
)
def test_date_ranges(text, expected):
    r = extract.parse_date_range(text)
    assert r is not None and (r[0], r[1]) == expected


def test_date_without_year_uses_document_year():
    assert extract.parse_date_range("10. 14.~16.", 2026)[:2] == ("2026-10-14", "2026-10-16")
    assert extract.parse_date_range("10. 14.~16.") is None


@pytest.mark.parametrize(
    "text, value",
    [("1억 원", 100_000_000), ("9천만 원", 90_000_000), ("500만 원", 5_000_000),
     ("1억 5천만 원", 150_000_000), ("100,000,000원", 100_000_000), ("1억5000만원", 150_000_000)],
)
def test_money(text, value):
    assert extract.parse_money(text)[0] == value


def test_counts():
    assert extract.parse_count("120명") == 120
    assert extract.parse_count("1,200명 기준") == 1200


def _doc(doc_type: str, did: str = "d1", file_type: str = "pdf") -> dict:
    return {"id": did, "doc_type": doc_type, "filename": f"{doc_type}.{file_type}", "file_type": file_type}


def _blocks(*items) -> list[dict]:
    out = []
    for i, it in enumerate(items, start=1):
        kind, text = it[0], it[1]
        table = it[2] if len(it) > 2 else None
        out.append({"id": i, "doc_id": "d1", "page": 1, "seq": i, "kind": kind, "text": text, "table": table,
                    "bbox": None})
    return out


def _vals(values, key):
    return [v for v in values if v.key == key]


def test_several_labels_in_one_block_and_staffing_basis():
    blocks = _blocks(
        ("paragraph", "피보험자: 참가 시민 및 운영요원 보장 기간: 2026. 9. 1.~10. 13."),
        ("paragraph", "참가 인원 100명 기준 · 운영요원 4명 · 안전요원 2명"),
    )
    vals = extract.extract_document(_doc("staffing"), blocks)
    assert _vals(vals, "insurance_start")[0].value == "2026-09-01"
    assert _vals(vals, "insurance_end")[0].value == "2026-10-13"
    assert [v.value for v in _vals(vals, "staffing_basis")] == ["100"]
    assert not _vals(vals, "participants"), "«100명 기준» is the staffing basis, not the participant count"
    assert _vals(vals, "staff_count")[0].value == "4"
    assert _vals(vals, "safety_staff_count")[0].value == "2"
    basis = _vals(vals, "staffing_basis")[0]
    assert basis.block_id == 2 and basis.page == 1 and basis.raw in blocks[1]["text"]


def test_tables_label_rows_staff_and_programs():
    app = [["항목", "내용"], ["참가 인원", "120명"], ["행사 기간", "2026. 10. 14.~10. 16.(3일간)"],
           ["신청 구분", "변경신청"]]
    vals = extract.extract_document(_doc("application"), _blocks(("table", "", app)))
    assert _vals(vals, "participants")[0].value == "120"
    assert _vals(vals, "participants")[0].snippet == "참가 인원 | 120명"
    assert (_vals(vals, "period_start")[0].value, _vals(vals, "period_end")[0].value) == ("2026-10-14", "2026-10-16")
    assert _vals(vals, "application_kind")[0].value == "변경"

    for head in ("이수 교육", "자격"):  # the column of completed courses; a column named 자격 is read the same way
        staff = [["성명", "역할", head], ["최하늘", "총괄 운영요원", "응급처치 교육 이수"],
                 ["정가람", "프로그램 운영요원", "안전관리 교육 이수"]]
        vals = extract.extract_document(_doc("staffing"), _blocks(("table", "", staff)))
        assert _vals(vals, "staff_count")[0].value == "2"
        assert _vals(vals, "staff_qualifications")[0].value == "응급처치 교육 이수 · 안전관리 교육 이수"
    cert = [["성명", "이수 교육", "이수 번호"], ["최하늘", "응급처치 교육 이수", "가상-2026-0001"]]
    vals = extract.extract_document(_doc("qualification"), _blocks(("table", "", cert)))
    assert _vals(vals, "staff_qualifications")[0].value == "응급처치 교육 이수" and not _vals(vals, "staff_count")

    prog = [["세부 프로그램", "내용", "소요 시간"], ["가을 걷기", "둘레길 걷기", "2시간"], ["불빛 공연", "조명 공연", "1시간"]]
    vals = extract.extract_document(_doc("plan", file_type="hwpx"), _blocks(("table", "", prog)))
    units = _vals(vals, "program_units")[0]
    assert units.value == "2" and units.raw == "가을 걷기 · 불빛 공연"

    sched = [["시간", "프로그램", "장소"], ["18:00~19:00", "어울림 마당", "잔디광장"], ["20:00~21:00", "불빛 공연", "무대"]]
    vals = extract.extract_document(_doc("schedule"), _blocks(("table", "", sched)))
    assert _vals(vals, "night_programs")[0].value == "20:00~21:00 불빛 공연"


def test_manager_values_stay_masked_and_setup_section():
    blocks = _blocks(
        ("paragraph", "□ 현장 책임자: 김●● ●●●-●●●●-●●●●"),
        ("heading", "시설물 설치 계획"),
        ("paragraph", "□ 설치 위치: 잔디광장 무대, 천막 6동 배치"),
        ("paragraph", "□ 철거 18:00, 전기 설비 점검 07:00"),
        ("heading", "안전관리 계획"),
    )
    vals = extract.extract_document(_doc("plan", file_type="hwpx"), blocks)
    assert _vals(vals, "manager_name")[0].value == "김●●"
    assert _vals(vals, "manager_contact")[0].value == "●●●-●●●●-●●●●"
    setup = _vals(vals, "setup_plan")
    assert len(setup) == 1 and "천막 6동" in setup[0].value and "철거" in setup[0].value


def test_unmasked_personal_value_is_masked_anyway():
    vals = extract.extract_document(_doc("plan", file_type="hwpx"), _blocks(("paragraph", "현장 책임자: 홍길동")))
    assert _vals(vals, "manager_name")[0].value == "홍●●"


def test_ocr_blocks_get_lower_confidence():
    blocks = _blocks(("paragraph", "참가 인원: 120명"))
    normal = extract.extract_document(_doc("plan"), blocks)[0]
    ocr = extract.extract_document(_doc("plan"), blocks, unstyled={(1, 1)})[0]
    assert ocr.confidence == pytest.approx(normal.confidence * extract.OCR_FACTOR, abs=0.01)


def test_block_styles_roundtrip(home):
    extract.record_block_styles("dX", [Block(page=1, seq=1, kind="paragraph", text="a", styled=True),
                                       Block(page=2, seq=3, kind="paragraph", text="b", styled=False)])
    assert extract._unstyled("dX") == {(2, 3)}
