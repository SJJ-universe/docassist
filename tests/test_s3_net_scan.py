"""S3-net: distribution string scan (tools/scan_strings.py) on a synthetic distribution folder, including a
zip-based HWPX and a PyInstaller CArchive with an embedded PYZ module archive."""

from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("scan_strings", ROOT / "tools" / "scan_strings.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["scan_strings"] = mod
    spec.loader.exec_module(mod)
    return mod


scan_strings = _load()


@pytest.fixture()
def dist(tmp_path) -> Path:
    d = tmp_path / "dist"
    (d / "lib").mkdir(parents=True)
    (d / "lib" / "engine.js").write_text(
        "const MODEL = 'https://huggingface.co/x/y/resolve/main/m.onnx';\n"
        "const NS = 'http://www.w3.org/2000/svg';\n"
        "fetch('http://127.0.0.1:8765/api/health');\n"
        "post('https://upload.unknown-vendor.com/api/v1/collect');\n"
        "// see https://github.com/owner/repo/issues/12\n"
        "const host = 'telemetry.unknown-vendor.com';\n"
        "this.options.to = 1; a.cover.org = 2; gongmun.cover.org = 3;\n",
        encoding="utf-8")
    (d / "lib" / "README.md").write_text("Docs: https://docs.unknown-vendor.com/guide\n", encoding="utf-8")
    blob = b"\x00\x01MZ" + "https://utf16.unknown-vendor.com/beacon".encode("utf-16-le") + b"\x00\x00" + \
        "www.a".encode("utf-16-le") + b"\x00" * 8 + b"version 10.0.19041.1 and 1.1.1.1 here"
    (d / "native.dll").write_bytes(blob)
    with zipfile.ZipFile(d / "template.hwpx", "w") as z:
        z.writestr("Contents/section0.xml",
                   '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section">본문</hs:sec>')
    return d


def _host(result, host):
    s = scan_strings.summarize(result)
    return next((h for h in s["hosts"] if h["host"] == host), None)


def test_classes_on_a_folder(dist):
    r = scan_strings.scan(dist)
    assert _host(r, "huggingface.co")["cls"] == "network"
    assert "KORDOC_OFFLINE" in _host(r, "huggingface.co")["note"]
    assert _host(r, "www.w3.org")["cls"] == "namespace"
    assert _host(r, "www.hancom.co.kr")["cls"] == "namespace"  # found inside the zip-based HWPX
    assert _host(r, "127.0.0.1")["cls"] == "loopback"
    assert _host(r, "github.com")["cls"] == "docs"
    assert _host(r, "upload.unknown-vendor.com")["cls"] == "unknown"
    assert _host(r, "telemetry.unknown-vendor.com")["cls"] == "unknown"  # quoted bare host in code
    assert _host(r, "docs.unknown-vendor.com")["cls"] == "docs"  # only in a README
    assert _host(r, "utf16.unknown-vendor.com")["cls"] == "unknown"  # UTF-16LE string in a binary
    assert _host(r, "1.1.1.1")["cls"] == "network"  # the self-test's blocked target
    for junk in ("this.options.to", "a.cover.org", "gongmun.cover.org", "www.a", "10.0.19041.1"):
        assert _host(r, junk) is None, junk


def test_pyinstaller_onefile_archive_is_opened(tmp_path):
    from PyInstaller.archive.writers import CArchiveWriter, ZlibArchiveWriter

    src = tmp_path / "mod.py"
    src.write_text("URL = 'https://pyz-only.unknown-vendor.com/v1/upload'\n", encoding="utf-8")
    pyz = tmp_path / "PYZ.pyz"
    ZlibArchiveWriter(str(pyz), [("hidden_mod", str(src), "PYMODULE")],
                      code_dict={"hidden_mod": compile(src.read_text(encoding="utf-8"), "mod.py", "exec")})
    data = tmp_path / "data.txt"
    data.write_text("see https://api.openai.com/v1 and http://localhost:8765/\n", encoding="utf-8")
    exe = tmp_path / "DocAssist.exe"
    CArchiveWriter(str(exe), [("PYZ.pyz", str(pyz), False, "z"), ("docassist/data.txt", str(data), True, "x")],
                   pylib_name="python313.dll")
    r = scan_strings.scan(exe)
    pyz_host = _host(r, "pyz-only.unknown-vendor.com")
    assert pyz_host and pyz_host["cls"] == "unknown"
    assert any("!PYZ.pyz!hidden_mod" in f for f in pyz_host["files"])
    assert _host(r, "api.openai.com")["cls"] == "network"
    assert _host(r, "localhost")["cls"] == "loopback"


def test_report_is_korean_and_lists_every_non_namespace_host(dist, tmp_path):
    out = tmp_path / "out"
    assert scan_strings.main([str(dist), "--out", str(out), "--label", "test"]) == 0
    md = next(out.glob("배포본_문자열점검_test_*.md")).read_text(encoding="utf-8")
    js = json.loads(next(out.glob("배포본_문자열점검_test_*.json")).read_text(encoding="utf-8"))
    assert md.startswith("# 배포본 문자열 점검")
    for host in ("huggingface.co", "upload.unknown-vendor.com", "github.com", "docs.unknown-vendor.com"):
        assert f"`{host}`" in md
    assert "`www.w3.org`" not in md.split("## 분류별 개수")[1]  # namespaces are counted, not listed
    assert "--no-webui" in md and "--hf-repo" in md
    assert js["host_counts"]["network"] >= 2 and js["llama_server_args"][0] == "-m"
