"""S1: inbox folder watch. A dropped bundle is ingested exactly once; originals stay untouched."""

from __future__ import annotations

import hashlib
import os
import shutil
import time

from docassist import store, watcher
from docassist.config import get_settings


def _sha(p) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _age(p, seconds: float = 30) -> None:
    t = time.time() - seconds
    os.utime(p, (t, t))


def test_dropped_zip_is_ingested_once_and_original_kept(home, samples):
    inbox = get_settings().inbox_dir
    inbox.mkdir(parents=True, exist_ok=True)
    dropped = inbox / samples["case_0731"].name
    shutil.copyfile(samples["case_0731"], dropped)
    _age(dropped)
    before = (_sha(dropped), dropped.stat().st_mtime, dropped.stat().st_size)

    r = watcher.scan_inbox(debounce=1)
    assert len(r["ingested"]) == 1 and r["errors"] == []
    cases = store.list_cases()
    assert [c["case_no"] for c in cases] == ["2026-0731"]
    assert (_sha(dropped), dropped.stat().st_mtime, dropped.stat().st_size) == before, "original must not change"

    # second pass, a renamed copy and a restart (fresh watcher state) all leave it alone
    assert watcher.scan_inbox(debounce=1)["skipped"] == 1
    renamed = inbox / "다시받음.zip"
    shutil.copyfile(dropped, renamed)
    _age(renamed)
    assert watcher.scan_inbox(debounce=1)["skipped"] == 2
    assert len(store.list_cases()) == 1
    led = watcher.ledger()
    assert len(led) == 1 and led[0]["status"] == "done" and led[0]["case_ids"] == [cases[0]["id"]]
    assert dropped.exists() and renamed.exists()
    assert any(a["action"] == "inbox.ingested" for a in store.list_audit(cases[0]["id"]))


def test_partial_downloads_and_fresh_files_wait(home, samples):
    inbox = get_settings().inbox_dir
    inbox.mkdir(parents=True, exist_ok=True)
    part = inbox / "제출서류.zip.crdownload"
    part.write_bytes(b"partial")
    fresh = inbox / samples["case_0802"].name
    shutil.copyfile(samples["case_0802"], fresh)   # just written: not stable yet
    r = watcher.scan_inbox(debounce=60)
    assert r["ingested"] == [] and r["waiting"] == 1
    assert store.list_cases() == []


def test_broken_zip_is_reported_with_next_step(home):
    inbox = get_settings().inbox_dir
    inbox.mkdir(parents=True, exist_ok=True)
    bad = inbox / "깨진자료.zip"
    bad.write_bytes(b"this is not a zip")
    _age(bad, 300)
    r = watcher.scan_inbox(debounce=1)
    assert store.list_cases() == []
    assert len(r["errors"]) == 1 and "다시 받아" in r["errors"][0]["message"]
    assert "Error" not in r["errors"][0]["message"]
    led = watcher.ledger()
    assert led[0]["status"] == "error" and led[0]["message"] == r["errors"][0]["message"]
    # the ledger keeps a broken file from being retried in a loop
    assert watcher.scan_inbox(debounce=1)["skipped"] == 1


def test_background_watcher_picks_up_a_drop(home, samples):
    inbox = get_settings().inbox_dir
    w = watcher.InboxWatcher()
    w.start(inbox, debounce=0.5)
    try:
        assert w.running
        shutil.copyfile(samples["case_0802"], inbox / samples["case_0802"].name)
        deadline = time.time() + 90
        while time.time() < deadline and not store.list_cases():
            time.sleep(0.5)
        while time.time() < deadline and not (store.list_cases() and store.list_cases()[0]["status"] == "ready"):
            time.sleep(0.5)
        cases = store.list_cases()
        assert [c["case_no"] for c in cases] == ["2026-0802"]
        time.sleep(1.5)   # later events (our own reads) must not ingest it again
        assert len(store.list_cases()) == 1
    finally:
        w.stop()
    assert not w.running
