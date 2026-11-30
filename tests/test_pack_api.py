"""Criteria-pack API (docassist/routes_packs.py): the contract the criteria screen is built against, refusals
in Korean with a code, audits without standards text. The pack comes from the fictional filled template (no
document engine)."""

from __future__ import annotations

import json
from urllib.parse import quote

import pytest
import yaml

from docassist import criteria_pack, judge, store

from .pack_util import check, doc, make_pack

KINDS = {"doc_present", "text_present", "number_at_least", "number_at_most", "ratio_at_least"}


@pytest.fixture()
def template_file(tmp_path):
    from samples import make_standards

    return make_standards.xlsx(tmp_path / "거리형_확인기준_서식.xlsx")


def _upload(client, path, title="거리형 가상 기준"):
    with open(path, "rb") as f:
        return client.post("/api/packs", files=[("files", (path.name, f.read(), criteria_pack_mime(path)))],
                           data={"title": title})


def criteria_pack_mime(path):
    return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" if path.suffix == ".xlsx" else \
        "application/octet-stream"


def _korean_refusal(r, status, code):
    assert r.status_code == status, r.text
    body = r.json()
    assert body["code"] == code and body["error"] and "Error" not in body["error"] and "Traceback" not in body["error"]
    assert any("가" <= ch <= "힣" for ch in body["error"])
    return body


def test_list_starts_with_the_builtin_table(client):
    body = client.get("/api/packs").json()
    assert body["active"] is None and body["packs"] == []
    assert body["builtin"]["id"] == "builtin" and body["builtin"]["items"] == 14 and body["builtin"]["active"] is True
    assert body["builtin"]["read_only"] is True and body["builtin"]["version"] == "0.5"
    assert not criteria_pack.packs_dir().exists()  # looking never creates anything


def test_builtin_detail_is_read_only(client):
    body = client.get("/api/packs/builtin").json()
    assert body["pack"]["read_only"] and len(body["items"]) == 14 and body["problems"] == []
    labels = {i["id"]: i["method_label"] for i in body["items"]}
    assert labels["A-01"] == "AI 판단" and labels["B-02"] == "정해진 규칙"
    assert {c["kind"] for c in body["checks"]} == KINDS
    assert all(i["reviewed"] and i["enabled"] for i in body["items"])
    _korean_refusal(client.put("/api/packs/builtin/items/A-01", json={"title": "x"}), 409, "read_only")
    _korean_refusal(client.post("/api/packs/builtin/review-all"), 409, "read_only")
    _korean_refusal(client.delete("/api/packs/builtin"), 409, "read_only")


def test_template_download_is_the_spreadsheet(client):
    r = client.get("/api/packs/template")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert "filename*=UTF-8''" in r.headers["content-disposition"]
    path = criteria_pack.packs_dir().parent / "t.xlsx"
    path.write_bytes(r.content)
    sheets = dict(criteria_pack.read_xlsx(path))
    assert sheets["확인 항목"] == [criteria_pack.TEMPLATE_HEADER] and "작성 안내" in sheets


def test_create_view_edit_apply_and_delete(client, template_file):
    r = _upload(client, template_file)
    assert r.status_code == 200, r.text
    body = r.json()
    pack = body["pack"]
    pid = pack["id"]
    assert pack["title"] == "거리형 가상 기준" and pack["items"] == 7 and pack["reviewed"] == 0 and not pack["active"]
    assert pack["sources"] == ["거리형_확인기준_서식.xlsx"] and body["problems"] == []
    listed = client.get("/api/packs").json()
    assert [p["id"] for p in listed["packs"]] == [pid] and listed["active"] is None

    d = client.get(f"/api/packs/{pid}").json()
    items = {i["id"]: i for i in d["items"]}
    assert set(items["A-01"]) >= {"id", "area", "basis", "title", "method", "check", "params", "question", "evidence",
                                  "docs", "enabled", "reviewed", "source", "method_label"}
    assert items["B-01"]["method_label"] == "비율 기준" and items["B-01"]["params"]["per_count"] == 50
    assert items["C-01"]["check"] == "doc_present" and items["C-01"]["params"] == {"doc": "insurance"}
    assert {"key": "named_1", "label": "입주민 동의서", "keywords": ["입주민 동의서"], "builtin": False} in \
        d["pack"]["doc_types"]
    assert items["A-01"]["source"]["file"] == "거리형_확인기준_서식.xlsx" and items["A-01"]["reviewed"] is False

    # change an item: words given as text become a list; a wrong unit is refused in Korean
    r = client.put(f"/api/packs/{pid}/items/C-02", json={"params": {"label": "대인 배상, 대인", "value": "1억",
                                                                     "unit": "원"}})
    _korean_refusal(r, 400, "invalid")
    r = client.put(f"/api/packs/{pid}/items/C-02", json={"params": {"label": "대인 배상, 대인", "value": "100000000",
                                                                     "unit": "원", "docs": ["insurance"]},
                                                          "title": "대인 배상 1억 원 이상", "reviewed": True})
    assert r.status_code == 200, r.text
    assert r.json()["params"] == {"label": ["대인 배상", "대인"], "value": 100000000, "unit": "원", "docs": ["insurance"]}
    _korean_refusal(client.put(f"/api/packs/{pid}/items/C-02", json={"params": {"label": ["대인"], "value": 1,
                                                                                "unit": "kg"}}), 400, "invalid")
    _korean_refusal(client.put(f"/api/packs/{pid}/items/C-02", json={"docs": ["passport"]}), 400, "invalid")
    _korean_refusal(client.put(f"/api/packs/{pid}/items/C-02", json={"colour": "red"}), 400, "invalid")
    _korean_refusal(client.put(f"/api/packs/{pid}/items/C-02", json={"enabled": "no"}), 400, "invalid")
    _korean_refusal(client.put(f"/api/packs/{pid}/items/Z-99", json={"title": "x"}), 404, "not_found")
    _korean_refusal(client.put("/api/packs/pk_000000000000/items/C-02", json={"title": "x"}), 404, "not_found")
    _korean_refusal(client.get("/api/packs/nonsense"), 404, "not_found")
    assert client.get("/api/packs/pk_..%2F..%2Fx").status_code == 404  # never a path outside the packs folder
    # switch an item to a model question and back to a check
    r = client.put(f"/api/packs/{pid}/items/C-03", json={"method": "model"})
    assert r.json()["method"] == "model" and r.json()["question"] and r.json()["check"] is None
    r = client.put(f"/api/packs/{pid}/items/C-03", json={"method": "check", "check": "text_present",
                                                         "params": {"any": ["안전교육"]}})
    assert r.json()["method_label"] == "내용 있음" and r.json()["params"] == {"any": ["안전교육"]}

    # add and delete
    r = client.post(f"/api/packs/{pid}/items", json={"title": "야간 인원 점검", "area": "장소·안전",
                                                     "evidence": "인원 점검, 안내"})
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["id"] == "C-06" and new["method"] == "model" and new["reviewed"] is True and new["question"]
    _korean_refusal(client.post(f"/api/packs/{pid}/items", json={"area": "장소·안전"}), 400, "invalid")
    assert client.delete(f"/api/packs/{pid}/items/C-06").json() == {"deleted": "C-06", "items": 7}
    _korean_refusal(client.delete(f"/api/packs/{pid}/items/C-06"), 404, "not_found")

    # review all, apply, outdated cases
    cid = store.create_case("2026-9201", "가상", "test")
    doc(cid, "행사계획서.pdf", "plan", ["행사 전 안전교육 실시"])
    judge.run_case(cid, background=False)
    r = client.post(f"/api/packs/{pid}/review-all").json()
    assert r["reviewed"] == 6 and r["pack"]["reviewed"] == 7  # C-02 was marked reviewed with its change
    r = client.post(f"/api/packs/{pid}/apply")
    assert r.status_code == 200 and r.json() == {"active": pid, "outdated_cases": 1, "unreviewed": 0}
    assert client.get("/api/packs").json()["active"] == pid
    assert client.get(f"/api/cases/{cid}").json()["freshness"]["why"] == "criteria"
    _korean_refusal(client.delete(f"/api/packs/{pid}"), 409, "active")
    # the active pack stays valid: switching every item off is refused
    for it in client.get(f"/api/packs/{pid}").json()["items"][:-1]:
        assert client.put(f"/api/packs/{pid}/items/{it['id']}", json={"enabled": False}).status_code == 200
    last = client.get(f"/api/packs/{pid}").json()["items"][-1]["id"]
    _korean_refusal(client.put(f"/api/packs/{pid}/items/{last}", json={"enabled": False}), 400, "invalid")

    # export, revert, delete
    r = client.get(f"/api/packs/{pid}/export")
    assert r.status_code == 200 and quote("거리형 가상 기준_기준표.yaml") in r.headers["content-disposition"]
    exported = yaml.safe_load(r.content.decode("utf-8"))
    assert exported["pack_id"] == pid and len(exported["items"]) == 7
    assert client.get("/api/packs/builtin/export").status_code == 200
    assert client.post("/api/packs/builtin/apply").json()["active"] is None
    assert client.delete(f"/api/packs/{pid}").json() == {"deleted": pid}
    assert client.get("/api/packs").json()["packs"] == []

    # every change audited with ids and counts only
    acts = [a for a in store.list_audit(None, 500) if a["action"].startswith("pack.")]
    kinds = {a["action"] for a in acts}
    assert kinds == {"pack.created", "pack.item_changed", "pack.applied", "pack.deleted"}
    text = json.dumps([a["detail"] for a in acts], ensure_ascii=False)
    assert "migrated" not in text and "안전교육" not in text and "대인 배상" not in text and "입주민" not in text
    changed = [a["detail"] for a in acts if a["action"] == "pack.item_changed"]
    assert {"pack": pid, "item": "C-02", "change": "updated", "fields": ["title", "reviewed", "params"],
            "items": 7} in changed


def test_upload_refusals(client, tmp_path):
    _korean_refusal(client.post("/api/packs", data={"title": "x"}), 400, "empty")
    bad = tmp_path / "기준.doc"
    bad.write_bytes(b"not a document")
    r = _upload(client, bad)
    assert r.status_code == 200  # a draft without items: the problems say what was not read
    probs = r.json()["problems"]
    assert r.json()["pack"]["items"] == 0 and any("읽을 수 없는 파일 형식" in p["why"] for p in probs)
    pid = r.json()["pack"]["id"]
    _korean_refusal(client.post(f"/api/packs/{pid}/apply"), 400, "invalid")  # nothing to judge with
    broken = tmp_path / "기준표.yaml"
    broken.write_text("items:\n  - id: A-01\n    title: x\n    method: check\n    check: doc_present\n"
                      "    params: {doc: passport}\n", encoding="utf-8")
    _korean_refusal(_upload(client, broken), 400, "invalid")
    assert [p["id"] for p in client.get("/api/packs").json()["packs"]] == [pid]  # nothing half-built stays


def test_a_yaml_criteria_table_is_taken_as_is(client, tmp_path):
    table = yaml.safe_load((criteria_pack.builtin_table()[1]).read_text(encoding="utf-8"))
    path = tmp_path / "검토한_기준표.yaml"
    path.write_text(yaml.safe_dump(table, allow_unicode=True), encoding="utf-8")
    r = _upload(client, path, "검토한 기준표")
    assert r.status_code == 200, r.text
    d = client.get(f"/api/packs/{r.json()['pack']['id']}").json()
    assert [i["id"] for i in d["items"]] == [i["id"] for i in table["items"]]
    assert all(i["reviewed"] for i in d["items"])  # flags as written: the table says nothing of review


def test_check_items_through_the_api_are_judged(client):
    pid = make_pack([check("D-01", "doc_present", {"doc": "insurance"})], apply=False)
    assert client.post(f"/api/packs/{pid}/apply").json()["active"] == pid
    cid = store.create_case("2026-9202", "가상", "test")
    doc(cid, "보험증명.pdf", "insurance", ["배상책임보험 가입증명서"])
    r = client.post(f"/api/cases/{cid}/refresh")
    assert r.status_code == 200
    js = client.get(f"/api/cases/{cid}").json()["judgments"]
    assert [(j["item_id"], j["verdict"], j["unreviewed"]) for j in js] == [("D-01", "met", False)]
    assert client.get("/api/criteria").json()["pack_id"] == pid
