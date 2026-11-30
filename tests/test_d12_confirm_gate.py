"""Confirm gate: an opinion is confirmed only when no 판단 유보 item lacks a reviewer decision, the draft is not
stale (a later correction or re-judgment changed what it would say), and every request/check item cites a page.
Each refusal tells the reviewer in Korean what to do next (no exception names, no HTTP codes), and the opinion
view carries the same reasons for the screen (shown where the confirm button is)."""

from __future__ import annotations

import re

import pytest

from docassist import compare, judge, llm, opinion, pipeline, store

from .test_s2a_llm import offline_client
from .test_s2a_opinion import decide_c05, seed_0731


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


@pytest.fixture()
def case0731(home, samples):
    """Fictional case 2026-0731 with the seeded judgments (B-02 불일치, C-02 보완 필요, C-05 판단 유보 0.58)."""
    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    seed_0731(cid)
    return cid


def _next_step_only(msg: str) -> None:
    """A refusal is Korean, ends with what to do («…확정하세요»), and names no exception or HTTP status."""
    assert re.search(r"[가-힣]", msg) and "확정하세요" in msg
    assert not re.search(r"\b[45]\d\d\b|Error|Exception|Traceback|HTTP", msg), msg


def _codes(view: dict) -> list[str]:
    return [b["code"] for b in (view["confirm_gate"] or {}).get("blockers", [])]


def test_clean_draft_still_confirms(case0731):
    decide_c05(case0731)
    op = opinion.draft(case0731)
    assert op["confirm_gate"] == {"ok": True, "blockers": []}
    res = opinion.confirm(case0731, op["version"], actor="담당자A", export_files=False)
    assert res["opinion"]["status"] == "confirmed" and res["opinion"]["confirm_gate"] is None
    assert store.get_case(case0731)["status"] == "confirmed"


def test_undecided_defer_item_blocks_confirm(case0731):
    op = opinion.draft(case0731)
    assert _codes(op) == ["undecided"]
    msg = op["confirm_gate"]["blockers"][0]["message"]
    assert msg.startswith("판단 유보 1건(C-05 야간 프로그램 조명·동선 계획)에 담당자 판단을 넣은 뒤 확정하세요.")
    _next_step_only(msg)
    with pytest.raises(opinion.OpinionError) as e:
        opinion.confirm(case0731, op["version"])
    assert e.value.status == 409 and str(e.value) == msg
    assert opinion.get_version(case0731)["status"] == "draft"
    refused = [a for a in store.list_audit(case0731) if a["action"] == "opinion.confirm_refused"]
    assert refused and refused[0]["detail"]["reasons"] == ["undecided"]
    # the reviewer's decision (here: keep it 판단 유보, with a note) is what the gate asks for
    decide_c05(case0731)
    assert opinion.view(case0731)["confirm_gate"]["ok"]
    assert opinion.confirm(case0731, op["version"], export_files=False)["opinion"]["status"] == "confirmed"


def test_stale_draft_blocks_confirm_after_a_correction(case0731):
    decide_c05(case0731)
    op = opinion.draft(case0731)
    js = {j["item_id"]: j for j in store.latest_judgments(case0731)}
    store.set_judgment_override(js["C-02"]["id"], {"verdict": "met", "note": "보험사 확인"})  # corrected after the draft
    view = opinion.view(case0731)
    assert view["stale"] and _codes(view) == ["stale"]
    with pytest.raises(opinion.OpinionError) as e:
        opinion.confirm(case0731, op["version"])
    assert e.value.status == 409 and str(e.value) == opinion.STALE_MSG
    _next_step_only(str(e.value))
    redraft = opinion.draft(case0731)  # «초안 다시 작성»
    assert redraft["version"] == op["version"] + 1 and redraft["confirm_gate"]["ok"]
    assert opinion.confirm(case0731, redraft["version"], export_files=False)["opinion"]["status"] == "confirmed"


def test_stale_draft_blocks_confirm_after_a_rejudgment(case0731):
    """A real re-run with a changed reading under a guard (RB-15): first real judgments and decisions, then the
    insurance amount is read again from a scan with another value, and the case is judged again."""
    judge.run_case(case0731)  # real judgments (no model here: the model items read «판정 모델 미연결»)
    for j in store.latest_judgments(case0731):
        if j["verdict"] == "defer" and not j["override"]:
            store.set_judgment_override(j["id"], {"verdict": "defer", "note": "원문 확인 · 판단 유보 유지",
                                                  "machine_verdict": "defer"})
    op = opinion.draft(case0731)
    assert op["confirm_gate"]["ok"], op["confirm_gate"]
    fields = store.list_fields(case0731)
    for f in fields:
        if f["key"] == "insurance_person_limit":
            f.update(value="50000000", ocr=1)  # the replacement reading: a scan that says 5천만 원
    store.replace_fields(case0731, fields)
    judge.run_case(case0731)
    c03 = next(j for j in store.latest_judgments(case0731) if j["item_id"] == "C-03")
    assert (c03["verdict"], c03["guard"]) == ("defer", "scan")
    view = opinion.view(case0731)
    assert "stale" in _codes(view) and "undecided" in _codes(view)
    with pytest.raises(opinion.OpinionError):
        opinion.confirm(case0731, op["version"])
    assert opinion.get_version(case0731)["status"] == "draft"


def test_uncited_item_blocks_confirm(case0731):
    decide_c05(case0731)
    op = opinion.draft(case0731)
    items = [dict(i) for i in op["items"]]
    items[1]["body"] = "보장 기간 ~10. 17. · 행사일 10. 16.~18. 미포함 → 보장 기간 수정 증명 제출"  # page mark removed
    items.append({"kind": "note", "head": "[참고]", "body": "현장 책임자와 통화함"})  # a note needs no page
    v2 = opinion.edit(case0731, items, op["version"])
    assert _codes(v2) == ["uncited"]
    msg = v2["confirm_gate"]["blockers"][0]["message"]
    assert msg.startswith("근거 쪽 표시가 없는 항목 1건([보완 요청 2] 보험 증빙)에 원문 위치를 적은 뒤 확정하세요.")
    _next_step_only(msg)
    with pytest.raises(opinion.OpinionError) as e:
        opinion.confirm(case0731, v2["version"])
    assert e.value.status == 422 and str(e.value) == msg
    items[1]["body"] += " (보험가입증명서 1쪽)"
    v3 = opinion.edit(case0731, items, v2["version"])
    assert v3["confirm_gate"]["ok"]


def test_blockers_come_in_the_order_to_fix_them(case0731):
    op = opinion.draft(case0731)
    items = [dict(i) for i in op["items"]]
    items[0]["body"] = "배치 확인 → 제출"  # uncited
    v2 = opinion.edit(case0731, items, op["version"])
    js = {j["item_id"]: j for j in store.latest_judgments(case0731)}
    store.set_judgment_override(js["B-02"]["id"], {"verdict": "met", "note": "전화 확인"})  # stale too
    assert _codes(opinion.view(case0731)) == ["undecided", "stale", "uncited"]
    assert all(_next_step_only(b["message"]) is None for b in opinion.view(case0731)["confirm_gate"]["blockers"])
    with pytest.raises(opinion.OpinionError) as e:
        opinion.confirm(case0731, v2["version"])
    assert str(e.value).startswith("판단 유보 1건")


def test_supplement_notes_do_not_make_the_draft_stale(home, samples):
    """Through compare.run_supplement (RB-15): the redraft carries what the supplement resolved and the
    reviewer's note; neither makes it «changed since the draft». The note was written before the supplement,
    so the reviewer re-acknowledges it (C-h)."""
    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    for j in store.latest_judgments(cid):
        if j["verdict"] == "defer":
            store.set_judgment_override(j["id"], {"verdict": "defer", "note": "원문 확인 · 판단 유보 유지",
                                                  "machine_verdict": "defer"})
    v1 = opinion.draft(cid)
    opinion.edit(cid, [*v1["items"], {"kind": "note", "head": "[참고]", "body": "현장 확인"}], v1["version"])
    compare.run_supplement(cid, [samples["supplement_0731"]], samples["supplement_0731"].name)
    op = opinion.view(cid)
    assert op["kind"] == "redraft" and op["stale"] is False and "stale" not in _codes(op)
    heads = [it["head"] for it in op["items"]]
    assert "[참고]" in heads and any(h.startswith("[보완 확인]") for h in heads)
    assert "reack" in _codes(op)


def test_api_refusal_says_what_to_do_and_the_view_carries_the_gate(client, samples):
    with open(samples["case_0731"], "rb") as f:
        cid = client.post("/api/ingest", files=[("files", (samples["case_0731"].name, f, "application/zip"))]).json()["case_ids"][0]
    seed_0731(cid)
    op = client.post(f"/api/cases/{cid}/opinion/draft").json()["opinion"]
    assert op["confirm_gate"]["ok"] is False
    r = client.post(f"/api/cases/{cid}/opinion/confirm", json={"version": op["version"], "seen": op["seen"]})
    assert r.status_code == 409
    body = r.json()
    assert body["error"] == op["confirm_gate"]["blockers"][0]["message"]
    _next_step_only(body["error"])
    c05 = next(j for j in client.get(f"/api/cases/{cid}").json()["judgments"] if j["item_id"] == "C-05")
    assert client.post(f"/api/judgments/{c05['id']}/override", json={"verdict": "supplement",
                                                                     "note": "스캔 원문 판독 불가"}).status_code == 200
    gate = client.get(f"/api/cases/{cid}/opinion").json()["opinion"]["confirm_gate"]
    assert [b["code"] for b in gate["blockers"]] == ["stale"]  # the decision changed the draft: write it again
    v2 = client.post(f"/api/cases/{cid}/opinion/draft").json()["opinion"]
    assert v2["confirm_gate"]["ok"]
    assert client.post(f"/api/cases/{cid}/opinion/confirm", json={"version": v2["version"]}).status_code == 409
    # an earlier revision (D-1): the screen sends the fingerprint of the judgments it showed
    assert client.post(f"/api/cases/{cid}/opinion/confirm",
                       json={"version": v2["version"], "seen": v2["seen"]}).status_code == 200


def test_screen_shows_the_reason_where_the_confirm_button_is():
    from docassist.config import APP_ROOT

    js = (APP_ROOT / "docassist" / "web" / "js" / "opinion.js").read_text(encoding="utf-8")
    assert "confirm_gate" in js and "확정 전에 할 일" in js and 'class="op-foot"' in js
    # the reasons sit in the same sticky footer as the buttons, right above them
    assert js.index("${gateHtml}") < js.index('<div class="op-btns">${btns}</div>')
