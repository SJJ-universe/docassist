"""S1: personal data masking (names next to role words, phone numbers, table cells)."""

from __future__ import annotations

import pytest

from docassist import pii


@pytest.mark.parametrize(
    "text, expected",
    [
        ("□ 현장 책임자: 김민준 010-2345-6789", "□ 현장 책임자: 김●● ●●●-●●●●-●●●●"),
        ("현장 책임자 김민준 · 010-2345-6789", "현장 책임자 김●● · ●●●-●●●●-●●●●"),
        ("현장 책임자 연락처: 010-2345-6789", "현장 책임자 연락처: ●●●-●●●●-●●●●"),
        ("담당자: 이서연, 박지우", "담당자: 이●●, 박●●"),
        ("현장 책임자: 한별", "현장 책임자: 한●"),
        ("김민준 대표가 진행합니다", "김●● 대표가 진행합니다"),
        ("대표자 남궁민수 동행", "대표자 남궁●● 동행"),
    ],
)
def test_masks_names_and_phones(text, expected):
    masked, n = pii.mask(text)
    assert masked == expected
    assert n >= 1


@pytest.mark.parametrize(
    "text",
    [
        "□ 구청장 승인 및 현장 책임자 배치 협의 완료",
        "응급 조치 담당자 지정, 인근 병원 이송 체계 마련",
        "참가 인원 120명 기준 · 운영요원 5명 · 안전요원 2명",
        "대표자 연락",
        "현장 책임자 배치표 첨부",
    ],
)
def test_keeps_ordinary_sentences_and_counts(text):
    assert pii.mask(text) == (text, 0)


def test_table_rows_and_role_columns_are_masked_consistently():
    rows = [["현장 책임자", "연락처"], ["김민준", "010-2345-6789"]]
    assert pii.mask_table(rows) == [["현장 책임자", "연락처"], ["김●●", "●●●-●●●●-●●●●"]]
    label_rows = [["항목", "내용"], ["현장 책임자", "김민준"], ["참가 인원", "120명"]]
    assert pii.mask_table(label_rows)[1] == ["현장 책임자", "김●●"]
    # the bridge joins table cells with " | " for block text: the same masking applies
    text = "\n".join(" | ".join(r) for r in rows)
    assert pii.mask(text)[0] == "현장 책임자 | 연락처\n김●● | ●●●-●●●●-●●●●"


def test_staff_names_in_staff_tables_stay_visible():
    rows = [["성명", "역할", "자격"], ["최하늘", "총괄 운영요원", "응급처치 교육 이수"]]
    assert pii.mask_table(rows) == rows


def test_mask_value_safety_net():
    assert pii.mask_value("김민준") == "김●●"
    assert pii.mask_value("김●●") == "김●●"
    assert pii.mask_value("010-2345-6789", "contact") == "●●●-●●●●-●●●●"
