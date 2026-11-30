"""Background judging of model items (docassist.model_queue) on the fictional sample 2026-0731.

The case opens after the rules; model items are placeholders (판단 유보, pending) until the queue's worker
has asked the model and written the result into the same row. Background mode is off by default.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import shutil
import threading
import time
from pathlib import Path

import pytest

from docassist import compare, extract, judge, llm, model_queue, opinion, pipeline, store, watcher
from docassist.config import get_settings

from .test_s2a_llm import FakeLLM, offline_client

MODEL_ITEMS = ("A-01", "C-04", "C-05")
WORKER = "docassist-model-queue"
A01_TITLE = "행사 목적과 참가 대상"
REAL_SUBMIT = model_queue.submit
SURE_MET = {"A": math.log(0.95), "C": math.log(0.05)}
SURE_SUPPLEMENT = {"C": math.log(0.97), "A": math.log(0.03)}


def answers(default: dict[str, float], gate: threading.Event | None = None,
            per_title: dict[str, dict[str, float]] | None = None, entered: threading.Event | None = None):
    """FakeLLM chooser: `per_title` answers by item title; calls from the worker set `entered` and wait
    for `gate`."""
    def chooser(body):
        if gate is not None and threading.current_thread().name == WORKER:
            if entered is not None:
                entered.set()
            assert gate.wait(20), "test gate never opened"
        user = body["messages"][1]["content"]
        for title, out in (per_title or {}).items():
            if f"[확인 항목] {title}" in user:
                return dict(out)
        return dict(default)
    return chooser


class Queue:
    """Background mode in a test. hold: mode on, but jobs are only recorded (the state right after the
    rules, or of a program closed before the model finished). start: the real worker (a program start)."""

    def __init__(self, mp: pytest.MonkeyPatch) -> None:
        self.mp = mp
        self.jobs: list[tuple[str, str]] = []

    def hold(self) -> None:
        self.mp.setattr(model_queue, "_enabled", True)
        self.mp.setattr(model_queue, "submit", lambda cid, rid: self.jobs.append((cid, rid)))

    def start(self, requeue: bool = True) -> None:
        self.mp.setattr(model_queue, "submit", REAL_SUBMIT)
        model_queue.enable(requeue=requeue)

    def stop(self) -> None:
        model_queue.disable(timeout=10)


@pytest.fixture()
def queue(home, monkeypatch):
    q = Queue(monkeypatch)
    yield q
    q.stop()


@pytest.fixture()
def bg(queue):
    """Background mode on with the worker running."""
    queue.start(requeue=False)
    return queue


def _ingest(samples, key="case_0731") -> str:
    return pipeline.ingest([samples[key]], samples[key].name)[0]


def _by_item(cid: str) -> dict[str, dict]:
    return {j["item_id"]: j for j in store.latest_judgments(cid)}


def _machine(js: dict[str, dict]) -> dict[str, tuple]:
    return {k: (j["verdict"], j["method"], j["reason"], j["probability"], j["probs"], j["pending"],
                [(e["filename"], e["page"], e["snippet"]) for e in j["evidence"]]) for k, j in js.items()}


def _dropped(cid: str) -> list[dict]:
    return [a for a in store.list_audit(cid) if a["action"] == "judgment.override_dropped"]


def _override_a01(cid: str, verdict: str = "supplement") -> None:
    j = _by_item(cid)["A-01"]
    store.set_judgment_override(j["id"], {"verdict": verdict, "note": "현장 확인", "actor": "reviewer",
                                          "machine_verdict": j["verdict"]})


# ---- phase 1: rules at once, model items pending ---------------------------------------------------

def test_ingest_in_background_returns_with_pending_model_items(bg, samples):
    gate = threading.Event()
    with llm.use_client(FakeLLM(chooser=answers(SURE_MET, gate)).client()):
        try:
            cid = _ingest(samples)
            js = _by_item(cid)
            for item in MODEL_ITEMS:
                j = js[item]
                assert j["pending"] is True and j["verdict"] == "defer" and j["method"] == "model"
                assert j["reason"] == "판정 모델이 판정하는 중" and j["probability"] is None
            assert js["A-01"]["evidence"]  # the passages the model will read can already be opened
            # rule items are decided as usual
            assert js["B-02"]["verdict"] == "mismatch" and js["C-02"]["verdict"] == "supplement"
            assert not any(j["pending"] for k, j in js.items() if k not in MODEL_ITEMS)
            s = judge.summarize(list(js.values()))
            # a placeholder is not a verdict: 판단 유보 0 while 3 items wait (round-4 review)
            assert (s["pending"], s["defer"], s["met"], s["total"]) == (3, 0, 9, 14)
            assert s["unfinished"] == 3
        finally:
            gate.set()
        assert model_queue.wait_idle(30)
    js = _by_item(cid)
    assert not any(j["pending"] for j in js.values())
    assert js["A-01"]["verdict"] == "met" and js["A-01"]["probability"] == pytest.approx(0.95)
    assert js["C-05"]["verdict"] == "defer" and "스캔본 글자 인식" in js["C-05"]["reason"]
    s = judge.summarize(list(js.values()))
    assert (s["pending"], s["met"], s["mismatch"], s["supplement"], s["defer"]) == (0, 11, 1, 1, 1)
    assert any(a["action"] == "judge.background_done" for a in store.list_audit(cid))


def test_worker_gives_the_same_verdicts_as_synchronous_mode(queue, samples):
    """Same fake model, sample 0731: background results equal synchronous ones, item by item."""
    with llm.use_client(FakeLLM(SURE_MET).client()):
        sync = _machine(_by_item(_ingest(samples)))
        queue.start(requeue=False)
        cid = _ingest(samples)
        assert model_queue.wait_idle(30)
    assert _machine(_by_item(cid)) == sync
    assert [sync[i][0] for i in MODEL_ITEMS] == ["met", "met", "defer"]


def test_worker_reports_an_offline_model_as_today(bg, samples):
    with llm.use_client(offline_client()):
        cid = _ingest(samples)
        assert model_queue.wait_idle(30)
    js = _by_item(cid)
    assert js["C-04"]["verdict"] == "defer" and js["C-04"]["reason"] == "판정 모델 미연결 · 근거를 보고 담당자가 판단"
    assert not any(j["pending"] for j in js.values())


def test_worker_waits_while_the_model_server_starts(bg, samples, monkeypatch):
    states = iter(["starting", "starting"])
    seen: list[str] = []

    def state() -> str:
        seen.append(next(states, "ready"))
        return seen[-1]

    monkeypatch.setattr(model_queue, "_model_state", state)
    monkeypatch.setattr(model_queue, "POLL_S", 0.01)
    with llm.use_client(FakeLLM(SURE_MET).client()):
        cid = _ingest(samples)
        assert model_queue.wait_idle(30)
    assert seen == ["starting", "starting", "ready"]
    assert _by_item(cid)["A-01"]["verdict"] == "met"


# ---- stale jobs and restart --------------------------------------------------------------------------

def test_a_job_for_an_older_run_writes_nothing(bg, samples, monkeypatch):
    # The worker is held just before it asks the model about the old run's first item. (Held outside the
    # model client: the client serialises calls, one llama-server slot, so a worker parked inside a model
    # call would also hold up the synchronous re-run below.)
    gate, entered = threading.Event(), threading.Event()
    real = judge.decide_pending

    def held(ctx, row):
        if threading.current_thread().name == WORKER:
            entered.set()
            assert gate.wait(20), "test gate never opened"
        return real(ctx, row)

    monkeypatch.setattr(judge, "decide_pending", held)
    with llm.use_client(FakeLLM(SURE_MET).client()):
        try:
            cid = _ingest(samples)
            old_run = store.latest_run_id(cid)
            assert entered.wait(20)
            pipeline.refresh_case(cid, background=False)  # a newer run lands meanwhile
        finally:
            gate.set()
        assert model_queue.wait_idle(30)
    old = [store.get_judgment(r["id"]) for r in store.rows("SELECT id FROM judgments WHERE run_id=?", (old_run,))]
    assert sorted(j["item_id"] for j in old if j["pending"]) == sorted(MODEL_ITEMS)  # untouched
    assert all(j["reason"] == judge.PENDING_REASON for j in old if j["pending"])
    new = _by_item(cid)
    assert store.latest_run_id(cid) != old_run and not any(j["pending"] for j in new.values())
    assert not any(a["action"] == "judge.background_done" for a in store.list_audit(cid))


def test_enable_queues_cases_left_pending(queue, samples):
    with llm.use_client(FakeLLM(SURE_MET).client()):
        queue.hold()
        cid = _ingest(samples)
        assert queue.jobs == [(cid, store.latest_run_id(cid))]
        assert judge.summarize(store.latest_judgments(cid))["pending"] == 3
        queue.start()  # the program was closed before the model finished; this is the next start
        assert model_queue.wait_idle(30)
    js = _by_item(cid)
    assert not any(j["pending"] for j in js.values())
    assert js["A-01"]["verdict"] == "met" and js["C-04"]["verdict"] == "met"


def test_requeue_skips_cases_without_pending_items(home, samples):
    with llm.use_client(offline_client()):
        _ingest(samples)  # background off: nothing pending
    assert model_queue.requeue_pending() == 0 and model_queue.queued() == []


# ---- reviewer overrides across a background run ----------------------------------------------------

def test_override_waits_on_the_placeholder_and_survives_a_restart(queue, samples):
    with llm.use_client(FakeLLM(SURE_MET).client()):
        cid = _ingest(samples)  # background off: A-01 met
        _override_a01(cid)  # the reviewer says 보완 필요
        queue.hold()
        pipeline.refresh_case(cid)  # background: A-01 is a placeholder again
        a01 = _by_item(cid)["A-01"]
        assert a01["pending"] and a01["override"]["verdict"] == "supplement"
        assert a01["override"]["machine_before"]["verdict"] == "met"  # kept in the database: survives a restart
        assert not _dropped(cid)
        s = judge.summarize(store.latest_judgments(cid))
        assert s["pending"] == 2 and s["supplement"] == 2  # A-01 counts with its override, not as pending
        assert s["unfinished"] == 3  # ...but it is still unfinished: the screen keeps polling
        queue.start()  # restart: the case is queued again
        assert model_queue.wait_idle(30)
    a01 = _by_item(cid)["A-01"]
    assert not a01["pending"] and a01["verdict"] == "met"
    assert a01["override"]["verdict"] == "supplement" and "machine_before" not in a01["override"]
    assert not _dropped(cid)


def test_override_is_dropped_when_the_model_decides_otherwise(bg, samples):
    with llm.use_client(FakeLLM(SURE_MET).client()):
        cid = _ingest(samples)
        assert model_queue.wait_idle(30)
    _override_a01(cid, "defer")
    gate = threading.Event()
    with llm.use_client(FakeLLM(chooser=answers(SURE_MET, gate, {A01_TITLE: SURE_SUPPLEMENT})).client()):
        try:
            pipeline.refresh_case(cid)
            assert _by_item(cid)["A-01"]["override"]["machine_before"]["verdict"] == "met"
        finally:
            gate.set()
        assert model_queue.wait_idle(30)
    a01 = _by_item(cid)["A-01"]
    assert a01["verdict"] == "supplement" and a01["override"] is None
    dropped = _dropped(cid)
    assert len(dropped) == 1 and dropped[0]["target"] == "A-01"
    assert dropped[0]["detail"]["old_machine"] == "met" and dropped[0]["detail"]["new_machine"] == "supplement"
    assert dropped[0]["detail"]["override"]["verdict"] == "defer"
    assert "machine_before" not in dropped[0]["detail"]["override"]


@pytest.mark.parametrize("answer, kept", [(SURE_MET, True), (SURE_SUPPLEMENT, False)])
def test_synchronous_rerun_compares_with_the_verdict_before_the_placeholder(queue, samples, answer, kept):
    with llm.use_client(FakeLLM(SURE_MET).client()):
        cid = _ingest(samples)
        _override_a01(cid)
        queue.hold()
        judge.run_case(cid)  # A-01 placeholder carries the override, machine_before met
        assert _by_item(cid)["A-01"]["override"]["machine_before"]["verdict"] == "met"
    with llm.use_client(FakeLLM(chooser=answers(SURE_MET, per_title={A01_TITLE: answer})).client()):
        pipeline.refresh_case(cid, background=False)  # e.g. a supplement while the model was still busy
    a01 = _by_item(cid)["A-01"]
    if kept:
        assert a01["override"]["verdict"] == "supplement" and "machine_before" not in a01["override"]
        assert not _dropped(cid)
    else:
        assert a01["override"] is None and a01["verdict"] == "supplement"
        assert _dropped(cid)[0]["detail"]["old_machine"] == "met"


def test_override_api_refuses_a_pending_item(queue, client, samples):
    queue.hold()
    with open(samples["case_0731"], "rb") as f:
        body = client.post("/api/ingest", files=[("files", (samples["case_0731"].name, f, "application/zip"))]).json()
    assert body["pending"] == 3
    cid = body["case_ids"][0]
    data = client.get(f"/api/cases/{cid}").json()
    assert data["summary"]["pending"] == 3
    assert [j["item_id"] for j in data["judgments"] if j["pending"]] == list(MODEL_ITEMS)
    listed = {c["id"]: c for c in client.get("/api/cases").json()}
    assert listed[cid]["summary"]["pending"] == 3
    jid = next(j["id"] for j in data["judgments"] if j["item_id"] == "A-01")
    r = client.post(f"/api/judgments/{jid}/override", json={"verdict": "met", "note": "확인함"})
    assert r.status_code == 409 and "판정하는 중" in r.json()["detail"]
    assert store.get_judgment(jid)["override"] is None


# ---- counts, opinion, synchronous entry points -----------------------------------------------------

def test_summarize_counts_pending_items_without_override():
    js = [{"verdict": "met"}, {"verdict": "defer", "pending": True},
          {"verdict": "defer", "pending": True, "override": {"verdict": "met"}},
          {"verdict": "mismatch", "override": None}]
    # the pending row without override is `pending`, not 판단 유보; `unfinished` counts both placeholders
    assert judge.summarize(js) == {"met": 2, "mismatch": 1, "supplement": 0, "defer": 0, "total": 4, "pending": 1,
                                   "unfinished": 2}
    assert judge.summarize([])["pending"] == 0


def test_rows_without_the_pending_field_read_as_decided(home):
    cid = store.create_case("2026-9999", "가상", "test")
    run = store.start_run(cid, "judge")
    store.save_judgments(cid, run, [{"item_id": "A-01", "title": "t", "verdict": "met", "method": "rule",
                                     "reason": "r", "evidence": []}])
    j = store.latest_judgments(cid)[0]
    assert j["pending"] is False and store.get_judgment(j["id"])["pending"] is False


def test_opinion_waits_for_the_model(queue, client, samples):
    with llm.use_client(FakeLLM(SURE_MET).client()):
        queue.hold()
        cid = _ingest(samples)
        with pytest.raises(opinion.OpinionError) as e:
            opinion.draft(cid)
        assert e.value.status == 409 and str(e.value) == "판정 모델이 아직 판정하는 중입니다. 잠시 후 다시 누르세요."
        r = client.post(f"/api/cases/{cid}/opinion/draft")
        assert r.status_code == 409 and r.json()["error"] == opinion.PENDING_MSG
        assert client.post(f"/api/cases/{cid}/opinion/confirm", json={"version": 1}).status_code == 409
        assert client.post(f"/api/cases/{cid}/opinion/export", json={}).status_code == 409
        assert opinion.history(cid) == []
        queue.start()
        assert model_queue.wait_idle(30)
        op = opinion.draft(cid)
    assert op["version"] == 1 and op["items"]


def test_supplement_and_doctype_change_stay_synchronous(queue, client, samples):
    with llm.use_client(FakeLLM(SURE_MET).client()):
        queue.hold()
        cid = _ingest(samples)
        assert len(queue.jobs) == 1  # the ingest went to the background
        res = compare.run_supplement(cid, [samples["supplement_0731"]], samples["supplement_0731"].name)
        assert len(queue.jobs) == 1  # nothing queued: every item decided before the diff
        # a placeholder had no verdict yet: the model deciding A-01 is not «resolved by the supplement»
        assert sorted(e["item_id"] for e in res["judgments"]["resolved"]) == ["B-02", "C-02"]
        notes = [i for i in opinion.view(cid)["items"] if i["kind"] == "resolved"]
        assert notes and all("A-01" not in i["item_ids"] for i in notes)
        # C-05 was 판정 중 before and is 판단 유보 after: still open with no «before» verdict, not «new»
        c05 = [e for e in res["judgments"]["still_open"] if e["item_id"] == "C-05"]
        assert len(c05) == 1 and c05[0]["before"] == "pending" and c05[0]["before_label"] == "판정 중"
        assert all(e["item_id"] not in MODEL_ITEMS for e in res["judgments"]["new"])
        js = _by_item(cid)
        assert not any(j["pending"] for j in js.values())
        assert js["B-02"]["verdict"] == "met" and js["A-01"]["verdict"] == "met"
        assert res["opinion_version"] == 1  # the redraft was not refused
        doc = next(d for d in store.list_documents(cid) if d["doc_type"] == "schedule")
        r = client.post(f"/api/docs/{doc['id']}/doctype", json={"doc_type": "schedule"})
        assert r.status_code == 200 and r.json()["refresh"]["judgments"]["pending"] == 0
        assert len(queue.jobs) == 1 and not judge.has_pending(store.latest_judgments(cid))
        # POST /refresh follows the mode: back to the background
        assert client.post(f"/api/cases/{cid}/refresh").json()["judgments"]["pending"] == 3
        assert len(queue.jobs) == 2


def test_inbox_watcher_goes_to_the_background(queue, samples):
    inbox = get_settings().inbox_dir
    inbox.mkdir(parents=True, exist_ok=True)
    dropped = inbox / samples["case_0731"].name
    shutil.copyfile(samples["case_0731"], dropped)
    t = time.time() - 30
    os.utime(dropped, (t, t))
    queue.hold()
    with llm.use_client(FakeLLM(SURE_MET).client()):
        r = watcher.scan_inbox(debounce=1)
    cid = r["ingested"][0]["case_ids"][0]
    assert queue.jobs == [(cid, store.latest_run_id(cid))]
    assert judge.summarize(store.latest_judgments(cid))["pending"] == 3
    assert watcher.ledger()[0]["status"] == "done"  # the file is handled; the model items follow


def test_background_off_is_synchronous_as_before(home, samples, monkeypatch):
    assert model_queue.enabled() is False

    def no_queue(*a):
        raise AssertionError("nothing may be queued with background mode off")

    monkeypatch.setattr(model_queue, "submit", no_queue)
    with llm.use_client(FakeLLM(SURE_MET).client()):
        cid = _ingest(samples)
    js = _by_item(cid)
    assert not any(j["pending"] for j in js.values())
    assert js["A-01"]["verdict"] == "met" and js["A-01"]["probability"] == pytest.approx(0.95)
    assert judge.summarize(list(js.values()))["pending"] == 0
    row = store.row("SELECT payload_json FROM judgments WHERE id=?", (js["A-01"]["id"],))
    assert json.loads(row["payload_json"])["pending"] is False


def test_background_mode_switch(monkeypatch):
    assert model_queue.enabled() is False  # library calls stay synchronous unless the app turns it on
    monkeypatch.delenv(model_queue.ENV, raising=False)
    assert model_queue.wanted() is True
    monkeypatch.setenv(model_queue.ENV, "0")
    assert model_queue.wanted() is False


# ---- smoke test of the built exe (tools/smoke_dist.py) ----------------------------------------------

def _smoke():
    spec = importlib.util.spec_from_file_location("smoke_dist", Path(__file__).resolve().parent.parent / "tools"
                                                  / "smoke_dist.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_smoke_waits_until_no_item_is_pending():
    smoke = _smoke()

    class Http:
        def __init__(self, pages):
            self.pages = pages

        def get(self, url):
            js = self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]
            return type("R", (), {"json": lambda _self: {"judgments": js}})()

    run = smoke.Run.__new__(smoke.Run)
    run.http = Http([[{"pending": True}], [{"pending": False}, {"item_id": "old"}]])
    assert run.wait_decided("c1", timeout=5) is True
    run.http = Http([[{"pending": True}]])
    assert run.wait_decided("c1", timeout=0) is False


def test_smoke_summary_shows_first_screen_and_all_decided_times():
    ok = {"ok": True}
    a = {"counts_0731": ok, "counts_0802": ok, "ingest_0731_first_screen_s": 3.1, "ingest_0731_s": 17.4,
         "ingest_0802_first_screen_s": 2.8, "ingest_0802_s": 12.0}
    text = "\n".join(_smoke().korean_summary({"exe_mb": 1.0, "ok": True, "A": a, "B": {}, "C": {}, "E": {}}))
    assert "2026-0731 판정 통과 (화면 3.1초 · 전체 17.4초)" in text
    assert "2026-0802 판정 통과 (화면 2.8초 · 전체 12.0초)" in text


# ---- round-4 review ------------------------------------------------------------------------------------

def test_a_synchronous_rerun_cancels_the_background_job(bg, samples, monkeypatch):
    """The worker is inside a model call when a synchronous re-run starts (supplement, document type): the
    re-run waits for that one call only, the worker stops, nothing is written into the old run, the new run
    is complete."""
    gate, entered, armed = threading.Event(), threading.Event(), threading.Event()
    answered_by: list[str] = []

    def chooser(body):
        name = threading.current_thread().name
        answered_by.append(name)
        if name == WORKER:
            entered.set()
            assert gate.wait(20), "test gate never opened"
        return dict(SURE_MET)

    real_cancel = model_queue.cancel

    def cancel_then_release(case_id):
        real_cancel(case_id)
        if armed.is_set():  # the in-flight call ends shortly after, while the re-run waits for the client
            threading.Timer(0.2, gate.set).start()

    monkeypatch.setattr(model_queue, "cancel", cancel_then_release)
    with llm.use_client(FakeLLM(chooser=chooser).client()):
        try:
            cid = _ingest(samples)
            old_run = store.latest_run_id(cid)
            assert entered.wait(20)  # the worker is asking the model about the old run's first item
            armed.set()
            pipeline.refresh_case(cid, background=False)
        finally:
            gate.set()
        assert model_queue.wait_idle(30)
    assert answered_by.count(WORKER) == 1  # the worker stopped after the call it was in
    assert answered_by.count("MainThread") == 3  # the re-run asked about its own three items
    old = [store.get_judgment(r["id"]) for r in store.rows("SELECT id FROM judgments WHERE run_id=?", (old_run,))]
    assert sorted(j["item_id"] for j in old if j["pending"]) == sorted(MODEL_ITEMS)  # nothing written
    new = _by_item(cid)
    assert store.latest_run_id(cid) != old_run and not any(j["pending"] for j in new.values())
    assert [new[i]["verdict"] for i in MODEL_ITEMS] == ["met", "met", "defer"]
    assert not any(a["action"] == "judge.background_done" for a in store.list_audit(cid))


def test_a_job_failing_outside_an_item_finishes_its_items_as_defer(bg, samples, monkeypatch):
    real = judge.build_context

    def broken(case_id):
        if threading.current_thread().name == WORKER:
            raise judge.CriteriaError("기준표를 읽지 못했습니다.")
        return real(case_id)

    monkeypatch.setattr(judge, "build_context", broken)
    with llm.use_client(FakeLLM(SURE_MET).client()):
        cid = _ingest(samples)
        assert model_queue.wait_idle(30)
    js = _by_item(cid)
    for item in MODEL_ITEMS:
        assert js[item]["pending"] is False and js[item]["verdict"] == "defer"
        assert js[item]["reason"] == judge.UNFINISHED_REASON == "자동 판정을 마치지 못함 · 담당자 원문 확인"
    assert js["A-01"]["evidence"]  # the passages stay for the reviewer
    assert judge.summarize(list(js.values()))["unfinished"] == 0
    assert any(a["action"] == "judge.background_error" for a in store.list_audit(cid))


def test_a_launch_with_background_mode_off_settles_leftovers(queue, samples, monkeypatch):
    """The real start-up condition: the launcher's hooks with DOCASSIST_MODEL_BACKGROUND=0."""
    from docassist import __main__ as launcher
    from docassist import hooks

    with llm.use_client(FakeLLM(SURE_MET).client()):
        queue.hold()
        cid = _ingest(samples)  # the earlier session was closed before the model decided these
    monkeypatch.setattr(hooks, "_startup", [])
    monkeypatch.setattr(hooks, "_shutdown", [])
    monkeypatch.setenv(model_queue.ENV, "0")  # this launch: background mode off
    launcher.register_queue_hooks()
    assert hooks._startup == [model_queue.settle_leftovers] and hooks._shutdown == []
    hooks.run_startup()
    js = _by_item(cid)
    for item in MODEL_ITEMS:
        assert js[item]["pending"] is False and js[item]["verdict"] == "defer"
        assert js[item]["reason"] == judge.LEFTOVER_REASON
    assert model_queue.settle_leftovers() == 0
    # a default launch registers the queue instead (not run here: it would start the worker)
    monkeypatch.setattr(hooks, "_startup", [])
    monkeypatch.setattr(hooks, "_shutdown", [])
    monkeypatch.delenv(model_queue.ENV)
    launcher.register_queue_hooks()
    assert hooks._startup == [model_queue.enable] and hooks._shutdown == [launcher._stop_queue]


def test_nothing_is_accepted_or_written_after_disable(queue, samples):
    gate, entered = threading.Event(), threading.Event()
    with llm.use_client(FakeLLM(chooser=answers(SURE_MET, gate, entered=entered)).client()):
        queue.start(requeue=False)
        try:
            cid = _ingest(samples)
            assert entered.wait(20)  # the worker is inside a model call
            worker = model_queue._worker
            model_queue.disable(timeout=0)  # the program quits
        finally:
            gate.set()
        worker.join(20)
        assert not worker.is_alive()
        assert judge.summarize(store.latest_judgments(cid))["unfinished"] == 3  # the late answer was dropped
        judge.run_case(cid, background=True)  # a run finishing during shutdown: its submit is a no-op
        assert model_queue.queued() == [] and model_queue._worker is None
        assert judge.summarize(store.latest_judgments(cid))["unfinished"] == 3
        queue.start()  # the next start queues them again
        assert model_queue.wait_idle(30)
    assert not judge.has_pending(store.latest_judgments(cid))


def test_decided_row_override_and_audit_commit_together(queue, samples, monkeypatch):
    with llm.use_client(FakeLLM(SURE_MET).client()):
        cid = _ingest(samples)  # background off: A-01 met
        _override_a01(cid, "defer")
        queue.hold()
        pipeline.refresh_case(cid)  # A-01 placeholder carries the override, machine_before met
    a01 = _by_item(cid)["A-01"]
    result = {**judge.unfinished_result(a01), "verdict": "supplement"}  # another machine verdict: drop + audit
    real = store._audit_values

    def disk_full(*a):
        raise RuntimeError("disk full")

    monkeypatch.setattr(store, "_audit_values", disk_full)
    with pytest.raises(RuntimeError):
        judge.finish_pending(cid, a01["id"], result)
    after = store.get_judgment(a01["id"])  # nothing half-written
    assert after["pending"] and after["override"]["machine_before"]["verdict"] == "met" and after["verdict"] == "defer"
    monkeypatch.setattr(store, "_audit_values", real)
    assert judge.finish_pending(cid, a01["id"], result)
    after = store.get_judgment(a01["id"])
    assert not after["pending"] and after["verdict"] == "supplement" and after["override"] is None
    assert len(_dropped(cid)) == 1


def test_review_log_export_waits_for_the_model(queue, client, samples):
    with llm.use_client(FakeLLM(SURE_MET).client()):
        queue.hold()
        _ingest(samples)
        r = client.get("/api/eval/export")
        assert r.status_code == 409 and "판정 중" in r.json()["error"]
        queue.start()
        assert model_queue.wait_idle(30)
    items = client.get("/api/eval/export").json()["cases"][0]["items"]
    assert len(items) == 14 and all(i["pending"] is False for i in items)


def test_supplement_diff_has_no_before_verdict_for_a_placeholder():
    before = [{"item_id": "A-01", "verdict": "defer", "pending": True},
              {"item_id": "C-05", "verdict": "defer", "pending": True},
              {"item_id": "C-04", "verdict": "defer", "pending": True, "override": {"verdict": "supplement"}}]
    after = [{"item_id": "A-01", "verdict": "met"}, {"item_id": "C-05", "verdict": "defer"},
             {"item_id": "C-04", "verdict": "met"}]
    d = compare.judgment_diff(before, after)
    assert d["met"] == 1 and d["new"] == []
    assert [e["item_id"] for e in d["still_open"]] == ["C-05", "C-04"]
    assert d["still_open"][0]["before_label"] == "판정 중"
    # a carried override counts as «before»; the re-run dropped it, so the reviewer decides again (F8):
    # listed as still open, never «resolved»
    c04 = d["still_open"][1]
    assert c04["before"] == "supplement" and c04["override_dropped"] and c04["note"] == compare.REDECIDE_NOTE
    assert d["resolved"] == []


def test_draft_builds_from_the_snapshot_it_checked(home, samples, monkeypatch):
    with llm.use_client(FakeLLM(SURE_MET).client()):
        cid = _ingest(samples)
    decided = store.latest_judgments(cid)
    expected = opinion.build_items(cid, judgments=decided)
    landed = [dict(j, pending=True, verdict="defer", reason=judge.PENDING_REASON) if j["item_id"] == "A-01" else j
              for j in decided]  # a background run lands right after the check
    reads = iter([decided])
    monkeypatch.setattr(store, "latest_judgments", lambda c: next(reads, landed))
    opinion.draft(cid)
    saved = opinion.get_version(cid)
    assert saved["items"] == expected and saved["run_id"] == decided[0]["run_id"]


def test_confirm_stands_when_the_export_has_to_wait(home, samples, monkeypatch):
    with llm.use_client(FakeLLM(SURE_MET).client()):
        cid = _ingest(samples)
    for j in store.latest_judgments(cid):  # the confirm gate asks for a reviewer decision on each 판단 유보 item
        if j["verdict"] == "defer":
            store.set_judgment_override(j["id"], {"verdict": "defer", "note": "원문 확인"})
    op = opinion.draft(cid)

    def later(*a, **k):
        raise opinion.OpinionError(opinion.PENDING_MSG, 409)

    monkeypatch.setattr(opinion, "export", later)
    res = opinion.confirm(cid, op["version"])
    assert res["export"] == {"ok": False, "errors": [opinion.PENDING_MSG]}
    assert res["opinion"]["status"] == "confirmed"


def test_selftest_reads_counts_only_when_every_item_is_decided():
    from docassist import selftest

    class Resp:
        status_code = 200

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    class Client:
        def __init__(self, pages):
            self.pages = pages

        def get(self, url):
            return Resp(self.pages.pop(0) if len(self.pages) > 1 else self.pages[0])

    busy = {"judgments": [{"pending": True}], "summary": {"unfinished": 1}}
    done = {"judgments": [{"pending": False}], "summary": {"unfinished": 0, "met": 1}}
    assert selftest._decided(Client([busy, busy, done]), "c1", timeout=5, poll=0.01) is done
    with pytest.raises(selftest.StepFailed, match="판정을 마치지 못했습니다"):
        selftest._decided(Client([busy]), "c1", timeout=0, poll=0.01)


# ---- round-5 review ------------------------------------------------------------------------------------

def test_a_failed_refresh_gives_the_old_run_its_job_back(bg, samples, monkeypatch):
    """refresh_case cancels the case's work first; when it then fails (no new run saved) the old run's
    pending items are queued again instead of staying 판정 중 for ever."""
    gate, entered = threading.Event(), threading.Event()

    def boom(case_id):
        raise RuntimeError("simulated failure during the refresh")

    with llm.use_client(FakeLLM(chooser=answers(SURE_MET, gate, entered=entered)).client()):
        try:
            cid = _ingest(samples)
            old_run = store.latest_run_id(cid)
            assert entered.wait(20)  # the worker is inside a model call for the old run
            real = extract.extract_case
            monkeypatch.setattr(extract, "extract_case", boom)
            with pytest.raises(RuntimeError):
                pipeline.refresh_case(cid)  # e.g. POST /api/cases/{id}/refresh
            monkeypatch.setattr(extract, "extract_case", real)
            assert model_queue.queued() == [(cid, old_run)]  # resumed
        finally:
            gate.set()
        assert model_queue.wait_idle(30)
    assert store.latest_run_id(cid) == old_run
    js = _by_item(cid)
    assert not any(j["pending"] for j in js.values())
    # an earlier revision (G-8): the failed refresh had moved the input revision, so the model's answer for the old run is not
    # published; its items are closed for a person, «다시 판정» (outdated) is what the gate asks for. an earlier revision (H-11,
    # reviewer B side note): the reason says the re-judgment failed, not that documents changed while judging
    assert (js["A-01"]["verdict"], js["A-01"]["reason"]) == ("defer", judge.REFRESH_FAILED_REASON)
    assert js["A-01"]["superseded"] and judge.freshness(cid)["why"] == "input"


def test_a_run_failing_before_it_is_saved_resumes_the_old_run(bg, samples, monkeypatch):
    gate, entered = threading.Event(), threading.Event()
    with llm.use_client(FakeLLM(chooser=answers(SURE_MET, gate, entered=entered)).client()):
        try:
            cid = _ingest(samples)
            old_run = store.latest_run_id(cid)
            assert entered.wait(20)
            real = judge.build_context

            def broken(case_id):
                if threading.current_thread().name != WORKER:
                    raise judge.CriteriaError("기준표를 읽지 못했습니다.")
                return real(case_id)

            monkeypatch.setattr(judge, "build_context", broken)
            with pytest.raises(judge.CriteriaError):
                judge.run_case(cid)
            monkeypatch.setattr(judge, "build_context", real)
            assert model_queue.queued() == [(cid, old_run)]
        finally:
            gate.set()
        assert model_queue.wait_idle(30)
    assert store.latest_run_id(cid) == old_run and not judge.has_pending(store.latest_judgments(cid))
    # an earlier revision (G-8): the run that failed had started (input revision moved): the old answer is not published; the
    # reason names the failed re-judgment (H-11)
    assert {j["reason"] for j in store.latest_judgments(cid) if j["item_id"] in MODEL_ITEMS} == {
        judge.REFRESH_FAILED_REASON}


def test_a_failed_supplement_closes_the_old_rows_saying_so(bg, samples, monkeypatch):
    """H-11 (reviewer B side note): after a supplement that failed (a damaged file) the old job could only close its rows
    with «판정 도중 서류나 판정 기준이 바뀌어 …» although nothing had changed. It now names the failed supplement;
    the gate still asks for «다시 판정»."""
    gate, entered = threading.Event(), threading.Event()
    with llm.use_client(FakeLLM(chooser=answers(SURE_MET, gate, entered=entered)).client()):
        try:
            cid = _ingest(samples)
            old_run = store.latest_run_id(cid)
            assert entered.wait(20)

            def damaged(case_id, paths, source):
                raise OSError("simulated damaged supplement file")

            monkeypatch.setattr(pipeline, "add_supplement", damaged)
            with pytest.raises(opinion.OpinionError):
                compare.run_supplement(cid, [samples["supplement_0731"]], "보완자료.zip")
        finally:
            gate.set()
        assert model_queue.wait_idle(30)
    assert store.latest_run_id(cid) == old_run
    js = _by_item(cid)
    assert {js[i]["reason"] for i in MODEL_ITEMS} == {judge.SUPPLEMENT_FAILED_REASON}
    assert all(js[i]["verdict"] == "defer" and js[i]["superseded"] for i in MODEL_ITEMS)
    assert judge.freshness(cid)["why"] == "input"
    assert judge.SUPPLEMENT_FAILED_REASON.startswith("보완자료 반영이 실패해")


def test_a_run_failing_after_it_is_saved_still_queues_its_items(bg, samples, monkeypatch):
    with llm.use_client(FakeLLM(SURE_MET).client()):
        cid = _ingest(samples)
        assert model_queue.wait_idle(30)
        old_run = store.latest_run_id(cid)

        real = store.merge_case_meta

        def broken(case_id, **meta):  # recording the scope is the step after the run (with its overrides) is saved
            if "scope" in meta:
                raise RuntimeError("simulated failure after the run was saved")
            return real(case_id, **meta)

        monkeypatch.setattr(store, "merge_case_meta", broken)
        with pytest.raises(RuntimeError):
            pipeline.refresh_case(cid)
        new_run = store.latest_run_id(cid)
        assert new_run != old_run  # saved, with placeholders
        assert model_queue.wait_idle(30)
    assert not judge.has_pending(store.latest_judgments(cid))  # its job was queued all the same
    assert store.row("SELECT status FROM runs WHERE id=?", (new_run,))["status"] == "error"


def test_settling_without_a_model_verdict_drops_the_override_and_asks_again(queue, samples, monkeypatch):
    """C-c: a carried decision survives only the reading it was made against. Leftovers of an earlier
    session and a failed job settle as «판정을 마치지 못함», which is another reading: the decision is dropped
    (audited, codes only) and the gate asks the reviewer again."""
    with llm.use_client(FakeLLM(SURE_MET).client()):
        cid = _ingest(samples)  # background off: A-01 met
        _override_a01(cid)  # the reviewer says 보완 필요
        queue.hold()
        pipeline.refresh_case(cid)  # A-01 placeholder carries the override (machine_before: the met reading)
        assert _by_item(cid)["A-01"]["override"]["machine_before"]["verdict"] == "met"
        # leftovers of an earlier session: no model verdict, so not the reading the reviewer saw
        assert model_queue.settle_leftovers() == 3
        a01 = _by_item(cid)["A-01"]
        assert a01["verdict"] == "defer" and a01["reason"] == judge.LEFTOVER_REASON
        assert a01["override"] is None
        dropped = _dropped(cid)
        assert len(dropped) == 1 and dropped[0]["detail"]["old_machine"] == "met"
        assert "reason" in dropped[0]["detail"]["changed"] and "note" not in dropped[0]["detail"]["override"]
        # decided again on the unfinished row, then a background job that fails outside an item settles the same way
        _override_a01(cid)
        pipeline.refresh_case(cid)
        assert _by_item(cid)["A-01"]["override"]["machine_before"]["verdict"] == "defer"
        real = judge.build_context

        def broken(case_id):
            if threading.current_thread().name == WORKER:
                raise judge.CriteriaError("기준표를 읽지 못했습니다.")
            return real(case_id)

        monkeypatch.setattr(judge, "build_context", broken)
        queue.start()  # picks the held run up; the job fails
        assert model_queue.wait_idle(30)
    a01 = _by_item(cid)["A-01"]
    assert not a01["pending"] and a01["reason"] == judge.UNFINISHED_REASON
    assert a01["override"] is None and "machine_before" not in json.dumps(a01)
    assert len(_dropped(cid)) == 2


def test_supplement_stops_the_old_background_work_before_it_changes_anything(queue, samples, monkeypatch):
    """RA-8 (G-8): the old run's job was cancelled only after the supplement had bumped the input
    revision and parsed the new documents, so an old model answer could still settle its row meanwhile (until
    an earlier revision this test even expected it). Now the job is cancelled first and checks the input revision before each
    write: nothing of the old run is published during the supplement, and «before» keeps its placeholders."""
    gate, entered = threading.Event(), threading.Event()
    published: list[int] = []
    real_finish = judge.finish_pending

    def finish(case_id, jid, result, decided=True):
        if threading.current_thread().name == WORKER:
            published.append(jid)
        return real_finish(case_id, jid, result, decided)

    monkeypatch.setattr(judge, "finish_pending", finish)
    chooser = answers(SURE_MET, gate=gate, per_title={A01_TITLE: SURE_SUPPLEMENT}, entered=entered)
    real_add = pipeline.add_supplement

    def add_while_the_old_answer_arrives(*a, **k):
        gate.set()  # the old job's model answer arrives while the new documents are read
        assert model_queue.wait_idle(30)
        return real_add(*a, **k)

    monkeypatch.setattr(pipeline, "add_supplement", add_while_the_old_answer_arrives)
    with llm.use_client(FakeLLM(chooser=chooser).client()):
        queue.start(requeue=False)
        cid = _ingest(samples)
        assert entered.wait(20)  # the old job is inside its first model call
        try:
            res = compare.run_supplement(cid, [samples["supplement_0731"]], samples["supplement_0731"].name)
        finally:
            gate.set()
    assert published == []
    d = res["judgments"]
    assert "A-01" not in [e["item_id"] for e in d["resolved"]]  # it was 판정 중 before: not «resolved»
    c05 = next(e for e in d["still_open"] if e["item_id"] == "C-05")
    assert c05["before"] == "pending" and c05["before_label"] == "판정 중"


def test_old_job_publishes_nothing_once_the_input_revision_moved(queue, samples):
    """G-8: the revision check runs under the store lock with the write: the answer for the old input is not
    published, the rows are closed for a person (nothing stays 판정 중), and a carried reviewer decision survives
    for the next run; a run at the current revision still publishes."""
    with llm.use_client(FakeLLM(SURE_MET).client()):
        queue.start(requeue=False)
        cid = _ingest(samples)
        assert model_queue.wait_idle(30)
    _override_a01(cid, "supplement")  # the reviewer decided A-01 (machine 충족) as 보완 필요
    gate, entered = threading.Event(), threading.Event()
    with llm.use_client(FakeLLM(chooser=answers(SURE_MET, gate=gate, entered=entered)).client()):
        pipeline.refresh_case(cid)  # a new run: A-01 a placeholder carrying the decision
        assert entered.wait(20)
        store.bump_input_rev(cid)  # the input changes outside any case operation (no cancel)
        gate.set()
        assert model_queue.wait_idle(30)
    js = _by_item(cid)
    assert not any(js[i]["pending"] for i in MODEL_ITEMS)
    assert {js[i]["reason"] for i in MODEL_ITEMS} == {judge.OUTDATED_RUN_REASON}
    assert js["A-01"]["override"]["verdict"] == "supplement" and js["A-01"]["override"]["machine_before"]
    blockers = opinion.confirm_blockers(cid, {"items": []}, store.latest_judgments(cid))
    assert [b["code"] for b in blockers][0] == "outdated"  # «다시 판정» is what helps
    with llm.use_client(FakeLLM(SURE_MET).client()):
        pipeline.refresh_case(cid)  # nearby: a new run at the current revision is published as always
        assert model_queue.wait_idle(30)
    js = _by_item(cid)
    assert not any(js[i]["pending"] for i in MODEL_ITEMS) and js["A-01"]["verdict"] == "met"
    assert js["A-01"]["override"]["verdict"] == "supplement"  # the same reading: the decision stays
    assert not _dropped(cid)


def test_disable_returns_only_after_the_write_in_progress(queue, samples, monkeypatch):
    """The worker is parked inside its locked write when the program quits: disable returns only after
    that write, so nothing can land after disable has returned."""
    gate, entered, release = threading.Event(), threading.Event(), threading.Event()
    order: list[str] = []
    real = store.settle_judgment

    def parked(*a, **k):
        if threading.current_thread().name == WORKER and not release.is_set():
            entered.set()
            assert release.wait(20), "test release never came"
        real(*a, **k)
        order.append("write")

    monkeypatch.setattr(store, "settle_judgment", parked)
    with llm.use_client(FakeLLM(chooser=answers(SURE_MET, gate)).client()):
        queue.start(requeue=False)
        cid = _ingest(samples)
        gate.set()  # the ingest is done: let the worker reach its first write
        assert entered.wait(20)

        def quit_program():
            model_queue.disable(timeout=0)
            order.append("disabled")

        quitter = threading.Thread(target=quit_program)
        quitter.start()
        quitter.join(0.5)
        assert quitter.is_alive()  # disable waits for the write in progress
        release.set()
        quitter.join(20)
        assert not quitter.is_alive()
    assert order == ["write", "disabled"]
    assert judge.summarize(store.latest_judgments(cid))["unfinished"] == 2  # stopped after that write


def test_a_hanging_model_start_is_waited_out_only_once(bg, samples, monkeypatch):
    state = {"now": "starting", "calls": 0}
    started = {"at": 1.0}

    def model_state():
        state["calls"] += 1
        return state["now"]

    monkeypatch.setattr(model_queue, "_model_state", model_state)
    monkeypatch.setattr(model_queue, "_model_started_at", lambda: started["at"])
    monkeypatch.setattr(model_queue, "POLL_S", 0.01)
    monkeypatch.setattr(model_queue, "START_WAIT_S", 0.2)
    with llm.use_client(FakeLLM(SURE_MET).client()):
        cid = _ingest(samples)
        assert model_queue.wait_idle(30)
        assert state["calls"] > 5  # the first job waited out the limit

        def job() -> int:  # one more background run of the case: how often it looked at the server state
            before = state["calls"]
            judge.run_case(cid, background=True)
            assert model_queue.wait_idle(30)
            return state["calls"] - before

        assert job() == 1 and job() == 1  # same start still loading: no second wait
        started["at"] = 2.0  # the server was started again: wait again
        assert job() > 5
        state["now"] = "ready"
        assert job() == 2  # ready: the give-up is forgotten
        state["now"] = "starting"
        assert job() > 5
    assert not judge.has_pending(store.latest_judgments(cid))
