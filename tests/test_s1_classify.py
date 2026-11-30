"""S1: unpacking, case grouping, document type rules and the model fallback."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from docassist import classify, model_judge
from docassist.models import Block, DocType, ParsedDoc


def _zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _groups(tmp_path: Path, src: list[Path], name: str = "upload"):
    files = classify.unpack(src, tmp_path / "work")
    return {(g.case_no or g.title): g for g in classify.group_cases(files, name)}


def test_nested_zip_and_case_numbers(tmp_path):
    inner = _zip_bytes({"2026-0002_마을음악회/행사계획서.hwpx": b"plan-b"})
    outer = _zip(tmp_path / "묶음.zip", {
        "2026-0001_가을축제/사용신청서.hwpx": b"app-a",
        "2026-0001_가을축제/행사계획서.hwpx": b"plan-a",
        "추가/제출서류_2026-0002.zip": inner,
    })
    groups = _groups(tmp_path, [outer])
    assert set(groups) == {"2026-0001", "2026-0002"}
    assert groups["2026-0001"].title == "가을축제"
    assert [f.path.name for f in groups["2026-0002"].files] == ["행사계획서.hwpx"]
    assert groups["2026-0002"].files[0].rel_path.endswith("2026-0002_마을음악회/행사계획서.hwpx")


def test_cp949_names_without_utf8_flag(tmp_path):
    name = "사용신청서.hwpx"
    raw = name.encode("cp949")
    placeholder = "X" * len(raw)
    p = _zip(tmp_path / "a.zip", {placeholder: b"data"})
    p.write_bytes(p.read_bytes().replace(placeholder.encode(), raw))  # local header + central directory
    files = classify.unpack([p], tmp_path / "work")
    assert [f.path.name for f in files] == [name]


def test_junk_and_partial_files_are_skipped(tmp_path):
    p = _zip(tmp_path / "2026-0003.zip", {
        "__MACOSX/._행사계획서.hwpx": b"x", "Thumbs.db": b"x", "~$행사계획서.hwpx": b"x", ".DS_Store": b"x",
        "보험증명.pdf.crdownload": b"x", "행사계획서.hwpx": b"plan",
    })
    files = classify.unpack([p], tmp_path / "work")
    assert [f.path.name for f in files] == ["행사계획서.hwpx"]


def test_duplicate_content_is_kept_once(tmp_path):
    p = _zip(tmp_path / "2026-0004.zip", {"행사계획서.hwpx": b"same", "행사계획서(1).hwpx": b"same", "일정표.pdf": b"other"})
    g = classify.group_cases(classify.unpack([p], tmp_path / "work"), p.name)
    assert len(g) == 1 and g[0].case_no == "2026-0004"
    assert sorted(f.path.name for f in g[0].files) == ["일정표.pdf", "행사계획서.hwpx"]
    assert g[0].duplicates[0]["rel_path"].endswith("행사계획서(1).hwpx")


def test_grouping_without_case_numbers(tmp_path):
    # single wrapper folder with two case folders -> two cases
    a = _zip(tmp_path / "자료.zip", {"자료/건A/신청서.hwpx": b"1", "자료/건B/신청서.hwpx": b"2"})
    assert set(_groups(tmp_path / "a", [a])) == {"건A", "건B"}
    # root files next to a sub folder -> still one case
    b = _zip(tmp_path / "제출서류_가을.zip", {"신청서.hwpx": b"1", "첨부/보험증명.pdf": b"2"})
    gb = _groups(tmp_path / "b", [b])
    assert len(gb) == 1 and len(next(iter(gb.values())).files) == 2


def test_folder_input(tmp_path):
    d = tmp_path / "2026-0005_축제"
    d.mkdir()
    (d / "행사계획서.hwpx").write_bytes(b"p")
    (d / "desktop.ini").write_bytes(b"x")
    g = classify.group_cases(classify.unpack([d], tmp_path / "work"), d.name)
    assert [(x.case_no, x.title, len(x.files)) for x in g] == [("2026-0005", "축제", 1)]


def _parsed(*texts: tuple[str, str]) -> ParsedDoc:
    blocks = [Block(page=1, seq=i, kind=k, text=t) for i, (k, t) in enumerate(texts, start=1)]
    return ParsedDoc(ok=True, file_type="pdf", page_count=1, blocks=blocks)


def test_rule_type_name_title_and_body():
    assert classify.rule_type("운영요원배치표_수정.pdf", None)[:2] == (DocType.STAFFING, 0.95)
    assert classify.rule_type("교육이수확인서.pdf", None)[0] == DocType.QUALIFICATION
    assert classify.rule_type("scan01.pdf", _parsed(("heading", "운영요원 배치표")))[:2] == (DocType.STAFFING, 0.85)
    dt, conf, method = classify.rule_type(
        "scan02.pdf", _parsed(("paragraph", "계약자: 가상센터"), ("paragraph", "피보험자: 참가 시민 보장 기간: 2026. 9. 1.~10. 13."),
                              ("table", "담보 | 보장 금액")))
    assert dt == DocType.INSURANCE and conf >= 0.6 and method == "rule"
    assert classify.rule_type("scan03.pdf", _parsed(("paragraph", "안녕하세요")))[0] == DocType.OTHER


@pytest.mark.parametrize("name, doc_type", [
    ("사용신청서.hwpx", DocType.APPLICATION), ("행사계획서.hwpx", DocType.PLAN), ("행사일정표.pdf", DocType.SCHEDULE),
    ("운영요원배치표.pdf", DocType.STAFFING), ("교육이수확인서.pdf", DocType.QUALIFICATION),
    ("보험가입증명서.pdf", DocType.INSURANCE), ("안전관리계획서.hwpx", DocType.SAFETY), ("단체소개.pdf", DocType.OTHER),
    ("시설 사용 신청서(변경).hwpx", DocType.APPLICATION), ("교육 이수 확인서_스캔.pdf", DocType.QUALIFICATION),
    ("배상책임보험 가입증명서.pdf", DocType.INSURANCE), ("운영요원 배치표 수정.pdf", DocType.STAFFING),
])
def test_the_default_file_names_of_the_example_papers(name, doc_type):
    assert classify.rule_type(name, None)[0] == doc_type


@pytest.mark.parametrize("lines, doc_type", [
    (["성명 | 이수 교육 | 이수 번호", "발급 기관: 가상안전교육원", "응급처치 교육 이수"], DocType.QUALIFICATION),
    (["참가 인원 150명 기준", "성명 | 역할", "총괄 운영요원 배치"], DocType.STAFFING),
    (["계약자: 가상한마음시민회", "증권번호: HM-2026-10016", "피보험자: 참가 시민", "담보 | 보장 금액"], DocType.INSURANCE),
    (["1일차 2026. 10. 16.", "시간 | 프로그램 | 장소", "개회 및 안전 안내", "정리 및 폐회"], DocType.SCHEDULE),
    (["비상 연락 체계", "응급 조치와 사고 대응", "대피 안내"], DocType.SAFETY),
    (["1. 행사 개요", "2. 프로그램 내용", "3. 행사 목적", "4. 시설물 설치 계획"], DocType.PLAN),
    (["신청 구분 | 변경 신청", "접수 번호 | 제2026-0731호(가상)", "제출 서류"], DocType.APPLICATION),
])
def test_body_words_of_the_example_papers(lines, doc_type):
    dt, conf, method = classify.rule_type("scan.pdf", _parsed(*(("paragraph", ln) for ln in lines)))
    assert (dt, method) == (doc_type, "rule") and conf >= 0.6


def test_ambiguous_files_go_to_the_model(monkeypatch):
    calls = []

    def fake_choose(question, labels, evidence):
        calls.append((question, labels, evidence))
        return "배상책임보험 가입증명서", {"배상책임보험 가입증명서": 0.91, "기타": 0.09}

    monkeypatch.setattr(model_judge, "choose", fake_choose)
    assert classify.classify_document("scan03.pdf", _parsed(("paragraph", "안녕하세요"))) == (DocType.INSURANCE, 0.91, "model")
    assert "파일 이름: scan03.pdf" in calls[0][2][0]
    # clear rule results never ask the model
    assert classify.classify_document("행사계획서.hwpx", None) == (DocType.PLAN, 0.95, "rule")
    assert len(calls) == 1


@pytest.mark.parametrize("answer", [(None, {}), ("없는 서류", {}), RuntimeError("model down")])
def test_rule_result_kept_without_model_answer(monkeypatch, answer):
    def fake_choose(question, labels, evidence):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(model_judge, "choose", fake_choose)
    assert classify.classify_document("scan03.pdf", _parsed(("paragraph", "안녕하세요"))) == (DocType.OTHER, 0.3, "rule")


def test_missing_docs():
    assert classify.missing_docs({"plan", "staffing"}, ["application", "plan", "staffing"]) == ["application"]


# ---- a staffing table that names the training of each person is still the staffing table ----------------------

def test_staffing_table_with_training_per_person_is_not_the_training_paper():
    doc = _parsed(("heading", "운영 인력 현황"),
                  ("paragraph", "참가 인원 90명 기준 · 운영요원 3명 · 안전요원 1명"),
                  ("table", "성명 | 역할 | 이수 교육"),
                  ("table", "최가람 | 총괄 운영요원 | 응급처치 교육 이수"),
                  ("table", "한소리 | 프로그램 운영요원 | 안전관리 교육 이수"),
                  ("table", "윤다온 | 안전요원 | 행사 안전 교육 이수"))
    assert classify.rule_type("scan_001.hwpx", doc)[0] == DocType.STAFFING


def test_training_paper_is_found_by_its_own_words():
    doc = _parsed(("paragraph", "아래 사람은 교육을 이수하였음을 확인합니다."),
                  ("table", "성명 | 이수 교육 | 이수 번호"),
                  ("table", "최가람 | 응급처치 교육 이수 | 가상-2026-0001"),
                  ("paragraph", "발급 기관: 가상안전교육원"))
    assert classify.rule_type("scan_002.pdf", doc)[0] == DocType.QUALIFICATION


@pytest.mark.parametrize(("name", "doc_type"), [
    ("운영요원 배치표(교육이수 포함).pdf", DocType.STAFFING),
    ("미이수자 명단.pdf", DocType.OTHER),
    ("안전 계획서.pdf", DocType.SAFETY),
    ("배치 계획서.pdf", DocType.STAFFING),
    ("일정 계획서.pdf", DocType.SCHEDULE),
    ("사용신청서(행사계획서 첨부).hwpx", DocType.APPLICATION),
    ("교육이수확인서.pdf", DocType.QUALIFICATION),
])
def test_file_names_that_hold_the_word_of_another_paper(name, doc_type):
    assert classify.rule_type(name, None)[0] == doc_type
