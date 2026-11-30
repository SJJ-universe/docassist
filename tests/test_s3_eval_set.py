"""The fictional evaluation set (case specification and bundles) and the harness end to end.

The end-to-end test builds a few bundles into a temporary folder and runs the harness rules-only:
every rule-decided item must match the case specification. It guards the fixes the evaluation found
(PDF plans with «□» bullets, A-03 without a plan, model items without their documents).

The generator tests build the whole set once: every paper obeys the writing rules of the example, and
for every specification without an inserted error on the item the rules-only pipeline gives D-02 충족,
A-04 충족 and C-05 «해당 없음». They guard the generator; they do not write the answer key."""

from __future__ import annotations

import json
import re
import zipfile
from collections import Counter
from pathlib import Path

import pytest

from docassist import evaluate as ev
from samples import make_eval_set as mes

from .test_example_papers import ACT_WORDS, TIME, _hwpx_text, _pdf_text

VERDICTS = {"met", "mismatch", "supplement", "defer"}

# inserted errors of the set: tag -> number of (case, item) pairs that carry it
INSERTED = {"plan_missing": 5, "schedule_missing": 2, "staffing_missing": 1, "insurance_missing": 2,
            "no_manager_without_plan": 1, "basis_mismatch": 1, "staff_short": 1, "insurance_late_start": 1,
            "insurance_early_end": 1, "limit_low": 3, "period_mismatch": 1, "no_safety_staff": 1, "no_setup_plan": 1,
            "no_consult": 1, "over_capacity": 1, "members_only": 1, "vague_safety_plan": 1, "night_scan_only": 2}


def test_case_specification_covers_the_variation():
    nos = [s.no for s in mes.CASES]
    assert len(nos) == 20 and len(set(nos)) == 20 and all(n.startswith("2026-70") for n in nos)
    omitted = Counter(d for s in mes.CASES for d in s.omit)
    assert omitted == Counter(mes.REQUIRED)                          # each required document missing once
    defects = {d for s in mes.CASES for d in s.defects}
    for need in ("complete", *(t for t in INSERTED if not t.endswith(("_missing", "_without_plan"))),
                 "night_text_plan", "noisy_file_names", "nested_folders", "two_cases_in_one_zip", "duplicate_file",
                 "cp949_names", "pdf_plan_two_pages", "scanned_qualification", "label_synonyms"):
        assert need in defects, need
    assert sum(1 for s in mes.CASES if "complete" in s.defects) >= 3
    assert any(len([d for d in s.defects if not d.endswith(("_names", "_dates", "_folders", "_root", "_pages"))]) >= 2
               for s in mes.CASES)                                   # some cases combine two errors
    for s in mes.CASES:
        assert set(s.expect) <= set(mes.ITEMS), s.no
        assert all(v in VERDICTS for v, _ in s.expect.values()), s.no
        assert {mes.night_program()[0]} & {p[0] for p in mes.all_programs(s)} == ({mes.night_program()[0]} if s.night else set())
        assert s.days in (2, 3) and (s.end - s.start).days == s.days - 1, s.no
        assert s.org.startswith("가상"), s.no


def test_the_inserted_errors_are_the_planned_ones():
    tags = Counter(tag for s in mes.CASES for _v, tag in s.expect.values())
    assert tags == Counter(INSERTED) and sum(tags.values()) == 27
    gold = [mes._item_gold(s) for s in mes.CASES]   # noqa: SLF001
    assert sum(1 for g in gold for it in g.values() if it["model"]) == 43
    assert Counter(i for g in gold for i, it in g.items() if it["model"]) == {"A-01": 19, "C-04": 19, "C-05": 5}
    assert sum(1 for g in gold if g["C-05"]["tag"] == "not_applicable") == 15
    # the numbers of the key follow the standard, not the code: staff needed at 1 per 50, capacity 300
    short = [s.no for s in mes.CASES if s.staff * mes.PER_STAFF < s.participants]
    over = [s.no for s in mes.CASES if s.participants > mes.CAPACITY]
    assert short == ["2026-7011"] and over == ["2026-7019"]
    assert [s.no for s in mes.CASES if (s.basis or s.participants) != s.participants] == ["2026-7010"]
    assert {s.labels.get("참가 인원") for s in mes.CASES} == {None, "참여 인원"}
    assert {s.person_limit for s in mes.CASES} >= {"1억 원", "100,000,000원", "1억 2천만 원"}


def test_gold_is_written_by_hand_not_by_the_pipeline():
    """The generator may use the document engine to write HWPX, nothing that classifies or judges."""
    import ast

    tree = ast.parse(Path(mes.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("docassist"):
            imported |= {a.name for a in node.names} | {node.module}
        elif isinstance(node, ast.Import):
            imported |= {a.name for a in node.names if a.name.startswith("docassist")}
    assert imported == {"docassist", "kordoc_bridge"}


@pytest.fixture(scope="module")
def small_set(tmp_path_factory):
    out = tmp_path_factory.mktemp("evalset")
    gold = mes.build(out, only=["2026-7002", "2026-7005", "2026-7019"])
    return out, gold


def test_subset_bundles_and_gold(small_set):
    out, gold = small_set
    assert sorted(b["file"] for b in gold["bundles"]) == ["2026-7002.zip", "2026-7005.zip", "2026-7019_2026-7020.zip"]
    assert sorted(c["case_no"] for c in gold["cases"]) == ["2026-7002", "2026-7005", "2026-7019", "2026-7020"]
    saved = json.loads((out / "gold.json").read_text(encoding="utf-8"))
    assert saved["fictional"] is True and saved["set"] == "docassist-eval-fictional-v1"
    assert saved["criteria"] == {"id": "example_event", "version": "0.5"} and saved["items"] == mes.ITEMS
    with zipfile.ZipFile(out / "2026-7019_2026-7020.zip") as zf:
        infos = zf.infolist()
        assert infos and all(not (i.flag_bits & 0x800) for i in infos)   # CP949 names, no UTF-8 flag
        assert {i.filename.encode("cp437").decode("cp949").split("/")[0] for i in infos} == {
            "2026-7019_다솜걷기대회", "2026-7020_밤빛음악회"}
    with zipfile.ZipFile(out / "2026-7002.zip") as zf:
        assert all("/" not in n for n in zf.namelist())                # files at the zip root
    g05 = next(c for c in gold["cases"] if c["case_no"] == "2026-7005")
    assert g05["missing_docs"] == ["plan"]
    assert g05["items"]["A-01"] == {"verdict": "supplement", "tag": "plan_missing", "model": False}
    assert g05["items"]["C-05"]["tag"] == "not_applicable"
    g02 = next(c for c in gold["cases"] if c["case_no"] == "2026-7002")
    assert g02["documents"]["이수증사본.pdf"] == "qualification" and g02["documents"]["안전관리계획서.hwpx"] == "safety"
    assert g02["evidence"]["D-01"] == [{"doc_type": "plan", "page": 2}]
    assert {"doc_type": "safety", "page": 1} in g02["evidence"]["C-04"]
    g19 = next(c for c in gold["cases"] if c["case_no"] == "2026-7019")
    assert g19["items"]["A-04"] == {"verdict": "supplement", "tag": "over_capacity", "model": False}
    assert g19["items"]["A-01"] == {"verdict": "supplement", "tag": "members_only", "model": True}
    assert g19["items"]["B-02"]["verdict"] == "met" and g19["facts"]["required_staff"] == 7 == g19["facts"]["staff"]


def test_harness_rules_only_matches_the_specification(small_set, home):
    out, _ = small_set
    result = ev.evaluate(out, label="test")
    m = result["metrics"]
    assert m["grouping"]["cases_found"] == 4 and not m["grouping"]["problems"]
    assert m["doc_types"]["accuracy"] == 1.0 and not m["doc_types"]["unexpected"]
    assert (m["missing_docs"]["precision"], m["missing_docs"]["recall"]) == (1.0, 1.0)
    rule = m["verdicts"]["rule"]
    # With the plan missing, «no evening programme» is not settled by code. The specification says 해당 없음
    # for 7005 C-05; the tool holds it for a person («야간 프로그램 여부 원문 확인 · 행사계획서 없음»).
    held = [(r["case_no"], r["item"], r["pred"]) for r in m["misses"] if not r["model"]]
    assert held == [("2026-7005", "C-05", "defer")], held
    assert rule["exact"] == rule["n"] - 1
    assert next(r for r in m["items"] if (r["case_no"], r["item"]) == ("2026-7005", "C-05"))["reason"].startswith(
        "야간 프로그램 여부 원문 확인 · 행사계획서 없음")
    assert m["evidence"]["top1"] == m["evidence"]["n"]
    assert not m["failures"]
    # model items stay 판단 유보 without a model, and the report says how it was measured
    assert all(r["pred"] == "defer" for r in m["items"] if r["model"])
    assert result["items"] == mes.ITEMS and result["model_items"] == ["A-01", "C-04", "C-05"]
    assert result["criteria"]["example"] is True and result["model"] is None
    md = ev.report_md(result)
    assert "가상 평가 세트 4건" in md and "판정 모델 없이" in md and "예시 기준(가상)" in md
    assert "모델 항목(A-01·C-04·C-05)" in md
    jp, mp = ev.write_outputs(result, out / "report")
    assert "run" not in json.loads(jp.read_text(encoding="utf-8")) and mp.name.startswith("검증결과_")


def test_harness_refuses_a_non_loopback_model_url(small_set):
    out, _ = small_set
    with pytest.raises(ev.EvalError, match="127.0.0.1"):
        ev.run_pipeline(out, model_url="http://192.0.2.10:8080/v1")


def test_item_order_and_sheet_columns_follow_the_table_and_the_gold_file(home):
    assert ev.ITEM_ORDER == mes.ITEMS
    assert ev.MANUAL_COLUMNS == ["담당자", "건 번호", "시작 시각", "종료 시각", "소요 시간(분)", *mes.ITEMS, "메모"]
    assert ev.item_order({"items": ["X-01", "X-02"]}) == ["X-01", "X-02"]
    assert ev.manual_columns({"items": ["X-01"]})[5:] == ["X-01", "메모"]
    from docassist.models import DOC_TYPE_LABELS, DocType

    assert ev.DOC_TYPES == [t.value for t in DocType]
    assert all(ev.DOC_KO[t.value] == DOC_TYPE_LABELS[t] for t in DocType)


def test_report_names_the_model_by_a_neutral_name_and_its_hash():
    result = {"mode": "model", "model_url": "http://127.0.0.1:8183/v1",
              "model": {"name": "소형 로컬 언어 모델", "sha256": "ab" * 32, "bytes": 1234567, "server_build": "b1"}}
    line = ev._mode_ko(result)   # noqa: SLF001
    assert "소형 로컬 언어 모델" in line and "abababababababab…" in line and "1,234,567바이트" in line
    assert "llama-server b1" in line and ".gguf" not in line


# ---- generator tests: the whole set ----------------------------------------------------------------

@pytest.fixture(scope="module")
def full_set(tmp_path_factory):
    out = tmp_path_factory.mktemp("evalset_full")
    gold = mes.build(out)
    return out, gold


@pytest.fixture(scope="module")
def papers(full_set, tmp_path_factory) -> dict[tuple[str, str], str]:
    """{(case number, file name): text} of every paper of the set (a whole-page scan has no text)."""
    out, gold = full_set
    tmp = tmp_path_factory.mktemp("eval_papers")
    names = {c["case_no"]: set(c["documents"]) for c in gold["cases"]}
    texts: dict[tuple[str, str], str] = {}
    for b in gold["bundles"]:
        with zipfile.ZipFile(out / b["file"]) as zf:
            for info in zf.infolist():
                arc = info.filename if info.flag_bits & 0x800 else info.filename.encode("cp437").decode("cp949")
                name = arc.rsplit("/", 1)[-1]
                owner = [no for no in b["cases"] if name in names[no] and (len(b["cases"]) == 1 or arc.startswith(no))]
                if len(owner) != 1:
                    continue        # a duplicate copy or a junk file
                data = zf.read(info)
                texts[(owner[0], name)] = (_hwpx_text(data, tmp, f"{owner[0]}_{name}") if name.endswith(".hwpx")
                                           else _pdf_text(data))
    return texts


def test_counts_of_the_set(full_set, papers):
    _, gold = full_set
    docs = [(c["case_no"], n, t) for c in gold["cases"] for n, t in c["documents"].items()]
    assert len(gold["cases"]) == 20 and len(gold["bundles"]) == 19
    assert len(docs) == 116 == len(papers)
    kinds = Counter(t for _, _, t in docs)
    assert kinds == {**{t: 19 for t in mes.REQUIRED}, "safety": 1, "other": 1}
    formats = Counter(f for c in gold["cases"] for f in c["facts"]["formats"].values())
    assert formats == {"hwpx": 37, "pdf": 73, "pdf2": 4, "scan": 1}     # + 1 text PDF of type «other»
    assert sum(len(c["items"]) for c in gold["cases"]) == 280
    assert sum(len(c["missing_docs"]) for c in gold["cases"]) == 6
    assert sum(1 for c in gold["cases"] for it in c["items"].values() if it["verdict"] != "met") == 27
    assert {i for c in gold["cases"] for i in c["evidence"]} == {"C-02", "C-03", "C-04", "B-03", "D-01", "D-02", "C-05"}
    assert sum(1 for t in papers.values() if not t.strip()) == 1        # the whole-page scan


def _spec(no: str) -> mes.Spec:
    return next(s for s in mes.CASES if s.no == no)


def _is_plan(no: str, name: str) -> bool:
    return name == _spec(no).name("plan")


def test_papers_obey_the_writing_rules(papers):
    for (no, name), text in papers.items():
        s = _spec(no)
        # 1. the words of an act only in the plan section «구청 협의»
        if _is_plan(no, name) and s.consult:
            start, end = text.index("구청 협의"), text.index("안전관리 계획")
            assert start < end and mes.CONSULT_LINE in text[start:end], (no, name)
            assert not ACT_WORDS.search(text[:start] + text[end:]), (no, name)
        else:
            assert not ACT_WORDS.search(text), (no, name, ACT_WORDS.search(text))
        # 2. a case without an evening programme shows none
        if not s.night:
            assert "야간" not in text, (no, name)
            assert all(5 <= int(h) < 20 for h, _ in TIME.findall(text)), (no, name)
        # 3. the setup word only in the plan, as a heading only in its own section
        if _is_plan(no, name):
            heads = [h for h, _lines, _table in mes.plan_sections(s) if "설치" in h]
            assert heads == (["4. 시설물 설치 계획"] if s.setup else []), (no, name, heads)
            assert ("시설물 설치 계획" in text) == s.setup and ("설치" in text) == s.setup, (no, name)
        else:
            assert "설치" not in text, (no, name)
        # 4. the type field holds no word that looks negated
        for ln in text.split("\n"):
            if "행사 유형" in ln and "일반단체" in ln:
                assert not re.search(r"(?<![가-힣])비", ln), (no, name, ln)
        # 6. fictional names
        assert s.org.startswith("가상"), (no, s.org)
    for no in ("2026-7008", "2026-7020"):
        sched = papers[(no, _spec(no).name("schedule"))]
        assert "야간" in sched and "20:00" in sched
    # 5. staff training is written as completed courses
    for s in mes.CASES:
        assert all(course.endswith("교육 이수") and role.endswith("운영요원") for _n, role, course in s.staff_rows()), s.no


def test_rules_only_pipeline_agrees_with_the_generator_on_the_guarded_items(full_set, home):
    out, gold = full_set
    run = ev.run_pipeline(out)
    got = {c["case_no"]: c["judgments"] for c in run["cases"]}
    assert sorted(got) == [s.no for s in mes.CASES]
    for s in mes.CASES:
        js = got[s.no]
        if "D-02" not in s.expect:
            assert js["D-02"]["verdict"] == "met", (s.no, js["D-02"]["reason"])
        if "A-04" not in s.expect:
            assert js["A-04"]["verdict"] == "met", (s.no, js["A-04"]["reason"])
        if not s.night and not {"plan", "schedule"} & set(s.omit):
            # with the plan or the schedule missing the tool holds the item for a person instead
            assert (js["C-05"]["verdict"], js["C-05"]["reason"]) == ("met", "야간 프로그램 없음 · 해당 없음"), s.no
