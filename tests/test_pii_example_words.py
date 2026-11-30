"""The name mask against the words of the built-in example.

The mask runs before the rules (pipeline). A word of the example that looks like «surname + syllables» right after
a role word would be turned into «구●●», which the answer reader takes for a hidden tick. Every such word is on the
stop list of docassist/pii.py; a word added to the example later must be added here as well."""

from __future__ import annotations

import pytest

from docassist import pii
from samples import make_samples

KEPT = [
    "현장 책임자 구청장 승인 완료",
    "현장 책임자: 구청 협의 완료",
    "신청인: 일반단체",
    "담당자 거리형",
    "신청인: 체험형",
    "책임자 공단 승인",
    "구청장 승인 및 현장 책임자 배치 협의 완료",
    "신청인: 야외형",
    "담당자: 실내형",
    "대표자: 시민회 대표",
    "현장 책임자: 운영요원 대표",
    "책임자 주무관 확인",
    "담당자: 팀장 확인",
    "현장 담당 진행 예정",
    "현장 책임자 현장 상주",
    "응급 조치 담당자 지정",
]


@pytest.mark.parametrize("text", KEPT)
def test_example_words_after_a_role_word_are_not_masked(text):
    assert pii.mask(text) == (text, 0)


@pytest.mark.parametrize("text, masked", [
    ("담당자 박지훈", "담당자 박●●"),
    ("현장 책임자: 김민준 010-2345-6789", "현장 책임자: 김●● ●●●-●●●●-●●●●"),
    ("현장책임자 정다온", "현장책임자 정●●"),
    ("구청장 한서준", "구청장 한●●"),
    ("김민준 대표", "김●● 대표"),
    ("박지우 주무관", "박●● 주무관"),
    ("최서연 팀장", "최●● 팀장"),
])
def test_names_next_to_a_role_word_are_still_masked(text, masked):
    assert pii.mask(text)[0] == masked


def test_the_example_papers_lose_only_the_manager_and_the_phone_numbers():
    """Every line of the demo papers written as text: the mask changes the manager's name and the phone number,
    nothing else (no example word is taken for a name)."""
    for md, name in ((make_samples.APPLICATION_0731, "김민준"), (make_samples.PLAN_0731, "김민준"),
                     (make_samples.APPLICATION_0802, "박지우"), (make_samples.PLAN_0802, "박지우")):
        for line in md.split("\n"):
            got = pii.mask(line)[0]
            if name in line:
                assert name not in got and name[0] + pii.MASK * 2 in got, line
                assert not any(ch.isdigit() for ch in got.split(name[0] + pii.MASK * 2, 1)[1]), got
            else:
                assert got == line, (line, got)
