"""Declarative checks of a criteria pack (docassist/checks.py): each kind, the scan guard and the «not found
is tri-state» hold, merged-file holds, validation in Korean. Store-level fictional cases (no document engine)."""

from __future__ import annotations

import pytest

from docassist import checks, criteria_pack, judge, store

from .pack_util import check, doc, judged, make_pack

CONSENT = {"consent": {"label": "입주민 동의서", "keywords": ["입주민 동의서", "대표자 확인서"]}}


def _typed_case() -> str:
    cid = store.create_case("2026-7101", "가상 행진 축제", "test")
    doc(cid, "행사계획서.pdf", "plan", ["행사명: 가상 행진 축제", "참가 인원: 120명", "행사 전 안전교육 실시",
                                    "운영요원 4명 배치"])
    doc(cid, "운영요원배치표.pdf", "staffing", [{"table": [["구분", "인원"], ["참가 인원", "120명"], ["운영요원 수", "3명"]]}])
    doc(cid, "보험증명.pdf", "insurance", ["대인 배상(1인당): 1억 원"])
    doc(cid, "입주민동의서.pdf", "other", ["동의합니다"])
    return cid


def test_each_check_kind_on_typed_documents(home):
    make_pack([
        check("D-01", "doc_present", {"doc": "insurance"}),
        check("D-02", "doc_present", {"doc": "safety"}),
        check("D-03", "doc_present", {"doc": "consent"}, docs=["consent"]),
        check("T-01", "text_present", {"any": ["안전교육"], "docs": ["plan"]}),
        check("T-02", "text_present", {"any": ["응급 처치"], "docs": ["plan"]}, title="응급 처치 계획"),
        check("T-03", "text_present", {"all": ["운영요원", "배치"], "docs": ["plan"]}),
        check("N-01", "number_at_least", {"label": ["참가 인원"], "value": 100, "unit": "명", "docs": ["plan"]}),
        check("N-02", "number_at_most", {"label": ["참가 인원"], "value": 100, "unit": "명", "docs": ["plan"]}),
        check("N-03", "number_at_least", {"label": ["대인 배상"], "value": 100000000, "unit": "원",
                                          "docs": ["insurance"]}),
        check("N-04", "number_at_least", {"label": ["설치 일수"], "value": 1, "unit": "일"}),
        check("N-05", "number_at_least", {"label": ["참가 인원"], "value": 100, "unit": "명",
                                          "docs": ["plan", "staffing"]}),
        check("R-01", "ratio_at_least", {"of": ["운영요원 수"], "per": ["참가 인원"], "per_count": 30,
                                         "docs": ["staffing"]}),
        check("R-02", "ratio_at_least", {"of": ["운영요원 수"], "per": ["참가 인원"], "per_count": 40,
                                         "docs": ["staffing"]}),
    ], doc_names=CONSENT)
    cid = _typed_case()
    j = judged(cid)
    v = {k: (x["verdict"], x["reason"]) for k, x in j.items()}
    assert v["D-01"] == ("met", "배상책임보험 가입증명서 제출됨 · 보험증명.pdf")
    assert v["D-02"] == ("supplement", "안전관리계획서 없음 · 제출 필요") and j["D-02"]["absent"] == ["safety"]
    assert v["D-03"] == ("met", "입주민 동의서 제출됨 · 입주민동의서.pdf")
    assert v["T-01"][0] == "met" and "«안전교육»" in v["T-01"][1] and j["T-01"]["evidence"]
    assert v["T-02"] == ("supplement", "응급 처치 계획 내용 없음")
    assert v["T-03"][0] == "met"
    assert v["N-01"] == ("met", "참가 인원 120명 · 기준 100명 이상")
    assert v["N-02"] == ("supplement", "참가 인원 120명 · 기준 100명 초과")
    assert v["N-03"] == ("met", "대인 배상 1억 원 · 기준 1억 원 이상")
    assert v["N-04"] == ("defer", "설치 일수 값을 찾지 못함 · 원문 확인")  # no value: never a guess
    assert v["N-05"][0] == "met"  # the same value in two documents
    assert v["R-01"] == ("mismatch", "참가 인원 120명 · 운영요원 수 3명 · 기준 4명 이상 필요")
    assert v["R-02"] == ("met", "참가 인원 120명 · 운영요원 수 3명(기준 3명 이상)")
    assert all(x["method"] == "rule" and x["unreviewed"] is False for x in j.values())


def test_number_values_that_disagree_are_held(home):
    make_pack([check("N-01", "number_at_least", {"label": ["참가 인원"], "value": 100, "unit": "명"})])
    cid = store.create_case("2026-7102", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["참가 인원: 120명"])
    doc(cid, "사용신청서.pdf", "application", ["참가 인원: 90명"])
    j = judged(cid)["N-01"]
    assert j["verdict"] == "defer" and j["reason"] == "참가 인원 값이 서로 다름 · 90명 · 120명 · 원문 확인"


def test_a_value_read_from_a_scan_never_settles(home):
    make_pack([
        check("N-01", "number_at_least", {"label": ["참가 인원"], "value": 100, "unit": "명", "docs": ["plan"]}),
        check("N-02", "number_at_least", {"label": ["참가 인원"], "value": 100, "unit": "명", "docs": ["schedule"]}),
        check("T-01", "text_present", {"any": ["응급 처치"], "docs": ["schedule"]}),
        check("R-01", "ratio_at_least", {"of": ["운영요원 수"], "per": ["참가 인원"], "per_count": 30,
                                         "docs": ["staffing"]}),
    ])
    cid = store.create_case("2026-7103", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["참가 인원: 120명", (1, "참가 인원: 90명", False)])
    doc(cid, "행사일정표.pdf", "schedule", [(1, "참가 인원 150명", False), (1, "응급 처치 교육", False)])
    doc(cid, "운영요원배치표.pdf", "staffing", ["참가 인원 60명", (1, "운영요원 수: 5명", False)])
    j = judged(cid)
    # a typed value and a scanned reading say different things: both shown, a person compares
    assert j["N-01"]["verdict"] == "defer" and j["N-01"]["guard"] == "scan"
    assert "입력 120명 · 스캔 인식 90명" in j["N-01"]["reason"]
    # only scanned readings: the verdict the machine would give is held
    assert j["N-02"]["verdict"] == "defer" and j["N-02"]["guard"] == "scan"
    assert j["N-02"]["reason"].startswith("스캔에서 읽은 값으로 판정이 갈립니다")
    assert any(e["ocr"] for e in j["N-02"]["evidence"])
    assert j["T-01"]["verdict"] == "defer" and j["T-01"]["guard"] == "scan"
    assert j["R-01"]["verdict"] == "defer" and j["R-01"]["guard"] == "scan"


def test_not_found_over_unread_content_is_held(home):
    make_pack([
        check("T-01", "text_present", {"any": ["소방 훈련"], "docs": ["schedule"]}, title="소방 훈련"),
        check("T-02", "text_present", {"any": ["보험"], "docs": ["insurance"]}, title="보험 내용"),
        check("T-03", "text_present", {"any": ["소방 훈련"], "docs": ["plan"]}, title="소방 훈련"),
    ])
    cid = store.create_case("2026-7104", "가상", "test")
    doc(cid, "행사일정표.pdf", "schedule", ["1일차 행진", (1, "2일차 야간 행진", False)])
    doc(cid, "보험증명.pdf", "insurance", [], parse_ok=0)
    doc(cid, "행사계획서.pdf", "plan", ["안전 계획"], page_count=2)  # page 2 has no text at all
    j = judged(cid)
    assert j["T-01"]["verdict"] == "defer" and j["T-01"]["guard"] == "scan"
    assert j["T-01"]["reason"] == "소방 훈련 내용 없음 · 행사일정표 스캔·사진 부분 원문 확인"
    assert j["T-02"]["verdict"] == "defer" and "배상책임보험 가입증명서 파일을 읽지 못함" in j["T-02"]["reason"]
    assert j["T-03"]["verdict"] == "defer" and "행사계획서 스캔·사진 부분 원문 확인" in j["T-03"]["reason"]


def test_missing_and_merged_papers(home):
    make_pack([
        check("D-01", "doc_present", {"doc": "safety"}),
        check("D-02", "doc_present", {"doc": "consent"}, docs=["consent"]),
        check("T-01", "text_present", {"any": ["대피"], "docs": ["safety"]}),
    ], doc_names=CONSENT)
    cid = store.create_case("2026-7105", "가상", "test")
    doc(cid, "합본.pdf", "plan", [(1, "행사계획서", True), (2, "안전관리 계획서", True), (3, "입주민 동의서", True)],
        page_count=3, parts=[{"page": 1, "doc_type": "plan", "label": "행사계획서", "title": "행사계획서"},
                             {"page": 2, "doc_type": "safety", "label": "안전관리계획서", "title": "안전관리 계획서"}])
    j = judged(cid)
    assert j["D-01"]["verdict"] == "defer" and j["D-01"]["guard"] == "merged"
    assert "합본 파일 합본.pdf 2쪽에 있을 수 있음" in j["D-01"]["reason"]
    # a named paper whose title opens a later page of a file
    assert j["D-02"]["verdict"] == "defer" and j["D-02"]["guard"] == "merged"
    assert j["D-02"]["reason"] == "입주민 동의서 없음 · 합본 파일 합본.pdf 3쪽에 있을 수 있음 · 원문 확인"
    # none of the searched papers submitted: absent (no page to cite); the merged file holds it
    assert j["T-01"]["verdict"] == "defer" and j["T-01"]["guard"] == "merged"


def test_named_paper_found_by_a_scanned_title_or_hidden_by_an_unread_file(home):
    make_pack([check("D-01", "doc_present", {"doc": "consent"}, docs=["consent"])], doc_names=CONSENT)
    cid = store.create_case("2026-7106", "가상", "test")
    doc(cid, "scan01.pdf", "other", [(1, "입주민 동의서", False), (1, "동의함", False)])
    j = judged(cid)["D-01"]
    assert j["verdict"] == "defer" and j["guard"] == "scan"  # found only by text read from a scan
    cid2 = store.create_case("2026-7107", "가상", "test")
    doc(cid2, "행사계획서.pdf", "plan", ["행사계획서"])
    doc(cid2, "첨부2.pdf", "other", [], parse_ok=0)
    j2 = judged(cid2)["D-01"]
    assert j2["verdict"] == "defer" and j2["guard"] == "scan"
    assert j2["reason"] == "입주민 동의서 없음 · 제출 필요 · 첨부2 파일을 읽지 못함 · 원본 파일 확인"
    cid3 = store.create_case("2026-7108", "가상", "test")
    doc(cid3, "행사계획서.pdf", "plan", ["행사계획서"])
    j3 = judged(cid3)["D-01"]
    assert (j3["verdict"], j3["reason"], j3["absent"]) == ("supplement", "입주민 동의서 없음 · 제출 필요", ["consent"])
    # the case's missing papers name it by its label (refresh computes them)
    from docassist import pipeline

    pipeline.refresh_case(cid3, background=False)
    assert {"doc_type": "consent", "label": "입주민 동의서"} in store.get_case(cid3)["meta"]["missing_docs"]


def test_a_model_item_over_a_named_paper(home):
    make_pack([{"id": "M-01", "title": "동의서 내용", "method": "model", "question": "대표자가 확인하였는가?",
                "evidence": ["동의"], "docs": ["consent"]}], doc_names=CONSENT)
    cid = store.create_case("2026-7110", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["행사계획서"])
    j = judged(cid)["M-01"]
    assert (j["verdict"], j["reason"], j["absent"]) == ("supplement", "입주민 동의서 없음 · 제출 필요", ["consent"])
    doc(cid, "대표자 확인서.pdf", "other", ["대표자 확인서", "동의함"])
    j = judged(cid)["M-01"]
    assert j["verdict"] == "defer" and j["absent"] == [] and j["method"] == "model"  # the model is asked (offline)


def test_disabled_items_are_not_judged_and_unreviewed_items_are_marked(home):
    make_pack([check("D-01", "doc_present", {"doc": "plan"}, reviewed=False),
               check("D-02", "doc_present", {"doc": "insurance"}, enabled=False),
               {"id": "M-01", "title": "모델 항목", "method": "model", "question": "확인되는가?", "evidence": ["계획"],
                "docs": ["plan"], "reviewed": False}])
    cid = store.create_case("2026-7109", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["행사계획서"])
    j = judged(cid)
    assert set(j) == {"D-01", "M-01"}
    assert j["D-01"]["unreviewed"] is True and j["M-01"]["unreviewed"] is True
    assert [i["id"] for i in judge.load_criteria()["items"]] == ["D-01", "M-01"]


@pytest.mark.parametrize("item, words", [
    ({"check": "unknown_kind", "params": {}}, "모르는 확인 방법"),
    ({"check": "number_at_least", "params": {"value": 1, "unit": "명"}}, "«찾을 말» 값이 없습니다"),
    ({"check": "number_at_least", "params": {"label": ["인원"], "value": 1, "unit": "kg"}}, "단위를 다시 고르세요"),
    ({"check": "number_at_least", "params": {"label": ["인원"], "value": "많이", "unit": "명"}}, "숫자만 적으세요"),
    ({"check": "doc_present", "params": {"doc": "passport"}}, "서류 목록에서 다시 고르세요"),
    ({"check": "text_present", "params": {}}, "찾을 말을 하나 이상 적으세요"),
    ({"check": "ratio_at_least", "params": {"of": ["운영요원"], "per": ["참가 인원"], "per_count": 0}}, "1 이상의 정수"),
    ({"check": "text_present", "params": {"any": ["안전"], "typo": 1}}, "쓰지 않는 조건(typo)"),
])
def test_invalid_params_are_told_in_korean(item, words):
    why = checks.problem({"id": "X-01", "method": "check", **item}, {})
    assert why and words in why and "Error" not in why


def test_a_pack_table_with_invalid_params_stops_judging_with_a_next_step(home):
    pid = make_pack([check("N-01", "number_at_least", {"label": ["인원"], "value": 1, "unit": "명"})])
    path = criteria_pack.packs_dir() / pid / "table.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("unit: 명", "unit: kg"), encoding="utf-8")
    judge.load_criteria.cache_clear()
    with pytest.raises(judge.CriteriaError) as e:
        judge.load_criteria()
    msg = str(e.value)
    assert "«검토 기준» 화면에서" in msg and "N-01" in msg and "Error" not in msg and "criteria 폴더" not in msg


def test_value_after_reads_units_near_the_label():
    assert checks.value_after(": 120명", "명") == (120.0, "120명")
    assert checks.value_after(" 1억 5천만 원", "원")[0] == 150_000_000
    assert checks.value_after("(1인당) 대인 배상", "명") is None   # «1인당» is no count
    assert checks.value_after(" 3일차 일정", "일") is None
    assert checks.value_after(" | 45", "명") == (45.0, "45")        # a cell holding only the number
    far = " 기준은 아래 별표에서 따로 정하되 행사 전에 최소한 2시간"  # the number is too far from the label
    assert far.index("2") > checks.NEAR and checks.value_after(far, "시간") is None
    assert checks.fmt(90_000_000, "원") == "9천만 원" and checks.fmt(2.5, "시간") == "2.5시간"
