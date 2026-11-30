"""D12 review fixes, round 5, decisions, opinions and records. Each test reproduces a finding of the adversarial
confirmation reviews of the code (reviewer A 4, 8, 9; reviewer B and its side note; probes h1, a1) and checks a
nearby case it must not break. Fictional data only.

  H-5  «원본 확인함» acknowledges only what the screen showed: the blocker's documents and the input revision, refused
       when missing (400), stale or not current (409 «changed») or during a change (409 «busy»); a stale-version
       «문구 확인함» is 409 «not_latest»
  H-9  audit records are sanitised by an allowlist per action, with nesting and size limits (migration v3)
  H-11 a job closed because a supplement or a re-judgment failed says so
"""

from __future__ import annotations

import json
import threading

import pytest

from docassist import judge, llm, store
from docassist import opinion  # noqa: F401 - registers the opinion tables before the data folder is made

from .d12b_util import audits, codes, insurance_case, use_table
from .test_s2a_llm import offline_client


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


# ---- H-5: «원본 확인함» acknowledges only what the screen showed (reviewer A 4, reviewer B 4; probe h1) -------------------------

def _unreadable_case(client) -> tuple[str, str, dict]:
    """C-03 over an insurance certificate plus an unreadable plan; the opinion view the screen shows."""
    use_table(keep={"C-03"})
    cid, _ = insurance_case(100_000_000, ocr=False)
    bad = store.add_document(cid, filename="행사계획서_암호.hwp", doc_type="plan", parse_ok=0, page_count=0,
                             file_type="hwp", parse_error="문서를 읽지 못했습니다.")
    judge.run_case(cid)
    view = client.post(f"/api/cases/{cid}/opinion/draft").json()["opinion"]
    return cid, bad, view


def test_the_screen_acknowledges_exactly_the_documents_its_gate_named(client):
    cid, bad, view = _unreadable_case(client)
    blocker = next(b for b in view["confirm_gate"]["blockers"] if b["code"] == "unreadable")
    assert blocker["docs"] == [bad] and isinstance(view["input_rev"], int)
    r = client.post(f"/api/cases/{cid}/documents/verify", json={"doc_ids": blocker["docs"], "rev": view["input_rev"]})
    assert r.status_code == 200 and r.json()["verified"] == [bad]
    assert store.get_document(bad)["verified_by"] == "reviewer"
    assert "unreadable" not in codes(client.get(f"/api/cases/{cid}/opinion").json()["opinion"])


@pytest.mark.parametrize("body, code", [({}, "no_docs"), ({"doc_ids": []}, "no_docs"), ({"doc_ids": "d_1"}, "no_docs"),
                                        ({"doc_ids": ["x"]}, "no_rev"), ({"doc_ids": ["x"], "rev": "3"}, "no_rev")])
def test_a_request_that_names_nothing_acknowledges_nothing(client, body, code):
    """reviewer B 4: the shipped button posted {} and the server read it as «every unread or unverified document»."""
    cid, bad, view = _unreadable_case(client)
    if body.get("doc_ids") == ["x"]:
        body = {**body, "doc_ids": [bad]}
    r = client.post(f"/api/cases/{cid}/documents/verify", json=body)
    assert r.status_code == 400 and r.json()["code"] == code and r.json()["error"].endswith("누르세요.")
    assert store.get_document(bad)["verified_by"] is None


def test_a_stale_screen_cannot_acknowledge_a_replacement_it_never_showed(client):
    """reviewer A 4: window A shows unreadable D1; window B's supplement adds unreadable D2; A's stale button ticked D2."""
    cid, d1, view_a = _unreadable_case(client)
    d2 = store.add_document(cid, filename="행사계획서_암호_수정.hwp", doc_type="plan", parse_ok=0, page_count=0,
                            file_type="hwp", version=2)
    judge.run_case(cid)  # window B: the documents and the revision moved on
    r = client.post(f"/api/cases/{cid}/documents/verify", json={"doc_ids": [d1], "rev": view_a["input_rev"]})
    assert r.status_code == 409 and r.json()["code"] == "changed"
    r = client.post(f"/api/cases/{cid}/documents/verify", json={"doc_ids": [d2], "rev": view_a["input_rev"]})
    assert r.status_code == 409 and r.json()["code"] == "changed"
    assert store.get_document(d1)["verified_by"] is None and store.get_document(d2)["verified_by"] is None
    assert [a["detail"]["reasons"] for a in audits(cid, "doc.verify_refused")] == [["changed"], ["changed"]]
    view_b = client.get(f"/api/cases/{cid}/opinion").json()["opinion"]  # nearby: the redrawn screen may
    blocker = next(b for b in view_b["confirm_gate"]["blockers"] if b["code"] == "unreadable")
    assert sorted(blocker["docs"]) == sorted([d1, d2])
    r = client.post(f"/api/cases/{cid}/documents/verify", json={"doc_ids": blocker["docs"], "rev": view_b["input_rev"]})
    assert r.status_code == 200


def test_ids_that_are_not_currently_unread_are_refused(client):
    cid, bad, view = _unreadable_case(client)
    readable = next(d["id"] for d in store.list_documents(cid) if d["parse_ok"])
    for ids in ([readable], [bad, readable], ["d_nonexistent"]):
        r = client.post(f"/api/cases/{cid}/documents/verify", json={"doc_ids": ids, "rev": view["input_rev"]})
        assert r.status_code == 409 and r.json()["code"] == "changed", ids
    assert store.get_document(bad)["verified_by"] is None
    r = client.post(f"/api/cases/{cid}/documents/verify", json={"doc_ids": [bad], "rev": view["input_rev"]})
    assert r.status_code == 200
    r = client.post(f"/api/cases/{cid}/documents/verify", json={"doc_ids": [bad], "rev": view["input_rev"]})
    assert r.status_code == 200 and r.json()["verified"] == []  # already acknowledged: a replay is a no-op


def test_no_acknowledgement_while_another_change_runs(client):
    """reviewer B 4: during a running supplement the route answered 200 and ticked the files."""
    cid, bad, view = _unreadable_case(client)
    held, hold = threading.Event(), threading.Event()

    def run():
        with store.case_operation(cid, "supplement"):
            held.set()
            hold.wait(20)

    t = threading.Thread(target=run)
    t.start()
    assert held.wait(5)
    try:
        r = client.post(f"/api/cases/{cid}/documents/verify", json={"doc_ids": [bad], "rev": view["input_rev"]})
        assert r.status_code == 409 and r.json()["code"] == "busy"
    finally:
        hold.set()
        t.join(10)
    assert store.get_document(bad)["verified_by"] is None
    r = client.post(f"/api/cases/{cid}/documents/verify", json={"doc_ids": [bad], "rev": view["input_rev"]})
    assert r.status_code == 200  # nearby: once it has finished


def test_a_stale_version_acknowledgement_is_coded_not_latest(client):
    """reviewer A (checks that held): a stale-version «문구 확인함» returned 409 with an empty code."""
    use_table(keep={"C-03"})
    cid, _ = insurance_case(50_000_000, ocr=False)
    judge.run_case(cid)
    v1 = client.post(f"/api/cases/{cid}/opinion/draft").json()["opinion"]
    note = {"kind": "note", "head": "[참고]", "body": "가상 메모"}
    v2 = client.put(f"/api/cases/{cid}/opinion", json={"items": [*v1["items"], note],
                                                         "base_version": v1["version"]}).json()["opinion"]
    r = client.post(f"/api/cases/{cid}/opinion/ack", json={"version": v1["version"], "seen": v1["seen"]})
    assert r.status_code == 409 and r.json()["code"] == "not_latest" and r.json()["error"].endswith("누르세요.")
    assert audits(cid, "opinion.ack_refused")[0]["detail"]["reasons"] == ["not_latest"]
    r = client.post(f"/api/cases/{cid}/opinion/ack", json={"version": v2["version"], "seen": v2["seen"]})
    assert r.status_code == 200  # nearby: the latest version


# ---- H-9: audit records are sanitised by an allowlist (reviewer A 8 and 9; probe a1) ------------------------------------

SECRET = "FICTIONAL DOCUMENT TEXT 가상 문서 본문"


def _raw_audit(action: str, detail_json: str, case_id: str = "c_legacy") -> None:
    store.execute("INSERT INTO audit(ts, actor, action, case_id, target, detail_json) VALUES (?,?,?,?,?,?)",
                  (store.now(), "system", action, case_id, "t", detail_json))


def _details(case_id: str = "c_legacy") -> list[dict]:
    return [json.loads(r["detail_json"]) for r in
            store.rows("SELECT detail_json FROM audit WHERE case_id=? ORDER BY id", (case_id,))]


NARRATIVE_ROWS = [
    ("opinion.drafted", json.dumps({"items": [{"head": SECRET}], "kind": "auto"}, ensure_ascii=False)),   # reviewer A 8
    ("opinion.drafted", json.dumps({"items": [SECRET], "kind": "auto"}, ensure_ascii=False)),             # reviewer A 8
    ("opinion.confirmed", json.dumps({"items": 3, "lines": [SECRET], "stale": False}, ensure_ascii=False)),
    ("judgment.override", json.dumps({"verdict": "met", "note": SECRET}, ensure_ascii=False)),
    ("judge.item_error", json.dumps({"kind": "ValueError", "detail": SECRET}, ensure_ascii=False)),
    ("judgment.override_dropped", json.dumps({"old_machine": "defer", "override": {"verdict": "met", "x": SECRET},
                                              "changed": ["reason"]}, ensure_ascii=False)),
    ("doc.parsed", json.dumps({"ok": True, "pages": SECRET}, ensure_ascii=False)),        # a value of another shape
    ("some.future_action", json.dumps({"kind": "x"})),                                    # an action never written
]
EXPECTED = [
    {"kind": "auto", "migrated": "scrubbed"},
    {"kind": "auto", "migrated": "scrubbed"},
    {"items": 3, "stale": False, "migrated": "scrubbed"},
    {"verdict": "met", "has_note": True, "migrated": "scrubbed"},
    {"kind": "ValueError", "migrated": "scrubbed"},
    {"old_machine": "defer", "override": {"verdict": "met"}, "changed": ["reason"], "migrated": "scrubbed"},
    {"ok": True, "migrated": "scrubbed"},
    {"migrated": "unknown_action"},
]


def test_narrative_inside_accepted_containers_is_removed_by_the_migration(home):
    """reviewer A 8: «_codes_only» was a key blacklist; a heading inside «items» and a list of sentences survived the
    migration and list_audit, and the scrub considered the second record clean."""
    for action, detail in NARRATIVE_ROWS:
        _raw_audit(action, detail)
    shown = json.dumps(store.list_audit("c_legacy"), ensure_ascii=False)
    assert SECRET not in shown and "scrubbed" in shown  # list_audit sanitises before the migration ran
    store.execute("DELETE FROM store_meta")
    store.execute("INSERT INTO store_meta(key, value) VALUES ('audit_scrub_v2', '1')")  # a an earlier revision folder
    store.init_db()
    assert _details() == EXPECTED
    assert SECRET not in json.dumps(_details(), ensure_ascii=False)
    assert store.AUDIT_SCRUB == "audit_scrub_v5" and store.row("SELECT 1 AS x FROM store_meta WHERE key=?",
                                                               (store.AUDIT_SCRUB,))  # an earlier revision: v5 (was v4)
    store.execute("DELETE FROM store_meta")
    assert store._scrub_audit() == 0  # noqa: SLF001 - sanitised records pass unchanged (idempotent)


def test_deep_or_large_audit_records_never_stop_the_start_or_the_list(home):
    """reviewer A 9: a 2.4 KB record of 1,200 nested arrays raised RecursionError in the scrub and in list_audit;
    startup caught only DatabaseError, so every start aborted."""
    _raw_audit("opinion.drafted", "[" * 1200 + "]" * 1200)                                  # deeper than the parser
    _raw_audit("opinion.drafted", json.dumps({"kind": [[[[["auto"]]]]]}))                   # deeper than the limit
    _raw_audit("opinion.drafted", json.dumps({"kind": "auto", "pad": "x" * 20_000}))        # larger than the limit
    _raw_audit("opinion.drafted", '{"kind": "auto", "items": ')                             # truncated
    _raw_audit("opinion.drafted", json.dumps({"kind": "auto", "items": 2, "input_rev": 5}))  # a clean record
    listed = store.list_audit("c_legacy")
    marks = [a["detail"].get("migrated") for a in reversed(listed)]
    # 1,200 levels: the parser's own recursion limit (unreadable) or the depth limit (too_deep), never an error
    assert marks[0] in ("unreadable", "too_deep") and marks[1:] == ["too_deep", "too_large", "unreadable", None]
    store.execute("DELETE FROM store_meta")
    store.init_db()  # must not raise
    got = _details()
    assert got[0] in ({"migrated": "unreadable"}, {"migrated": "too_deep"})
    assert got[1:] == [{"migrated": "too_deep"}, {"migrated": "too_large"}, {"migrated": "unreadable"},
                       {"kind": "auto", "items": 2, "input_rev": 5}]
    assert store.row("SELECT 1 AS x FROM store_meta WHERE key=?", (store.AUDIT_SCRUB,))


def test_a_parser_recursion_error_is_a_coded_record(home, monkeypatch):
    """The parser itself giving up (RecursionError) is caught in parsing, in the migration and in the list."""
    _raw_audit("opinion.drafted", json.dumps({"kind": "auto"}))

    def deep(*a, **k):
        raise RecursionError("maximum recursion depth exceeded while decoding a JSON array")

    monkeypatch.setattr(store.json, "loads", deep)
    assert store._parse_detail('{"kind": "auto"}') == store.UNREADABLE_AUDIT  # noqa: SLF001
    assert store.list_audit("c_legacy")[0]["detail"] == store.UNREADABLE_AUDIT
    store.execute("DELETE FROM store_meta")
    store.init_db()  # must not raise
    monkeypatch.undo()
    assert _details() == [store.UNREADABLE_AUDIT]


@pytest.mark.parametrize("detail, expected", [
    # a nested record keeps the fields of its shape (an earlier revision kept the override's verdict too)
    ({"old_machine": "defer", "override": {"verdict": "met", "note": SECRET}},
     {"old_machine": "defer", "override": {"verdict": "met"}, "migrated": "scrubbed"}),
    ({"override": {"verdict": SECRET}}, {"override": {}, "migrated": "scrubbed"}),
    # reviewer A 4: a code-shaped word that is no verdict is dropped like any narrative
    ({"override": {"verdict": "ParticipantHasRareCondition"}}, {"override": {}, "migrated": "scrubbed"}),
    ({"override": SECRET}, {"migrated": "scrubbed"}),                        # not a record: dropped whole
    ({"override": {"verdict": "met"}, "new_machine": "met"},                 # exactly of its shape: unchanged
     {"override": {"verdict": "met"}, "new_machine": "met"}),
])
def test_nested_records_are_cleaned_field_by_field(detail, expected):
    got = store.sanitise_audit("judgment.override_dropped", detail)
    assert got == expected and SECRET not in json.dumps(got, ensure_ascii=False)
    assert store.sanitise_audit("judgment.override_dropped", got) == got  # idempotent


def test_lists_of_records_are_cleaned_record_by_record():
    parts = [{"page": 1, "doc_type": "plan", "title": SECRET}, {"page": 2, "doc_type": "insurance"}]
    got = store.sanitise_audit("doc.merged_file", {"filename": "묶음.pdf", "parts": parts})
    assert got == {"filename": "묶음.pdf", "parts": [{"page": 1, "doc_type": "plan"}, {"page": 2, "doc_type": "insurance"}],
                   "migrated": "scrubbed"}
    clean = {"filename": "묶음.pdf", "parts": [{"page": 1, "doc_type": "plan"}]}
    assert store.sanitise_audit("doc.merged_file", clean) == clean
    assert store.sanitise_audit("doc.merged_file", {"filename": "묶음.pdf", "parts": [SECRET]}) == {
        "filename": "묶음.pdf", "migrated": "scrubbed"}                     # a sentence in the list: dropped whole


def test_new_audit_records_pass_the_allowlist_when_written(home):
    store.audit("judgment.override", "c_1", "C-03", verdict="met", note=SECRET, judgment_id=1)
    store.audit("opinion.drafted", "c_1", "v1", kind="auto", items=2, input_rev=3)
    rows = _details("c_1")
    assert rows == [{"verdict": "met", "judgment_id": 1, "has_note": True, "migrated": "scrubbed"},
                    {"kind": "auto", "items": 2, "input_rev": 3}]


# The static check of every audit call (field names, the values of literal calls, the keys of expanded dictionaries
# read from the code, and the vocabularies read back from the code that writes them) is in test_d12f_lifecycle.py
# (the version here read names only and trusted a hand copy of the expanded keys).


def test_real_records_of_a_workflow_pass_unchanged(client):
    """Nearby: the records an ordinary case writes carry no «migrated» mark (nothing of them is dropped)."""
    use_table(keep={"C-03"})
    cid, _ = insurance_case(50_000_000, ocr=False)
    judge.run_case(cid)
    view = client.post(f"/api/cases/{cid}/opinion/draft").json()["opinion"]
    client.post(f"/api/cases/{cid}/opinion/ack", json={"version": view["version"] + 5, "seen": view["seen"]})
    client.post(f"/api/cases/{cid}/documents/verify", json={})
    listed = store.list_audit(cid)
    assert listed and all("migrated" not in a["detail"] for a in listed), listed
