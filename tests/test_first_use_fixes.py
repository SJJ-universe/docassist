"""What a first-time user ran into: a file nobody can read makes no case, the same bundle makes no second case, a
case can be taken off the list, papers of another case are no supplement, the mark of the example standard follows
the table a case was judged with, and nothing promises a model result when no model is connected."""

from __future__ import annotations

import io
import zipfile

import pytest

from docassist import judge, opinion, pipeline, store
from docassist.config import get_settings


def _upload(client, name: str, data: bytes):
    return client.post("/api/ingest?dedupe=1", files=[("files", (name, data, "application/octet-stream"))])


@pytest.mark.parametrize(("name", "data"), [
    ("메모.txt", "회의 메모입니다.".encode("utf-8")),
    ("깨진파일.pdf", b"%PDF-1.4 this is not a pdf"),
    ("깨진한글.hwpx", b"PK\x03\x04 not a document"),
])
def test_a_file_nobody_can_read_makes_no_case(client, name, data):
    r = _upload(client, name, data)
    assert r.status_code == 422, r.text
    msg = r.json()["detail"]
    assert name in msg and "읽지 못했습니다" in msg and "다시 받아 넣으세요" in msg
    assert client.get("/api/cases").json() == []
    assert not any(get_settings().files_dir.glob("*/*"))  # no copy of the file is kept


def test_the_same_bundle_twice_makes_one_case(client, samples):
    data = samples["case_0802"].read_bytes()
    first = _upload(client, "제출서류_2026-0802.zip", data).json()
    assert first["existing"] == [] and first["unread"] == [] and first["model"] is False
    again = _upload(client, "제출서류_2026-0802.zip", data).json()
    assert again["case_ids"] == first["case_ids"] and again["existing"] == first["case_ids"]
    assert len(client.get("/api/cases").json()) == 1
    # the bundle of both example cases: the one already there is not made again, the other is new
    both = _upload(client, "제출서류_묶음.zip", samples["both"].read_bytes()).json()
    assert len(both["case_ids"]) == 2 and both["existing"] == first["case_ids"]
    assert sorted(c["case_no"] for c in client.get("/api/cases").json()) == ["2026-0731", "2026-0802"]


def test_a_case_is_taken_off_the_list_with_its_rows_and_files(client, samples):
    data = samples["case_0802"].read_bytes()
    cid = _upload(client, "제출서류_2026-0802.zip", data).json()["case_ids"][0]
    assert any((get_settings().files_dir / cid).iterdir())
    doc_ids = [d["id"] for d in store.list_documents(cid, include_superseded=True)]
    assert client.delete(f"/api/cases/{cid}").json() == {"ok": True, "deleted": cid}
    assert client.get("/api/cases").json() == [] and client.get(f"/api/cases/{cid}").status_code == 404
    assert not (get_settings().files_dir / cid).exists()
    for table in ("documents", "fields", "judgments", "runs"):
        assert store.rows(f"SELECT 1 FROM {table} WHERE case_id=?", (cid,)) == [], table
    marks = ",".join("?" * len(doc_ids))
    assert store.rows(f"SELECT 1 FROM blocks WHERE doc_id IN ({marks})", tuple(doc_ids)) == []
    last = store.rows("SELECT action FROM audit WHERE case_id=? ORDER BY id DESC LIMIT 1", (cid,))
    assert [a["action"] for a in last] == ["case.deleted"]
    assert client.delete(f"/api/cases/{cid}").status_code == 404
    # the same bundle can be put in again afterwards
    again = _upload(client, "제출서류_2026-0802.zip", data).json()
    assert len(again["case_ids"]) == 1 and again["existing"] == []


def test_papers_of_another_case_are_no_supplement(client, samples):
    cid = _upload(client, "제출서류_2026-0731.zip", samples["case_0731"].read_bytes()).json()["case_ids"][0]
    before = len(store.list_documents(cid, include_superseded=True))
    r = client.post(f"/api/cases/{cid}/supplement",
                    files=[("files", ("제출서류_2026-0802.zip", samples["case_0802"].read_bytes(), "application/zip"))])
    assert r.status_code == 409 and r.json()["code"] == "other_case"
    assert "2026-0802" in r.json()["error"] and "2026-0731" in r.json()["error"]
    assert len(store.list_documents(cid, include_superseded=True)) == before
    # a file that names no case is taken as before
    buf = io.BytesIO()
    with zipfile.ZipFile(samples["supplement_0731"]) as z, zipfile.ZipFile(buf, "w") as out:
        name = next(n for n in z.namelist() if n.endswith(".pdf"))
        out.writestr("추가서류.pdf", z.read(name))
    plain = client.post(f"/api/cases/{cid}/supplement", files=[("files", ("추가.zip", buf.getvalue(), "application/zip"))])
    assert plain.status_code == 200, plain.text
    # and so is its own supplement
    own = client.post(f"/api/cases/{cid}/supplement",
                      files=[("files", ("추가제출_2026-0731.zip", samples["supplement_0731"].read_bytes(),
                                        "application/zip"))])
    assert own.status_code == 200, own.text


def test_the_example_mark_follows_the_table_the_case_was_judged_with(client, samples):
    cid = _upload(client, "제출서류_2026-0802.zip", samples["case_0802"].read_bytes()).json()["case_ids"][0]
    view = client.get(f"/api/cases/{cid}").json()["criteria"]
    assert view["example"] is True and view["current"] is True
    assert judge.judged_with(cid) == {"current": True, "example": True}
    assert client.get("/api/cases").json()[0]["rejudge"] is False
    # another table comes into force (a reviewed table in the data folder that is no example): the case was judged
    # with the example and keeps its mark; the list says «다시 판정»
    name = get_settings().criteria_file
    src = judge.criteria_path(name).read_text(encoding="utf-8")
    assert "example: true" in src
    own = get_settings().home / "criteria"
    own.mkdir(parents=True, exist_ok=True)
    (own / name).write_text(src.replace("example: true", "example: false"), encoding="utf-8")
    judge.load_criteria.cache_clear()
    assert judge.load_criteria().get("example") is False
    assert judge.judged_with(cid)["current"] is False
    assert client.get("/api/cases").json()[0]["rejudge"] is True
    draft = client.post(f"/api/cases/{cid}/opinion/draft")
    if draft.status_code == 200:  # a draft made now still says what the case was judged with
        assert opinion.view(cid)["criteria_changed"] is True
    # judged again with the table in force: no example mark, nothing to re-judge
    pipeline.refresh_case(cid, background=False)
    assert judge.judged_with(cid) == {"current": True, "example": False}
    assert client.get(f"/api/cases/{cid}").json()["criteria"]["example"] is False
    assert client.get("/api/cases").json()[0]["rejudge"] is False


def test_a_case_judged_with_the_own_table_is_no_example_case_after_the_example_returns(client, samples):
    name = get_settings().criteria_file
    builtin = judge.criteria_path(name)
    own = get_settings().home / "criteria"
    own.mkdir(parents=True, exist_ok=True)
    (own / name).write_text(builtin.read_text(encoding="utf-8").replace("example: true", "example: false"),
                            encoding="utf-8")
    judge.load_criteria.cache_clear()
    cid = _upload(client, "제출서류_2026-0802.zip", samples["case_0802"].read_bytes()).json()["case_ids"][0]
    assert client.get(f"/api/cases/{cid}").json()["criteria"]["example"] is False
    (own / name).unlink()  # the example is in force again
    judge.load_criteria.cache_clear()
    assert judge.load_criteria().get("example") is True
    view = client.get(f"/api/cases/{cid}").json()["criteria"]
    assert view["example"] is False and view["current"] is False


def test_the_opinion_file_does_not_claim_a_model_wrote_it(client, samples):
    cid = _upload(client, "제출서류_2026-0802.zip", samples["case_0802"].read_bytes()).json()["case_ids"][0]
    js = {j["item_id"]: j for j in store.latest_judgments(cid)}
    held = [j for j in js.values() if j["verdict"] == "defer"]
    assert held and all(j["reason"] == "판정 모델 미연결 · 근거를 보고 담당자가 판단" for j in held)
    items = opinion.build_items(cid)
    text = " ".join(f"{it['head']} {it['body']}" for it in items)
    assert "판정 모델" not in text and "기계가 판단하지 않은 항목" in text
    opinion.draft(cid)
    md = opinion.to_markdown(cid, opinion.get_version(cid))
    assert "로컬 AI 도우미가" not in md and "프로그램이 판정 결과와 근거 쪽으로 초안을 작성" in md
    assert "판정 모델" not in md.split("## 확인항목별 판정")[0]
