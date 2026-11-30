"""The writing rules of the built-in example papers (samples/make_samples.py), checked on the built bundles.

The papers are shaped so that the reading rules see exactly what the example means:
  1. the words 승인, 협의, 동의, 결재 occur only in the plan section «구청 협의»;
  2. a case without an evening programme never holds «야간», a start at 20:00 or later or a start before 05:00;
  3. the word «설치» occurs only in the plan (its section «시설물 설치 계획»);
  4. the type field never holds a word that starts with 비;
  5. staff training is written as «… 교육 이수»;
  6. every organisation, insurer and issuing body is fictional and its name starts with 가상.
The last test judges case 2026-0731 without a model and reads every sentence the program writes about it: the mask
character appears only in the manager's name and phone number."""

from __future__ import annotations

import re
import zipfile

import pytest

from docassist import config, judge, llm, opinion, pii, pipeline, store
from samples import make_samples

from .test_s2a_llm import offline_client

ACT_WORDS = re.compile(r"승인|협의|동의|결재")
TIME = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})")
BUNDLES = ("case_0731", "case_0802", "supplement_0731")


def _hwpx_text(data: bytes, tmp_path, name: str) -> str:
    p = tmp_path / name
    p.write_bytes(data)
    with zipfile.ZipFile(p) as zf:
        xml = "".join(zf.read(n).decode("utf-8") for n in sorted(zf.namelist())
                      if re.search(r"Contents/section\d+\.xml$", n))
    return "\n".join(re.sub(r"<[^>]+>", "", t) for t in re.findall(r"<hp:t\b[^>]*>(.*?)</hp:t>", xml, re.S))


def _pdf_text(data: bytes) -> str:
    import fitz  # PyMuPDF: tests and samples only

    with fitz.open(stream=data, filetype="pdf") as doc:
        return "\n".join(page.get_text() for page in doc)


@pytest.fixture(scope="module")
def papers(samples, tmp_path_factory) -> dict[tuple[str, str], str]:
    """{(bundle key, file name): text} of every paper in the three demo bundles."""
    tmp = tmp_path_factory.mktemp("papers")
    out: dict[tuple[str, str], str] = {}
    for key in BUNDLES:
        with zipfile.ZipFile(samples[key]) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = info.filename.rsplit("/", 1)[-1]
                data = zf.read(info)
                out[(key, name)] = _hwpx_text(data, tmp, f"{key}_{name}") if name.endswith(".hwpx") else _pdf_text(data)
    return out


def test_the_bundles_hold_the_papers_of_the_example(papers):
    names = {key: sorted(n for k, n in papers if k == key) for key in BUNDLES}
    assert names["case_0731"] == ["보험가입증명서.pdf", "사용신청서.hwpx", "운영요원배치표.pdf", "행사계획서.hwpx",
                                  "행사일정표.pdf"]
    assert names["case_0802"] == ["교육이수확인서.pdf", "보험가입증명서.pdf", "사용신청서.hwpx", "운영요원배치표.pdf",
                                  "행사계획서.hwpx", "행사일정표.pdf"]
    assert names["supplement_0731"] == ["교육이수확인서.pdf", "보험가입증명서_수정.pdf", "운영요원배치표_수정.pdf"]
    assert all(len(text.strip()) > 20 for text in papers.values())


def test_rule_1_act_words_only_in_the_consultation_section(papers):
    for (key, name), text in papers.items():
        if not name.startswith("행사계획서"):
            assert not ACT_WORDS.search(text), (key, name, ACT_WORDS.search(text).group(0))
            continue
        start, end = text.index("구청 협의"), text.index("안전관리 계획")
        assert start < end
        outside = text[:start] + text[end:]
        assert not ACT_WORDS.search(outside), (key, name)
        assert "구청장 승인 및 현장 책임자 배치 협의 완료" in text[start:end]


def test_rule_2_a_case_without_an_evening_programme_shows_none(papers):
    for (key, name), text in papers.items():
        if key != "case_0802":
            continue
        assert "야간" not in text, name
        hours = [int(h) for h, _ in TIME.findall(text)]
        assert all(5 <= h < 20 for h in hours), (name, hours)
    night = papers[("case_0731", "행사일정표.pdf")]
    assert "야간" in night and "20:00" in night  # the other case is the one with the evening programme


def test_rule_3_the_setup_word_only_in_the_plan(papers):
    for (key, name), text in papers.items():
        if name.startswith("행사계획서"):
            assert "시설물 설치 계획" in text
        else:
            assert "설치" not in text, (key, name)
    for md in (make_samples.PLAN_0731, make_samples.PLAN_0802):
        heads = [ln for ln in md.split("\n") if ln.startswith("#") and "설치" in ln]
        assert heads == ["## 4. 시설물 설치 계획"]


def test_rule_4_the_type_field_holds_no_negated_looking_word(papers):
    seen = 0
    for md in (make_samples.APPLICATION_0731, make_samples.PLAN_0731, make_samples.APPLICATION_0802,
               make_samples.PLAN_0802):
        for ln in md.split("\n"):
            if "행사 유형" in ln:
                seen += 1
                assert "일반단체 · 야외형" in ln and not re.search(r"(?<![가-힣])비", ln), ln
    assert seen == 4


def test_rule_5_staff_training_is_written_as_completed_courses():
    for rows in (make_samples.STAFF_ROWS_4, make_samples.STAFF_ROWS_0802):
        for _name, role, course in rows:
            assert course.endswith("교육 이수") and role.endswith("운영요원"), (role, course)
            assert not re.search(r"\d\s*급|경력|\d\s*년", course)


def test_rule_6_every_organisation_is_marked_fictional(papers):
    assert make_samples.ORG_0731.startswith("가상") and make_samples.ORG_0802.startswith("가상")
    for (key, name), text in papers.items():
        for label in ("계약자", "발급 기관"):
            for m in re.finditer(label + r"\s*[:：]\s*(\S+)", text):
                assert m.group(1).startswith("가상"), (key, name, m.group(0))
        if name.startswith("보험가입증명서"):
            assert "가상손해보험(주) 발급" in text
    for md in (make_samples.APPLICATION_0731, make_samples.APPLICATION_0802):
        org = re.search(r"\| 기관명 \| (\S+) \|", md).group(1)
        assert org.startswith("가상")
        assert re.search(r"\| 행사 장소 \| 가상시 ", md)


@pytest.fixture()
def _no_model():
    with llm.use_client(offline_client()):
        yield


def test_what_the_program_writes_about_the_first_case_masks_only_the_manager(home, samples, _no_model):
    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    js = {j["item_id"]: j for j in store.latest_judgments(cid)}
    assert len(js) == 14
    drafted = opinion.draft(cid)
    lines = [j["reason"] for j in js.values()] + [f"{it['head']} {it['body']}" for it in drafted["items"]]
    lines += [e.get("snippet") or "" for j in js.values() for e in j.get("evidence") or []]
    lines += [f["value"] for f in store.list_fields(cid) if f["key"] not in ("manager_name", "manager_contact")]
    allowed = re.compile(rf"김{pii.MASK}{pii.MASK}|{pii.MASK}{{3}}-{pii.MASK}{{4}}-{pii.MASK}{{4}}")
    for ln in lines:
        assert pii.MASK not in allowed.sub("", ln), ln
    assert js["D-02"]["verdict"] == "met" and "구청장" in js["D-02"]["reason"]
    assert config.get_settings().home == home and judge.load_criteria()["id"] == "example_event"
