"""S3: regression tests for the errors the evaluation set found (one test per fix, general behaviour).

1. PDF plans with «□» bullets: the PDF layout analysis labels every «□ label: value» line a heading, and
   extraction skipped headings, so the head count, the period, the 현장 책임자 and the setup section were lost
   (D-01 and D-02 became 보완 필요 on complete cases).
1b. The same mislabelled kinds were stored, so the model judge's evidence passage ended at the next
   «heading» and held one line only (A-01/C-04 판단 유보 on those cases). The corrected kinds are stored.
2. A-03 compared the schedule with the application when the plan was missing and returned 충족
   (a case without the plan); the item compares the plan, a required document.
3. Model items whose documents were all missing went to the model (판단 유보 without a model) although
   a missing required document is 보완 필요 by the shared verdict policy (A-01 and C-04 without the plan).
"""

from __future__ import annotations

import pytest

from docassist import extract, judge, model_judge, rules
from docassist.models import FieldValue, Judgment, Verdict


def _doc(doc_type: str) -> dict:
    return {"id": "d1", "doc_type": doc_type, "filename": f"{doc_type}.pdf", "file_type": "pdf"}


def _blocks(*items: tuple) -> list[dict]:
    """(kind, text[, page]) -> store-like block rows."""
    return [{"id": i, "doc_id": "d1", "page": it[2] if len(it) > 2 else 1, "seq": i, "kind": it[0], "text": it[1],
             "table": None, "bbox": None} for i, it in enumerate(items, start=1)]


def _vals(values, key):
    return [v.value for v in values if v.key == key]


# ---- 1. bullet-led headings are content --------------------------------------------

PDF_PLAN = _blocks(
    ("heading", "행사계획서"),
    ("list", "1. 행사 개요"),
    ("heading", "□ 참가 대상: 시민 누구나"),
    ("heading", "□ 참가 인원: 60명"),
    ("heading", "□ 행사 기간: 2026-11-04 ~ 2026-11-05(2일간)"),
    ("heading", "□ 행사 장소: 가상시 강변광장"),
    ("heading", "4. 시설물 설치 계획", 2),
    ("heading", "□ 설치 위치: 강변광장 북측, 무대 1동과 천막 4동", 2),
    ("heading", "□ 철거는 마지막 날 18:00까지 마침", 2),
    ("heading", "5. 운영요원 배치", 2),
    ("heading", "□ 운영요원 2명(응급처치 교육 이수자 포함), 안전요원 1명", 2),
    ("heading", "□ 현장 책임자: 김●● 010-****-****", 2),
    ("heading", "6. 안전관리 계획", 2),
    ("heading", "□ 비상 연락망 구성, 응급 조치 담당자 지정", 2),
)


def test_bullet_led_pdf_headings_yield_values():
    vals = extract.extract_document(_doc("plan"), PDF_PLAN)
    assert _vals(vals, "participants") == ["60"]
    assert _vals(vals, "target") == ["시민 누구나"]
    assert _vals(vals, "period_start") == ["2026-11-04"] and _vals(vals, "period_end") == ["2026-11-05"]
    assert _vals(vals, "venue") == ["가상시 강변광장"]
    assert _vals(vals, "manager_name") == ["김●●"]
    assert _vals(vals, "safety_staff_count") == ["1"]


def test_setup_section_from_pdf_headings_stops_at_next_title():
    vals = extract.extract_document(_doc("plan"), PDF_PLAN)
    setup = [v for v in vals if v.key == "setup_plan"]
    assert len(setup) == 1
    assert "설치 위치" in setup[0].value and "철거는 마지막 날 18:00" in setup[0].value
    assert "운영요원 2명" not in setup[0].value and "비상 연락망" not in setup[0].value
    assert setup[0].page == 2


@pytest.mark.parametrize("kind, text, title", [
    ("heading", "4. 시설물 설치 계획", True),
    ("heading", "시설물 설치 계획", True),
    ("list", "1. 행사 개요", True),
    ("heading", "□ 설치 위치: 잔디광장 북측", False),
    ("heading", "참가 인원: 60명", False),
    ("heading", "○ 철거 18:00", False),
    ("list", "1. 행사 전 안전교육을 실시한다.", False),
    ("list", "가. 행사계획서 1부\n나. 행사일정표 1부", False),
    ("paragraph", "시설물 설치 계획", False),
])
def test_section_titles(kind, text, title):
    assert extract.is_section_title({"kind": kind, "text": text}) is title


def test_hwpx_style_headings_unchanged():
    """Real headings (HWPX) still open and close sections; their paragraphs are the section lines."""
    blocks = _blocks(("heading", "시설물 설치 계획"), ("paragraph", "□ 설치 위치: 잔디광장 북측, 무대 1동과 천막 6동"),
                     ("paragraph", "□ 철거는 마지막 날 18:00까지 마침"), ("heading", "안전관리 계획"),
                     ("paragraph", "□ 비상 연락망 구성"))
    setup = [v for v in extract.extract_document(_doc("plan"), blocks) if v.key == "setup_plan"]
    assert len(setup) == 1 and "철거" in setup[0].value and "비상" not in setup[0].value


# ---- 2 and 3. missing plan --------------------------------------------------------------

def _ctx(values: dict[tuple[str, str], str], docs: tuple[str, ...]) -> judge.CaseContext:
    ids = {d: f"d_{d}" for d in ("plan", "application", "schedule", "staffing", "insurance", "qualification", "safety")}
    fields = [FieldValue(key=k, value=v, raw=v, doc_id=ids[dt], page=1, snippet=f"{k}: {v}", confidence=0.9,
                         doc_type=dt, filename=f"{dt}.pdf") for (k, dt), v in values.items()]
    documents = [{"id": ids[d], "doc_type": d, "filename": f"{d}.pdf"} for d in docs]
    return judge.CaseContext(case={"id": "c_x"}, documents=documents, fields=fields, criteria=judge.load_criteria())


def _item(item_id: str) -> dict:
    return next(i for i in judge.load_criteria()["items"] if i["id"] == item_id)


PERIOD = {("period_start", "application"): "2026-11-18", ("period_end", "application"): "2026-11-19",
          ("period_start", "schedule"): "2026-11-18", ("period_end", "schedule"): "2026-11-19"}


def test_a03_needs_the_plan_even_when_the_application_states_the_period(home):
    j = rules.RULES["schedule_matches_plan"](_ctx(PERIOD, ("application", "schedule")), _item("A-03"))
    assert (j.verdict, j.reason) == (Verdict.SUPPLEMENT, "행사계획서 없음 · 제출 필요")
    j = rules.RULES["schedule_matches_plan"](_ctx({}, ("application",)), _item("A-03"))
    assert j.reason == "행사계획서·행사일정표 없음 · 제출 필요"


def test_a03_still_compares_when_both_documents_exist(home):
    values = {**PERIOD, ("period_start", "plan"): "2026-11-18", ("period_end", "plan"): "2026-11-20"}
    j = rules.RULES["schedule_matches_plan"](_ctx(values, ("plan", "application", "schedule")), _item("A-03"))
    assert j.verdict == Verdict.MISMATCH


def test_model_item_without_any_of_its_documents_is_supplement_without_the_model(home, monkeypatch):
    def boom(ctx, item):
        raise AssertionError("the model must not be asked")

    monkeypatch.setattr(model_judge, "evaluate", boom)
    ctx = _ctx(PERIOD, ("application", "schedule", "staffing", "insurance"))
    for item_id in ("A-01", "C-04"):
        j = judge.evaluate_item(ctx, _item(item_id))
        assert (j.verdict, j.method, j.reason) == (Verdict.SUPPLEMENT, "rule", "행사계획서 없음 · 제출 필요"), item_id
        assert j.area == _item(item_id)["area"]


def test_model_item_with_one_of_its_documents_still_asks_the_model(home, monkeypatch):
    asked = []

    def fake(ctx, item):
        asked.append(item["id"])
        return Judgment(item_id=item["id"], title=item["title"], verdict=Verdict.DEFER, method="model", reason="x")

    monkeypatch.setattr(model_judge, "evaluate", fake)
    ctx = _ctx({}, ("application", "schedule", "safety"))   # plan missing, separate safety plan submitted
    assert judge.evaluate_item(ctx, _item("C-04")).method == "model"
    assert asked == ["C-04"]


# ---- 1b. corrected kinds are stored, so evidence passages keep their section --------------

def test_ingest_stores_corrected_kinds_and_model_passages_keep_the_section(home):
    from docassist import store
    from docassist.models import Block, Evidence

    cid = store.create_case("2026-0001", "t", "t")
    did = store.add_document(cid, filename="plan.pdf", doc_type="plan")
    blocks = [Block(1, 1, "heading", "행사계획서"), Block(1, 2, "list", "6. 안전관리 계획"),
              Block(1, 3, "heading", "□ 비상 연락망 구성, 응급 조치 담당자 지정"),
              Block(1, 4, "heading", "□ 사고 발생 시 즉시 보고"), Block(1, 5, "heading", "7. 구청 협의"),
              Block(1, 6, "heading", "□ 구청장 승인")]
    store.replace_blocks(did, [{"page": b.page, "seq": b.seq, "kind": b.kind, "text": b.text, "table": None,
                                "bbox": None} for b in blocks])
    extract.record_block_styles(did, blocks)
    stored = store.list_blocks(did)
    assert [b["kind"] for b in stored] == ["heading", "heading", "paragraph", "paragraph", "heading", "paragraph"]
    assert [b.kind for b in blocks] == [b["kind"] for b in stored]   # the caller's blocks agree with the store
    head = stored[1]
    passage = model_judge._passage(Evidence(doc_id=did, filename="plan.pdf", page=1, snippet=head["text"],
                                            block_id=head["id"]))
    assert "비상 연락망" in passage and "사고 발생" in passage and "구청장" not in passage


@pytest.mark.parametrize("kind, text, expected", [
    ("heading", "□ 참가 인원: 60명", "paragraph"),
    ("heading", "참가 인원: 60명", "paragraph"),
    ("heading", "줄 하나\n줄 둘", "paragraph"),
    ("heading", "행사계획서", "heading"),
    ("list", "3. 프로그램 내용", "heading"),
    ("list", "1. 행사 전 안전교육을 실시한다.", "list"),
    ("paragraph", "□ 비상 연락망", "paragraph"),
])
def test_layout_kind(kind, text, expected):
    assert extract.layout_kind(kind, text) == expected
