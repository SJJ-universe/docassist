"""S3-dist: program API (quit, practice cases, info), the two «자세히» buttons, kordoc model cache."""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

from docassist import __version__, kordoc_bridge, routes_app, store

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "docassist" / "web"


@pytest.fixture()
def no_quit_handler():
    routes_app.set_quit_handler(None)
    yield
    routes_app.set_quit_handler(None)


def test_quit_without_launcher_says_what_to_do(client, no_quit_handler):
    r = client.post("/api/app/quit")
    assert r.status_code == 409
    msg = r.json()["detail"]
    assert "프로그램 창을 닫아" in msg and "409" not in msg


def test_quit_answers_then_stops(client, no_quit_handler):
    called = []
    routes_app.set_quit_handler(lambda: called.append(time.monotonic()))
    t0 = time.monotonic()
    r = client.post("/api/app/quit")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "message": "프로그램을 껐습니다. 다시 쓰려면 DocAssist.exe를 실행하세요."}
    end = time.monotonic() + 3
    while not called and time.monotonic() < end:
        time.sleep(0.05)
    assert called and called[0] - t0 >= 0.25  # after the response, not before
    assert any(a["action"] == "app.quit" for a in store.list_audit(None, 20))


def test_quit_needs_the_token(client, no_quit_handler):
    routes_app.set_quit_handler(lambda: None)
    r = client.post("/api/app/quit", headers={"X-DA-Token": "wrong"})
    assert r.status_code == 401


def test_info(client):
    body = client.get("/api/app/info").json()
    assert body["version"] == __version__ == "0.5.0"
    assert body["home"] and body["log"].endswith("app.log") and isinstance(body["samples"], bool)


def test_load_samples_missing_bundles(client, tmp_path, monkeypatch):
    monkeypatch.setattr(routes_app, "samples_dir", lambda: tmp_path / "none")
    r = client.post("/api/app/load-samples")
    assert r.status_code == 404
    assert "배포본을 다시 받아" in r.json()["detail"]


@pytest.mark.kordoc
def test_load_samples_is_idempotent(client, samples, monkeypatch):
    monkeypatch.setattr(routes_app, "samples_dir", lambda: samples["case_0731"].parent)
    first = client.post("/api/app/load-samples")
    assert first.status_code == 200, first.text
    body = first.json()
    assert len(body["case_ids"]) == 2 and body["skipped"] == []
    assert "2건을 불러왔습니다" in body["message"]
    cases = {c["case_no"]: c for c in client.get("/api/cases").json()}
    assert {"2026-0731", "2026-0802"} <= set(cases)
    assert cases["2026-0802"]["summary"]["total"] == 14
    again = client.post("/api/app/load-samples").json()
    assert again["case_ids"] == [] and sorted(again["skipped"]) == sorted(body["case_ids"])
    assert "이미 목록에 있습니다" in again["message"]
    assert len(client.get("/api/cases").json()) == 2


def test_home_has_the_two_buttons():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert '<script src="/static/js/app.js"></script>' in html
    js = (WEB / "js" / "app.js").read_text(encoding="utf-8")
    for text in ("가상 사례 불러오기", "프로그램 끄기", "/api/app/load-samples", "/api/app/quit",
                 "advanced-body"):
        assert text in js
    assert "프로그램을 껐습니다" in js
    assert not re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", js)  # no decorative emoji


def test_kordoc_env_uses_bundled_models(tmp_path, monkeypatch):
    monkeypatch.setenv("KORDOC_MODEL_CACHE", r"C:\somewhere\user-cache")
    monkeypatch.setattr(kordoc_bridge, "APP_ROOT", tmp_path)
    env = kordoc_bridge._env()
    assert env["KORDOC_MODEL_CACHE"] == r"C:\somewhere\user-cache"  # no bundle: leave it alone
    assert env["KORDOC_OFFLINE"] == "1"
    bundled = tmp_path / "vendor" / "kordoc_models"
    (bundled / "ppocr").mkdir(parents=True)
    env = kordoc_bridge._env()
    assert env["KORDOC_MODEL_CACHE"] == str(bundled)
    monkeypatch.delenv("KORDOC_MODEL_CACHE")
    (bundled / "ppocr").rmdir()
    bundled.rmdir()
    assert "KORDOC_MODEL_CACHE" not in kordoc_bridge._env()
