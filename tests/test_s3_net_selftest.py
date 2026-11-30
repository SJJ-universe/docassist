"""S3-net: self-test (자가점검) end to end on the fictional samples, without a model server."""

from __future__ import annotations

import json

import pytest

from docassist import config, netguard, selftest

from .test_s2b_matching import MOCK_SCAN


def test_selftest_passes_and_writes_korean_report(tmp_path, samples, monkeypatch):
    monkeypatch.setenv("DOCASSIST_INBOX", str(tmp_path / "someone_elses_inbox"))
    before = config._settings  # noqa: SLF001
    out = tmp_path / "report"
    code = selftest.main(["--no-model", "--out", str(out)])
    assert config._settings is before  # noqa: SLF001 - settings restored
    assert not (tmp_path / "someone_elses_inbox").exists()  # the watched inbox override was not used
    mds, jss = list(out.glob("자가점검_결과_*.md")), list(out.glob("자가점검_결과_*.json"))
    assert len(mds) == 1 and len(jss) == 1
    report = json.loads(jss[0].read_text(encoding="utf-8"))
    failed = [s for s in report["steps"] if not s["ok"]]
    assert code == 0 and report["ok"], failed or report["expected"]
    ids = [s["id"] for s in report["steps"]]
    for sid in ("environment", "ingest_0731", "ingest_0802", "judge", "search", "opinion", "supplement",
                "autofill", "pairing", "netguard", "probes", "records"):
        assert sid in ids
    assert report["model"]["used"] is False
    assert [e["actual"] for e in report["expected"]] == [selftest.EXPECTED_NO_MODEL[k] for k in ("0731", "0802", "0731_after")]
    names = {a["name"] for a in report["attempts"]}
    assert {"py_connect", "py_dns", "py_httpx", "node_fetch", "node_connect"} <= names
    assert all(a["result"] == "blocked" and a["recorded"] for a in report["attempts"])
    md = mds[0].read_text(encoding="utf-8")
    assert md.startswith("# 자가점검 결과")
    assert "결론: 통과" in md and "1.1.1.1:443" in md and "example.com" in md
    assert "Traceback" not in md


def test_form_scan_reads_mock_form_like_the_side_panel():
    html = (config.APP_ROOT / "docassist" / "web" / "mock" / "apply.html").read_text(encoding="utf-8")
    scan = selftest._FormScan()  # noqa: SLF001
    scan.feed(html)
    page = scan.page("http://127.0.0.1/mock/apply")
    assert page["signature"] == MOCK_SCAN["signature"] and page["title"] == MOCK_SCAN["title"]
    got = {f["selector"]: f for f in page["fields"]}
    for want in MOCK_SCAN["fields"]:
        f = got[want["selector"]]
        assert want["label"] in f["label"], want["selector"]  # the consent box carries a longer sentence
        assert f["type"] == want["type"], want["selector"]
        if want.get("options"):
            assert [o["text"] for o in f["options"]] == [o["text"] for o in want["options"]]


def test_probe_step_fails_when_an_attempt_is_not_blocked(monkeypatch):
    monkeypatch.setattr(netguard, "probe_all", lambda: [
        {"name": "py_connect", "title": "Python 소켓 연결", "result": "blocked", "ok": True},
        {"name": "node_fetch", "title": "문서 엔진(node) fetch", "result": "not_blocked", "ok": False},
    ])
    with pytest.raises(selftest.StepFailed, match="문서 엔진"):
        selftest._probe_step({})  # noqa: SLF001


def test_markdown_lists_failures_without_tracebacks():
    r = {"ok": False, "steps": [{"id": "x", "title": "자료 넣기", "ok": False, "seconds": 1,
                                 "summary": "예상하지 못한 문제로 이 단계를 끝내지 못했습니다.", "trace": "Traceback ..."}],
         "expected": [], "attempts": [], "blocked": [], "children": [], "conclusion": "결론: 확인 필요 · 자료 넣기"}
    md = selftest.render_markdown(r)
    assert "확인 필요" in md and "Traceback" not in md
