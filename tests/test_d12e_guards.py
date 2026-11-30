"""D12 review fixes, round 5, code guards. Each test reproduces a finding of the adversarial confirmation
reviews of the code (reviewer A 1-3, 5-7, 10; reviewer B 1-3, 5-7; probes s1, s1b, s1c, s1d, u1, u3, u3b, g1, t1)
and checks a nearby case it must not break. Fictional data only.

  H-1  D-02 reads the complete answer (suffixed labels, next cell or block, continuation lines, box answers); only an
       unambiguous yes is yes, a clear negative is no, everything else is 판단 유보
  H-2  an unreadable document is never superseded implicitly
  H-3  unread state is recorded at parse time per page and per document; any kordoc code not known benign is text loss
  H-4  every OCR line counts, punctuation included
  H-6  insurance-record identity needs resolved values
  H-7  equivalence folds only spacing, dashes and middle dots; a scanned reading contained in the typed one agrees
  H-8  every participant group is recognised; harmless bullets and qualifiers are not marks
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from docassist import extract, judge, kordoc_bridge, llm, opinion, pipeline, rules, store

from .d12b_util import add_doc, by_item, use_table
from .test_s2a_llm import offline_client

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


def _extract_and_judge(cid: str) -> dict[str, dict]:
    store.replace_fields(cid, [v.to_dict() for v in extract.extract_case(cid)])
    judge.run_case(cid)
    return by_item(cid)


# ---- H-1: D-02 reads the complete answer, as amended by I-1: the default is inverted ------------
#
# The round-5 lines of both reviews with their an earlier revision outcome. «no» (보완 필요) only for a whole negative token or a tick
# on the negative option; «yes» only for a whole affirmative answer in an unambiguous place; everything else «hold»
# (판단 유보 «구청 협의 답을 확정하지 못함 · 원문 확인»). Lead decision I-1a added completion sentences without a colon
# («구청장 승인 받음»: yes) and their whole-line negatives («구청장 승인 못 받음»: no); (J-1) only allowed
# shapes bound to the act are yes and no sentence is no, and a column layout holds only with nothing beside the
# answer (J-2). The new cases of the round-6 reviews are in test_d12f_d02.py, of the round-7 reviews in
# test_d12g_d02.py.
NEGATIVE = [
    # reviewer A 1
    ("구청 협의: 완료하지 않음", "hold"),              # an earlier revision: no; a negative sentence is no whole negative token
    ("구청 협의: □완료 ■미완료", "no"),
    ("구청 협의 완료 여부 | 미완료", "no"),
    ("구청 협의: 완료\n아님", "hold"),                 # an earlier revision: no
    # reviewer B 1 (s1, s1d)
    ("구청 협의 완료 여부: 미정", "hold"),             # an earlier revision: no
    ("구청 협의 완료 여부: X", "no"),
    ("구청 협의 완료 여부: □ 예 ■ 아니오", "no"),
    ("구청 협의 완료일: 미정", "hold"),               # an earlier revision: no
    ("구청 협의 완료되지 않음", "hold"),              # an earlier revision: no; I-1: hold; I-1a: no; J-1: hold
    ("구청장 승인 완료하지 못함", "hold"),             # an earlier revision: no; I-1: hold; I-1a: no; J-1: hold
    ("구청 협의 완료(예정)", "hold"),                 # an earlier revision: no
    ("구청 협의: [ ] 완료 [V] 미완료", "no"),
    ("구청 협의 완료 여부 | 미정", "hold"),            # an earlier revision: no
    ("구청 협의 여부 | 아니오", "no"),
    ("구청 협의 여부: □예 ■아니오", "no"),
    ("구청 협의: 미완료", "no"),
    # s1b
    ("구청장 동의서 제출 예정", "hold"),              # an earlier revision: no
    ("구청장 동의서: 미제출", "hold"),               # an earlier revision: no («구청장 동의서» is no consultation label)
    # what still has to be done
    ("구청장 승인 받아야 함", "hold"),               # an earlier revision: no
    ("구청 협의: 완료해야 함", "hold"),              # an earlier revision: no
    ("구청 협의: 완료 안 됨", "hold"),               # an earlier revision: no
    ("구청장 승인 못 받음", "hold"),                 # an earlier revision: no; I-1: hold; I-1a: no; J-1: hold
]
HELD = [
    ("구청 협의 완료 여부:", "hold"),                 # an empty form field
    ("구청장 승인 확인란: (미기재)", "hold"),          # «확인란» is the label, «(미기재)» no answer
    ("구청 협의 완료 시 제출 예정", "hold"),
    ("구청 협의 결과: 이상 없음", "hold"),
    ("구청 협의 여부: 예, 아니오", "hold"),            # both printed options, none chosen
    ("구청 협의: 완료/미완료", "hold"),
    ("구청 협의: □완료 □미완료", "hold"),             # boxes, nothing ticked
    ("구청 협의: ■완료 ■미완료", "hold"),             # several ticked
    ("구청 협의: 완료 미완료", "hold"),     # symbol-font marks
    ("구청 협의: 2026. 9. 1.", "hold"),              # a date under a label that is not «…일/일자»
    ("구청 측 협의: 2026. 9. 1. 협의", "hold"),
]
# The round-5 «yes» lines (reviewer B 6, s1c and the controls). I-1 usability cost: 4 of these 26 held under I-1a (7 under
# the strict I-1 of the first an earlier revision pass), 6 (J-1, J-2).
AFFIRMATIVE = [
    ("구청장 승인: 승인", "yes"),
    ("구청장 승인: 득", "yes"),
    ("구청 협의 여부: 예", "yes"),
    ("구청 협의 여부: 협의함", "yes"),
    ("구청장 동의 여부 : 동의", "yes"),
    ("구청장 승인일: 2026. 9. 1.", "yes"),             # on or before the document's date (here: today)
    ("구청 협의 일자: 2026. 9. 1.", "yes"),
    ("구청 협의 결과: 적합", "yes"),
    ("구청 협의 여부 | 예", "yes"),
    ("구분 | 구청 협의 | 현장 책임자\n여부 | 완료 | 김민수", "hold"),   # J-2: something beside the answer
    ("구청 협의 | 2026. 9. 1. 완료", "hold"),           # cost: a date and a word are not one token
    ("구청장 승인 | 승인", "yes"),
    ("구청장 동의서 첨부", "hold"),                    # cost: a sentence, no label and answer
    ("구청 협의: 완료함", "yes"),
    ("구청 협의: ■완료 □미완료", "yes"),
    ("구청 협의 여부: ■예 □아니오", "yes"),
    ("구청장 승인(결재) 여부: 승인", "yes"),
    ("구청장 승인 여부 | 완료", "yes"),
    ("구청 협의: 완료", "yes"),
    ("구청장 승인 및 현장 책임자 배치 협의 완료", "yes"),      # I-1a: the evaluation set's completion sentence
    ("구청장과 협의하여 승인 받음", "hold"),             # I-1a: yes; J-1: no allowed shape
    ("구청 협의: O", "yes"),
    ("구청 협의 완료: 2026. 9. 1.", "hold"),           # cost: a date under a label that is not «…일/일자»
    ("구청장 승인 받음", "yes"),                       # I-1a: a completion sentence
    ("구청장 승인: 승인 (O)", "yes"),                  # the «O» inside its mark ticks «승인»
    ("구청 협의: 완료\n안전 교육 실시", "hold"),         # cost: the next line may continue the answer
]


def _outcome(line: str) -> str:
    kinds = [k for k, _ in rules.consult_kinds(line)]
    answered = [k for k in kinds if k != "label"]
    if answered and all(k == "yes" for k in answered):
        return "yes"
    if answered and all(k == "no" for k in answered):
        return "no"
    return "hold"


@pytest.mark.parametrize("line, outcome", NEGATIVE + HELD + AFFIRMATIVE)
def test_the_complete_answer_decides_the_kind(line, outcome):
    """Unit layer: the reader on one block of text (« | » separates cells, a line break separates rows/lines)."""
    assert _outcome(line) == outcome, (line, rules.consult_kinds(line))


def test_the_usability_cost_of_the_inverted_default():
    """I-1 asks how many round-5 «yes» lines now hold: 6 of 26 (4 under I-1a: a date and a word in one
    cell, a sentence that ends with no completion predicate, a date under «완료:», a next line that may continue the
    answer; J-1 and J-2 add «구청장과 협의하여 승인 받음» and the «구분» column table); the strict I-1 held 7. No round-5 line
    moved towards a more definite verdict: 14 of the 22 «no» lines changed, to 판단 유보 (11 under I-1a, 14 under the
    strict I-1), and none of the held ones."""
    held = [line for line, o in AFFIRMATIVE if _outcome(line) == "hold"]
    assert len(AFFIRMATIVE) == 26 and len(held) == 6, held
    assert sum(1 for line, o in NEGATIVE if _outcome(line) == "hold") == 14
    assert all(_outcome(line) == "hold" for line, o in HELD)


def _consult_case(texts: list[str] | str, ocr_from: str | None = None, extra: list[str] | None = None,
                  bboxes: list[dict | None] | None = None, tables: list[list[list[str]] | None] | None = None,
                  file_type: str = "pdf") -> dict:
    """D-02 through blocks -> extract -> judge: a plan with a typed manager name and the given blocks."""
    use_table(keep={"D-02"})
    cid = store.create_case("2026-9877", "가상 구청 협의", "test")
    did = store.add_document(cid, filename=f"행사계획서.{file_type}", doc_type="plan", parse_ok=1, page_count=1,
                             file_type=file_type, parse_rev=pipeline.PARSE_REV)
    lines = [texts] if isinstance(texts, str) else list(texts)
    head = ["행사 유형: 일반단체 야외형", "현장 책임자: 김민수", *(extra or [])]
    blocks = []
    for i, t in enumerate(head):
        blocks.append({"page": 1, "seq": i + 1, "kind": "paragraph", "text": t, "table": None, "bbox": None,
                       "styled": True})
    for j, t in enumerate(lines):
        spans = [[t.index(ocr_from), t.index(ocr_from) + len(ocr_from)]] if ocr_from and ocr_from in t else None
        table = (tables or [None] * len(lines))[j]
        blocks.append({"page": 1, "seq": len(head) + j + 1, "kind": "table" if ("|" in t or table) else "paragraph",
                       "text": t, "table": table, "bbox": (bboxes or [None] * len(lines))[j], "styled": True,
                       "ocr_spans": spans})
    store.replace_blocks(did, blocks)
    return _extract_and_judge(cid)["D-02"]


VERDICT = {"yes": ("met", None), "no": ("supplement", None), "hold": ("defer", None)}


@pytest.mark.parametrize("line, outcome", NEGATIVE + HELD + AFFIRMATIVE)
def test_the_complete_answer_decides_d02_end_to_end(home, line, outcome):
    """Real path (blocks -> extract -> judge): every round-5 line in its an earlier revision direction."""
    j = _consult_case(line)
    assert (j["verdict"], j["guard"]) == VERDICT[outcome], (line, j["reason"])
    if outcome == "no":
        assert "구청 협의 안 됨" in j["reason"]
    elif outcome == "hold":
        assert j["reason"].endswith("구청 협의 답을 확정하지 못함 · 원문 확인"), j["reason"]


def test_table_answer_cell_read_by_ocr_holds(home):
    """reviewer A 1: the evidence span stopped before the answer cell, so an OCR-read «미완료» never held the item."""
    line = "구청 협의 완료 여부 | 미완료"
    j = _consult_case(line, ocr_from="미완료")
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]
    assert any(e["ocr"] for e in j["evidence"])
    j = _consult_case("구청 협의 완료 여부 | 완료", ocr_from="완료")  # an OCR-read «yes» holds too
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]
    j = _consult_case("구청 협의 완료 여부 | 완료")  # nearby: typed
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]


def test_answer_on_the_next_line_read_by_ocr_holds(home):
    """An empty label takes a whole answer token from the next line; the evidence span covers it, so OCR there holds
    the item. A line that continues a non-empty answer makes it no whole token (판단 유보, OCR or not)."""
    j = _consult_case("구청 협의:\n완료", ocr_from="완료")
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]
    j = _consult_case("구청 협의:\n완료")  # nearby: typed
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]
    j = _consult_case("구청 협의: 완료\n아님", ocr_from="아님")
    assert j["verdict"] == "defer", j["reason"]


def test_real_table_cells_are_read_like_the_text():
    """A kordoc table block (cells kept in `table`): the label cell's answer is the cell its layout pairs it with, the
    cell to the right in a row layout, the cell below in a column layout (a header row over answer rows), with the
    consultation header in the first column as well as behind a «구분» column; neighbouring headers that name
    another consent or approval never answer; an ambiguous orientation answers nothing (reviewer A, reviewer B: the earlier
    tables always started with «구분», so the label was never in column 0)."""
    def kinds(cells):
        return [k for k, _ in rules.consult_kinds(kordoc_bridge._table_text(cells), table=cells)]  # noqa: SLF001

    # an earlier revision (J-2): a column layout holds only when nothing stands beside the answer; these were no / yes / label
    assert kinds([["구분", "구청 협의", "현장 책임자"], ["여부", "미완료", "김민수"]]) == ["doubt"]
    assert kinds([["구청 협의 완료 여부", "완료"], ["구청장 승인 여부", "미완료"]]) == ["yes", "no"]
    assert kinds([["구청장 승인", "입주민 동의"], ["미승인", "완료"]]) == ["doubt"]          # label in column 0
    assert kinds([["구청장 승인", "입주민 동의"], ["승인", "완료"]]) == ["doubt"]
    assert kinds([["구청 협의 여부", "대표자 동의 여부"], ["미완료", "완료"]]) == ["doubt"]
    assert kinds([["구분", "구청 협의 여부", "차량 승인 여부"], ["결과", "-", "완료"]]) == ["doubt"]
    assert kinds([["구청 협의", "완료"], ["미완료", "비고"]]) == ["doubt"]                # right and below both answer
    assert kinds([["구분", "구청 협의"], ["", "미완료"]]) == ["no"]                     # nothing beside: still read
    assert kinds([["구청장 승인"], ["승인"]]) == ["yes"]


def test_table_block_with_cells_end_to_end(home):
    for cells, verdict in (([["구분", "구청 협의", "현장 책임자"], ["여부", "완료", "김민수"]], "defer"),  # J-2 (was met)
                           ([["구청 협의", "현장 책임자"], ["완료", "김민수"]], "defer"),                # J-2 (was met)
                           ([["구청장 승인", "입주민 동의"], ["미승인", "완료"]], "defer"),        # J-2 (was supplement)
                           ([["구청장 승인", "입주민 동의", "보험 가입"], ["", "완료", "완료"]], "defer"),
                           ([["구청 협의", "현장 책임자"], ["완료", ""]], "met"),
                           ([["구분", "구청장 승인"], ["", "미승인"]], "supplement")):
        j = _consult_case(kordoc_bridge._table_text(cells), tables=[cells])  # noqa: SLF001
        assert (j["verdict"], j["guard"]) == (verdict, None), (cells, j["reason"])
    cells = [["구분", "구청 협의"], ["", "미완료"]]
    j = _consult_case(kordoc_bridge._table_text(cells), tables=[cells], ocr_from="미완료")  # noqa: SLF001
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]


def _bb(x: float, y: float, w: float = 120, h: float = 12) -> dict:
    return {"page": 1, "x": x, "y": y, "width": w, "height": h}


@pytest.mark.parametrize("answer, verdict", [("완료", "met"), ("미완료", "supplement"), ("예", "met"),
                                             ("아니오", "supplement")])
def test_label_and_answer_in_separate_blocks_by_position(home, answer, verdict):
    """reviewer A (usability): a label and its answer in separate blocks were not associated. The answer is the block to
    the right of the label, or right below it."""
    right = _consult_case(["구청 협의 완료 여부", answer], bboxes=[_bb(72, 600), _bb(230, 601, 40)])
    assert right["verdict"] == verdict, right["reason"]
    below = _consult_case(["구청 협의 완료 여부", answer], bboxes=[_bb(72, 600), _bb(80, 586, 40)])
    assert below["verdict"] == verdict, below["reason"]


@pytest.mark.parametrize("box", [
    _bb(300, 200, 40),    # far below (round 5)
    _bb(470, 600, 40),    # on the same line but further than 150 pt to the right (reviewer B 1 b: another column)
    _bb(72, 560, 40),     # two lines down, not the next line
])
def test_a_block_far_away_is_no_answer(home, box):
    j = _consult_case(["구청 협의 완료 여부", "완료"], bboxes=[_bb(72, 600), box])
    assert (j["verdict"], j["guard"]) == ("defer", None), j["reason"]


def test_the_next_form_line_is_no_answer(home):
    """reviewer B 1 (b): the block right below an empty field is the next item of the form, not its answer."""
    j = _consult_case(["구청 협의 여부:", "천막 안전 점검 완료"], bboxes=[_bb(72, 600, 100), _bb(72, 584, 140)])
    assert (j["verdict"], j["guard"]) == ("defer", None), j["reason"]
    j = _consult_case(["구청 협의 여부:", "완료"], bboxes=[_bb(72, 600, 100), _bb(72, 584, 40)])  # nearby: the answer
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]


def test_next_block_answer_without_positions(home):
    """HWPX paragraphs carry no position: the next block answers an empty label only when it is a whole answer
    token; an empty field followed by another item stays empty (reviewer B 1 b)."""
    j = _consult_case(["구청 협의 여부:", "예"], file_type="hwpx")
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]
    j = _consult_case(["구청 협의 여부:", "아니오"], file_type="hwpx")
    assert (j["verdict"], j["guard"]) == ("supplement", None), j["reason"]
    for nxt in ("입주민 동의서 제출", "현장 책임자: 김민수", "안전 교육 실시 완료"):
        j = _consult_case(["구청 협의 여부:", nxt], file_type="hwpx")
        assert (j["verdict"], j["guard"]) == ("defer", None), (nxt, j["reason"])


def test_a_section_title_never_takes_the_next_block_as_its_answer(home):
    """«7. 구청 협의» is a title, not a field: the sentence below it is not its answer."""
    j = _consult_case(["현장 책임자 2명 배치 예정"], extra=["7. 구청 협의"])
    assert (j["verdict"], j["guard"]) == ("defer", None)
    j = _consult_case(["구청 협의: 완료"], extra=["7. 구청 협의"])
    assert (j["verdict"], j["guard"]) == ("met", None)


def test_a_doubtful_statement_holds_a_yes_elsewhere(home):
    j = _consult_case(["구청 협의 여부: 예, 아니오"], extra=["구청장 승인: 완료"])
    assert (j["verdict"], j["guard"]) == ("defer", None)
    j = _consult_case(["구청 협의: 2026. 9. 1."], extra=["구청장 승인: 완료"])  # other wording is mixed too
    assert (j["verdict"], j["guard"]) == ("defer", None), j["reason"]
    j = _consult_case(["구청장 승인일:"], extra=["구청장 승인: 완료"])  # an empty field does not undo the yes
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]


# ---- H-2: an unreadable document is never superseded implicitly (reviewer B 2, probes u3, u3b) -------------------------

def _stored(cid: str, folder: Path, name: str, dt: str, lines: list[str], ok: int = 1) -> str:
    p = folder / name
    p.write_bytes(b"fictional")
    did = store.add_document(cid, filename=name, doc_type=dt, parse_ok=ok, page_count=1 if ok else 0,
                             file_type=name.rsplit(".", 1)[1], stored_path=str(p),
                             parse_rev=pipeline.PARSE_REV if ok else None)
    store.replace_blocks(did, [{"page": 1, "seq": i + 1, "kind": "paragraph", "text": t, "table": None, "bbox": None,
                                "styled": True} for i, t in enumerate(lines)])
    return did


def _supplement_over_annex(monkeypatch, tmp_path, supplement: str, keep: set[str]) -> tuple[str, dict, dict]:
    """u3/u3b: a readable plan, an unreadable plan annex (DRM or password), a supplement with a revised plan; real
    add_supplement with the engine replaced by a fixed reading."""
    from docassist.models import Block, ParsedDoc

    use_table(keep=keep)
    cid = store.create_case("2026-9906", "가상 야외형", "test")
    src = tmp_path / "src"
    src.mkdir()
    _stored(cid, src, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 야외형", "행사 장소: 가상시민문화회관"])
    _stored(cid, src, "행사일정표.hwpx", "schedule", ["1일차 2026. 10. 14. 13:00~14:00 개회",
                                                   "3일차 2026. 10. 16. 10:00~11:00 폐회"])
    _stored(cid, src, "행사계획서.hwpx", "plan", ["행사 기간: 2026. 10. 14.~10. 16.", "행사 장소: 가상시민문화회관"])
    annex = _stored(cid, src, "행사계획서_붙임_저녁일정.hwp", "plan", [], ok=0)
    before = _extract_and_judge(cid)
    rev = src / supplement
    rev.write_bytes(b"fictional")
    monkeypatch.setattr(kordoc_bridge, "parse_many", lambda paths, timeout=600: {str(p): ParsedDoc(
        ok=True, file_type="hwpx", page_count=1, blocks=[
            Block(page=1, seq=1, kind="paragraph", text="행사 기간: 2026. 10. 14.~10. 16."),
            Block(page=1, seq=2, kind="paragraph", text="행사 장소: 가상시민문화회관")]) for p in paths})
    new = pipeline.add_supplement(cid, [rev], "보완자료")
    after = _extract_and_judge(cid)
    return annex, before, {"after": after, "new": store.get_document(new[0]), "cid": cid}


def test_a_supplement_does_not_hide_an_unreadable_annex(home, monkeypatch, tmp_path):
    """u3b: the revised plan superseded the unreadable annex because of file-name order; the gate went quiet and
    C-05 became «해당 없음» 충족 over a file nobody read."""
    annex, before, res = _supplement_over_annex(monkeypatch, tmp_path, "행사계획서_수정본.hwpx", {"C-05"})
    assert (before["C-05"]["verdict"], before["C-05"]["guard"]) == ("defer", "scan")
    cid, new = res["cid"], res["new"]
    assert store.get_document(new["supersedes"])["filename"] == "행사계획서.hwpx"  # the same stem, not the annex
    assert [d["filename"] for d in judge.unreadable_documents(cid)] == ["행사계획서_붙임_저녁일정.hwp"]
    c05 = res["after"]["C-05"]
    assert (c05["verdict"], c05["guard"]) == ("defer", "scan") and "행사계획서 파일을 읽지 못함" in c05["reason"]
    assert "unreadable" in [b["code"] for b in opinion.confirm_blockers(cid, {"items": []}, store.latest_judgments(cid))]


def test_a_supplement_hides_no_unreadable_file_for_d01(home, monkeypatch, tmp_path):
    """u3: the same shape with D-01 ended as a definite «행사계획서에 설치 관리 계획 없음»."""
    _, _, res = _supplement_over_annex(monkeypatch, tmp_path, "행사계획서_수정본.hwpx", {"D-01"})
    d01 = res["after"]["D-01"]
    assert (d01["verdict"], d01["guard"]) == ("defer", "scan") and "파일을 읽지 못함" in d01["reason"], d01["reason"]


@pytest.mark.parametrize("name", ["행사계획서_붙임_저녁일정_v2.hwp", "행사계획서_붙임_저녁일정(1).hwpx",
                                  "행사계획서_붙임_저녁일정_최종.hwpx", "행사계획서 붙임 저녁일정_재제출.hwpx"])
def test_a_supplement_with_the_same_stem_replaces_the_unreadable_file(home, monkeypatch, tmp_path, name):
    """Nearby: a readable copy of the same file (explicit revision words removed) supersedes it explicitly. Since
    an earlier revision (I-3) a date or a session number is no revision word: test_d12f_guards covers those."""
    annex, _, res = _supplement_over_annex(monkeypatch, tmp_path, name, {"C-05"})
    assert res["new"]["supersedes"] == annex
    assert judge.unreadable_documents(res["cid"]) == []
    assert (res["after"]["C-05"]["verdict"], res["after"]["C-05"]["guard"]) == ("met", None)


@pytest.mark.parametrize("name, stem", [
    ("행사계획서_수정본.hwpx", "행사계획서"), ("행사계획서(1).pdf", "행사계획서"), ("행사계획서_v2.hwp", "행사계획서"),
    ("행사계획서_최종_수정.hwpx", "행사계획서"), ("행사 계획서.hwpx", "행사계획서"),
    ("행사계획서_붙임_저녁일정.hwp", "행사계획서붙임저녁일정"), ("행사계획서_붙임.hwpx", "행사계획서붙임"),
    # an earlier revision: version_stem (the implicit replacement's looser stem) is gone (J-7); with the revision words of J-5 a date,
    # «재발급» and «final» name another document (they gave «행사계획서», «보험가입증명서», «plan»)
    ("행사계획서_2026-10-15.pdf", "행사계획서2026-10-15"), ("보험가입증명서_재발급.pdf", "보험가입증명서재발급"),
    ("Plan_Final(2).PDF", "planfinal"),
])
def test_version_stem(name, stem):
    assert pipeline.revision_stem(name) == stem


# ---- H-3: unread state is recorded at parse time, per page and per document (reviewer A 3, reviewer B 3; probe u1) -----------

def _bbox(y: float, page: int = 1) -> dict:
    return {"page": page, "x": 60, "y": y, "width": 300, "height": 14}


DAY = [
    {"type": "paragraph", "text": "1일차 2026. 10. 14. 13:00~14:00 개회", "pageNumber": 1, "bbox": _bbox(700)},
    {"type": "paragraph", "text": "2일차 2026. 10. 15. 09:00~12:00 걷기", "pageNumber": 1, "bbox": _bbox(680)},
    {"type": "paragraph", "text": "3일차 2026. 10. 16. 10:00~11:00 폐회", "pageNumber": 1, "bbox": _bbox(660)},
]
HWP_DAY = [{"type": "paragraph", "text": t["text"], "pageNumber": 1} for t in DAY]
HEADING_P2 = {"type": "paragraph", "text": "붙임 2. 저녁 일정(사진)", "pageNumber": 2, "bbox": _bbox(760, 2)}
QUALITY_2 = [{"page": 1, "textChars": 80}, {"page": 2, "textChars": 12, "needsOcr": False}]
IMG_P2 = {"type": "image", "text": "image_001.png", "pageNumber": 2}

UNREAD_SHAPES = {
    # r1 of round 4 (control): page 2 has no block; SKIPPED_IMAGE + OCR_FAILED name it
    "blank-looking page": dict(fileType="pdf", pageCount=2, blocks=DAY, pageQuality=[
        {"page": 1, "textChars": 80}, {"page": 2, "textChars": 0, "needsOcr": True, "ocrReason": "low_text"}],
        warnings=[{"page": 2, "code": "SKIPPED_IMAGE", "message": "이미지 크기 초과로 추출 생략 (8160×6120)"},
                  {"page": 2, "code": "OCR_FAILED", "message": "페이지 2 OCR 실패: OCR 페이지 2 타임아웃 (120초)"}]),
    # declared residual 1: page 2 has a typed heading; its photo region's OCR timed out
    "typed heading, page OCR failed": dict(
        fileType="pdf", pageCount=2, blocks=[*DAY, HEADING_P2], pageQuality=QUALITY_2,
        warnings=[{"page": 2, "code": "OCR_FAILED", "message": "페이지 2 OCR 실패: OCR 페이지 2 타임아웃 (120초)"}]),
    # reviewer A 3: a typed heading and a textless image block, OCR failed on the page
    "typed heading, textless image, OCR failed": dict(
        fileType="pdf", pageCount=2, blocks=[*DAY, HEADING_P2, IMG_P2], pageQuality=QUALITY_2,
        warnings=[{"page": 2, "code": "OCR_FAILED", "message": "페이지 2 OCR 결과 없음"}]),
    # the OCR engine could not start (document level); a large photo region on page 2 was not read
    "typed heading, OCR engine failed": dict(
        fileType="pdf", pageCount=2, blocks=[*DAY, HEADING_P2, IMG_P2], pageQuality=QUALITY_2,
        warnings=[{"code": "OCR_FAILED", "message": "OCR 실행 불가: 모델을 불러오지 못했습니다"},
                  {"page": 2, "code": "SKIPPED_IMAGE",
                   "message": "1개 이미지 영역에 추출 가능한 텍스트 없음 (그림/차트/도장 내용 누락 가능)"}]),
    # HWP: a section kordoc could not parse (its «page» is the section index)
    "hwp section lost": dict(fileType="hwp", pageCount=2, blocks=HWP_DAY,
                             warnings=[{"page": 2, "code": "PARTIAL_PARSE", "message": "섹션 2 파싱 실패: invalid record"}]),
    # HWPX: text of an unsupported control lost; a table skipped; an OLE object skipped
    "hwpx control text lost": dict(fileType="hwpx", pageCount=1, blocks=HWP_DAY, warnings=[
        {"page": 1, "code": "UNSUPPORTED_ELEMENT", "message": "미지원 제어 요소의 텍스트 손실: hp:ctrl"}]),
    "hwpx table skipped": dict(fileType="hwpx", pageCount=1, blocks=HWP_DAY, warnings=[
        {"code": "TRUNCATED_TABLE", "message": "테이블 크기 초과 (900x40) — 스킵"}]),
    "hwp OLE skipped": dict(fileType="hwp", pageCount=1, blocks=HWP_DAY, warnings=[
        {"page": 1, "code": "SKIPPED_OLE", "message": "스킵된 OLE 개체"}]),
    # HWPX: a pasted picture beside the text (DocAssist never OCRs pictures in HWP/HWPX), its size unknown
    "hwpx picture beside text": dict(fileType="hwpx", pageCount=1, blocks=[
        *HWP_DAY, {"type": "paragraph", "text": "저녁 일정은 아래 표와 같음", "pageNumber": 1},
        {"type": "image", "text": "image_001.png", "pageNumber": 1}]),
    # a code this version does not know: text loss (fail closed), with or without a page
    "unknown code on a page": dict(fileType="pdf", pageCount=1, blocks=DAY, pageQuality=[{"page": 1, "textChars": 80}],
                                   warnings=[{"page": 1, "code": "FUTURE_CODE", "message": "새 경고"}]),
    "unknown code without a page": dict(fileType="hwpx", pageCount=1, blocks=HWP_DAY,
                                        warnings=[{"code": "FUTURE_CODE", "message": "새 경고"}]),
    "warning without a code": dict(fileType="pdf", pageCount=1, blocks=DAY, pageQuality=[{"page": 1, "textChars": 80}],
                                   warnings=[{"page": 1, "message": "알 수 없는 경고"}]),
    # a PDF image on a page kordoc did not OCR: its size is unknown to DocAssist (kordoc reports none), so it counts;
    # e.g. a scanned column of 4.8% of the page that kordoc neither read nor reported (fixture mixed_two_column)
    "pdf image kordoc did not read": dict(fileType="pdf", pageCount=1, pageQuality=[{"page": 1, "textChars": 80}],
                                          blocks=[*DAY, {"type": "image", "text": "image_001.png", "pageNumber": 1}]),
    # an earlier revision (I-6, reviewer A residual 3): a page kordoc OCR'd only in regions; this picture may be one it skipped
    "pdf image on a page OCR'd in regions": dict(
        fileType="pdf", pageCount=1, pageQuality=[{"page": 1, "textChars": 80, "ocrApplied": True}],
        blocks=[*DAY, {"type": "image", "text": "image_001.png", "pageNumber": 1}],
        ocrLines=[{"pageNumber": 1, "width": 1785, "height": 2526, "scale": 3, "deskewAngle": 0, "regionsOnly": True,
                   "lines": []}]),
}
READ_SHAPES = {
    # benign codes: OCR ran, hidden text filtered (memos, tracked deletions, running headers), the page filter note
    "benign warnings": dict(fileType="pdf", pageCount=1, blocks=DAY, pageQuality=[{"page": 1, "textChars": 80}],
                            warnings=[{"code": "OCR_APPLIED", "message": "1개 페이지에 OCR 적용 (내장 PP-OCRv5)"},
                                      {"page": 1, "code": "HIDDEN_TEXT_FILTERED", "message": "3개 숨겨진 텍스트 요소 필터링됨"},
                                      {"code": "HIDDEN_TEXT_FILTERED", "message": "반복 러닝 헤더 2개 제거"},
                                      {"code": "PAGE_BOUNDARY_APPROXIMATE", "message": "pages 필터 섹션 단위 근사"}]),
    # a drawing shape without picture or text box (a line, a rectangle) is no unread content
    "hwpx decorative shape": dict(fileType="hwpx", pageCount=1, blocks=HWP_DAY,
                                  warnings=[{"page": 1, "code": "SKIPPED_IMAGE", "message": "스킵된 요소: line"}]),
    # a PDF image on a page kordoc rendered and read whole by OCR (what it read carries OCR provenance)
    "pdf image on a page kordoc read": dict(
        fileType="pdf", pageCount=1, pageQuality=[{"page": 1, "textChars": 80, "ocrApplied": True}],
        blocks=[*DAY, {"type": "image", "text": "image_001.png", "pageNumber": 1}],
        ocrLines=[{"pageNumber": 1, "width": 1785, "height": 2526, "scale": 3, "deskewAngle": 0, "lines": []}]),
}


def _unread_case(data: dict, image_places: dict | None = None) -> tuple[dict, dict]:
    """C-05 (night programme «not found» over the schedule) with the schedule read through the real path: kordoc JSON
    -> parse_json -> _store_parse -> extract -> judge. `image_places`: the uses of each HWPX picture
    (kordoc_bridge.hwpx_image_places)."""
    use_table(keep={"C-05"})
    cid = store.create_case("2026-9861", "가상 야외형", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 야외형"], file_type="hwpx")
    add_doc(cid, "행사계획서.hwpx", "plan", ["행사 기간: 2026. 10. 14.~10. 16."], file_type="hwpx")
    ft = data["fileType"]
    sch = store.add_document(cid, filename=f"행사일정표.{ft}", doc_type="schedule", parse_ok=1, file_type=ft)
    pd = kordoc_bridge.parse_json({"success": True, **data}, image_places=image_places)
    pipeline._store_parse(sch, pd)  # noqa: SLF001
    store.update_document(sch, page_count=pd.page_count, parse_rev=pipeline.PARSE_REV)
    return _extract_and_judge(cid), store.get_document(sch)


@pytest.mark.parametrize("name", list(UNREAD_SHAPES))
def test_unread_content_holds_the_not_found_finding(home, name):
    """u1 / reviewer A 3: unread signals counted only for PDF pages without text; a typed heading, a document-level OCR
    failure, a lost HWP section and HWP/HWPX text-loss codes left «야간 프로그램 없음 · 해당 없음» definite."""
    js, doc = _unread_case(UNREAD_SHAPES[name])
    state = json.loads(doc["unread_json"])
    assert state["doc"] or state["pages"], state
    assert (js["C-05"]["verdict"], js["C-05"]["guard"]) == ("defer", "scan"), (name, js["C-05"]["reason"])
    assert "행사일정표" in js["C-05"]["reason"]


@pytest.mark.parametrize("name", list(READ_SHAPES))
def test_benign_warnings_and_small_images_leave_the_finding(home, name):
    js, doc = _unread_case(READ_SHAPES[name])
    assert json.loads(doc["unread_json"]) == {"doc": [], "pages": {}}
    assert (js["C-05"]["verdict"], js["C-05"]["guard"], js["C-05"]["reason"]) == ("met", None, "야간 프로그램 없음 · 해당 없음")


def test_unread_state_is_kept_per_page_and_per_document():
    st = kordoc_bridge.parse_json({"success": True, **UNREAD_SHAPES["typed heading, page OCR failed"]}).unread
    assert st == {"doc": [], "pages": {"2": ["OCR_FAILED"]}}
    st = kordoc_bridge.parse_json({"success": True, **UNREAD_SHAPES["typed heading, OCR engine failed"]}).unread
    assert st["doc"] == ["OCR_FAILED"] and st["pages"] == {"2": ["SKIPPED_IMAGE", "IMAGE"]}
    st = kordoc_bridge.parse_json({"success": True, **UNREAD_SHAPES["hwp section lost"]}).unread
    assert st == {"doc": ["PARTIAL_PARSE"], "pages": {}}  # a section index is no page: the document
    st = kordoc_bridge.parse_json({"success": True, **UNREAD_SHAPES["hwpx picture beside text"]}).unread
    assert st == {"doc": [], "pages": {"1": ["IMAGE"]}}
    cap = {"page": 3, "code": "SKIPPED_IMAGE", "message": "이미지 추출 상한 도달 (200개/128MB) — 이후 이미지 생략"}
    st = kordoc_bridge.parse_json({"success": True, "fileType": "pdf", "pageCount": 3, "blocks": DAY,
                                   "warnings": [cap]}).unread
    assert st["doc"] == ["SKIPPED_IMAGE"]  # the image cap: every later page is in doubt


def test_every_kordoc_warning_code_is_classified():
    """The table lists every code of kordoc 4.22.16 (its WarningCode union); anything else is text loss."""
    d_ts = ROOT / "vendor" / "kordoc" / "node_modules" / "kordoc" / "dist" / "index.d.ts"
    declared = {"SKIPPED_IMAGE", "SKIPPED_OLE", "TRUNCATED_TABLE", "OCR_FALLBACK", "UNSUPPORTED_ELEMENT",
                "BROKEN_ZIP_RECOVERY", "HIDDEN_TEXT_FILTERED", "MALFORMED_XML", "PARTIAL_PARSE", "LENIENT_CFB_RECOVERY",
                "NEEDS_OCR", "OCR_FAILED", "OCR_APPLIED", "OCR_LOW_CONF", "COM_EMPTY", "DRM_COM_FALLBACK",
                "PAGE_BOUNDARY_APPROXIMATE"}
    if d_ts.is_file():
        import re as _re

        s = d_ts.read_text(encoding="utf-8")
        m = _re.search(r"type WarningCode = (.*?);", s, _re.S)
        assert m and set(_re.findall(r'"([A-Z_]+)"', m.group(1))) == declared
    assert set(kordoc_bridge.WARNING_CLASS) == declared
    assert {c for c, k in kordoc_bridge.WARNING_CLASS.items() if k == "benign"} == {
        "OCR_APPLIED", "HIDDEN_TEXT_FILTERED", "PAGE_BOUNDARY_APPROXIMATE"}
    assert kordoc_bridge.warning_class({"code": "SOMETHING_NEW"}) == "loss"
    assert kordoc_bridge.warning_class({"message": "코드 없음"}) == "loss"


def test_pictures_are_measured_against_their_page(home):
    """HWPX pictures: their displayed size against the page (IMAGE_SHARE) cleared a logo until an earlier revision; since an earlier revision
    (J-6) size alone never clears a picture in the body (its place on the page is not known): a logo-sized one marks
    its page like a large one. Only a small use inside a header or footer is decoration (tests/test_d12g_guards.py)."""
    data = UNREAD_SHAPES["hwpx picture beside text"]
    js, doc = _unread_case(data, image_places={"image_001.png": [{"share": 0.01, "band": None}]})
    assert json.loads(doc["unread_json"])["pages"] == {"1": ["IMAGE"]}          # an earlier revision: {} (the logo cleared)
    assert (js["C-05"]["verdict"], js["C-05"]["guard"]) == ("defer", "scan")    # an earlier revision: met
    for share in (0.2, 0.03):  # a large picture, and a mid-size one (a few lines of scanned text)
        js, doc = _unread_case(data, image_places={"image_001.png": [{"share": share, "band": None}]})
        assert json.loads(doc["unread_json"])["pages"] == {"1": ["IMAGE"]}
        assert (js["C-05"]["verdict"], js["C-05"]["guard"]) == ("defer", "scan")
    assert kordoc_bridge.IMAGE_SHARE == 0.02


def _hwpx(path: Path, pics: list[tuple[str, int, int]], page: tuple[int, int] = (59528, 84188)) -> Path:
    """A minimal fictional HWPX package: a manifest, one section with the page size and the given pictures
    (binary item id, displayed width and height in HWPUNIT)."""
    import zipfile

    items = "".join(f'<opf:item id="{i}" href="BinData/{i}.png" media-type="image/png"/>' for i, _, _ in pics)
    body = "".join(f'<hp:p><hp:run><hp:pic id="{n}"><hp:curSz width="{w}" height="{h}"/>'
                   f'<hc:img binaryItemIDRef="{i}"/></hp:pic></hp:run></hp:p>' for n, (i, w, h) in enumerate(pics))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/content.hpf",
                   f'<opf:package xmlns:opf="o"><opf:manifest>{items}</opf:manifest></opf:package>')
        z.writestr("Contents/section0.xml", '<hs:sec xmlns:hs="s" xmlns:hp="p" xmlns:hc="c"><hp:p><hp:run><hp:secPr>'
                   f'<hp:pagePr width="{page[0]}" height="{page[1]}"/></hp:secPr></hp:run></hp:p>{body}</hs:sec>')
        for i, _, _ in pics:
            z.writestr(f"BinData/{i}.png", b"fictional")
    return path


def test_hwpx_picture_sizes_are_read_from_the_package(tmp_path):
    path = _hwpx(tmp_path / "plan.hwpx", [("logo", 7200, 7200), ("photo", 42000, 28000), ("stamp", 5000, 5000)])
    data = {"images": [{"filename": "image_001.png", "source": "BinData/logo.png"},
                       {"filename": "image_002.png", "source": "BinData/photo.png"},
                       {"filename": "image_003.png", "source": "BinData/stamp.png"},
                       {"filename": "image_004.png", "source": "BinData/elsewhere.png"}]}
    shares = kordoc_bridge.hwpx_image_shares(path, data)
    assert shares["image_001.png"] < 0.02 and shares["image_003.png"] < 0.01
    assert 0.2 < shares["image_002.png"] < 0.3
    assert "image_004.png" not in shares  # not found in the package: unknown size, counted
    assert kordoc_bridge.hwpx_image_shares(tmp_path / "missing.hwpx", data) == {}


@pytest.mark.parametrize("engine_ok", [True, False])
def test_an_upgrade_reads_stored_documents_again(home, monkeypatch, tmp_path, engine_ok):
    """reviewer A (tests that do not test): the round-5 test asserted two constants. This one runs the upgrade: a document
    read at the previous revision is read again from its stored copy when its case is judged, its unread state is
    replaced (a small header logo is decoration, recorded as such) and a re-read error is cleared; when the
    engine cannot read the copy, the old text stays and the document is «unverified» for the gate."""
    from docassist.models import Block, ParsedDoc

    assert pipeline.PARSE_REV == 7 and kordoc_bridge.BLANK_PAGES_REV == 5
    use_table(keep={"C-05"})
    cid = store.create_case("2026-9869", "가상 야외형", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 야외형"], file_type="hwpx")
    copy = tmp_path / "행사일정표.hwpx"
    copy.write_bytes(b"fictional")
    did = add_doc(cid, "행사일정표.hwpx", "schedule", [t["text"] for t in HWP_DAY], file_type="hwpx")
    store.update_document(did, parse_rev=pipeline.PARSE_REV - 1, stored_path=str(copy), reread_error="parse_failed",
                          unread_json=json.dumps({"doc": [], "pages": {"1": ["IMAGE"]}}))  # an earlier revision: the logo marked it
    data = {"success": True, "fileType": "hwpx", "pageCount": 1,
            "blocks": [*HWP_DAY, {"type": "image", "text": "image_001.png", "pageNumber": 1}],
            "images": [{"filename": "image_001.png", "data": __import__("base64").b64encode(_png(120, 60)).decode()}]}
    header_logo = {"image_001.png": [{"share": 0.004, "band": "header"}]}
    result = (kordoc_bridge.parse_json(data, image_places=header_logo) if engine_ok
              else ParsedDoc(ok=False, file_type="hwpx", page_count=0, blocks=[], error="x"))
    calls = []
    monkeypatch.setattr(kordoc_bridge, "parse_many", lambda paths, timeout=600: calls.append(list(paths)) or {
        str(p): result for p in paths})
    pipeline.refresh_case(cid, background=False)
    d = store.get_document(did)
    assert calls == [[str(copy)]]
    if engine_ok:
        assert d["parse_rev"] == pipeline.PARSE_REV and d["reread_error"] is None
        assert json.loads(d["unread_json"]) == {"doc": [], "pages": {}, "decoration": ["image_001.png"]}
        assert judge.unverified_documents(cid) == []
    else:
        assert d["parse_rev"] == pipeline.PARSE_REV - 1 and d["reread_error"] == "parse_failed"
        assert [x["id"] for x in judge.unverified_documents(cid)] == [did]


def _png(w: int, h: int) -> bytes:
    import struct
    import zlib

    raw = b"".join(b"\x00" + b"\xff\xff\xff" * w for _ in range(h))

    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


@pytest.mark.parametrize("readable, expected", [(False, ("defer", "scan")), (True, ("supplement", None))])
def test_model_finding_over_a_partly_unread_document_is_held(home, readable, expected):
    """«Not found» over a marked document holds as for an unreadable file, model items included (C-04 «보완 필요»
    while the plan's page 2 photo was never read)."""
    import math

    from .test_s2a_llm import FakeLLM

    use_table(keep={"C-04"})
    cid = store.create_case("2026-9862", "가상 야외형", "test")
    data = {"fileType": "pdf", "pageCount": 2, "pageQuality": QUALITY_2,
            "blocks": [{"type": "paragraph", "text": "안전관리 계획", "pageNumber": 1, "bbox": _bbox(700)},
                       {"type": "paragraph", "text": "비상 연락망 운영", "pageNumber": 1, "bbox": _bbox(680)}, HEADING_P2],
            "warnings": [] if readable else [{"page": 2, "code": "OCR_FAILED", "message": "페이지 2 OCR 결과 없음"}]}
    did = store.add_document(cid, filename="행사계획서.pdf", doc_type="plan", parse_ok=1, file_type="pdf")
    pd = kordoc_bridge.parse_json({"success": True, **data})
    pipeline._store_parse(did, pd)  # noqa: SLF001
    store.update_document(did, page_count=2, parse_rev=pipeline.PARSE_REV)
    store.replace_fields(cid, [v.to_dict() for v in extract.extract_case(cid)])
    with llm.use_client(FakeLLM({"C": math.log(0.95), "A": math.log(0.05)}).client()):
        judge.run_case(cid, background=False)
    j = by_item(cid)["C-04"]
    assert (j["verdict"], j["guard"]) == expected, j["reason"]
    if not readable:
        assert "행사계획서 일부를 읽지 못함" in j["reason"]


# ---- H-4: every OCR line counts, punctuation included (reviewer A 2) ---------------------------------------------------

def _px(x_pt, y_pt, w_pt, h_pt, page_h=842.0, scale=3.0):
    return {"x": x_pt * scale, "y": (page_h - (y_pt + h_pt)) * scale, "w": w_pt * scale, "h": h_pt * scale}


def _ocr_lines(lines: list[dict]) -> list[dict]:
    return [{"pageNumber": 1, "width": 1785, "height": 2526, "scale": 3, "deskewAngle": 0, "regionsOnly": True,
             "lines": lines}]


LIMIT = {"type": "paragraph", "pageNumber": 1, "text": "대인 배상(1인당): 1.2억 원",
         "bbox": {"page": 1, "x": 72, "y": 700, "width": 220, "height": 12}}


def _limit_case(lines: list[dict]) -> tuple[dict, dict]:
    use_table(keep={"C-03"})
    cid = store.create_case("2026-9863", "가상 보험", "test")
    did = store.add_document(cid, filename="보험가입증명.pdf", doc_type="insurance", parse_ok=1, file_type="pdf")
    pd = kordoc_bridge.parse_json({"success": True, "fileType": "pdf", "pageCount": 1, "blocks": [LIMIT],
                                   "ocrLines": _ocr_lines(lines)})
    pipeline._store_parse(did, pd)  # noqa: SLF001
    store.update_document(did, page_count=1, parse_rev=pipeline.PARSE_REV)
    return _extract_and_judge(cid)["C-03"], store.get_document(did)


def test_a_decimal_point_read_by_ocr_holds_the_amount(home):
    """reviewer A 2: the positioned OCR line «.» inside «1.2억 원» was discarded as punctuation: 120,000,000, ocr False,
    C-03 met with no guard."""
    j, _ = _limit_case([{"text": ".", "box": _px(197, 700, 3, 12), "confidence": 0.8}])
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]
    j, _ = _limit_case([{"text": "2", "box": _px(200, 700, 6, 12), "confidence": 0.8}])  # control: a digit
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]
    j, _ = _limit_case([])  # nearby: typed
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]


def test_a_punctuation_line_marks_only_its_characters():
    pd = kordoc_bridge.parse_json({"success": True, "fileType": "pdf", "pageCount": 1, "blocks": [LIMIT],
                                   "ocrLines": _ocr_lines([{"text": ".", "box": _px(197, 700, 3, 12)}])})
    b = pd.blocks[0]
    i = b.text.index("1.2") + 1
    assert b.ocr_spans == [[i, i + 1]] and b.styled is not False and pd.ocr_unplaced == []


@pytest.mark.parametrize("line", [
    {"text": ".", "box": _px(400, 100, 3, 12)},     # under no block
    {"text": "-"},                                   # without a position
])
def test_a_punctuation_line_that_cannot_be_placed_marks_its_page(home, line):
    j, doc = _limit_case([line])
    assert json.loads(doc["ocr_unplaced"]) == [1]
    assert (j["verdict"], j["guard"]) == ("met", None)  # the amount itself is typed and placed


# ---- H-10: OCR underline offsets in the units the browser uses (reviewer A 10) -----------------------------------------

TEXT_JS = ROOT / "docassist" / "web" / "js" / "text.js"


def _run_text_js(calls: list[list]) -> list:
    """Execute docassist/web/js/text.js in node (the file the browser loads) on [function name, *arguments]."""
    import subprocess

    try:
        node = kordoc_bridge._node()  # noqa: SLF001
    except kordoc_bridge.KordocUnavailable:
        pytest.skip("node not installed")
    script = ("const t = require(process.argv[1]); const calls = JSON.parse(process.argv[2]);"
              "process.stdout.write(JSON.stringify(calls.map(([f, ...a]) => t[f](...a))));")
    proc = subprocess.run([node, "-e", script, str(TEXT_JS), json.dumps(calls, ensure_ascii=False)],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _underlined(html: str) -> list[str]:
    import re

    return re.findall(r'<span class="rv-ocrspan"[^>]*>(.*?)</span>', html)


@pytest.mark.parametrize("text, part", [
    ("📌 AB1", "1"),                 # reviewer A 10: an emoji before the OCR-read digit
    ("𠀀가 값 7", "7"),              # CJK Extension B (two UTF-16 units)
    ("값 7 📌", "7"),                # nothing astral before the span: unchanged
])
def test_text_block_underline_uses_code_point_offsets(text, part):
    """The server's span (Python, code points) underlines the same character in the browser (UTF-16 units)."""
    i = text.index(part)
    out = _run_text_js([["markRanges", text, [], [[i, i + len(part)]]]])[0]
    assert _underlined(out["html"]) == [part], out["html"]


def test_table_cell_underline_uses_code_point_offsets():
    """A table block's span is mapped onto its cells in code points, cells stripped as Python strips them."""
    cells = [[" 𠀀 항목 ", "값 📌 9"], ["📌", " 7 "]]
    text = kordoc_bridge._table_text(cells)  # noqa: SLF001 - the server's block text
    spans = [[text.index("9"), text.index("9") + 1], [text.rindex("7"), text.rindex("7") + 1]]
    per_cell = _run_text_js([["cellSpans", cells, spans]])[0]
    calls = [["markRanges", c, [], per_cell[r][k]] for r, row in enumerate(cells) for k, c in enumerate(row)]
    htmls = [o["html"] for o in _run_text_js(calls)]
    assert [_underlined(h) for h in htmls] == [[], ["9"], [], ["7"]], htmls


def test_unit_spans_convert_code_points_to_utf16():
    out = _run_text_js([["unitSpans", "📌 AB1", [[4, 5], [0, 1]]], ["unitSpans", "abc", [[1, 2]]]])
    assert out == [[[5, 6], [0, 2]], [[1, 2]]]


def test_the_verify_request_names_the_blockers_documents_and_the_revision():
    """H-5 in the browser: the button sends exactly its blocker's documents and the view's revision."""
    gate = {"blockers": [{"code": "unreadable", "docs": ["d_1", "d_2"]}, {"code": "unverified", "docs": ["d_3"]},
                         {"code": "undecided", "message": "x"}]}
    out = _run_text_js([["verifyBody", gate, "unreadable", 7], ["verifyBody", gate, "unverified", 7],
                        ["verifyBody", gate, "undecided", 7], ["verifyBody", None, "unreadable", 7]])
    assert out == [{"doc_ids": ["d_1", "d_2"], "rev": 7}, {"doc_ids": ["d_3"], "rev": 7}, None, None]


def test_the_viewer_and_the_opinion_pane_use_the_shared_helpers():
    index = (ROOT / "docassist" / "web" / "index.html").read_text(encoding="utf-8")
    assert index.index("js/core.js") < index.index("js/text.js") < index.index("js/review.js")
    review = (ROOT / "docassist" / "web" / "js" / "review.js").read_text(encoding="utf-8")
    pane = (ROOT / "docassist" / "web" / "js" / "opinion.js").read_text(encoding="utf-8")
    assert "function markRanges" not in review and "DA.text" in review
    assert "DA.text.verifyBody(" in pane and "json: {}" not in pane


# ---- H-6: insurance-record identity needs resolved values (reviewer A 5) ------------------------------------------------

def _certificates(scan_lines: list[str], typed_lines: list[str]) -> dict:
    """C-03 with a scanned certificate and another, typed one (fictional insurers and parties)."""
    use_table(keep={"C-03"})
    cid = store.create_case("2026-9864", "가상 보험", "test")
    add_doc(cid, "보험증명_스캔.pdf", "insurance", [(1, t, False) for t in scan_lines])
    add_doc(cid, "보험증명_전자.pdf", "insurance", [(1, t, True) for t in typed_lines])
    return _extract_and_judge(cid)["C-03"]


BASE = ["증권번호: 2026-A-0001", "대인 배상(1인당): 1억 원", "보험사: 가상화재", "피보험자: 가상문화원 참가자"]


@pytest.mark.parametrize("extra", [["보험사: 다른화재"], ["피보험자: 다른문화원 참가자"]])
def test_contradictory_identity_readings_on_one_side_are_no_same_record(home, extra):
    """reviewer A 5: a scan with insurer readings {가상화재, 다른화재} and a typed certificate with {가상화재}, same number
    and amount: same_record was True and C-03 met with no guard. The same for insured parties."""
    j = _certificates(BASE + extra, BASE)
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]


def test_resolved_equal_identity_is_the_same_record(home):
    j = _certificates(BASE, BASE[:2] + ["보험사: 가상화재(주)", "피보험자: 가상문화원 참가자"])
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]


@pytest.mark.parametrize("scan, typed", [
    (BASE[:3], BASE[:3]),                                   # no insured on either side: not resolved
    ([x for x in BASE if "증권" not in x], BASE),           # a number on one side only
])
def test_unresolved_identity_keeps_the_scan_hold(home, scan, typed):
    j = _certificates(scan, typed)
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]


def test_same_record_rules():
    from docassist.models import FieldValue

    def ctx(*docs):
        fields = []
        for did, vals in docs:
            for k, v in vals:
                fields.append(FieldValue(key=k, value=v, raw=v, doc_id=did, page=1, snippet=v, confidence=0.9,
                                         doc_type="insurance"))
        return judge.CaseContext(case={"id": "c"}, documents=[], fields=fields, criteria={})

    one = [("insurer", "가상화재"), ("insured", "가상문화원"), ("insurance_policy_no", "2026A0001")]
    assert ctx(("a", one), ("b", one)).same_record("a", "b", "insurance")
    assert not ctx(("a", one + [("insurer", "다른화재")]), ("b", one)).same_record("a", "b", "insurance")
    assert not ctx(("a", one), ("b", one + [("insured", "다른문화원")])).same_record("a", "b", "insurance")
    two_numbers = one + [("insurance_policy_no", "2026A0002")]
    assert not ctx(("a", two_numbers), ("b", one)).same_record("a", "b", "insurance")
    period = [("insurer", "가상화재"), ("insured", "가상문화원"), ("insurance_start", "2026-10-01"),
              ("insurance_end", "2026-10-31")]
    assert ctx(("a", period), ("b", period)).same_record("a", "b", "insurance")  # no number on either side
    longer = period + [("insurance_end", "2026-11-30")]
    assert not ctx(("a", longer), ("b", period)).same_record("a", "b", "insurance")
    assert ctx(("a", one)).same_record("a", "a", "insurance")


# ---- H-7: equivalence is conservative; containment agrees (reviewer A 6, reviewer B 5; probe g1) -------------------------------

def _typed_and_scanned(item: str, typed: str, scanned: str) -> dict:
    use_table(rules_only=True, keep={item})
    cid = store.create_case("2026-9865", "가상", "test")
    add_doc(cid, "행사계획서.pdf", "plan", [(1, "행사 유형: 일반단체 야외형", True), (1, typed, True), (2, scanned, False)],
            page_count=2)
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 야외형", typed], file_type="hwpx")
    return _extract_and_judge(cid)[item]


@pytest.mark.parametrize("typed, scanned", [
    ("행사 장소: 제1.2교육관", "행사 장소: 제12교육관"),      # reviewer A 6: identifier punctuation is meaningful
    ("행사 장소: 가상시민문화회관(본관)", "행사 장소: 가상시민문화회관 본관"),
])
def test_punctuation_is_never_folded_away(home, typed, scanned):
    j = _typed_and_scanned("C-01", typed, scanned)
    assert (j["verdict"], j["guard"]) == ("defer", "scan") and "서로 다름" in j["reason"], j["reason"]


@pytest.mark.parametrize("item, typed, scanned", [
    ("C-01", "행사 장소: 가상시민문화회관", "행사 장소: 가상 시민문화회관"),
    ("C-01", "행사 장소: 가상시민문화회관(본관)", "행사 장소: 가상시민문화회관 (본관)"),
    ("C-01", "행사 장소: 중앙공원 1~3구역", "행사 장소: 중앙공원 1 – 3구역"),
    ("C-01", "행사 장소: 가상시민문화회관 A·B동", "행사 장소: 가상시민문화회관 AㆍB동"),   # middle-dot variants
    ("C-01", "행사 장소: 가상시민문화회관 A·B동", "행사 장소: 가상시민문화회관 A・B동"),
])
def test_spacing_dashes_and_middle_dots_still_agree(home, item, typed, scanned):
    j = _typed_and_scanned(item, typed, scanned)
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]


def test_reading_folds_only_spacing_dashes_and_middle_dots():
    from docassist.models import FieldValue

    def r(v):
        return rules.reading(FieldValue(key="venue", value=v, raw=v, doc_id="d", page=1, snippet=v, confidence=1))

    assert r("가상 시민 문화회관") == r("가상시민문화회관")
    assert r("1 - 3") == r("1~3") == r("1 – 3") == r("1∼3")
    assert r("1·2") == r("1ㆍ2") == r("1・2") == r("1 · 2")
    assert r("제1.2교육관") != r("제12교육관") and r("A,B") != r("AB") and r("a") != r("A")


SECTION = "설치 위치: 가상A시설 무대 · 2인 1실 · 철거 22:30"


@pytest.mark.parametrize("scanned, agrees", [
    ("설치 위치: 가상A시설 무대", True),                # reviewer B 5 (g1): contained on token boundaries
    ("설치 위치: 2인 1실 · 철거 22:30", True),
    ("설치 위치: 가상A시설 무대 · 2인 1실 · 철거 22:3", False),   # a number split
    ("설치 위치: 시설 무대", False),                     # a word split
    ("설치 위치: 가상B시설 무대", False),                # another place
])
def test_a_scanned_setup_reading_contained_in_the_typed_one_agrees(home, scanned, agrees):
    use_table(keep={"D-01"})
    cid = store.create_case("2026-9866", "가상 설치", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 야외형"], file_type="hwpx")
    add_doc(cid, "행사계획서.pdf", "plan", [(1, SECTION, True), (2, scanned, False)], page_count=2)
    j = _extract_and_judge(cid)["D-01"]
    assert (j["verdict"], j["guard"]) == (("met", None) if agrees else ("defer", "scan")), j["reason"]


def test_containment_needs_the_same_document(home):
    """A scan of ANOTHER plan saying less is no part of this document's typed text: it is compared as a whole."""
    use_table(keep={"D-01"})
    cid = store.create_case("2026-9867", "가상 설치", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 야외형"], file_type="hwpx")
    add_doc(cid, "행사계획서.pdf", "plan", [(1, SECTION, True)])
    add_doc(cid, "행사계획서_붙임.pdf", "plan", [(1, "설치 위치: 가상A시설 무대", False)])
    j = _extract_and_judge(cid)["D-01"]
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]


def test_contained_on_token_boundaries():
    assert rules.contained("가상A시설 무대", SECTION)
    assert rules.contained("2인 1실", SECTION) and rules.contained("철거 22:30", SECTION)
    assert not rules.contained("22:3", SECTION) and not rules.contained("2:30", SECTION)
    assert not rules.contained("시설 무대", SECTION) and not rules.contained("1실 철거 22", SECTION)
    assert not rules.contained("", SECTION)
    assert rules.contained("응급처치 교육 이수", "응급처치 교육 이수 · 안전관리 교육 이수")
    assert not rules.contained("응급처치 교육 2", "응급처치 교육 이수 · 안전관리 교육 이수")
    assert not rules.contained("제12교육관", "제1.2교육관 · 본관")


# ---- H-8: every group family is recognised; harmless bullets and qualifiers are not marks (reviewer A 7, reviewer B 6) --------

@pytest.mark.parametrize("line", [
    "일반단체 가족 야외형",                     # reviewer A 7: two participant groups
    "야외형(거리형 포함)",
    "야외형 (일반단체·개인 모두 가능)",
    "가족 야외형 · 일반단체",
    "◆ 야외형", "◇야외형", "þ 야외형", "야외형 v", "X 야외형", "\uf0fe 야외형",   # box-like marks keep the F-3 rules
])
def test_values_that_stay_unclear(line):
    assert extract.read_type_list(line) == ("unclear", []), line
    assert judge.type_matches(extract.ticked_types(line), ["일반단체 야외형"]) is False


@pytest.mark.parametrize("line", [
    "☞ 야외형", "▶ 야외형", "• 야외형", "- 야외형", "※ 야외형", "A. 야외형", "1. 야외형", "가. 야외형", "a) 야외형",
    "야외형 A코스", "야외형 Ⅱ유형", "야외형 (3일간)", "일반단체 야외형", "가족 야외형",
])
def test_bullets_numbering_and_qualifiers_are_plain(line):
    """reviewer B 6 (t1): «☞ 야외형», «A. 야외형», «야외형 A코스», «야외형 Ⅱ유형» held four type-specific items."""
    state, labels = extract.read_type_list(line)
    assert (state, labels) == ("plain", [line]), line


def test_a_ticked_group_is_read_from_the_box_list():
    assert extract.read_type_list("□일반단체 ■가족 야외형") == ("ticked", ["가족 야외형"])


def test_two_groups_named_hold_the_type_specific_items_end_to_end(home):
    """reviewer A 7: «일반단체 가족 야외형» was plain and the scope check against «일반단체 야외형» matched."""
    use_table(rules_only=True)
    cid = store.create_case("2026-9868", "가상 행사", "test")
    add_doc(cid, "사용신청서.hwp", "application", ["행사 유형: 일반단체 가족 야외형", "참가 대상: 시민 누구나"],
            file_type="hwp")
    add_doc(cid, "행사계획서.hwpx", "plan", ["행사 기간: 2026. 10. 14.~10. 16.", "참가 인원: 60명"], file_type="hwpx")
    js = _extract_and_judge(cid)
    for item in ("D-01", "B-03", "D-02", "A-03"):
        assert (js[item]["verdict"], js[item]["guard"]) == ("defer", "scope"), item
    assert store.get_case(cid)["meta"]["scope"]["status"] == "unknown"


def test_the_reason_quotes_the_statement_as_written():
    """The quoted statement is the label with its tail and the answer as written (no words dropped or split)."""
    assert rules.consult_kinds("구청 협의 완료 후 현장 책임자: 김민수") == [("unclear", "구청 협의 완료 후 현장 책임자: 김민수")]
    assert rules.consult_kinds("구청장 동의서 첨부(붙임 3)") == [("unclear", "구청장 동의서 첨부(붙임 3)")]
    assert rules.consult_kinds("구청 협의 완료 여부 | 미정") == [("unclear", "구청 협의 완료 여부 미정")]
    assert rules.consult_kinds("구청 협의 완료 여부 | 미완료") == [("no", "구청 협의 완료 여부 미완료")]
