"""S3: evaluation metrics, scoring, baseline comparison and reviewer analysis (pure functions, no pipeline)."""

from __future__ import annotations

import json

import pytest

from docassist import evaluate as ev


# ---- statistics ---------------------------------------------------------------------

def test_cohen_kappa_known_values():
    assert ev.cohen_kappa(["met", "defer"] * 5, ["met", "defer"] * 5) == pytest.approx(1.0)
    # 2x2 table [[20, 5], [10, 15]]: po 0.7, pe 0.5 -> 0.4
    a = ["y"] * 25 + ["n"] * 25
    b = ["y"] * 20 + ["n"] * 5 + ["y"] * 10 + ["n"] * 15
    assert ev.cohen_kappa(a, b) == pytest.approx(0.4)
    assert ev.cohen_kappa([], []) is None
    assert ev.cohen_kappa(["met"] * 4, ["met"] * 4) == 1.0          # one category everywhere


def test_fleiss_kappa_known_value():
    # Fleiss (1971) style check: 3 raters, perfect agreement on 2 categories -> 1.0
    assert ev.fleiss_kappa([["a", "a", "a"], ["b", "b", "b"]]) == pytest.approx(1.0)
    # 4 subjects x 3 raters split 2:1, hand-computed: P_bar = 1/3, P_e = 1/2 -> -1/3
    r = [["a", "a", "b"], ["a", "b", "b"], ["a", "a", "b"], ["a", "b", "b"]]
    assert ev.fleiss_kappa(r) == pytest.approx(-1 / 3)
    assert ev.fleiss_kappa([["a"]]) is None


def test_detection_counts_defer_as_flagged_or_not():
    pairs = [("met", "met"), ("met", "defer"), ("supplement", "defer"), ("mismatch", "mismatch"), ("supplement", "met")]
    flagged = ev.detection(pairs, ev.PROBLEM)
    assert (flagged["tp"], flagged["fp"], flagged["fn"]) == (2, 1, 1)
    strict = ev.detection(pairs, ev.DEFINITE, ev.DEFINITE)
    assert (strict["tp"], strict["fp"], strict["fn"]) == (1, 0, 2)
    assert strict["precision"] == 1.0 and strict["recall"] == pytest.approx(1 / 3)
    # an item whose right answer is 판단 유보 (scan-only evidence) is neither found nor missed in strict
    gold_defer = [("defer", "defer"), ("defer", "met")]
    assert ev.detection(gold_defer, ev.DEFINITE, ev.DEFINITE)["fn"] == 0
    assert ev.detection(gold_defer, ev.PROBLEM)["fn"] == 1


def test_summary_page_lists_every_run():
    m = ev.score(GOLD, _run())
    base = {"created": "2026-10-21T10:00:00", "fictional": True, "cases_in_set": 20, "bundles_in_set": 19,
            "mode": "rules", "hardware": "PC", "metrics": m}
    md = ev.summary_md([{**base, "label": "first"}, {**base, "label": "final", "mode": "model"}])
    assert "| first | 규칙만" in md and "| final | 로컬 모델" in md and "실제 서류로 검증한 결과가 아닙니다" in md


@pytest.mark.parametrize("raw, code", [("충족", "met"), ("보완 필요", "supplement"), ("보완필요", "supplement"),
                                       ("판단 유보", "defer"), ("MISMATCH", "mismatch"), ("모름", None)])
def test_norm_verdict(raw, code):
    assert ev.norm_verdict(raw) == code


# ---- scoring ------------------------------------------------------------------------------

GOLD = {
    "set": "t", "fictional": True, "bundles": [{"file": "a.zip", "cases": ["2026-9901"]}],
    "cases": [{
        "case_no": "2026-9901",
        "documents": {"계획.hwpx": "plan", "일정.pdf": "schedule", "보험.pdf": "insurance"},
        "duplicates": [{"file": "계획_사본.hwpx", "same_as": "계획.hwpx"}],
        "missing_docs": ["staffing"],
        "items": {"A-01": {"verdict": "met", "model": True}, "B-02": {"verdict": "supplement", "model": False},
                  "C-02": {"verdict": "met", "model": False}, "D-01": {"verdict": "supplement", "model": False}},
        "evidence": {"C-02": [{"doc_type": "insurance", "page": 2}]},
    }],
}


def _run(**over):
    case = {
        "case_no": "2026-9901", "title": "t",
        "documents": [{"filename": "계획_사본.hwpx", "doc_type": "plan", "parse_ok": True},
                      {"filename": "일정.pdf", "doc_type": "other", "parse_ok": True},
                      {"filename": "보험.pdf", "doc_type": "insurance", "parse_ok": False}],
        "missing_docs": ["staffing", "schedule"],
        "judgments": {"A-01": {"verdict": "defer", "evidence": []},
                      "B-02": {"verdict": "supplement", "evidence": []},
                      "C-02": {"verdict": "met", "evidence": [{"doc_type": "insurance", "page": 1},
                                                              {"doc_type": "insurance", "page": 2}]},
                      "D-01": {"verdict": "met", "evidence": []}},
        "item_errors": [], "time": {"total_s": 2.0, "parse_s": 1.0, "judge_s": 0.5},
    }
    case.update(over)
    return {"cases": [case], "errors": [], "model_calls": 0, "model_ms": []}


def test_score_documents_missing_verdicts_evidence():
    m = ev.score(GOLD, _run())
    # a duplicate alias counts as its original; the schedule was misread as «other»
    assert (m["doc_types"]["correct"], m["doc_types"]["n"]) == (2, 3)
    assert m["doc_types"]["errors"] == [{"case_no": "2026-9901", "file": "일정.pdf", "gold": "schedule", "pred": "other"}]
    assert (m["missing_docs"]["tp"], m["missing_docs"]["fp"], m["missing_docs"]["fn"]) == (1, 1, 0)
    allv = m["verdicts"]["all"]
    assert (allv["n"], allv["exact"]) == (4, 2)
    assert allv["confusion"]["supplement"]["met"] == 1 and allv["confusion"]["met"]["defer"] == 1
    assert m["verdicts"]["rule"]["n"] == 3 and m["verdicts"]["model"]["n"] == 1
    assert m["evidence"]["top1"] == 0 and m["evidence"]["top3"] == 1
    assert {f["kind"] for f in m["failures"]} == {"parse_failed"}


def test_score_reports_a_case_the_pipeline_did_not_find():
    m = ev.score(GOLD, {"cases": [], "errors": [{"bundle": "a.zip", "kind": "X", "detail": ""}]})
    assert m["grouping"]["problems"] == [{"case_no": "2026-9901", "found": 0}]
    assert all(r["pred"] == "absent" for r in m["items"])
    assert m["doc_types"]["correct"] == 0


def test_report_states_the_fictional_caveat_and_targets():
    m = ev.score(GOLD, _run())
    result = {"label": "t", "created": "2026-10-21T10:00:00", "app_version": "0", "criteria": {"id": "x", "version": "0.5"},
              "fictional": True, "cases_in_set": 20, "bundles_in_set": 19, "mode": "rules", "model_url": None,
              "hardware": "test", "metrics": m}
    md = ev.report_md(result, before=result)
    assert "가상 평가 세트 20건" in md and "실제 서류로 검증한 결과가 아닙니다" in md
    for target in ("99% 이상", "90% 이상", "50% 이상"):
        assert target in md
    assert "## 첫 실행과 비교" in md
    assert "Traceback" not in md and "Error" not in md


# ---- external baseline ------------------------------------------------------------------

def test_baseline_csv_agreement_and_kappa(tmp_path):
    p = tmp_path / "baseline.csv"
    p.write_text("case_no,item_id,verdict\n2026-9901,A-01,충족\n2026-9901,B-02,보완 필요\n2026-9901,C-02,met\n"
                 "2026-9901,D-01,supplement\n2026-9999,A-01,met\n", encoding="utf-8-sig")
    base = ev.read_baseline(p)
    assert base[("2026-9901", "B-02")] == "supplement"
    cmp = ev.compare_baseline(ev.score(GOLD, _run())["items"], base)
    assert cmp["n"] == 4 and cmp["baseline_rows"] == 5
    assert cmp["agreement"] == pytest.approx(0.5)
    assert cmp["baseline_vs_gold"] == pytest.approx(1.0) and cmp["ours_vs_gold"] == pytest.approx(0.5)
    assert {d["item"] for d in cmp["disagreements"]} == {"A-01", "D-01"}


def test_baseline_csv_errors_say_what_to_do(tmp_path):
    p = tmp_path / "bad.csv"
    p.write_text("건,항목,판정\n", encoding="utf-8")
    with pytest.raises(ev.EvalError, match="case_no,item_id,verdict"):
        ev.read_baseline(p)
    with pytest.raises(ev.EvalError, match="경로"):
        ev.read_baseline(tmp_path / "none.csv")


# ---- reviewer comparison ---------------------------------------------------------------

def _export(name: str, verdicts: dict[str, str], minutes: float) -> dict:
    return {"kind": "docassist-review-log", "reviewer": name, "cases": [{
        "case_no": "2026-9901", "active_seconds": minutes * 60, "override_count": 1,
        "items": [{"item_id": i, "ai_verdict": "met", "final_verdict": v} for i, v in verdicts.items()]}]}


def test_reviewer_analysis_agreement_time_and_gold(tmp_path):
    manual = tmp_path / "수기.csv"
    header = ",".join(ev.MANUAL_COLUMNS)
    row1 = ["담당자D", "2026-9901", "", "", "30"] + [""] * 14 + ["메모"]
    row1[5 + ev.ITEM_ORDER.index("B-02")] = "보완 필요"
    row2 = ["담당자E", "2026-9901", "09:00", "09:50", ""] + [""] * 14 + [""]
    manual.write_text(header + "\n" + ",".join(row1) + "\n" + ",".join(row2) + "\n", encoding="cp949")
    rows = ev.load_manual(manual)
    assert rows[0]["minutes"] == 30 and rows[1]["minutes"] == 50
    assert rows[0]["verdicts"] == {"B-02": "supplement"}
    exports = [_export("A", {"B-02": "supplement", "D-01": "supplement"}, 10),
               _export("B", {"B-02": "supplement", "D-01": "met"}, 14),
               _export("C", {"B-02": "supplement", "D-01": "supplement"}, 12)]
    r = ev.analyse_reviewers(exports, rows, GOLD)
    ta = r["tool_agreement"]
    assert ta["pairwise_mean"] == pytest.approx(4 / 6)
    assert ta["fleiss_raters"] == 3 and ta["fleiss_subjects"] == 2 and ta["fleiss_kappa"] is not None
    assert r["time"]["tool_median_min"] == 12 and r["time"]["manual_median_min"] == 40
    assert r["time"]["reduction"] == pytest.approx(0.7)
    assert r["gold"]["tool"]["A"] == 1.0 and r["gold"]["tool"]["B"] == 0.5
    md = ev.reviewers_md(r)
    assert "70.0%" in md and "담당자 비교평가 결과" in md


def test_reviewer_export_files_are_checked(tmp_path):
    p = tmp_path / "x.json"
    p.write_text(json.dumps({"kind": "other"}), encoding="utf-8")
    with pytest.raises(ev.EvalError, match="내보내기"):
        ev.load_export(p)
