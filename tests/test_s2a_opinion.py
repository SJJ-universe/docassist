"""S2a: opinion draft -> edit -> confirm -> export (HWPX + PDF), citations, history, audit.

S1's rules are not in this worktree, so the judgments are seeded with fixtures shaped like
Judgment.to_dict that mirror the expected outcome of fictional case 2026-0731
(B-02 mismatch, C-02 supplement, C-05 defer at 0.58, others met, qualification missing).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from docassist import config, judge, kordoc_bridge, llm, opinion, pipeline, store

from .test_s2a_llm import offline_client

EDGE = Path(opinion.EDGE)
PUPPETEER = config.APP_ROOT / "vendor" / "kordoc" / "node_modules" / "puppeteer-core"


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    """Pipeline runs here must not reach a model server that happens to run on this PC."""
    monkeypatch.setattr(llm, "_override", offline_client())


def _ev(doc, page, snippet):
    return {"doc_id": doc["id"], "filename": doc["filename"], "page": page, "snippet": snippet,
            "block_id": None, "doc_type": doc["doc_type"], "score": 1.0}


def seed_0731(cid: str) -> dict[str, dict]:
    """Save a judgment run that mirrors the expected 0731 result. Returns docs by type."""
    docs = {d["doc_type"]: d for d in store.list_documents(cid)}
    special = {
        "B-02": dict(verdict="mismatch", method="rule", reason="계획서 180명 · 배치표 150명 기준",
                     evidence=[_ev(docs["plan"], 1, "참가 인원: 180명"), _ev(docs["staffing"], 1, "참가 인원 150명 기준")]),
        "C-02": dict(verdict="supplement", method="rule", reason="보장 기간 ~10. 17. · 행사일 10. 16.~18. 미포함",
                     evidence=[_ev(docs["insurance"], 1, "보장 기간: 2026. 9. 1.~10. 17.")]),
        "C-05": dict(verdict="defer", method="model", reason="확률 0.58 · 문턱 0.80 미달", probability=0.58,
                     probs={"met": 0.3, "mismatch": 0.02, "supplement": 0.58, "defer": 0.1}, threshold=0.8,
                     evidence=[_ev(docs["schedule"], 2, "20:00~21:00 불빛 공연")]),
    }
    out = []
    for it in judge.load_criteria()["items"]:
        base = dict(item_id=it["id"], title=it["title"], area=it["area"], basis=it["basis"], verdict="met",
                    method=it["method"], reason="확인됨", probability=None, probs=None, threshold=None,
                    evidence=[_ev(docs["plan"], 1, "행사계획서")])
        base.update(special.get(it["id"], {}))
        base["verdict_label"] = {"met": "충족", "mismatch": "불일치", "supplement": "보완 필요",
                                 "defer": "판단 유보"}[base["verdict"]]
        out.append(base)
    run = judge.begin_run(cid)  # recorded like a real run: this input revision, this version and table
    store.save_judgments(cid, run, out)
    store.finish_run(run)
    return docs


@pytest.fixture()
def case0731(home, samples):
    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    seed_0731(cid)
    return cid


def decide_c05(cid: str) -> None:
    """The reviewer's decision on the 판단 유보 item (the confirm gate asks for one): kept 판단 유보 with a note.
    The draft text stays the same (a model item below its threshold is stated as «확신 낮음»)."""
    js = {j["item_id"]: j for j in store.latest_judgments(cid)}
    store.set_judgment_override(js["C-05"]["id"], {"verdict": "defer", "note": "스캔 원문 확인 · 판단 유보 유지"})


EXPECTED = [
    ("[보완 요청 1] 운영요원 배치·이수 확인",
     "계획서 180명 · 배치표 150명 기준, 이수 확인 누락 → 최신 배치계획·이수 확인 제출 (행사계획서 1쪽 · 운영요원배치표 1쪽)"),
    ("[보완 요청 2] 보험 증빙",
     "보장 기간 ~10. 17. · 행사일 10. 16.~18. 미포함 → 보장 기간 수정 증명 제출 (보험가입증명서 1쪽)"),
    ("[확인 필요] 야간 프로그램 안전 계획", "확신 낮음(0.58) → 담당자 원문 직접 확인 (행사일정표 2쪽)"),
]


def test_draft_from_judgments_and_missing_docs(case0731):
    items = opinion.build_items(case0731)
    assert [(i["head"], i["body"]) for i in items] == EXPECTED
    assert items[0]["item_ids"] == ["B-02"] and items[0]["missing"] == ["qualification"]
    assert [i["kind"] for i in items] == ["request", "request", "check"]
    # deterministic: same input, same draft; opening twice does not add versions
    v1 = opinion.draft(case0731)
    v1b = opinion.draft(case0731)
    assert v1["version"] == v1b["version"] == 1 and v1["kind"] == "auto"
    assert v1["check"]["ok"] and all(c["ok"] for it in v1["items"] for c in it["citations"])
    assert v1["items"][0]["citations"][1]["filename"] == "운영요원배치표.pdf"


def test_override_to_met_drops_the_item(case0731):
    js = {j["item_id"]: j for j in store.latest_judgments(case0731)}
    store.set_judgment_override(js["C-02"]["id"], {"verdict": "met", "note": "보험 기간 재확인"})
    heads = [i["head"] for i in opinion.build_items(case0731)]
    assert heads == ["[보완 요청 1] 운영요원 배치·이수 확인", "[확인 필요] 야간 프로그램 안전 계획"]


def test_model_decided_request_states_probability(case0731):
    js = {j["item_id"]: j for j in store.latest_judgments(case0731)}
    c05 = dict(js["C-05"], verdict="supplement", probability=0.91, reason="모델 판정 보완 필요 · 확률 0.91 · 근거 행사일정표 2쪽")
    items = opinion.build_items(case0731, judgments=[c05], missing=[])
    assert items == [{"kind": "request", "head": "[보완 요청 1] 야간 프로그램 안전 계획",
                      "body": "로컬 모델 판단 보완 필요(확률 0.91) → 야간 프로그램 안전 계획(조명·안내 인력·귀가 동선) 제출 "
                              "(행사일정표 2쪽)", "item_ids": ["C-05"], "missing": []}]
    # a rule reason loses its «· 근거 …» tail, the citation parenthesis carries the location
    assert opinion._strip_tail("확률 0.97 · 근거 행사계획서 2쪽") == "확률 0.97"


def test_missing_doc_without_related_item_cites_application(case0731):
    # remove the B-02 problem: the missing qualification becomes its own request
    js = {j["item_id"]: j for j in store.latest_judgments(case0731)}
    store.set_judgment_override(js["B-02"]["id"], {"verdict": "met", "note": ""})
    items = opinion.build_items(case0731)
    q = [i for i in items if i["missing"] == ["qualification"]][0]
    assert q["head"] == "[보완 요청 2] 교육 이수 확인서"
    assert q["body"] == "필수 서류 미제출 → 교육 이수 확인서 제출 (사용신청서 1쪽)"
    assert opinion.check_citations(case0731, items)["ok"]


def test_citation_check_catches_missing_page_and_unknown_file(case0731):
    items = [{"kind": "request", "head": "[보완 요청 1] 운영요원 배치", "body": "180명 → 제출 (행사계획서 9쪽)"},
             {"kind": "request", "head": "[보완 요청 2] 기타", "body": "확인 (없는서류 1쪽 · 행사일정표 2쪽)"},
             {"kind": "note", "head": "", "body": "참고 의견"}]
    chk = opinion.check_citations(case0731, items)
    assert not chk["ok"]
    assert [p["citation"] for p in chk["problems"]] == ["행사계획서 9쪽", "없는서류 1쪽"]
    assert chk["items"][1]["citations"][1]["ok"]  # 행사일정표 2쪽 exists


def test_edit_confirm_export_flow(case0731):
    decide_c05(case0731)
    v1 = opinion.draft(case0731)
    items = [dict(i) for i in v1["items"]]
    items[2]["body"] = "확신 낮음(0.58) → 담당자가 스캔본 원문을 직접 확인함 (행사일정표 2쪽)"
    v2 = opinion.edit(case0731, items, base_version=1)
    assert v2["version"] == 2 and v2["kind"] == "edit" and v2["parent"] == 1 and v2["status"] == "draft"
    assert opinion.view(case0731, 1)["items"][2]["body"] == EXPECTED[2][1]  # old version kept as is
    with pytest.raises(opinion.OpinionError) as ei:  # stale edit
        opinion.edit(case0731, items, base_version=1)
    assert ei.value.status == 409

    res = opinion.confirm(case0731, 2, actor="담당자A")
    op = res["opinion"]
    assert op["status"] == "confirmed" and op["confirmed_by"] == "담당자A" and op["confirmed_at"]
    assert store.get_case(case0731)["status"] == "confirmed"

    ex = res["export"]
    hwpx = opinion.export_path(case0731, ex["hwpx"]["name"])
    assert hwpx and hwpx.name == "검토의견서_2026-0731_v2.hwpx"
    parsed = kordoc_bridge.parse(hwpx)  # kordoc reads its own output back
    assert parsed.ok
    text = parsed.markdown
    assert "검토의견서" in text and "[보완 요청 1] 운영요원 배치·이수 확인" in text
    assert "담당자가 스캔본 원문을 직접 확인함" in text and "근거: 행사일정표 2쪽" in text
    assert "제2판 · 확정" in text and "담당자A" in text
    if EDGE.exists() and PUPPETEER.exists():
        assert ex["ok"], ex
        pdf = opinion.export_path(case0731, ex["pdf"]["name"])
        assert pdf and pdf.read_bytes()[:5] == b"%PDF-" and pdf.stat().st_size > 10_000

    actions = [a["action"] for a in store.list_audit(case0731)]
    for a in ("opinion.drafted", "opinion.edited", "opinion.confirmed", "opinion.exported"):
        assert a in actions, a
    conf = [a for a in store.list_audit(case0731) if a["action"] == "opinion.confirmed"][0]
    assert conf["actor"] == "담당자A" and conf["target"] == "v2" and conf["ts"]

    hist = opinion.history(case0731)
    assert [(h["version"], h["kind"], h["status"]) for h in hist] == [(2, "edit", "confirmed"), (1, "auto", "draft")]
    assert hist[0]["exports"]["hwpx"]["url"].endswith(".hwpx")


def test_confirm_blocks_invalid_citation(case0731):
    decide_c05(case0731)
    opinion.draft(case0731)
    opinion.edit(case0731, [{"kind": "request", "head": "[보완 요청 1] 운영요원 배치", "body": "180명 (행사계획서 9쪽)"}], 1)
    with pytest.raises(opinion.OpinionError) as ei:
        opinion.confirm(case0731, 2)
    assert ei.value.status == 422 and "행사계획서 9쪽" in str(ei.value)
    assert opinion.get_version(case0731)["status"] == "draft"


@pytest.mark.parametrize("body, text, cites", [
    ("180명 → 제출 (행사계획서 1쪽 · 운영요원배치표 1쪽)", "180명 → 제출", ["행사계획서 1쪽", "운영요원배치표 1쪽"]),
    ("확인 (안전·보험 계획 1쪽)", "확인", ["안전·보험 계획 1쪽"]),                 # «·» inside a file name
    ("확인 (행사계획서(수정) 2쪽)", "확인", ["행사계획서(수정) 2쪽"]),             # parentheses in a file name
    ("계획서(2쪽 이상) 제출 필요 (행사계획서 1쪽)", "계획서(2쪽 이상) 제출 필요", ["행사계획서 1쪽"]),
    ("계획서 제출 필요 (2쪽 이상)", "계획서 제출 필요 (2쪽 이상)", []),           # not a citation: kept
    ("기간 확인 (보험 1쪽 · 참고 바람)", "기간 확인 (보험 1쪽 · 참고 바람)", []),  # mixed: kept as text
    ("근거 없음", "근거 없음", []),
])
def test_split_body(body, text, cites):
    assert opinion.split_body(body) == (text, cites)


def test_citation_with_odd_file_names(home, tmp_path):
    cid = store.create_case("2026-9999", "가상", "test")
    for name in ("안전·보험 계획.pdf", "행사계획서(수정).pdf"):
        did = store.add_document(cid, filename=name, rel_path=name, stored_path=str(tmp_path / name), sha256="x",
                                 size=1, file_type="pdf", doc_type="plan", page_count=2, parse_ok=1)
        store.replace_blocks(did, [{"page": 1, "seq": 1, "kind": "paragraph", "text": "가상 본문"}])
    items = [{"kind": "request", "head": "[보완 요청 1] 가", "body": "확인 (안전·보험 계획 2쪽 · 행사계획서(수정) 1쪽)"}]
    chk = opinion.check_citations(cid, items)
    assert chk["ok"] and [c["filename"] for c in chk["items"][0]["citations"]] == ["안전·보험 계획.pdf",
                                                                                "행사계획서(수정).pdf"]


def test_stale_after_override_and_redraft(case0731):
    opinion.draft(case0731)
    assert opinion.view(case0731)["stale"] is False
    js = {j["item_id"]: j for j in store.latest_judgments(case0731)}
    store.set_judgment_override(js["C-02"]["id"], {"verdict": "met", "note": ""})
    assert opinion.view(case0731)["stale"] is True
    v2 = opinion.draft(case0731)
    assert v2["version"] == 2 and v2["stale"] is False
    assert "[보완 요청 2] 보험 증빙" not in [i["head"] for i in v2["items"]]


def test_editing_a_confirmed_opinion_reopens_the_case(case0731):
    decide_c05(case0731)
    v1 = opinion.draft(case0731)
    opinion.confirm(case0731, 1, export_files=False)
    assert store.get_case(case0731)["status"] == "confirmed"
    items = [dict(i) for i in v1["items"]] + [{"kind": "note", "head": "[참고]", "body": "추가 의견"}]
    assert opinion.edit(case0731, items, 1)["version"] == 2
    assert store.get_case(case0731)["status"] == "ready"


def test_export_path_rejects_traversal(case0731):
    assert opinion.export_path(case0731, "../docassist.sqlite3") is None
    assert opinion.export_path(case0731, "..\\x.pdf") is None


def test_opinion_api(client, samples):
    with open(samples["case_0731"], "rb") as f:
        cid = client.post("/api/ingest", files=[("files", (samples["case_0731"].name, f, "application/zip"))]).json()["case_ids"][0]
    seed_0731(cid)
    c05 = next(j for j in client.get(f"/api/cases/{cid}").json()["judgments"] if j["item_id"] == "C-05")
    r = client.post(f"/api/judgments/{c05['id']}/override", json={"verdict": "defer", "note": "스캔 원문 확인"})
    assert r.status_code == 200
    r = client.get(f"/api/cases/{cid}/opinion").json()
    assert r["opinion"] is None and r["versions"] == []
    op = client.post(f"/api/cases/{cid}/opinion/draft").json()["opinion"]
    assert op["version"] == 1 and op["items"][0]["head"] == EXPECTED[0][0]
    items = [{"kind": i["kind"], "head": i["head"], "body": i["body"]} for i in op["items"]]
    items.append({"kind": "note", "head": "[참고] 담당자 의견", "body": "야간 공연 장소 출입 통제 확인 (행사일정표 2쪽)"})
    r = client.put(f"/api/cases/{cid}/opinion", json={"items": items, "base_version": 1, "actor": "담당자A"})
    assert r.status_code == 200 and r.json()["opinion"]["version"] == 2
    r = client.put(f"/api/cases/{cid}/opinion", json={"items": items, "base_version": 1})
    assert r.status_code == 409 and "새로 고친" in r.json()["error"]
    r = client.put(f"/api/cases/{cid}/opinion", json={"items": items, "base_version": "x"})
    assert r.status_code == 400 and "판 번호" in r.json()["detail"]
    r = client.put(f"/api/cases/{cid}/opinion", json={"items": "not a list", "base_version": 2})
    assert r.status_code == 400 and "error" in r.json()
    seen = client.get(f"/api/cases/{cid}").json()["seen"]  # what the screen showed (D-1)
    r = client.post(f"/api/cases/{cid}/opinion/confirm", json={"version": 2, "actor": "담당자A", "seen": seen})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["opinion"]["status"] == "confirmed" and len(body["versions"]) == 2
    url = body["export"]["hwpx"]["url"]
    f = client.get(url)
    assert f.status_code == 200 and f.content[:2] == b"PK"  # HWPX is a zip container
    assert client.get(f"/api/cases/{cid}/opinion/files/nothing.pdf").status_code == 404
    old = client.get(f"/api/cases/{cid}/opinion?version=1").json()["opinion"]
    assert old["version"] == 1 and not old["is_latest"]
