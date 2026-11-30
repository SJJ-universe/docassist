"""D12 review fixes, round 4, decisions and opinions. Each test reproduces a finding of the adversarial
confirmation review of the code (reviewer B F2, F5, F6, F8, F10; probes r2, r4a, r4c, r5, r7) and checks a nearby
case it must not break. Fictional data only.

  F-2  a decision made before an earlier revision (no versioned key) carries only onto the same evidence documents and pages: a
       superseding document drops it and the reviewer is asked again; a plain re-read keeps it (D-5)
  F-5  no reviewer text or reviewer draft while another operation changes the case (F5); the audit scrub never
       stops the program from starting (F6); the supplement result lists dropped decisions (F8); a an earlier revision
       confirmation without a stored reason says where the reason is (F10)
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from pathlib import Path

import pytest

from docassist import compare, config, index, judge, llm, opinion, pipeline, store
from docassist.models import Block, Evidence, ParsedDoc

from .d12b_util import audits, by_item, codes, decide, fv, insurance_case, use_table
from .test_s2a_llm import FakeLLM, offline_client


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


# ---- F-2: legacy decisions compare evidence identity (F2, probe r2) ------------------------------------------

def _latest_heading(case_id, q, k):
    """The search hit is the «안전관리 계획» heading of the newest plan; the model reads the line below it."""
    d = store.list_documents(case_id)[-1]
    b = store.list_blocks(d["id"])[0]
    return [Evidence(doc_id=d["id"], filename=d["filename"], page=1, snippet=b["text"], block_id=b["id"],
                     doc_type="plan", score=1.0)]


def _plan(cid: str, line: str, version: int = 1, supersedes: str | None = None, stored: Path | None = None) -> str:
    did = store.add_document(cid, filename="행사계획서.hwpx", doc_type="plan", parse_ok=1, page_count=1,
                             file_type="hwpx", version=version, sha256=("a" if version == 1 else "b") * 64,
                             stored_path=str(stored) if stored else None)
    store.replace_blocks(did, [
        {"page": 1, "seq": 1, "kind": "heading", "text": "안전관리 계획", "table": None, "bbox": None, "styled": True},
        {"page": 1, "seq": 2, "kind": "paragraph", "text": line, "table": None, "bbox": None, "styled": True}])
    if supersedes:
        store.update_document(did, supersedes=supersedes)
    return did


def _legacy_decision(cid: str, p: float) -> None:
    """Judge C-04 below the threshold, rewrite the row as an earlier revision wrote it (12-character key without a version
    prefix, run) and record the reviewer's 충족 on it."""
    with llm.use_client(FakeLLM({"A": math.log(p), "D": math.log(1 - p)}).client()):
        judge.run_case(cid, background=False)
    j = by_item(cid)["C-04"]
    assert j["verdict"] == "defer" and "문턱" in j["reason"]
    payload = {k: v for k, v in j.items() if k not in ("id", "run_id", "override", "reask")}
    payload["deciding"] = "0123456789ab"
    store.execute("UPDATE judgments SET payload_json=? WHERE id=?", (json.dumps(payload, ensure_ascii=False), j["id"]))
    store.execute("UPDATE runs SET app_version='0.3.2' WHERE id=?", (j["run_id"],))
    decide(cid, "C-04", "met", "안전요원 2명 상주 확인")


def test_legacy_model_decision_does_not_carry_onto_a_superseding_document(home, monkeypatch):
    """r2: the first an earlier revision run of a case waiting for a supplement carried the an earlier revision decision (충족 on «안전요원 2명
    상주») onto the supplement's plan («안전요원 없음»): both readings were «확률 · 문턱 0.80 미달»."""
    monkeypatch.setattr(index, "search", _latest_heading)
    use_table(keep={"C-04"})
    cid = store.create_case("2026-9971", "가상 안전 계획", "test")
    p1 = _plan(cid, "현장 안전요원 2명 상주 · 비상 연락망 운영")
    _legacy_decision(cid, 0.55)
    before = store.latest_judgments(cid)
    _plan(cid, "현장 안전요원 없음 · 비상 연락망 미정", version=2, supersedes=p1)
    with llm.use_client(FakeLLM({"A": math.log(0.62), "D": math.log(0.38)}).client()):
        judge.run_case(cid, background=False)
    after = store.latest_judgments(cid)
    j = by_item(cid)["C-04"]
    assert (j["verdict"], j["override"]) == ("defer", None) and j["reask"]["previous"] == "met"
    assert "evidence" in j["reask"]["changed"]
    assert "evidence" in audits(cid, "judgment.override_dropped")[0]["detail"]["changed"]
    d = compare.judgment_diff(before, after)
    e = next(x for x in d["still_open"] if x["item_id"] == "C-04")
    assert e["override_dropped"] and e["changed"] and d["met"] == 0
    assert codes(opinion.draft(cid, kind="redraft")) == ["undecided"]


def test_legacy_model_decision_survives_a_plain_reread_of_the_same_document(home, monkeypatch, tmp_path):
    """D-5 still holds: the upgrade re-reads the stored copy into the same document row (same id and pages)."""
    monkeypatch.setattr(index, "search", _latest_heading)
    use_table(keep={"C-04"})
    cid = store.create_case("2026-9972", "가상 안전 계획", "test")
    copy = tmp_path / "행사계획서.hwpx"
    copy.write_bytes(b"fictional")
    p1 = _plan(cid, "현장 안전요원 2명 상주 · 비상 연락망 운영", stored=copy)
    _legacy_decision(cid, 0.55)
    store.update_document(p1, parse_rev=None)  # read: refresh_case reads it again from its copy

    def parse_many(paths, timeout=600):
        return {str(p): ParsedDoc(ok=True, file_type="hwpx", page_count=1, blocks=[
            Block(page=1, seq=1, kind="heading", text="안전관리 계획"),
            Block(page=1, seq=2, kind="paragraph", text="현장 안전요원 2명 상주 · 비상 연락망 운영")]) for p in paths}

    from docassist import kordoc_bridge

    monkeypatch.setattr(kordoc_bridge, "parse_many", parse_many)
    with llm.use_client(FakeLLM({"A": math.log(0.62), "D": math.log(0.38)}).client()):
        pipeline.refresh_case(cid, background=False)
    assert store.get_document(p1)["parse_rev"] == pipeline.PARSE_REV
    j = by_item(cid)["C-04"]
    assert j["override"]["verdict"] == "met" and not j.get("reask")
    assert not audits(cid, "judgment.override_dropped")


def test_basis_changes_compares_evidence_only_for_legacy_rows():
    old = {"verdict": "defer", "guard": None, "reason": "확률 · 문턱 0.80 미달", "deciding": "0123456789ab",
           "ocr_docs": [], "evidence": [["d_1", 1]]}
    new = {**old, "deciding": "v3:mabc", "evidence": [["d_2", 1]]}
    assert judge.basis_changes(old, new) == ["evidence"]
    assert judge.basis_changes(old, {**new, "evidence": [["d_1", 1]]}) == []
    v3 = {**old, "deciding": "v3:mabc"}  # both current: the key decides, evidence documents are not compared
    assert judge.basis_changes(v3, {**v3, "evidence": [["d_2", 1]]}) == []
    assert judge.machine_basis({"verdict": "met", "reason": "r", "evidence": [
        {"doc_id": "d_2", "page": 3}, {"doc_id": "d_1", "page": 1}, {"doc_id": "d_1", "page": 1}]})["evidence"] == \
        [["d_1", 1], ["d_2", 3]]


# ---- F-5 (F5): no reviewer text while another operation changes the case (probe r7) -------------------------

NOTE = {"kind": "note", "head": "[참고]", "body": "보험 대인 보장 5천만 원 확인함 · 증권 재발급 받아 다시 제출하도록 안내"}


def _busy(cid: str):
    held, hold = threading.Event(), threading.Event()

    def run():
        with store.case_operation(cid, "judge"):
            held.set()
            hold.wait(20)

    t = threading.Thread(target=run)
    t.start()
    assert held.wait(5)
    return t, hold


def test_reviewer_text_and_drafts_are_refused_while_the_case_is_being_rejudged(client):
    """r7: a note saved during a re-judgment was stamped with the revision that run publishes, so it never needed
    «문구 확인함» although it was written against the judgments from before the change."""
    use_table(keep={"C-03"})
    cid, _ = insurance_case(50_000_000, ocr=False)
    judge.run_case(cid)
    op = opinion.draft(cid)
    t, hold = _busy(cid)
    try:
        with pytest.raises(opinion.OpinionError) as e:
            opinion.edit(cid, [*op["items"], NOTE], op["version"])
        assert (e.value.status, e.value.code) == (409, "busy") and str(e.value).endswith("하세요.")
        with pytest.raises(opinion.OpinionError) as e:
            opinion.draft(cid, from_screen=True)
        assert e.value.code == "busy"
        r = client.put(f"/api/cases/{cid}/opinion", json={"items": [*op["items"], NOTE], "base_version": op["version"]})
        assert r.status_code == 409 and r.json()["code"] == "busy"
        r = client.post(f"/api/cases/{cid}/opinion/draft")
        assert r.status_code == 409 and r.json()["code"] == "busy"
        assert opinion.get_version(cid)["version"] == op["version"]
    finally:
        hold.set()
        t.join(10)
    assert [a["detail"]["reasons"] for a in audits(cid, "opinion.edit_refused")] == [["busy"], ["busy"]]
    assert len(audits(cid, "opinion.draft_refused")) == 2
    v = opinion.edit(cid, [*op["items"], NOTE], op["version"])  # nearby: nothing in progress
    assert v["version"] == op["version"] + 1 and v["items"][-1]["body"] == NOTE["body"]
    assert client.post(f"/api/cases/{cid}/opinion/draft").status_code == 200


def test_supplement_still_redrafts_inside_its_own_operation(home, monkeypatch):
    """The supplement's own redraft runs inside the supplement's case operation: it is not a reviewer draft."""
    cid, _ = _judged_insurance(50_000_000)
    op = opinion.draft(cid)
    opinion.edit(cid, [*op["items"], NOTE], op["version"])

    def add_supplement(case_id, paths, source):
        assert store.case_busy(case_id) == "supplement"
        new = store.add_document(case_id, filename="보험증명_재발급.pdf", doc_type="insurance", parse_ok=1,
                                 page_count=1, file_type="pdf", version=2)
        store.replace_blocks(new, [{"page": 1, "seq": 1, "kind": "paragraph", "text": "대인 배상(1인당): 1억 원",
                                    "table": None, "bbox": None, "styled": True}])
        return [new]

    monkeypatch.setattr(pipeline, "add_supplement", add_supplement)
    res = compare.run_supplement(cid, ["보완자료.zip"], "보완자료.zip")
    red = opinion.get_version(cid)
    assert res["opinion_version"] == red["version"] > op["version"] + 1 and red["kind"] == "redraft"
    assert any(i["body"] == NOTE["body"] for i in red["items"])
    assert not audits(cid, "opinion.draft_refused")


def _judged_insurance(amount: int, ocr: bool = False):
    use_table(keep={"C-03"})
    cid, ins = insurance_case(amount, ocr)
    judge.run_case(cid)
    return cid, ins


# ---- F-5 (F6): a damaged audit table never stops the program from starting (probe r5) ------------------------

def _fill_audit(n: int, secret: str) -> None:
    """n override records with a narrative note, stored as an older version wrote them (the detail as given:
    store._audit_values sanitises which would leave the scrub nothing to do)."""
    rows = [(store.now(), "reviewer", "judgment.override", "c_legacy", "C-03",
             json.dumps({"verdict": "met", "note": f"{secret} {i} " + "가상 문서 문장 " * 30}, ensure_ascii=False))
            for i in range(n)]
    with store.connect() as c:
        c.executemany(store._AUDIT_SQL, rows)  # noqa: SLF001
        c.execute("DELETE FROM store_meta")  # written by a version before the scrub
    with store.connect() as c:  # after the commit: everything into the main file
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert store.row("SELECT COUNT(*) AS n FROM audit WHERE detail_json LIKE ?", (f"%{secret}%",))["n"] == n


def test_audit_scrub_runs_in_batches_and_once(home, monkeypatch):
    secret = "가상 비밀 메모"
    _fill_audit(25, secret)
    monkeypatch.setattr(store, "AUDIT_SCRUB_BATCH", 4)
    seen: list[int] = []
    real = store.connect

    def counting():
        seen.append(1)
        return real()

    monkeypatch.setattr(store, "connect", counting)
    store.init_db()
    monkeypatch.setattr(store, "connect", real)
    left = store.row("SELECT COUNT(*) AS n FROM audit WHERE detail_json LIKE ?", (f"%{secret}%",))["n"]
    assert left == 0 and len(seen) >= 1 + 25 // 4  # one transaction per batch (plus the schema step)
    assert store.row("SELECT value FROM store_meta WHERE key=?", (store.AUDIT_SCRUB,))
    assert store._scrub_audit() == 0  # noqa: SLF001 - once per data folder


def _damage_audit(db: Path, page_size: int) -> bool:
    """Overwrite part of one page in the audit table's area; True when the audit scan now fails while the case
    list is still readable (the probe's damage)."""
    size = db.stat().st_size
    pristine = db.read_bytes()
    for share in range(55, 95, 5):
        db.write_bytes(pristine)
        with open(db, "r+b") as f:
            f.seek((size * share // 100) // page_size * page_size + 64)
            f.write(b"\xff" * 2048)
        c = sqlite3.connect(db)
        try:
            try:
                c.execute("SELECT id, detail_json FROM audit").fetchall()
                continue
            except sqlite3.DatabaseError:
                pass
            try:
                c.execute("SELECT * FROM cases").fetchall()
                return True
            except sqlite3.DatabaseError:
                continue
        finally:
            c.close()
    return False


def test_damaged_audit_table_does_not_stop_the_start(home, caplog):
    """r5: an earlier revision ran the scrub inside the start-up transaction; one damaged audit page made every start fail with
    «예상하지 못한 문제로 프로그램을 켜지 못했습니다»; an earlier revision opened the same folder."""
    store.create_case("2026-9990", "가상 진행 중 사례", "test")
    _fill_audit(3000, "가상 비밀 메모")
    db = config.get_settings().db_path
    page_size = store.row("PRAGMA page_size")["page_size"]
    for suffix in ("-wal", "-shm"):
        Path(str(db) + suffix).unlink(missing_ok=True)
    assert _damage_audit(db, page_size), "could not damage the audit table alone"
    caplog.set_level("WARNING", logger="docassist.store")
    store.init_db()  # must not raise
    assert [c["case_no"] for c in store.list_cases()] == ["2026-9990"]
    assert not store.row("SELECT value FROM store_meta WHERE key=?", (store.AUDIT_SCRUB,))  # tried again next start
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "Error" in text and "가상" not in text and "malformed" not in text  # the type only


# ---- F-5 (F8): the supplement result lists dropped decisions whatever the new verdict (probe r4a) -------------

def test_dropped_decision_on_a_now_met_item_is_listed_as_still_open(home):
    """r4 (a): a reviewer decision on a scan hold, then the typed certificate of the same policy: the machine says
    충족, the decision is dropped (gate «redecide»), and the supplement result said nothing about C-03."""
    use_table(keep={"C-03"})
    cid, scan = insurance_case(100_000_000, ocr=True)
    scanned = [fv("insurance_person_limit", "100000000", scan, "insurance", "보험증명.pdf", ocr=True, raw="1억 원"),
               fv("insurance_policy_no", "2026A0001", scan, "insurance", "보험증명.pdf", ocr=True),
               fv("insurer", "가상화재", scan, "insurance", "보험증명.pdf", ocr=True),
               fv("insured", "가상문화원", scan, "insurance", "보험증명.pdf", ocr=True)]  # an earlier revision (H-6): resolved
    store.replace_fields(cid, scanned)
    judge.run_case(cid)
    assert (by_item(cid)["C-03"]["verdict"], by_item(cid)["C-03"]["guard"]) == ("defer", "scan")
    decide(cid, "C-03", "met", "원본 대조 1억 원")
    before = store.latest_judgments(cid)
    typed = store.add_document(cid, filename="보험증명_전자.pdf", doc_type="insurance", parse_ok=1, page_count=1,
                               file_type="pdf")
    store.replace_blocks(typed, [{"page": 1, "seq": 1, "kind": "paragraph", "text": "대인 배상(1인당): 1억 원",
                                  "table": None, "bbox": None, "styled": True}])
    store.replace_fields(cid, [*scanned,
                               fv("insurance_person_limit", "100000000", typed, "insurance", "보험증명_전자.pdf",
                                  raw="1억 원"),
                               fv("insurance_policy_no", "2026A0001", typed, "insurance", "보험증명_전자.pdf"),
                               fv("insurer", "가상화재", typed, "insurance", "보험증명_전자.pdf"),
                               fv("insured", "가상문화원", typed, "insurance", "보험증명_전자.pdf")])
    judge.run_case(cid)
    after = store.latest_judgments(cid)
    a = by_item(cid)["C-03"]
    assert (a["verdict"], a["override"]) == ("met", None) and a["reask"]
    d = compare.judgment_diff(before, after)
    e = next(x for x in d["still_open"] if x["item_id"] == "C-03")
    assert e["override_dropped"] and e["reask"] and e["changed"] and e["note"] == compare.REDECIDE_NOTE
    assert d["met"] == 0 and d["resolved"] == [] and d["new"] == []


def test_unanswered_reask_is_listed_and_an_unchanged_item_is_not():
    before = [{"item_id": "C-03", "verdict": "met", "reason": "r", "override": None,
               "reask": {"previous": "supplement", "changed": ["deciding"]}},
              {"item_id": "C-02", "verdict": "met", "reason": "r", "override": None}]
    after = [{**before[0]}, {**before[1]}]
    d = compare.judgment_diff(before, after)
    assert [e["item_id"] for e in d["still_open"]] == ["C-03"] and d["still_open"][0]["reask"]
    assert d["met"] == 1  # nearby: C-02 met before and after, no decision involved


# ---- F-5 (F10): a confirmation made by an earlier revision says where the reviewer's reason is (probe r4c) ------------------

def test_snapshot_without_a_stored_reason_points_to_the_file_of_that_time(home):
    cid, _ = _judged_insurance(50_000_000, ocr=True)
    decide(cid, "C-03", "met", "원본 대조: 1억 원(스캔 오인식)")
    op = opinion.draft(cid)
    opinion.confirm(cid, op["version"], export_files=False)
    md = opinion.to_markdown(cid, opinion.get_version(cid, op["version"]))
    row = next(ln for ln in md.splitlines() if ln.startswith("| C-03"))
    assert "담당자 판단: 원본 대조: 1억 원(스캔 오인식)" in row  # nearby: a an earlier revision+ snapshot keeps the note
    r = opinion.get_version(cid, op["version"])
    snap = r["snapshot"]
    for j in snap["judgments"]:
        j.pop("note", None)  # what an earlier revision stored
    snap.pop("citations", None)
    store.execute("UPDATE opinions SET snapshot_json=? WHERE id=?", (json.dumps(snap, ensure_ascii=False), r["id"]))
    md = opinion.to_markdown(cid, opinion.get_version(cid, op["version"]))
    row = next(ln for ln in md.splitlines() if ln.startswith("| C-03"))
    assert opinion.LEGACY_REASON in row and "사유 기록 없음" not in row
    assert opinion.LEGACY_REASON == "판정 기록이 없는 확정본: 담당자 사유는 확정 당시 파일에 있음"
    assert "| 충족 |" in row and "기계 판정 판단 유보:" in row


# ---- G-3 (RA-3): confirm and «문구 확인함» name the opinion version the screen shows ----------------------

def test_an_old_fingerprint_without_a_version_never_confirms_a_newer_unseen_text(client):
    """RA-3: a client read v1; another client saved v2 (judgments unchanged); posting only the old fingerprint
    confirmed v2, whose text the first client never showed."""
    use_table(keep={"C-03"})
    cid, _ = insurance_case(50_000_000, ocr=False)
    judge.run_case(cid)
    v1 = client.post(f"/api/cases/{cid}/opinion/draft").json()["opinion"]
    old_seen = v1["seen"]
    v2 = client.put(f"/api/cases/{cid}/opinion", json={"items": [*v1["items"], NOTE],
                                                         "base_version": v1["version"]}).json()["opinion"]
    assert v2["seen"] == old_seen  # the judgments did not change
    r = client.post(f"/api/cases/{cid}/opinion/confirm", json={"seen": old_seen})
    assert r.status_code == 400 and r.json()["code"] == "no_version" and r.json()["error"].endswith("확정하세요.")
    r = client.post(f"/api/cases/{cid}/opinion/confirm", json={"version": v1["version"], "seen": old_seen})
    assert r.status_code == 409 and r.json()["code"] == "not_latest"
    assert opinion.get_version(cid)["status"] == "draft"
    assert [a["detail"]["reasons"] for a in audits(cid, "opinion.confirm_refused")][-1] == ["no_version"]
    r = client.post(f"/api/cases/{cid}/opinion/ack", json={"seen": old_seen})
    assert r.status_code == 400 and r.json()["code"] == "no_version"
    # nearby: the screen that shows v2 names it and confirms it
    r = client.post(f"/api/cases/{cid}/opinion/confirm", json={"version": v2["version"], "seen": v2["seen"]})
    assert r.status_code == 200 and r.json()["opinion"]["status"] == "confirmed"


# ---- G-7 (RA-7): the audit migration codes malformed and nested records, version 2 ------------------------

def test_malformed_and_nested_narrative_audit_records_are_rewritten(home):
    secret = "가상 문서 본문 문장 비밀"
    rows = [
        ("judgment.override", '{"verdict": "met", "note": "' + secret),          # truncated JSON
        ("opinion.confirmed", json.dumps(f"[보완 요청 1] {secret}", ensure_ascii=False)),  # not a record
        ("opinion.drafted", json.dumps({"items": [{"head": "h", "body": secret}], "kind": "auto"},
                                       ensure_ascii=False)),                     # a note inside a list
        ("judgment.override", json.dumps({"verdict": "met", "has_note": True})),  # already clean
    ]
    for action, detail in rows:
        store.execute("INSERT INTO audit(ts, actor, action, case_id, target, detail_json) VALUES (?,?,?,?,?,?)",
                      (store.now(), "system", action, "c_legacy", "t", detail))
    # list_audit tolerates the corrupt rows before the migration ran
    shown = json.dumps(store.list_audit("c_legacy"), ensure_ascii=False)
    assert "migrated" in shown and secret not in shown
    store.execute("UPDATE store_meta SET key='audit_scrub_v1'")  # a folder migrated by an earlier revision runs version 3 again
    store.init_db()
    raw = [r["detail_json"] for r in store.rows("SELECT detail_json FROM audit WHERE case_id='c_legacy' ORDER BY id")]
    assert secret not in " ".join(raw)
    # an earlier revision (H-9, reviewer A round 5): the heading nested in «items» no longer survives; the allowlist of
    # «opinion.drafted» permits a count there, so the record keeps its codes and is marked scrubbed
    assert [json.loads(x) for x in raw] == [store.UNREADABLE_AUDIT, store.NONCONFORMING_AUDIT,
                                             {"kind": "auto", "migrated": "scrubbed"},
                                             {"verdict": "met", "has_note": True}]
    assert "head" not in raw[2] and "body" not in raw[2]
    assert store.row("SELECT value FROM store_meta WHERE key=?", (store.AUDIT_SCRUB,))
    assert store.AUDIT_SCRUB == "audit_scrub_v5"  # an earlier revision (J-9): v5 (was v4)
