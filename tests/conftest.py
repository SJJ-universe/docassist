"""Shared fixtures: an isolated data home per test session and the fictional sample bundles."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

# Tests must not depend on a real local model: never auto-start llama-server (servers started
# by e2e tests inherit this) and point the judge client at a closed loopback port. Set before
# docassist is imported because Settings reads the environment at import time.
os.environ["DOCASSIST_MODEL_AUTOSTART"] = "0"
os.environ["DOCASSIST_LLM_URL"] = "http://127.0.0.1:9/v1"

from docassist import config  # noqa: E402

SAMPLES_CACHE = Path(__file__).resolve().parent.parent / "samples" / "out"


@pytest.fixture(scope="session")
def samples() -> dict[str, Path]:
    """Fictional bundles (built once, reused across runs; delete samples/out to rebuild)."""
    from samples import make_samples

    expected = {
        "case_0731": SAMPLES_CACHE / "제출서류_2026-0731.zip",
        "case_0802": SAMPLES_CACHE / "제출서류_2026-0802.zip",
        "supplement_0731": SAMPLES_CACHE / "추가제출_2026-0731.zip",
        "both": SAMPLES_CACHE / "제출서류_묶음.zip",
    }
    if not all(p.exists() for p in expected.values()):
        return make_samples.build()
    return expected


@pytest.fixture(scope="session")
def edge_bundle(tmp_path_factory) -> Path:
    """Fictional edge-case submissions (scan, phone photo, merged PDF, legacy .hwp, event types):
    samples/make_fixtures.py, built once per session into a temporary folder."""
    from samples import make_fixtures

    return make_fixtures.build(tmp_path_factory.mktemp("fixtures"))


@pytest.fixture(scope="session")
def _edge_ingested(edge_bundle, tmp_path_factory):
    """The edge-case bundle ingested once (no model) into its own data folder: (settings, {case_no: case id})."""
    from docassist import judge, llm, pipeline, store

    from .test_s2a_llm import offline_client

    previous = config._settings  # noqa: SLF001
    s = config.Settings(home=tmp_path_factory.mktemp("edgehome"), token="test-token")
    config.set_settings(s)
    judge.load_criteria.cache_clear()
    try:
        store.init_db()
        with llm.use_client(offline_client()):
            ids = pipeline.ingest([edge_bundle], edge_bundle.name)
        cases = {store.get_case(c)["case_no"]: c for c in ids}
    finally:
        config.set_settings(previous)
        judge.load_criteria.cache_clear()
    return s, cases


@pytest.fixture()
def edge_cases(_edge_ingested):
    """{case_no: case id} of the ingested edge-case bundle, with its data folder active for this test."""
    from docassist import judge

    s, cases = _edge_ingested
    previous = config._settings  # noqa: SLF001
    config.set_settings(s)
    judge.load_criteria.cache_clear()
    yield cases
    config.set_settings(previous)
    judge.load_criteria.cache_clear()


@pytest.fixture()
def home(tmp_path, monkeypatch) -> Path:
    """Fresh data folder + settings for one test."""
    h = tmp_path / "home"
    s = config.Settings(home=h, token="test-token")
    config.set_settings(s)
    from docassist import judge, store

    judge.load_criteria.cache_clear()
    store.init_db()
    yield h
    config.set_settings(None)  # type: ignore[arg-type]


@pytest.fixture()
def client(home):
    from fastapi.testclient import TestClient

    from docassist.app import create_app

    c = TestClient(create_app())
    c.headers["X-DA-Token"] = "test-token"
    return c
