"""A reviewed criteria table in <home>/criteria overrides the built-in one; broken tables fail clearly."""

from __future__ import annotations

import os
import time

import pytest
import yaml

from docassist import judge
from docassist.config import get_settings


def _write(path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def test_builtin_table_without_override(home):
    assert judge.criteria_path() == get_settings().criteria_dir / get_settings().criteria_file
    assert len(judge.load_criteria()["items"]) == 14


def test_override_in_data_folder_wins_and_is_reloaded(home):
    builtin = judge.load_criteria()
    revised = {**builtin, "version": "1-reviewed", "items": builtin["items"][:3]}
    target = home / "criteria" / get_settings().criteria_file
    _write(target, revised)
    assert judge.criteria_path() == target
    assert judge.load_criteria()["version"] == "1-reviewed"
    assert len(judge.load_criteria()["items"]) == 3

    # a replaced file is picked up without restarting (cache keyed by modification time)
    revised["version"] = "2-reviewed"
    _write(target, revised)
    later = time.time() + 5
    os.utime(target, (later, later))
    assert judge.load_criteria()["version"] == "2-reviewed"


@pytest.mark.parametrize("content", ["items: [unclosed", "title: 확인항목 없음\n", "items:\n  - title: id 없음\n"])
def test_broken_override_raises_next_step_message(home, content):
    target = home / "criteria" / get_settings().criteria_file
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    with pytest.raises(judge.CriteriaError) as e:
        judge.load_criteria()
    msg = str(e.value)
    assert "criteria 폴더" in msg and "다시 판정하세요" in msg
    assert "Error" not in msg and "Traceback" not in msg


def test_broken_override_message_reaches_the_screen(home):
    from fastapi.testclient import TestClient

    from docassist.app import create_app

    target = home / "criteria" / get_settings().criteria_file
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("items: [unclosed", encoding="utf-8")
    c = TestClient(create_app(), raise_server_exceptions=False)
    c.headers["X-DA-Token"] = "test-token"
    r = c.get("/api/criteria")
    assert r.status_code == 500
    assert "criteria 폴더" in r.json()["error"]
