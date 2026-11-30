"""The name mask leaves everyday wording alone: a word in front of «대표», «팀장», «주무관», the name of a training
right of a role cell, an act word with an ending after the consulted party. Persons are still masked."""

from __future__ import annotations

import pytest

from docassist import extract, pii

KEPT = [
    "우리 마을의 대표 축제",
    "지역 예술 단체의 대표 공연으로 준비함",
    "가상시 대표 축제",
    "가상시 대표 음악회",
    "시민의 대표 행사",
    "조합원 대표 인사",
    "안전팀 팀장 1명 배치",
    "시설팀 주무관 통보",
    "구청장 승인서 첨부",
    "구청장 승인함",
    "구청장 허가서 사본",
    "구청장 승인을 받음",
    "현장 책임자: 안전관리 교육 이수",
    "박지우 | 현장 책임자 | 안전관리 교육 이수",
    "현장 책임자 | 안전관리 교육 이수\n운영요원 | 응급처치 교육 이수",
    "담당자: 안내",
]


@pytest.mark.parametrize("text", KEPT)
def test_everyday_words_are_not_masked(text):
    assert pii.mask(text) == (text, 0)


@pytest.mark.parametrize(("text", "masked"), [
    ("김민준 대표", "김●● 대표"),
    ("김민준 대표 연락처 안내", "김●● 대표 연락처 안내"),
    ("김민준 대표가 신청함", "김●● 대표가 신청함"),
    ("박지우 팀장", "박●● 팀장"),
    ("정가람 주무관 확인", "정●● 주무관 확인"),
    ("현장 책임자 | 김민준\n운영요원 | 4명", "현장 책임자 | 김●●\n운영요원 | 4명"),
    ("현장 책임자 | 김민준 주무관\n운영요원 | 4명", "현장 책임자 | 김●● 주무관\n운영요원 | 4명"),
    ("현장 책임자: 박지우", "현장 책임자: 박●●"),
    ("구청장 김민준", "구청장 김●●"),
])
def test_persons_are_still_masked(text, masked):
    assert pii.mask(text)[0] == masked


def _fields(text: str) -> dict[str, str]:
    return dict(extract._label_values(text))   # noqa: SLF001


@pytest.mark.parametrize("line", [
    "- 프로그램별 책임자: 정가람",
    "- 안전관리 책임자: 박지우 010-0000-0000",
    "응급 조치 책임자: 지정 예정",
    "무대 책임자 연락처: 010-0000-0000",
])
def test_the_person_of_one_task_is_not_the_person_in_charge(line):
    assert not {"manager", "manager_contact"} & set(_fields(line))


@pytest.mark.parametrize("line", [
    "- 현장 책임자: 박지우 010-0000-0000",
    "책임자: 박지우",
    "1. 책임자: 박지우",
    "기관명: 가상걷기모임  책임자: 박지우",
    "프로그램별 현장 책임자: 박지우",
])
def test_the_label_of_the_person_in_charge_is_still_read(line):
    assert "manager" in _fields(line)


def test_a_placeholder_is_not_the_name_of_the_person_in_charge():
    got: list[tuple[str, str]] = []
    extract._apply_group("manager", "지정 예정", lambda k, v, raw, *a, **kw: got.append((k, v)), {})   # noqa: SLF001
    assert got == []
