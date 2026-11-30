"""D12 review fixes, opinion lifecycle. Each test reproduces a finding of the adversarial reviews of
29e64d2 (probes p1, p1b, p1c, p4, p8, p11, p13, p15, p16, p17; reviewer A 1, 2, 3, 7, 9, 10, 11) and checks a nearby
case it must not break.

  C-a  a confirmed opinion is immutable: snapshot at confirm, exports render it, files never overwritten
  C-b  confirm is bound to the current input revision, app version and criteria table (blocker «outdated»)
  C-c  a reviewer override survives a re-run only when verdict, guard, reason and deciding values are unchanged
  C-h  a redraft keeps what the supplement resolved and the reviewer's notes; reviewer text is re-acknowledged
  C-j  absence findings need no page citation; «(제출 서류 없음)» is accepted
  C-k  audit records hold ids, revisions, verdict transitions and codes only; every refusal is audited
"""

from __future__ import annotations

import json
import re

import pytest

from docassist import compare, judge, llm, opinion, pipeline, store

from .d12b_util import (add_doc, audits, by_item, codes, decide, fv, insurance_case, set_amount, use_table)
from .test_s2a_llm import offline_client


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


def _korean_next_step(msg: str) -> None:
    assert re.search(r"[가-힣]", msg) and re.search(r"(하세요|누르세요)\.?$", msg), msg
    assert not re.search(r"\b[45]\d\d\b|Error|Exception|Traceback|HTTP", msg), msg


# ---- C-c: overrides across a re-run (RB-1, RA-3) -----------------------------------------------------

@pytest.mark.parametrize("ocr", [True, False])
def test_override_is_dropped_when_the_reading_behind_it_changes(home, ocr):
    """p1: the reviewer decided a scan-held 1억 as 충족; the replacement reads 5천만. Same machine verdict
    (판단 유보) for the scan, so the old carry-over kept the decision and the gate let it through."""
    use_table(keep={"C-03"})
    cid, ins = insurance_case(100_000_000, ocr)
    judge.run_case(cid)
    first = by_item(cid)["C-03"]
    assert (first["verdict"], first["guard"]) == (("defer", "scan") if ocr else ("met", None))
    decide(cid, "C-03", "met", "원본 대조: 1억 원 확인")
    set_amount(cid, ins, 50_000_000, ocr)
    judge.run_case(cid)
    j = by_item(cid)["C-03"]
    assert j["override"] is None
    dropped = audits(cid, "judgment.override_dropped")
    assert len(dropped) == 1 and dropped[0]["target"] == "C-03"
    assert "reason" in dropped[0]["detail"]["changed"]
    assert "원본 대조" not in json.dumps(dropped[0]["detail"], ensure_ascii=False)  # codes only, no note
    op = opinion.draft(cid)
    if ocr:  # still 판단 유보: the gate asks for a decision again
        assert codes(op) == ["undecided"]
        with pytest.raises(opinion.OpinionError):
            opinion.confirm(cid, op["version"], export_files=False)
    else:   # the typed reading now says 보완 필요: a request, no stale decision
        assert [i["head"] for i in op["items"]] == ["[보완 요청 1] 보험 보장 금액"]


def test_override_survives_a_rerun_that_reads_the_same(home):
    use_table(keep={"C-03"})
    cid, ins = insurance_case(100_000_000, ocr=True)
    judge.run_case(cid)
    decide(cid, "C-03", "met")
    set_amount(cid, ins, 100_000_000, True)  # extraction again, same reading
    judge.run_case(cid)
    assert by_item(cid)["C-03"]["override"]["verdict"] == "met"
    assert not audits(cid, "judgment.override_dropped")


def test_scope_decision_does_not_survive_a_scan_hold(home):
    """p1b: «해당 없음(실내형)» decided on a scope hold must not carry onto a scan hold after the type is fixed."""
    use_table(keep={"D-01"})
    cid = store.create_case("2026-9995", "가상 유형 정정 사례", "test")
    plan = add_doc(cid, "행사계획서_스캔.pdf", "plan", [(1, "행사계획서 (스캔) 행사 개요 ...", False)])

    def event(t):
        store.replace_fields(cid, [fv("event_type", t, plan, "plan", "행사계획서_스캔.pdf")])

    event("실내형 · 일반단체")
    judge.run_case(cid)
    assert by_item(cid)["D-01"]["guard"] == "scope"
    decide(cid, "D-01", "met", "해당 없음(실내형 행사)")
    before = store.latest_judgments(cid)
    event("야외형 · 일반단체")
    judge.run_case(cid)
    j = by_item(cid)["D-01"]
    assert (j["verdict"], j["guard"], j["override"]) == ("defer", "scan", None)
    d = compare.judgment_diff(before, store.latest_judgments(cid))  # p1c: the re-review screen shows it
    e = next(x for x in d["still_open"] + d["new"] if x["item_id"] == "D-01")
    assert e["changed"] and e["override_dropped"]


def test_dropped_decision_on_an_unchanged_verdict_is_shown_as_changed():
    """p1c: before = machine 판단 유보 + reviewer «판단 유보 유지», after = 판단 유보 with another reading."""
    before = [{"item_id": "C-03", "title": "t", "verdict": "defer", "reason": "스캔 인식 1억", "guard": "scan",
               "override": {"verdict": "defer", "note": "확인"}}]
    after = [{"item_id": "C-03", "title": "t", "verdict": "defer", "reason": "스캔 인식 5천만", "guard": "scan",
              "override": None}]
    d = compare.judgment_diff(before, after)
    assert d["still_open"][0]["changed"] and d["still_open"][0]["override_dropped"]
    same = compare.judgment_diff(before, [{**after[0], "reason": "스캔 인식 1억", "override": before[0]["override"]}])
    assert not same["still_open"][0]["changed"]


def test_placeholder_keeps_the_override_only_for_the_same_reading(home):
    """finish_pending compares the whole machine reading remembered on the placeholder, not only the verdict.
    an earlier revision (D-4): the probability is not part of it; another passage (evidence page) is, and the reviewer is then
    asked again even though the new machine verdict is 충족."""
    cid = store.create_case("2026-9991", "가상", "test")
    run = judge.begin_run(cid)
    row = {"item_id": "A-01", "title": "t", "verdict": "defer", "method": "model", "reason": judge.PENDING_REASON,
           "evidence": [], "pending": True}
    store.save_judgments(cid, run, [row])
    store.finish_run(run)
    p = by_item(cid)["A-01"]
    basis = judge.machine_basis({"verdict": "met", "guard": None, "reason": "확률 0.99 · 근거 행사계획서 1쪽",
                                 "deciding": "v3:k1"})
    store.set_judgment_override(p["id"], {"verdict": "supplement", "note": "현장 확인", "machine_before": basis})
    other = {**row, "pending": False, "verdict": "met", "reason": "확률 0.91 · 근거 행사계획서 2쪽", "deciding": "v3:k2"}
    assert judge.finish_pending(cid, p["id"], other)
    j = store.get_judgment(p["id"])
    assert j["override"] is None and j["reask"]["previous"] == "supplement"  # another passage: asked again
    assert audits(cid, "judgment.override_dropped")[0]["detail"]["changed"] == ["reason", "deciding"]
    assert codes(opinion.draft(cid)) == ["redecide"]


# ---- C-b: confirm bound to the current input (RB-2, RA-2, RA-7) -----------------------------------

def _judged_case(home, keep=frozenset({"C-03"})):
    use_table(keep=set(keep))
    cid, ins = insurance_case(100_000_000, ocr=False)
    judge.run_case(cid)
    return cid, ins


def test_case_that_was_never_judged_cannot_be_confirmed(home):
    """p16: no judgment run at all; the draft is empty and «보완 요청 사항 없음» must not be confirmable."""
    use_table(keep={"C-03"})
    cid = store.create_case("2026-9998", "가상 판정 실패 사례", "test")
    add_doc(cid, "행사계획서.pdf", "plan", ["가상 계획"])
    op = opinion.draft(cid)
    assert codes(op) == ["outdated"]
    with pytest.raises(opinion.OpinionError) as e:
        opinion.confirm(cid, op["version"], export_files=False)
    assert e.value.status == 409
    _korean_next_step(str(e.value))
    assert audits(cid, "opinion.confirm_refused")[0]["detail"]["reasons"] == ["outdated"]


def test_replaced_criteria_table_makes_the_run_outdated(home):
    """p17: the reviewed table arrives after judging (same file name in <home>/criteria)."""
    cid, _ = _judged_case(home)
    op = opinion.draft(cid)
    assert codes(op) == []
    use_table(keep={"C-03", "D-01", "D-02"})
    view = opinion.view(cid)
    assert codes(view) == ["outdated"]
    assert view["confirm_gate"]["blockers"][0]["message"] == opinion.OUTDATED_MSG
    assert opinion.OUTDATED_MSG == "이전 판이나 이전 기준표로 판정한 건입니다. 다시 판정한 뒤 확정하세요."
    with pytest.raises(opinion.OpinionError):
        opinion.confirm(cid, op["version"], export_files=False)
    pipeline.refresh_case(cid)  # «다시 판정»
    assert "outdated" not in codes(opinion.draft(cid))


def test_run_by_an_older_version_is_outdated(home):
    """p13: a run written by an earlier revision/an earlier revision (no revision record) or by another app version."""
    cid, _ = _judged_case(home)
    run = store.latest_run_id(cid)
    store.execute("UPDATE runs SET app_version='0.3.1' WHERE id=?", (run,))
    assert judge.freshness(cid)["why"] == "version"
    store.execute("UPDATE runs SET app_version=NULL, input_rev=NULL, criteria_fp=NULL WHERE id=?", (run,))
    f = judge.freshness(cid)
    assert not f["ok"] and f["message"] == opinion.OUTDATED_MSG
    assert codes(opinion.draft(cid)) == ["outdated"]
    judge.run_case(cid)
    assert judge.freshness(cid)["ok"]


def test_case_view_flags_an_outdated_case_and_refresh_fixes_it(client):
    use_table(keep={"C-03"})
    cid, _ = insurance_case(100_000_000, ocr=False)
    judge.run_case(cid)
    store.execute("UPDATE runs SET app_version=NULL, input_rev=NULL, criteria_fp=NULL")
    data = client.get(f"/api/cases/{cid}").json()
    assert data["freshness"]["ok"] is False and data["freshness"]["message"] == opinion.OUTDATED_MSG
    assert client.post(f"/api/cases/{cid}/refresh").status_code == 200
    assert client.get(f"/api/cases/{cid}").json()["freshness"]["ok"] is True


def test_changed_extraction_or_failed_run_is_outdated(home):
    cid, ins = _judged_case(home)
    rev = store.input_rev(cid)
    set_amount(cid, ins, 100_000_000, False)  # extraction again: a new input revision
    assert store.input_rev(cid) > rev and judge.freshness(cid)["why"] == "input"
    judge.run_case(cid)
    assert judge.freshness(cid)["ok"]
    store.finish_run(store.latest_run_id(cid), "error", "simulated")
    assert judge.freshness(cid)["why"] == "failed"


def test_second_window_cannot_confirm_while_a_supplement_is_rereviewed(home, monkeypatch):
    """RA-2: window A sends a supplement; while it is parsed and judged, window B presses «확정»."""
    cid, _ = _judged_case(home)
    op = opinion.draft(cid)
    assert codes(op) == []
    seen = {}

    def add_supplement(case_id, paths, source):
        try:
            opinion.confirm(case_id, op["version"], export_files=False)
            seen["confirm"] = "confirmed"
        except opinion.OpinionError as e:
            seen["confirm"] = str(e)
        raise OSError("simulated: the supplement could not be read")

    monkeypatch.setattr(pipeline, "add_supplement", add_supplement)
    with pytest.raises(opinion.OpinionError):
        compare.run_supplement(cid, ["보완자료.zip"], "보완자료.zip")
    assert seen["confirm"] != "confirmed" and opinion.get_version(cid)["status"] == "draft"
    # an earlier revision (D-2): the supplement is an operation in progress, which the gate names first
    assert audits(cid, "opinion.confirm_refused")[0]["detail"]["reasons"] == ["busy"]
    assert judge.freshness(cid)["why"] == "input"  # and the revision was bumped before the documents changed


def test_document_type_change_marks_the_case_before_it_is_judged_again(client, monkeypatch):
    use_table(keep={"C-03"})
    cid, ins = insurance_case(100_000_000, ocr=False)
    judge.run_case(cid)
    op = opinion.draft(cid)
    seen = {}
    real = pipeline.refresh_case

    def refresh(case_id, background=None):
        try:
            opinion.confirm(case_id, op["version"], export_files=False)
            seen["confirm"] = "confirmed"
        except opinion.OpinionError as e:
            seen["confirm"] = e.status
        return real(case_id, background=background)

    monkeypatch.setattr(pipeline, "refresh_case", refresh)
    assert client.post(f"/api/docs/{ins}/doctype", json={"doc_type": "insurance"}).status_code == 200
    assert seen["confirm"] == 409


# ---- C-a: a confirmed opinion is immutable (RA-1, RB-8) ----------------------------------------------

@pytest.fixture()
def fake_engine(monkeypatch):
    """HWPX/PDF writers that need no document engine: the HWPX file holds the opinion's markdown."""
    from docassist import kordoc_bridge

    def generate(md, out, preset="보고서", extra=None):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md, encoding="utf-8")
        return out

    def render(path, out, fmt="pdf", browser=None):
        out.write_bytes(b"%PDF-1.4 " + path.read_bytes())
        return out

    monkeypatch.setattr(kordoc_bridge, "generate_hwpx", generate)
    monkeypatch.setattr(kordoc_bridge, "render", render)


def test_confirmed_opinion_renders_its_snapshot_and_is_never_overwritten(home, fake_engine):
    """p8: confirm v1; a re-run then reads the amount from a scan (판단 유보). Re-confirming and exporting v1
    used to rewrite the confirmed files with the later, undecided judgments under the original stamp."""
    cid, ins = _judged_case(home)
    op = opinion.draft(cid)
    res = opinion.confirm(cid, op["version"])
    first = res["export"]["hwpx"]["name"]
    assert first.endswith("_v1.hwpx")
    path = opinion.export_path(cid, first)
    original = path.read_bytes()
    snap = opinion.get_version(cid, op["version"])["snapshot"]
    assert snap["input_rev"] == store.input_rev(cid) and snap["app_version"] == judge.__version__
    assert [(j["item_id"], j["verdict"], j["guard"]) for j in snap["judgments"]] == [("C-03", "met", None)]
    assert snap["judgments"][0]["evidence"][0]["filename"] == "보험증명.pdf"
    confirmed_at = opinion.get_version(cid, 1)["confirmed_at"]

    set_amount(cid, ins, 100_000_000, True)
    judge.run_case(cid)
    assert by_item(cid)["C-03"]["verdict"] == "defer"
    again = opinion.confirm(cid, op["version"])  # «확정» again: nothing new
    assert again["opinion"]["status"] == "confirmed" and again["opinion"]["confirmed_at"] == confirmed_at
    assert len(audits(cid, "opinion.confirmed")) == 1
    ex = opinion.export(cid, op["version"])
    assert ex["hwpx"]["name"] != first and re.search(r"_v1_\d{8}-\d{6}(_\d+)?\.hwpx$", ex["hwpx"]["name"])
    assert path.read_bytes() == original  # the confirmed file is untouched
    md = opinion.export_path(cid, ex["hwpx"]["name"]).read_text(encoding="utf-8")
    row = next(ln for ln in md.splitlines() if ln.startswith("| C-03"))
    assert "| 충족 |" in row and "1억 원" in row and "판단 유보" not in row and "스캔" not in row
    assert "확인항목 1건 · 충족 1 · 불일치 0 · 보완 필요 0 · 판단 유보 0" in md


def test_confirmed_export_does_not_wait_for_the_model(home, fake_engine):
    cid, _ = _judged_case(home)
    op = opinion.draft(cid)
    opinion.confirm(cid, op["version"], export_files=False)
    j = by_item(cid)["C-03"]
    store.execute("UPDATE judgments SET payload_json=? WHERE id=?",
                  (json.dumps({**{k: v for k, v in j.items() if k not in ("id", "run_id", "override")},
                               "pending": True}, ensure_ascii=False), j["id"]))
    assert opinion.export(cid, op["version"])["ok"]  # the snapshot needs no current judgment
    with pytest.raises(opinion.OpinionError):  # a draft still waits
        opinion.draft(cid)


def test_legacy_confirmed_version_without_snapshot_is_exported_with_a_note(home, fake_engine):
    cid, _ = _judged_case(home)
    op = opinion.draft(cid)
    opinion.confirm(cid, op["version"], export_files=False)
    store.execute("UPDATE opinions SET snapshot_json=NULL WHERE case_id=?", (cid,))
    md = opinion.export_path(cid, opinion.export(cid, 1)["hwpx"]["name"]).read_text(encoding="utf-8")
    assert "확정 당시 판정 기록이 없는 판" in md and "| C-03" not in md


# ---- C-h: redraft keeps the supplement's notes; reviewer text is re-acknowledged (RB-7, RA-9) ---------

@pytest.mark.kordoc
def test_supplement_flow_keeps_resolved_items_and_notes_through_a_redraft(home, samples, fake_engine):
    """p11 through the real paths: ingest, decisions, a note, compare.run_supplement, a later decision (stale),
    «초안 다시 작성», re-acknowledgement of the note, confirm. The confirmed file still says what the supplement
    resolved and keeps the reviewer's note."""
    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    for j in store.latest_judgments(cid):
        if j["verdict"] == "defer":
            decide(cid, j["item_id"], "defer", "원문 확인 · 판단 유보 유지")
    v1 = opinion.draft(cid)
    note = {"kind": "note", "head": "[참고]", "body": "기관 담당자와 통화: 자격증 사본 추가 제출 예정"}
    v2 = opinion.edit(cid, [*v1["items"], note], v1["version"])
    compare.run_supplement(cid, [samples["supplement_0731"]], samples["supplement_0731"].name)
    v3 = opinion.get_version(cid)
    heads = [i["head"] for i in v3["items"]]
    assert v3["kind"] == "redraft" and "[참고]" in heads and any(h.startswith("[보완 확인]") for h in heads)
    assert v3["version"] == v2["version"] + 1
    assert "reack" in codes(opinion.view(cid))  # the note was written before the supplement
    for j in store.latest_judgments(cid):  # the re-review asks again where the reading changed
        if j["verdict"] == "defer" and not j["override"]:
            decide(cid, j["item_id"], "defer", "보완 후 원문 확인 · 판단 유보 유지")
    # the reviewer changes a decision: the draft is stale; «초안 다시 작성» (kind auto) must keep both
    decide(cid, "A-01", "met", "원문 확인 · 행사 목적 적합")
    assert "stale" in codes(opinion.view(cid))
    v4 = opinion.draft(cid)
    heads4 = [i["head"] for i in v4["items"]]
    assert v4["kind"] == "auto" and "[참고]" in heads4 and any(h.startswith("[보완 확인]") for h in heads4)
    assert codes(v4) == ["reack"]
    blocker = v4["confirm_gate"]["blockers"][0]
    assert "[참고]" in blocker["message"]
    _korean_next_step(blocker["message"])
    v5 = opinion.acknowledge(cid, v4["version"])
    assert v5["confirm_gate"]["ok"] and v5["version"] == v4["version"] + 1
    res = opinion.confirm(cid, v5["version"])
    md = opinion.export_path(cid, res["export"]["hwpx"]["name"]).read_text(encoding="utf-8")
    assert "[보완 확인]" in md and "자격증 사본 추가 제출 예정" in md


def test_note_written_before_an_input_change_must_be_acknowledged(home):
    """RA-9: «참가 120명 확인» stays generated-identical after the input changes, so nothing was stale."""
    use_table(keep={"C-03"})
    cid, ins = insurance_case(100_000_000, ocr=False)
    judge.run_case(cid)
    v1 = opinion.draft(cid)
    v2 = opinion.edit(cid, [{"kind": "note", "head": "[참고]", "body": "참가 120명 확인함"}], v1["version"])
    assert codes(v2) == []
    set_amount(cid, ins, 100_000_000, False)  # replacement documents, verdicts unchanged
    judge.run_case(cid)
    view = opinion.view(cid)
    assert view["stale"] is False and codes(view) == ["reack"]
    with pytest.raises(opinion.OpinionError):
        opinion.confirm(cid, v2["version"], export_files=False)
    v3 = opinion.acknowledge(cid, v2["version"])
    assert opinion.confirm(cid, v3["version"], export_files=False)["opinion"]["status"] == "confirmed"
    acks = audits(cid, "opinion.acknowledged")
    assert acks and "120명" not in json.dumps(acks[0]["detail"], ensure_ascii=False)


def test_unchanged_reviewer_text_keeps_its_revision_and_edited_text_gets_the_current_one(home):
    use_table(keep={"C-03"})
    cid, ins = insurance_case(50_000_000, ocr=False)
    judge.run_case(cid)
    v1 = opinion.draft(cid)
    items = [dict(i) for i in v1["items"]]
    items[0]["body"] = items[0]["body"].replace("미달", "미달(원문 확인함)")
    v2 = opinion.edit(cid, items, v1["version"])
    stored = opinion.get_version(cid, v2["version"])["items"][0]
    assert stored["by"] == "reviewer" and stored["rev"] == store.input_rev(cid)
    set_amount(cid, ins, 50_000_000, False)
    judge.run_case(cid)
    assert "reack" in codes(opinion.view(cid))
    generated = opinion.draft(cid)  # a fresh generated draft carries no old reviewer wording
    assert codes(generated) == []


def test_resolved_note_is_dropped_when_the_item_is_open_again(home):
    use_table(keep={"C-03"})
    cid, ins = insurance_case(100_000_000, ocr=False)
    judge.run_case(cid)
    extra = opinion.resolved_items(cid, [{"item_id": "C-03", "title": "보험 보장 금액 기준", "before": "supplement",
                                          "after": "met", "evidence": []}], [])
    v1 = opinion.draft(cid, kind="redraft", extra=extra)
    assert [i["head"] for i in v1["items"]] == ["[보완 확인] 보험 보장 금액"]
    assert [i["head"] for i in opinion.draft(cid)["items"]] == ["[보완 확인] 보험 보장 금액"]  # still true: kept
    decide(cid, "C-03", "supplement", "증권 원본과 다름")
    assert [i["head"] for i in opinion.draft(cid)["items"]] == ["[보완 요청 1] 보험 보장 금액"]


# ---- C-j: absence findings need no page (RB-10) ---------------------------------------------------------

def test_absence_findings_are_not_uncited(home):
    """p4: missing documents and scope-held items have no page to cite; the old gate made reviewers append any
    existing page to pass it."""
    use_table(rules_only=True)
    cid = store.create_case("2026-9992", "가상 서류 누락 사례", "test")
    docs = {dt: add_doc(cid, fn, dt, [f"{fn} 가상 본문"])
            for dt, fn in (("application", "사용신청서.pdf"), ("plan", "행사계획서.pdf"), ("schedule", "행사일정표.pdf"))}
    vals = {"participants": "60", "period_start": "2026-11-10", "period_end": "2026-11-11", "target": "시민 누구나",
            "venue": "가상문화원", "program_units": "2"}
    store.replace_fields(cid, [fv(k, v, docs["plan"], "plan", "행사계획서.pdf", raw="A · B" if k == "program_units" else v)
                               for k, v in vals.items()])
    store.merge_case_meta(cid, missing_docs=[{"doc_type": d, "label": d} for d in ("staffing", "qualification",
                                                                                  "insurance")])
    judge.run_case(cid)
    for j in store.latest_judgments(cid):
        if j["verdict"] == "defer":
            decide(cid, j["item_id"], "defer", "행사 유형 원문 확인 필요")
    op = opinion.draft(cid)
    assert "uncited" not in codes(op), op["confirm_gate"]
    absent = [i for i in op["items"] if not i["citations"]]
    assert absent and all(not i["uncited"] for i in absent)
    # a request the reviewer stripped of its page is still uncited (nearby case)
    items = [dict(i) for i in op["items"]]
    cited = next(i for i in items if opinion.split_body(i["body"])[1])
    cited["body"] = opinion.split_body(cited["body"])[0]
    v2 = opinion.edit(cid, items, op["version"])
    assert "uncited" in codes(v2)
    cited["body"] += " (제출 서류 없음)"  # an explicit marker is accepted (and stays in the text)
    assert "uncited" not in codes(opinion.edit(cid, items, v2["version"]))
    assert opinion.split_body("빠진 서류 → 제출 (제출 서류 없음)") == ("빠진 서류 → 제출 (제출 서류 없음)", [])


# ---- C-k: privacy of audit records; every refusal audited (RA-10, RA-11) -----------------------------

def test_audit_records_hold_no_opinion_text_or_notes(client):
    use_table(keep={"C-03"})
    cid, _ = insurance_case(50_000_000, ocr=False)
    judge.run_case(cid)
    jid = by_item(cid)["C-03"]["id"]
    assert client.post(f"/api/judgments/{jid}/override", json={"verdict": "met", "note": "보험사 비밀 메모"}).status_code == 200
    assert client.post(f"/api/judgments/{jid}/override", json={"verdict": None, "note": "되돌림 메모"}).status_code == 200
    v1 = opinion.draft(cid)
    v2 = opinion.edit(cid, [*v1["items"], {"kind": "note", "head": "[참고]", "body": "담당자 메모 문장"}], v1["version"])
    opinion.confirm(cid, v2["version"], export_files=False)
    text = json.dumps(store.list_audit(cid, 500), ensure_ascii=False)
    for secret in ("보험사 비밀 메모", "되돌림 메모", "담당자 메모 문장", "대인 1인당"):
        assert secret not in text, secret
    ov = audits(cid, "judgment.override")[0]["detail"]
    assert ov["verdict"] == "met" and ov["machine_verdict"] == "supplement" and ov["has_note"] is True
    conf = audits(cid, "opinion.confirmed")[0]["detail"]
    assert conf["items"] == 2 and conf["input_rev"] == store.input_rev(cid) and "lines" not in conf


def test_every_confirm_refusal_is_audited(home):
    use_table(keep={"C-03"})
    cid = store.create_case("2026-9997", "가상", "test")
    with pytest.raises(opinion.OpinionError):
        opinion.confirm(cid, None, export_files=False)  # nothing to confirm
    cid2, _ = insurance_case(100_000_000, ocr=False, case_no="2026-9996")
    judge.run_case(cid2)
    op = opinion.draft(cid2)
    with pytest.raises(opinion.OpinionError):
        opinion.confirm(cid2, op["version"] + 5, export_files=False)  # not the latest version
    j = by_item(cid2)["C-03"]
    store.execute("UPDATE judgments SET payload_json=? WHERE id=?",
                  (json.dumps({**{k: v for k, v in j.items() if k not in ("id", "run_id", "override")},
                               "pending": True}, ensure_ascii=False), j["id"]))
    with pytest.raises(opinion.OpinionError):
        opinion.confirm(cid2, op["version"], export_files=False)  # still judged by the model
    reasons = [a["detail"]["reasons"] for a in audits(cid, "opinion.confirm_refused") + audits(cid2, "opinion.confirm_refused")]
    assert sorted(r[0] for r in reasons) == ["no_opinion", "not_latest", "pending"]
