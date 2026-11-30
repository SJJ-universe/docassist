"""D12 review fixes, round 3, opinion lifecycle. Each test reproduces a finding of the adversarial reviews
of the code (reviewer A 2, 3, 4, 5, 6, 8, 9, 11, 13; reviewer B F2, F3, F5, F8, F9; probes q3, q6, q8, q9) and
checks a nearby case it must not break. Fictional data only.

  D-1  what the reviewer saw is what gets confirmed: confirm and «문구 확인함» carry the screen's fingerprint
  D-2  one mutation at a time per case; an operation in progress blocks the gate; a superseded revision's
       results are never published; overrides only on the latest row of a current run
  D-4  the decision basis covers what was judged (model input, document identity of OCR parts); probability is
       not part of it; an invalidated decision is asked again even when the new verdict is 충족
  D-5  upgrades keep decisions; a failed re-read leaves documents «unverified» until resolved
  D-7  confirmed files show the reviewer's decision and the machine reason separately; confirmed views keep the
       citations frozen at confirmation; export names are reserved atomically
  D-9  old narrative audit fields are migrated to codes; the background queue logs no exception text
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time

import pytest

from docassist import compare, index, judge, llm, model_queue, opinion, pipeline, store
from docassist.models import Evidence

from .d12b_util import add_doc, audits, by_item, codes, decide, fv, insurance_case, set_amount, use_table
from .test_s2a_llm import FakeLLM, offline_client


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


def _korean_next_step(msg: str) -> None:
    assert re.search(r"[가-힣]", msg) and re.search(r"(하세요|누르세요|고치세요)\.?$", msg), msg
    assert not re.search(r"\b[45]\d\d\b|Error|Exception|Traceback|HTTP", msg), msg


def _judged(amount: int = 100_000_000, ocr: bool = False, keep=("C-03",)):
    use_table(keep=set(keep))
    cid, ins = insurance_case(amount, ocr)
    judge.run_case(cid)
    return cid, ins


@pytest.fixture()
def fake_engine(monkeypatch):
    """HWPX/PDF writers that need no document engine: the HWPX file holds the opinion's markdown."""
    from docassist import kordoc_bridge

    def generate(md, out, preset="보고서", extra=None):
        out.parent.mkdir(parents=True, exist_ok=True)
        time.sleep(0.2)  # long enough for a second export to start meanwhile
        out.write_text(md, encoding="utf-8")
        return out

    def render(path, out, fmt="pdf", browser=None):
        out.write_bytes(b"%PDF-1.4 " + path.read_bytes())
        return out

    monkeypatch.setattr(kordoc_bridge, "generate_hwpx", generate)
    monkeypatch.setattr(kordoc_bridge, "render", render)


# ---- D-1: what the reviewer saw is what gets confirmed (RA-4) ------------------------------------------

def test_confirm_refuses_a_screen_drawn_before_the_judgments_changed(home):
    """RA-4: a tab showed ₩100m; another run read ₩200m (still 충족, draft text unchanged, not stale); the old
    tab's «확정» snapshotted ₩200m, which it had never displayed."""
    cid, ins = _judged()
    shown = opinion.draft(cid)
    seen = shown["seen"]
    set_amount(cid, ins, 200_000_000, False)
    judge.run_case(cid)
    view = opinion.view(cid)
    assert view["stale"] is False and codes(view) == [] and view["seen"] != seen
    with pytest.raises(opinion.OpinionError) as e:
        opinion.confirm(cid, shown["version"], export_files=False, seen=seen)
    assert e.value.status == 409 and str(e.value) == opinion.CHANGED_MSG
    assert opinion.CHANGED_MSG == "화면을 연 뒤 판정이 바뀌었습니다. 새로 고친 화면을 확인한 뒤 확정하세요."
    assert audits(cid, "opinion.confirm_refused")[0]["detail"]["reasons"] == ["changed"]
    res = opinion.confirm(cid, view["version"], export_files=False, seen=view["seen"])  # nearby: the fresh screen
    snap = opinion.get_version(cid, view["version"])["snapshot"]
    assert res["opinion"]["status"] == "confirmed" and "2억 원" in snap["judgments"][0]["reason"]


def test_confirm_and_acknowledge_over_http_need_the_screen_fingerprint(client):
    use_table(keep={"C-03"})
    cid, ins = insurance_case(100_000_000, ocr=False)
    judge.run_case(cid)
    v1 = client.post(f"/api/cases/{cid}/opinion/draft").json()["opinion"]
    v2 = client.put(f"/api/cases/{cid}/opinion", json={"items": [{"kind": "note", "head": "[참고]",
                                                                    "body": "참가 120명 확인함"}],
                                                         "base_version": v1["version"]}).json()["opinion"]
    set_amount(cid, ins, 100_000_000, False)
    judge.run_case(cid)
    case_seen = client.get(f"/api/cases/{cid}").json()["seen"]
    old_seen = v2["seen"]
    r = client.post(f"/api/cases/{cid}/opinion/ack", json={"version": v2["version"], "seen": old_seen})
    assert r.status_code == 409 and r.json()["code"] == "changed"
    r = client.post(f"/api/cases/{cid}/opinion/ack", json={"version": v2["version"], "seen": case_seen})
    assert r.status_code == 200
    v3 = r.json()["opinion"]
    assert client.post(f"/api/cases/{cid}/opinion/confirm", json={"version": v3["version"]}).status_code == 409
    r = client.post(f"/api/cases/{cid}/opinion/confirm", json={"version": v3["version"], "seen": v3["seen"]})
    assert r.status_code == 200 and r.json()["opinion"]["status"] == "confirmed"


# ---- D-2: one mutation at a time per case (RA-3, reviewer B F8) ----------------------------------------------

def test_rejudge_waits_for_a_supplement_and_confirm_is_blocked_meanwhile(home, monkeypatch):
    """RA-3: a refresh finished during a paused supplement, made the case fresh again and let a third window
    confirm while the supplement was still active."""
    cid, _ = _judged()
    op = opinion.draft(cid)
    seen: dict = {}

    def add_supplement(case_id, paths, source):
        t = threading.Thread(target=pipeline.refresh_case, args=(case_id,), kwargs={"background": False})
        t.start()
        t.join(1.0)
        seen["refresh_waited"] = t.is_alive()
        seen["thread"] = t
        try:
            opinion.confirm(case_id, op["version"], export_files=False)
            seen["confirm"] = "confirmed"
        except opinion.OpinionError as e:
            seen["confirm"] = (e.status, str(e))
        raise OSError("simulated: the supplement could not be read")

    monkeypatch.setattr(pipeline, "add_supplement", add_supplement)
    with pytest.raises(opinion.OpinionError):
        compare.run_supplement(cid, ["보완자료.zip"], "보완자료.zip")
    seen["thread"].join(30)
    assert seen["refresh_waited"] is True
    assert seen["confirm"] == (409, opinion.BUSY_MSG)
    _korean_next_step(opinion.BUSY_MSG)
    assert audits(cid, "opinion.confirm_refused")[0]["detail"]["reasons"] == ["busy"]
    assert opinion.get_version(cid)["status"] == "draft"


def test_two_rejudgments_run_one_after_the_other(home, monkeypatch):
    """RA-3 (two-run probe): the older run saved last, became the selected run and left the case outdated."""
    cid, _ = _judged()
    entered, release = threading.Event(), threading.Event()
    real = judge.evaluate_item

    def evaluate_item(ctx, item, **kw):
        if threading.current_thread().name == "first":
            entered.set()
            release.wait(10)
        return real(ctx, item, **kw)

    monkeypatch.setattr(judge, "evaluate_item", evaluate_item)
    t1 = threading.Thread(target=judge.run_case, args=(cid,), name="first")
    t1.start()
    assert entered.wait(10)
    t2 = threading.Thread(target=judge.run_case, args=(cid,), name="second")
    t2.start()
    t2.join(1.0)
    second_waited = t2.is_alive()
    release.set()
    t1.join(30)
    t2.join(30)
    assert second_waited
    assert judge.freshness(cid)["ok"]


def test_results_for_a_superseded_revision_are_not_published(home, monkeypatch):
    cid, _ = _judged()
    first = store.latest_run_id(cid)
    real = judge.evaluate_item

    def evaluate_item(ctx, item, **kw):
        store.bump_input_rev(cid)  # the input changed while this run was judging (outside the case operation)
        return real(ctx, item, **kw)

    monkeypatch.setattr(judge, "evaluate_item", evaluate_item)
    judge.run_case(cid)
    assert store.latest_run_id(cid) == first
    last = store.row("SELECT status FROM runs WHERE case_id=? ORDER BY rowid DESC LIMIT 1", (cid,))
    assert last["status"] == "superseded" and judge.freshness(cid)["why"] == "input"
    monkeypatch.setattr(judge, "evaluate_item", real)
    judge.run_case(cid)  # nearby: the next run is published
    assert store.latest_run_id(cid) != first and judge.freshness(cid)["ok"]


def test_override_needs_the_latest_row_of_a_current_run(client):
    """q9, reviewer B F8: a decision recorded on a row a re-run had replaced was accepted («ok») and silently lost."""
    use_table(keep={"C-03"})
    cid, _ = insurance_case(100_000_000, ocr=True)
    judge.run_case(cid)
    old = by_item(cid)["C-03"]
    judge.run_case(cid)
    r = client.post(f"/api/judgments/{old['id']}/override", json={"verdict": "met", "note": "원본 대조 1억 원"})
    assert r.status_code == 409 and r.json()["detail"].endswith("다시 고치세요.")
    assert store.get_judgment(old["id"])["override"] is None
    store.bump_input_rev(cid)  # the documents changed after the run
    cur = by_item(cid)["C-03"]
    r = client.post(f"/api/judgments/{cur['id']}/override", json={"verdict": "met", "note": "원본 대조 1억 원"})
    assert r.status_code == 409 and "다시 판정" in r.json()["detail"]
    hold, held = threading.Event(), threading.Event()

    def busy():
        with store.case_operation(cid, "supplement"):
            held.set()
            hold.wait(10)

    judge.run_case(cid)
    cur = by_item(cid)["C-03"]
    t = threading.Thread(target=busy)
    t.start()
    assert held.wait(5)
    r = client.post(f"/api/judgments/{cur['id']}/override", json={"verdict": "met", "note": "원본 대조 1억 원"})
    hold.set()
    t.join(5)
    assert r.status_code == 409 and "진행 중" in r.json()["detail"]
    r = client.post(f"/api/judgments/{cur['id']}/override", json={"verdict": "met", "note": "원본 대조 1억 원"})
    assert r.status_code == 200  # nearby: the latest row of a current run, nothing in progress


# ---- D-4: the basis covers what was judged; probability is not part of it (RA-2, RA-6, reviewer B F3, F9) --

def test_probability_alone_never_drops_a_decision(home):
    """RA-6, reviewer B F9: a 0.99 -> 0.91 change of an unchanged 충족 deleted the reviewer's decision."""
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
    other = {**row, "pending": False, "verdict": "met", "reason": "확률 0.91 · 근거 행사계획서 1쪽", "deciding": "v3:k1"}
    assert judge.finish_pending(cid, p["id"], other)
    assert store.get_judgment(p["id"])["override"]["verdict"] == "supplement"
    assert not audits(cid, "judgment.override_dropped")


def _safety_case(line: str):
    """A plan whose «안전관리 계획» heading is the only search hit; the line below it is what the model reads."""
    use_table(keep={"C-04"})
    cid = store.create_case("2026-9989", "가상 안전 계획", "test")
    did = add_doc(cid, "행사계획서.hwpx", "plan", ["안전관리 계획", line], file_type="hwpx", kind="paragraph")
    store.execute("UPDATE blocks SET kind='heading' WHERE doc_id=? AND seq=1", (did,))
    return cid, did


def _only_heading(case_id, q, k):
    docs = store.list_documents(case_id)
    did = docs[0]["id"]
    b = store.list_blocks(did)[0]
    return [Evidence(doc_id=did, filename=docs[0]["filename"], page=1, snippet=b["text"], block_id=b["id"],
                     doc_type="plan", score=1.0)]


def test_model_decision_is_dropped_when_the_text_it_read_changes(home, monkeypatch):
    """RA-2: the deciding key hashed the retrieved heading only; the model read the section below it. Staff
    present -> staff absent, same 0.55 probability: the old 충족 decision survived and confirmation passed."""
    monkeypatch.setattr(index, "search", _only_heading)
    cid, did = _safety_case("현장 안전요원 2명 상주 · 비상 연락망 운영")
    fake = FakeLLM({"A": math.log(0.55), "D": math.log(0.45)})
    with llm.use_client(fake.client()):
        judge.run_case(cid)
        j = by_item(cid)["C-04"]
        assert j["verdict"] == "defer" and "문턱" in j["reason"]
        decide(cid, "C-04", "met", "현장 안전요원 상주 확인")
        judge.run_case(cid)  # nearby: the same text keeps the decision
        assert by_item(cid)["C-04"]["override"]["verdict"] == "met"
        store.execute("UPDATE blocks SET text=? WHERE doc_id=? AND seq=2", ("현장 안전요원 없음 · 비상 연락망 미정", did))
        judge.run_case(cid)
    j = by_item(cid)["C-04"]
    assert j["override"] is None and "deciding" in audits(cid, "judgment.override_dropped")[0]["detail"]["changed"]
    assert codes(opinion.draft(cid)) == ["undecided"]


def test_replacement_scan_with_the_same_reading_drops_the_decision(home):
    """q6, reviewer B F3: the reviewer compared scan #1 with its paper original; scan #2 (another file) reads the same
    1억 and silently kept the decision."""
    use_table(keep={"C-03"})
    cid = store.create_case("2026-9941", "가상 보험 교체", "test")
    ins1 = store.add_document(cid, filename="보험증명_스캔.pdf", doc_type="insurance", parse_ok=1, page_count=1,
                              file_type="pdf", sha256="a" * 64)
    store.replace_blocks(ins1, [{"page": 1, "seq": 1, "kind": "paragraph", "text": "대인 배상(1인당): 1억 원",
                                 "table": None, "bbox": None, "styled": False}])
    pipeline.refresh_case(cid, background=False)
    decide(cid, "C-03", "met", "원본(가상손해보험 증권 1) 대조: 1억 원 확인")
    before = store.latest_judgments(cid)

    def replace(sha: str) -> None:
        old = store.list_documents(cid)[0]["id"]
        new = store.add_document(cid, filename="보험증명_재발급_스캔.pdf", doc_type="insurance", parse_ok=1,
                                 page_count=1, file_type="pdf", version=2, sha256=sha)
        store.replace_blocks(new, [{"page": 1, "seq": 1, "kind": "paragraph", "text": "대인 배상(1인당): 1억 원",
                                    "table": None, "bbox": None, "styled": False}])
        store.update_document(new, supersedes=old)
        pipeline.refresh_case(cid, background=False)

    replace("a" * 64)  # nearby: the same file submitted again keeps the decision
    assert by_item(cid)["C-03"]["override"]["verdict"] == "met"
    replace("b" * 64)  # another scan: nobody compared it with its original
    after = store.latest_judgments(cid)
    j = by_item(cid)["C-03"]
    assert (j["verdict"], j["guard"], j["override"]) == ("defer", "scan", None)
    d = compare.judgment_diff(before, after)  # decided 충족 before, 판단 유보 again after: listed, not «met»
    e = next(x for x in d["still_open"] + d["new"] if x["item_id"] == "C-03")
    assert e["changed"] and e["override_dropped"] and d["met"] == 0
    assert codes(opinion.draft(cid, kind="redraft")) == ["undecided"]


def test_invalidated_decision_is_asked_again_even_when_the_new_verdict_is_met(home):
    """RA-6: a dropped decision on an item the machine now calls 충족 left nothing for the gate to ask."""
    cid, ins = _judged(ocr=True)
    decide(cid, "C-03", "supplement", "원본 대조: 증권 원본은 5천만 원")
    set_amount(cid, ins, 100_000_000, False)  # the replacement is typed: the machine now says 충족
    judge.run_case(cid)
    j = by_item(cid)["C-03"]
    assert (j["verdict"], j["override"]) == ("met", None) and j["reask"]
    op = opinion.draft(cid)
    assert codes(op) == ["redecide"]
    msg = op["confirm_gate"]["blockers"][0]["message"]
    assert "C-03" in msg and msg.endswith("확정하세요.")
    with pytest.raises(opinion.OpinionError):
        opinion.confirm(cid, op["version"], export_files=False)
    decide(cid, "C-03", "met", "입력본 1억 원 확인")
    assert codes(opinion.draft(cid)) == []
    judge.run_case(cid)  # nearby: an unchanged re-run keeps the new decision; nothing is asked again
    assert by_item(cid)["C-03"]["override"]["verdict"] == "met" and codes(opinion.draft(cid)) == []


# ---- D-5: upgrades keep decisions; a failed re-read is «unverified» (reviewer B F2, RA-5) ---------------------

@pytest.mark.parametrize("shape", ["0.3.1", "0.3.2"])
def test_upgrade_keeps_decisions_on_an_unchanged_reading(home, shape):
    """q3, reviewer B F2: the first an earlier revision re-judge dropped every an earlier revision/an earlier revision decision although nothing changed."""
    cid, ins = _judged(ocr=True)
    j = by_item(cid)["C-03"]
    payload = {k: v for k, v in j.items() if k not in ("id", "run_id", "override", "reask")}
    if shape == "0.3.1":
        payload.pop("deciding", None)
    else:
        payload["deciding"] = "0123456789ab"  # a an earlier revision key (no version prefix)
    store.execute("UPDATE judgments SET payload_json=? WHERE id=?", (json.dumps(payload, ensure_ascii=False), j["id"]))
    store.execute("UPDATE runs SET app_version=? WHERE id=?", (shape, j["run_id"]))
    decide(cid, "C-03", "met", "원본 대조: 1억 원 확인")
    assert judge.freshness(cid)["why"] == "version"
    judge.run_case(cid)
    assert by_item(cid)["C-03"]["override"]["verdict"] == "met"
    assert not audits(cid, "judgment.override_dropped")
    set_amount(cid, ins, 50_000_000, True)  # nearby: a changed reading still drops it
    judge.run_case(cid)
    assert by_item(cid)["C-03"]["override"] is None


def test_failed_reread_leaves_documents_unverified_until_resolved(client, tmp_path, monkeypatch):
    """RA-5: a legacy document whose re-read failed kept its old text, the run became current and the opinion
    was confirmed with unknown provenance."""
    use_table(keep={"C-03"})
    cid, ins = insurance_case(100_000_000, ocr=False)
    gone = tmp_path / "missing_copy.pdf"
    store.update_document(ins, stored_path=str(gone), parse_rev=None)  # read before an earlier revision; its copy is gone
    pipeline.refresh_case(cid, background=False)
    assert judge.freshness(cid)["ok"]
    op = client.post(f"/api/cases/{cid}/opinion/draft").json()["opinion"]
    assert codes(op)[0] == "unverified"
    blocker = op["confirm_gate"]["blockers"][0]
    assert "보험증명.pdf" in blocker["message"] and blocker["message"].endswith("확정하세요.")
    # what the screen posts: the blocker's documents and the revision the view was drawn at
    assert blocker["docs"] == [ins]
    r = client.post(f"/api/cases/{cid}/documents/verify", json={"doc_ids": blocker["docs"], "rev": op["input_rev"]})
    assert r.status_code == 200
    assert "unverified" not in codes(client.get(f"/api/cases/{cid}/opinion").json()["opinion"])
    assert audits(cid, "doc.provenance_verified")[0]["detail"]["docs"] == [ins]


def test_successful_reread_needs_no_reviewer_resolution(home, monkeypatch):
    from docassist import kordoc_bridge
    from docassist.models import Block, ParsedDoc

    use_table(keep={"C-03"})
    cid, ins = insurance_case(100_000_000, ocr=False)
    store.update_document(ins, stored_path=__file__, parse_rev=None)

    def parse_many(paths, timeout=600):
        return {str(p): ParsedDoc(ok=True, file_type="pdf", page_count=1,
                                  blocks=[Block(page=1, seq=1, kind="paragraph", text="대인 배상(1인당): 1억 원")])
                for p in paths}

    monkeypatch.setattr(kordoc_bridge, "parse_many", parse_many)
    pipeline.refresh_case(cid, background=False)
    assert store.get_document(ins)["parse_rev"] == pipeline.PARSE_REV
    assert "unverified" not in codes(opinion.draft(cid))


# ---- D-7: confirmed files and views (RA-8, RA-9, RA-13, reviewer B F5) --------------------------------

def test_confirmed_file_shows_the_reviewer_decision_and_the_machine_reason(home, fake_engine):
    """q8, reviewer B F5, RA-8: the row read «충족 | … 미달 · 원본과 대조해 판단하세요», nothing said a person decided."""
    cid, _ = _judged(50_000_000, ocr=True, keep=("C-03", "C-01"))
    decide(cid, "C-03", "met", "원본 대조: 1억 원(스캔 오인식)")
    for j in store.latest_judgments(cid):
        if j["item_id"] != "C-03" and j["verdict"] == "defer":
            decide(cid, j["item_id"], "defer", "원문 확인 · 판단 유보 유지")
    op = opinion.draft(cid)
    if op["confirm_gate"]["blockers"]:
        items = [{**it, "body": it["body"] + " (제출 서류 없음)"} if it.get("uncited") else it for it in op["items"]]
        op = opinion.edit(cid, items, op["version"])
    res = opinion.confirm(cid, op["version"])
    snap = opinion.get_version(cid, op["version"])["snapshot"]
    row = next(r for r in snap["judgments"] if r["item_id"] == "C-03")
    assert row["note"] == "원본 대조: 1억 원(스캔 오인식)" and row["overridden"] and row["machine_verdict"] == "defer"
    md = opinion.export_path(cid, res["export"]["hwpx"]["name"]).read_text(encoding="utf-8")
    line = next(ln for ln in md.splitlines() if ln.startswith("| C-03"))
    assert "| 충족 |" in line and "담당자 판단: 원본 대조: 1억 원(스캔 오인식)" in line
    assert "기계 판정 판단 유보:" in line and line.index("담당자 판단") < line.index("기계 판정")
    other = next(ln for ln in md.splitlines() if ln.startswith("| C-01"))
    assert "기계 판정" not in other or "담당자 판단" in other  # nearby: a machine row states only its reason


def test_confirmed_view_keeps_the_citations_frozen_at_confirmation(home):
    """RA-9: after «보험증명.pdf» was replaced, the old confirmed opinion linked to the new document."""
    cid, ins = _judged(50_000_000)
    op = opinion.draft(cid)
    opinion.confirm(cid, op["version"], export_files=False)
    cited = opinion.view(cid, op["version"])["items"][0]["citations"][0]
    assert cited["doc_id"] == ins
    new = store.add_document(cid, filename="보험증명.pdf", doc_type="insurance", parse_ok=1, page_count=1,
                             file_type="pdf", version=2)
    store.replace_blocks(new, [{"page": 1, "seq": 1, "kind": "paragraph", "text": "대인 배상(1인당): 1억 원",
                                "table": None, "bbox": None, "styled": True}])
    store.update_document(new, supersedes=ins)
    assert opinion.view(cid, op["version"])["items"][0]["citations"][0]["doc_id"] == ins
    store.execute("UPDATE opinions SET snapshot_json=NULL WHERE case_id=?", (cid,))  # confirmed before an earlier revision
    assert opinion.view(cid, op["version"])["items"][0]["citations"][0]["doc_id"] == ins
    # nearby: a draft resolves against the current documents
    v2 = opinion.edit(cid, [dict(i) for i in opinion.get_version(cid, op["version"])["items"]] +
                      [{"kind": "note", "head": "[참고]", "body": "새 증명서 확인"}], op["version"])
    assert v2["items"][0]["citations"][0]["doc_id"] == new


def test_two_exports_of_a_confirmed_version_never_share_a_file(home, fake_engine):
    """RA-13: two tabs passed the free-name check before either renderer created its file."""
    cid, _ = _judged()
    op = opinion.draft(cid)
    first = opinion.confirm(cid, op["version"])["export"]["hwpx"]["name"]
    names: list[str] = []
    ts = [threading.Thread(target=lambda: names.append(opinion.export(cid, op["version"])["hwpx"]["name"]))
          for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert len(names) == 2 and len({first, *names}) == 3


# ---- D-9: privacy of old audit records and logs (RA-11) ------------------------------------------------

def test_old_narrative_audit_records_are_migrated_to_codes(home):
    secret = "가상 문서 본문 문장 비밀"
    rows = [
        ("opinion.confirmed", {"items": 2, "lines": [f"[보완 요청 1] {secret}"]}),
        ("judgment.override", {"verdict": "met", "note": secret, "machine_verdict": "defer"}),
        ("judgment.override_cleared", {"previous": "met", "note": secret}),
        ("judgment.override_dropped", {"old_machine": "defer", "override": {"verdict": "met", "note": secret}}),
        ("judge.item_error", {"kind": "ValueError", "detail": secret}),
        ("error", {"kind": "RuntimeError", "detail": secret}),
    ]
    # stored as an older version wrote them: the detail as given (an earlier revision sanitises when writing, so going through
    # store._audit_values here would store clean records and leave the migration nothing to do)
    for action, detail in rows:
        store.execute(store._AUDIT_SQL, (store.now(), "system", action, "c_legacy", "t",  # noqa: SLF001
                                         json.dumps(detail, ensure_ascii=False)))
    stored = "SELECT COUNT(*) AS n FROM audit WHERE detail_json LIKE ?"
    assert store.row(stored, (f"%{secret}%",))["n"] == len(rows)  # the migration has something to do
    store.execute("DELETE FROM store_meta")
    store.init_db()
    store.init_db()  # twice: the migration is idempotent
    assert store.row(stored, (f"%{secret}%",))["n"] == 0  # rewritten in the table, not only hidden when listed
    got = {a["action"]: a["detail"] for a in store.list_audit("c_legacy")}
    assert secret not in json.dumps(got, ensure_ascii=False)
    # an earlier revision: a record that lost a field says so (`migrated: scrubbed`); a reviewer's note leaves `has_note`
    assert got["judgment.override"] == {"verdict": "met", "machine_verdict": "defer", "has_note": True,
                                        "migrated": "scrubbed"}
    assert got["judgment.override_cleared"] == {"previous": "met", "has_note": True, "migrated": "scrubbed"}
    assert got["judgment.override_dropped"]["override"] == {"verdict": "met"}
    assert got["judge.item_error"] == {"kind": "ValueError", "migrated": "scrubbed"}
    assert got["opinion.confirmed"] == {"items": 2, "migrated": "scrubbed"}


def test_log_file_records_exceptions_as_type_and_place_only():
    """The launcher's app.log handler (safelog.ScrubFilter): also tracebacks other code logs (uvicorn's
    «Exception in ASGI application») lose their message, which can quote document text."""
    import sys

    from docassist import safelog

    secret = "가상 문서 본문 문장 비밀"
    try:
        raise ValueError(secret)
    except ValueError:
        rec = logging.LogRecord("uvicorn.error", logging.ERROR, __file__, 1, "Exception in ASGI application", None,
                                sys.exc_info())
    assert safelog.ScrubFilter().filter(rec)
    out = logging.Formatter("%(message)s").format(rec)
    assert secret not in out and "Traceback" not in out
    assert out.startswith("Exception in ASGI application [ValueError at test_d12c_lifecycle.py:")
    plain = logging.LogRecord("docassist", logging.INFO, __file__, 1, "case %s judged", ("c_1",), None)
    assert safelog.ScrubFilter().filter(plain) and plain.getMessage() == "case c_1 judged"  # nearby: unchanged


def test_background_failure_logs_no_exception_text(home, caplog, monkeypatch):
    secret = "가상 문서 본문 문장 비밀"
    cid = store.create_case("2026-9988", "가상", "test")
    run = judge.begin_run(cid)
    store.save_judgments(cid, run, [{"item_id": "A-01", "title": "t", "verdict": "defer", "method": "model",
                                     "reason": judge.PENDING_REASON, "evidence": [], "pending": True}])
    store.finish_run(run)

    def boom(case_id):
        raise RuntimeError(secret)

    monkeypatch.setattr(judge, "build_context", boom)
    caplog.set_level(logging.INFO, logger="docassist.model_queue")
    model_queue.enable(requeue=False)
    try:
        model_queue.submit(cid, run)
        assert model_queue.wait_idle(20)
    finally:
        model_queue.disable()
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in text and secret not in text
    assert all(r.exc_info is None for r in caplog.records)
    assert by_item(cid)["A-01"]["pending"] is False  # nearby: the job still finishes its rows for a person
