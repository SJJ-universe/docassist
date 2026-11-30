"""S3: reviewer comparison support — reviewer name as actor, active review time, export, UI hook."""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import unquote

import pytest

from docassist import compare, evaluate, judge, review_log, routes_opinion, store

WEB = Path(__file__).resolve().parent.parent / "docassist" / "web"


def _case(verdicts: dict[str, str] | None = None) -> tuple[str, list[dict]]:
    cid = store.create_case("2026-9901", "가상 평가 건", "test")
    # recorded like a real run (input revision, version, table): an override needs a current run
    run = judge.begin_run(cid)
    verdicts = verdicts or {"B-02": "mismatch", "C-02": "supplement", "C-05": "defer", "A-01": "met"}
    store.save_judgments(cid, run, [{"item_id": i, "title": i, "verdict": v, "method": "rule", "reason": "r",
                                     "evidence": []} for i, v in verdicts.items()])
    store.finish_run(run)
    return cid, store.latest_judgments(cid)


def test_evaluation_mode_is_off_by_default_and_nothing_changes(client):
    cid, js = _case()
    assert client.get("/api/eval/reviewer").json() == {"reviewer": ""}
    assert client.post(f"/api/cases/{cid}/review/beat", json={"active_seconds": 20}).json() == {"recording": False}
    j = js[0]
    r = client.post(f"/api/judgments/{j['id']}/override", json={"verdict": "met", "note": "현장 확인"})
    assert r.json()["judgment"]["override"]["actor"] == "reviewer"
    assert routes_opinion._actor(None) == "reviewer"
    assert store.rows("SELECT * FROM review_time") == []


def test_reviewer_name_is_the_actor_of_reviewer_actions(client, monkeypatch):
    cid, js = _case()
    r = client.post("/api/eval/reviewer", json={"name": "  담당자A <b> "})
    assert r.json() == {"reviewer": "담당자A b"}       # trimmed, markup characters dropped
    j = next(x for x in js if x["item_id"] == "C-02")
    client.post(f"/api/judgments/{j['id']}/override", json={"verdict": "defer", "note": "보험사 확인 예정"})
    ov = next(x for x in store.latest_judgments(cid) if x["item_id"] == "C-02")["override"]
    assert ov["actor"] == "담당자A b"
    audit = next(a for a in store.list_audit(cid) if a["action"] == "judgment.override")
    assert audit["actor"] == "담당자A b"
    assert routes_opinion._actor(None) == "담당자A b" and routes_opinion._actor({"actor": "다른 이름"}) == "다른 이름"
    seen = {}

    def fake_supplement(case_id, paths, source, actor="reviewer"):
        seen["actor"] = actor
        return {"ok": True}

    monkeypatch.setattr(compare, "run_supplement", fake_supplement)
    r = client.post(f"/api/cases/{cid}/supplement", files={"files": ("보완.pdf", b"%PDF-1.4", "application/pdf")})
    assert r.status_code == 200 and seen["actor"] == "담당자A b"
    client.post("/api/eval/reviewer", json={"name": ""})
    assert review_log.actor() == "reviewer"


def test_active_time_is_credited_within_wall_time(client, monkeypatch):
    cid, _ = _case()
    client.post("/api/eval/reviewer", json={"name": "담당자B"})
    clock = {"t": 1000.0}
    monkeypatch.setattr(store, "now", lambda: clock["t"])
    first = client.post(f"/api/cases/{cid}/review/beat", json={"active_seconds": 0}).json()
    assert first["recording"] and first["first_open"] == 1000.0 and first["active_seconds"] == 0
    clock["t"] = 1025.0
    assert client.post(f"/api/cases/{cid}/review/beat", json={"active_seconds": 24.5}).json()["credited"] == 24.5
    clock["t"] = 1030.0   # 5 s later the page claims 60 s: only wall time + slack counts
    assert client.post(f"/api/cases/{cid}/review/beat", json={"active_seconds": 60}).json()["credited"] == 10.0
    clock["t"] = 5000.0   # long pause: one beat never credits more than BEAT_MAX
    r = client.post(f"/api/cases/{cid}/review/beat", json={"active_seconds": 900}).json()
    assert r["credited"] == review_log.BEAT_MAX and r["active_seconds"] == 94.5
    assert client.post(f"/api/cases/{cid}/review/beat", json={"active_seconds": -5}).json()["credited"] == 0
    r = client.post("/api/cases/c_none/review/beat", json={"active_seconds": 5})
    assert r.status_code == 404 and "Error" not in r.text


def test_export_has_times_verdicts_and_a_korean_file_name(client, monkeypatch):
    cid, js = _case()
    client.post("/api/eval/reviewer", json={"name": "담당자C"})
    clock = {"t": 2000.0}
    monkeypatch.setattr(store, "now", lambda: clock["t"])
    client.post(f"/api/cases/{cid}/review/beat", json={"active_seconds": 0})
    clock["t"] = 2020.0
    client.post(f"/api/cases/{cid}/review/beat", json={"active_seconds": 20})
    j = next(x for x in js if x["item_id"] == "B-02")
    client.post(f"/api/judgments/{j['id']}/override", json={"verdict": "met", "note": "배치표 재확인"})
    clock["t"] = 2600.0
    store.audit("opinion.confirmed", cid, "v1", actor="담당자C")
    r = client.get("/api/eval/export")
    assert r.status_code == 200
    disp = r.headers["content-disposition"]
    assert "attachment" in disp and "비교평가기록_담당자C_" in unquote(disp.split("filename*=UTF-8''")[1])
    data = r.json()
    assert data["kind"] == "docassist-review-log" and data["reviewer"] == "담당자C"
    assert data["criteria"]["version"] == "0.5" and data["app_version"]
    c = data["cases"][0]
    assert c["case_no"] == "2026-9901" and c["first_open"] == 2000.0 and c["confirmed_at"] == 2600.0
    assert c["active_seconds"] == 20.0 and c["wall_seconds"] == 600.0
    assert c["override_count"] == 1 and c["defer_count"] == 1 and c["final_defer_count"] == 1
    b02 = next(i for i in c["items"] if i["item_id"] == "B-02")
    assert (b02["ai_verdict"], b02["final_verdict"], b02["overridden"]) == ("mismatch", "met", True)
    # the analysis tool reads what the app exports
    r = evaluate.analyse_reviewers([evaluate.load_export(_saved(data))])
    assert r["reviewers"] == ["담당자C"] and r["time"]["tool_cases"] == 1


def _saved(data: dict) -> Path:
    import tempfile

    p = Path(tempfile.mkdtemp()) / "export.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


def test_ui_hook_lives_in_the_advanced_drawer_only():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert '<script src="/static/js/eval.js"></script>' in html
    js = (WEB / "js" / "eval.js").read_text(encoding="utf-8")
    assert 'getElementById("advanced-body")' in js and "비교평가 기록 내보내기" in js
    assert "if (!S.reviewer" in js                  # nothing is sent while the name is empty
    assert "/review/beat" in js and "document.hasFocus()" in js
    emoji = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
    assert not emoji.search(js) and not emoji.search(html)


@pytest.mark.parametrize("name, expected", [("담당자 A", "비교평가기록_담당자_A_"), ("", "비교평가기록_이름없음_")])
def test_export_file_name(name, expected):
    from docassist.routes_eval import export_filename

    assert export_filename(name, 0).startswith(expected)
