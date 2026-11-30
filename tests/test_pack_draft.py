"""Drawing check items from standards documents (docassist/criteria_pack.py): the fictional «거리형 행사 사용
검토 기준(가상)» as HWPX, PDF and the filled spreadsheet template (samples/make_standards.py)."""

from __future__ import annotations

import pytest
import yaml

from docassist import checks, criteria_pack, store


@pytest.fixture(scope="session")
def standards(tmp_path_factory):
    from samples import make_standards

    return make_standards.build(tmp_path_factory.mktemp("standards"))


def _items(pid: str) -> dict[str, dict]:
    return {i["id"]: i for i in criteria_pack.read_table(pid)["items"]}


def test_hwpx_criteria_table_and_numbered_clauses(home, standards):
    got = criteria_pack.build_draft([standards["hwpx"]], "거리형 가상 기준")
    pid = got["pack"]["id"]
    items = _items(pid)
    assert list(items) == ["A-01", "A-02", "B-01", "C-01", "C-02", "C-03", "C-04", "C-05"]
    assert all(i["reviewed"] is False and i["enabled"] is True for i in items.values())
    # (a) the criteria table: one item per row, the empty area cell carried down, 근거 and 제출 서류 read
    assert items["A-02"]["area"] == "행사 내용" and items["A-02"]["basis"] == "거리형_확인기준_가상 제5조 2항"
    assert items["A-01"]["docs"] == ["schedule"] and items["A-01"]["method"] == "model"
    assert items["A-01"]["question"] == "제출 서류에서 다음 기준이 확인되는가? 행진 경로와 구간별 일정을 수립할 것"
    assert items["B-01"]["check"] == "ratio_at_least" and items["B-01"]["params"]["per_count"] == 50
    assert items["C-01"]["check"] == "doc_present" and items["C-01"]["params"] == {"doc": "insurance"}
    # (b) the numbered clauses of «제8조(안전·보험 기준)»
    assert items["C-02"]["area"] == "안전·보험 기준" and items["C-02"]["basis"] == "거리형_확인기준_가상 제8조 ①"
    assert items["C-02"]["title"] == "행사 전 참가자 전원 안전교육 실시" and len(items["C-02"]["title"]) <= 28
    assert items["C-03"]["check"] == "number_at_least"
    assert items["C-03"]["params"] == {"label": ["대인 배상"], "value": 100000000, "unit": "원"}
    assert items["C-04"]["check"] == "doc_present" and items["C-04"]["params"] == {"doc": "named_1"}
    assert items["C-05"]["method"] == "model"  # «2킬로미터 이내»: no unit a check reads
    assert items["C-02"]["source"] == {"file": "거리형_확인기준_가상.hwpx", "page": 1,
                                       "text": "행사 전 참가자 전원에게 안전교육을 실시하여야 한다."}
    assert items["C-02"]["evidence"] == ["행사", "참가자", "안전교육", "실시"]  # particles and endings taken off
    assert items["C-03"]["evidence"] == ["대인", "배상"]
    table = criteria_pack.read_table(pid)
    assert table["doc_names"] == {"named_1": {"label": "입주민 동의서", "keywords": ["입주민 동의서"]}}
    assert table["required_docs"] == ["insurance"]
    # what was not understood: the revision table has no item column
    assert [p["why"] for p in got["problems"]] == ["확인 항목 열이 없는 표입니다 · 표의 머리글(확인 항목·기준 등)을 확인하세요"]
    meta = criteria_pack.read_meta(pid)
    assert meta["sources"][0]["name"] == "거리형_확인기준_가상.hwpx" and len(meta["sources"][0]["sha256"]) == 64
    assert (criteria_pack.packs_dir() / pid / "sources" / "거리형_확인기준_가상.hwpx").is_file()
    assert standards["hwpx"].is_file()  # the original stays where it was


def test_the_same_clauses_read_again_keep_their_ids(home, standards):
    first = _items(criteria_pack.build_draft([standards["hwpx"]], "한글본")["pack"]["id"])
    again = _items(criteria_pack.build_draft([standards["pdf"]], "PDF본")["pack"]["id"])
    assert {i["source"]["text"]: k for k, i in again.items()} == {i["source"]["text"]: k for k, i in first.items()}
    assert {k: (i.get("check"), i.get("params")) for k, i in again.items()} == \
        {k: (i.get("check"), i.get("params")) for k, i in first.items()}


def test_the_filled_template_is_read_deterministically(home, standards):
    got = criteria_pack.build_draft([standards["xlsx"]], "서식본")
    items = _items(got["pack"]["id"])
    assert got["problems"] == []
    assert [(k, i.get("check") or i["method"]) for k, i in items.items()] == [
        ("A-01", "text_present"), ("B-01", "ratio_at_least"), ("C-01", "doc_present"), ("C-02", "number_at_least"),
        ("C-03", "text_present"), ("C-04", "doc_present"), ("C-05", "model")]
    assert items["A-01"]["title"] == "행진 경로와 구간 일정"  # written by a person: kept as written
    assert items["B-01"]["params"] == {"of": ["운영요원"], "per": ["참가 인원"], "per_count": 50, "docs": ["staffing"]}
    assert items["C-02"]["params"] == {"label": ["대인 배상"], "value": 100000000, "unit": "원", "docs": ["insurance"]}
    assert items["C-03"]["params"] == {"any": ["안전교육", "안전 교육"], "docs": ["plan"]}
    assert items["C-05"]["evidence"] == ["행진 거리", "킬로미터"]
    assert all(checks.problem(i, criteria_pack.read_table(got["pack"]["id"]).get("doc_names")) is None
               for i in items.values() if i["method"] == "check")


def test_template_rows_that_cannot_be_used_become_model_questions_with_a_problem(home, tmp_path):
    rows = [criteria_pack.TEMPLATE_HEADER,
            ["운영 인력", "제1조", "운영요원 수", "숫자 기준", "운영요원", "많이", ""],
            ["운영 인력", "제2조", "이수 확인", "서류 있음", "", "", ""],
            ["운영 인력", "제3조", "기타", "눈으로 확인", "", "", ""]]
    path = tmp_path / "서식.xlsx"
    path.write_bytes(criteria_pack.write_xlsx([criteria_pack.Sheet("확인 항목", rows)]))
    got = criteria_pack.build_draft([path], "잘못 적은 서식")
    items = _items(got["pack"]["id"])
    assert all(i["method"] == "model" for i in items.values())
    whys = [p["why"] for p in got["problems"]]
    assert any("기준값을 읽지 못해" in w for w in whys) and any("관련 서류가 비어" in w for w in whys)
    assert any("확인 방법(눈으로 확인)을 읽지 못해" in w for w in whys)


def test_template_round_trip_and_reader():
    blob = criteria_pack.template_xlsx()
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        names = set(z.namelist())
        sheet = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert {"[Content_Types].xml", "xl/workbook.xml", "xl/styles.xml", "xl/worksheets/sheet2.xml"} <= names
    assert '<dataValidation type="list"' in sheet and "AI 판단,내용 있음,서류 있음,숫자 기준" in sheet


def test_template_opens_in_openpyxl_when_it_is_installed(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    path = tmp_path / "t.xlsx"
    path.write_bytes(criteria_pack.template_xlsx())
    wb = openpyxl.load_workbook(path)
    assert wb.sheetnames == ["확인 항목", "작성 안내"]
    assert [c.value for c in wb["확인 항목"][1]] == criteria_pack.TEMPLATE_HEADER


def test_merged_cells_carry_their_value(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "기준"
    ws.append(["영역", "확인 항목"])
    ws.append(["행사 환경", "보험에 가입할 것"])
    ws.append([None, "안전요원을 배치할 것"])
    ws.merge_cells("A2:A3")
    ws.append(["운영 인력", 30])
    path = tmp_path / "merged.xlsx"
    wb.save(path)
    rows = dict(criteria_pack.read_xlsx(path))["기준"]
    assert rows[2] == ["행사 환경", "안전요원을 배치할 것"] and rows[3] == ["운영 인력", "30"]


def test_text_files_masked_contacts_and_unsupported_files(home, tmp_path):
    txt = tmp_path / "확인기준.txt"
    txt.write_text("# 가상 확인 기준\n1. 사고 발생 시 담당자(010-1234-5678)에게 즉시 보고하여야 한다.\n"
                   "2. 구청장 승인 문서를 제출하여야 한다.\n", encoding="utf-8")
    odd = tmp_path / "기준.doc"
    odd.write_bytes(b"\x00\x01")
    got = criteria_pack.build_draft([txt, odd], "")
    items = list(_items(got["pack"]["id"]).values())
    texts = [i["source"]["text"] for i in items]
    assert "010-1234-5678" not in str(criteria_pack.read_table(got["pack"]["id"]))
    assert any("●" in t for t in texts) and any("구청장 승인" in t for t in texts)  # no name masking of rules
    assert got["pack"]["title"] == "확인기준"
    assert any(p["file"] == "기준.doc" and "읽을 수 없는 파일 형식" in p["why"] for p in got["problems"])


def test_no_file_and_a_broken_yaml_leave_nothing_behind(home, tmp_path):
    with pytest.raises(criteria_pack.PackError) as e:
        criteria_pack.build_draft([], "x")
    assert e.value.code == "empty"
    bad = tmp_path / "기준표.yaml"
    bad.write_text("items:\n  - id: A-01\n    title: x\n    method: check\n    check: nothing\n", encoding="utf-8")
    with pytest.raises(criteria_pack.PackError) as e:
        criteria_pack.build_draft([bad], "x")
    assert e.value.code == "invalid" and "모르는 확인 방법" in str(e.value)
    assert criteria_pack.list_ids() == []


def test_a_yaml_table_keeps_its_fields(home, tmp_path):
    table = {"id": "x", "version": "1", "title": "검토한 표", "required_docs": ["plan"],
             "items": [{"id": "A-01", "title": "계획서 제출", "method": "check", "check": "doc_present",
                        "params": {"doc": "plan"}, "reviewed": True}]}
    path = tmp_path / "검토.yaml"
    path.write_text(yaml.safe_dump(table, allow_unicode=True), encoding="utf-8")
    pid = criteria_pack.build_draft([path], "검토")["pack"]["id"]
    got = criteria_pack.read_table(pid)
    assert got["items"] == table["items"] and got["required_docs"] == ["plan"] and got["pack_id"] == pid


@pytest.mark.parametrize("clause, title", [
    ("참가자 전원은 배상책임보험에 가입하여야 한다.", "참가자 전원 배상책임보험 가입"),
    ("행진 경로와 구간별 일정을 수립할 것", "행진 경로와 구간별 일정 수립"),
    ("1일 행진 거리는 2킬로미터 이내로 할 것.", "1일 행진 거리 2킬로미터 이내"),
    ("야간 행진 시에는 책임자 2명 이상이 동행하고 구간마다 인원을 확인하며 결과를 기록하여 보관하여야 한다.",
     "야간 행진 시에 책임자 2명 이상이 동행…"),
])
def test_titles_are_short_noun_phrases(clause, title):
    got = criteria_pack.make_title(clause)
    assert got == title and len(got) <= criteria_pack.MAX_TITLE


@pytest.mark.parametrize("clause, spec", [
    ("참가자 50명당 운영요원 1명 이상을 배치하여야 한다.",
     ("ratio_at_least", {"of": ["운영요원 수", "운영요원"], "per": ["참가 인원", "참가자"], "per_count": 50})),
    ("참가인원 20명당 2명 이상의 운영요원을 둘 것",
     ("ratio_at_least", {"of": ["운영요원 수", "운영요원"], "per": ["참가 인원"], "per_count": 10})),
    ("대인 배상은 1인당 1억 원 이상이어야 한다.",
     ("number_at_least", {"label": ["대인 배상"], "value": 100000000, "unit": "원"})),
    ("안전교육은 2시간 이상 실시하여야 한다.", ("number_at_least", {"label": ["안전교육"], "value": 2, "unit": "시간"})),
    ("연속 행진 일수는 5일 이내로 한다.", ("number_at_most", {"label": ["행진 일수"], "value": 5, "unit": "일"})),
    ("참가 인원은 10명 초과여야 한다.", None),   # «초과» is strict: a person decides, not «이상»
    ("안전관리 계획을 수립하여야 한다.", None),
])
def test_number_clauses_become_check_proposals(clause, spec):
    assert criteria_pack._number_spec(clause) == spec  # noqa: SLF001


def test_no_pack_means_no_packs_folder_and_the_database_untouched(home):
    assert criteria_pack.active_id() is None and criteria_pack.active_table_path() is None
    assert not criteria_pack.packs_dir().exists()
    assert store.row("SELECT value FROM app_settings WHERE key=?", (criteria_pack.ACTIVE_KEY,)) is None
