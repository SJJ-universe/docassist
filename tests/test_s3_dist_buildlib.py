"""S3-dist: build helpers (requirements, pruning, PE imports, licenses, split zip, 합치기.bat)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packaging"))

import buildlib  # noqa: E402

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows batch file and PE checks")


# ---- requirements / forbidden ------------------------------------------------------------------------

def test_runtime_requirements_drop_dev_only(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text("# Runtime\nfastapi==0.139.0   # MIT\nPyMuPDF==1.28.0  # AGPL\nhttpx==0.28.1\n\n"
                   "# Development / samples / tests\npytest==8.4.2\nrich==1\n", encoding="utf-8")
    assert buildlib.runtime_requirements(req) == ["fastapi==0.139.0", "httpx==0.28.1"]


def test_real_requirements_never_bring_pymupdf():
    reqs = buildlib.runtime_requirements(ROOT / "requirements.txt")
    assert reqs and not any(r.lower().startswith(("pymupdf", "pytest", "playwright")) for r in reqs)
    assert any(r.startswith("fastapi==") for r in reqs)


def test_forbidden_entries():
    names = ["docassist.app", "fitz.fitz", "pymupdf/_mupdf.pyd", "vendor/node/node.exe", "libmupdf.dll"]
    assert buildlib.forbidden_entries(names) == ["fitz.fitz", "libmupdf.dll", "pymupdf/_mupdf.pyd"]


# ---- licenses ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("expr,ok", [
    ("MIT", True), ("Apache-2.0", True), ("(MIT OR GPL-3.0-or-later)", True), ("(MIT AND Zlib)", True),
    ("Apache-2.0 AND LGPL-3.0-or-later", False), ("GPL-3.0", False), ("AGPL-3.0-only", False), ("SSPL-1.0", False),
    ("BUSL-1.1", False), ("", False), (None, False), ("Some Custom License", False), ("MPL-2.0", True),
    ("Apache-2.0 WITH LLVM-exception", True), ("BSL-1.0", True), ("(MIT OR CC0-1.0)", True),
])
def test_license_verdict(expr, ok):
    assert buildlib.license_verdict(expr)[0] is ok


def test_license_verdict_picks_the_permissive_alternative():
    assert buildlib.license_verdict("(MIT OR GPL-3.0-or-later)") == (True, "MIT")


def test_python_dist_license_sources():
    assert buildlib.python_dist_license({"license_expression": "BSD-3-Clause"}) == "BSD-3-Clause"
    assert buildlib.python_dist_license({"license": "MIT"}) == "MIT"
    assert buildlib.python_dist_license({"license": "", "classifiers": [
        "License :: OSI Approved :: Apache Software License"]}) == "Apache-2.0"
    assert buildlib.python_dist_license({"license": "Mozilla Public License 2.0 (MPL 2.0)"}) == "MPL-2.0"


def test_allowlist_needs_a_reason_and_notices_are_written(tmp_path):
    lic = tmp_path / "LICENSE"
    lic.write_text("text")
    comps = [buildlib.Component("node", "a", "1", "MIT", files=[lic]),
             buildlib.Component("node", "b", "1", "GPL-3.0"),
             buildlib.Component("node", "c", "1", "LGPL-3.0-or-later"),
             buildlib.Component("binary", "d", "1", "")]
    bad = buildlib.apply_verdicts(comps, {"node:c": {"reason": "dynamic library, unmodified"}, "node:b": {}})
    assert [c.name for c in bad] == ["b", "d"]
    assert comps[2].ok and comps[2].allowlisted == "dynamic library, unmodified"
    buildlib.write_notices(comps, tmp_path / "N.txt", tmp_path / "licenses", "header")
    text = (tmp_path / "N.txt").read_text(encoding="utf-8")
    assert "a 1 -- MIT" in text and "allowlisted: dynamic library" in text
    assert (tmp_path / "licenses" / "node" / "a" / "LICENSE").read_text() == "text"


# ---- node_modules pruning ---------------------------------------------------------------------------------

def _pkg(root: Path, name: str, deps: dict | None = None, opt: dict | None = None, files: dict | None = None,
         license: str = "MIT") -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "package.json").write_text(json.dumps({"name": name.split("node_modules/")[-1], "version": "1.0.0",
                                                "license": license, "dependencies": deps or {},
                                                "optionalDependencies": opt or {}}), encoding="utf-8")
    for rel, text in (files or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return d


def test_dependency_closure_and_prune(tmp_path):
    nm = tmp_path / "node_modules"
    _pkg(nm, "kordoc", deps={"lib": "1", "mcp": "1"}, opt={"onnxruntime-node": "1"},
         files={"dist/cli.js": "x", "dist/cli.js.map": "m", "dist/index.cjs": "c", "dist/index.d.ts": "t",
                "README.md": "r", "LICENSE": "l", "NOTICE": "n", "templates/a.hwpx": "h"})
    _pkg(nm, "lib", deps={"nested": "2"}, files={"index.js": "x", "test/a.js": "t", "history.js": "keep me"})
    _pkg(nm, "lib/node_modules/nested", files={"index.js": "x"})
    _pkg(nm, "nested", files={"index.js": "top-level copy nobody uses"})
    _pkg(nm, "mcp", deps={"express": "1"})
    _pkg(nm, "express")
    _pkg(nm, "onnxruntime-node", files={"bin/napi-v6/win32/x64/onnxruntime.dll": "w", "bin/napi-v6/win32/x64/DirectML.dll": "d",
                                       "bin/napi-v6/linux/x64/libonnxruntime.so": "l",
                                       "bin/napi-v6/win32/arm64/onnxruntime.dll": "a", "dist/index.js": "x"})
    _pkg(nm, "puppeteer-core")
    keep = buildlib.dependency_closure(nm, ["kordoc", "puppeteer-core"], exclude={"mcp"})
    names = sorted(str(p.relative_to(nm.resolve())).replace("\\", "/") for p in keep)
    assert names == ["kordoc", "lib", "lib/node_modules/nested", "onnxruntime-node", "puppeteer-core"]

    out = tmp_path / "out"
    st = buildlib.prune_node_modules(nm, out, exclude={"mcp"})
    assert sorted(st.dropped_packages) == ["express", "mcp", "nested"]
    have = sorted(str(p.relative_to(out)).replace("\\", "/") for p in out.rglob("*") if p.is_file())
    assert "kordoc/dist/cli.js" in have and "kordoc/LICENSE" in have and "kordoc/NOTICE" in have
    assert "kordoc/templates/a.hwpx" in have and "lib/history.js" in have
    for gone in ("kordoc/dist/cli.js.map", "kordoc/dist/index.cjs", "kordoc/dist/index.d.ts", "kordoc/README.md",
                 "lib/test/a.js", "onnxruntime-node/bin/napi-v6/linux/x64/libonnxruntime.so",
                 "onnxruntime-node/bin/napi-v6/win32/arm64/onnxruntime.dll",
                 "onnxruntime-node/bin/napi-v6/win32/x64/DirectML.dll"):
        assert gone not in have
    assert "onnxruntime-node/bin/napi-v6/win32/x64/onnxruntime.dll" in have
    assert "lib/node_modules/nested/index.js" in have


def test_scan_node_reads_license_fields(tmp_path):
    nm = tmp_path / "node_modules"
    _pkg(nm, "a", files={"LICENSE.md": "x"})
    d = nm / "@scope" / "b"
    d.mkdir(parents=True)
    (d / "package.json").write_text(json.dumps({"name": "@scope/b", "version": "2", "licenses": [{"type": "BSD-2-Clause"}]}))
    comps = {c.name: c for c in buildlib.scan_node(nm)}
    assert comps["a"].license == "MIT" and comps["a"].files[0].name == "LICENSE.md"
    assert comps["@scope/b"].license == "BSD-2-Clause"


@windows_only
def test_pe_imports_of_python():
    names = [n.lower() for n in buildlib.pe_imports(Path(sys.executable))]
    assert any(n.startswith("python3") and n.endswith(".dll") for n in names), names


def test_prune_llama_keeps_server_backends_and_imports(tmp_path, monkeypatch):
    src = tmp_path / "llama"
    src.mkdir()
    for n in ("llama-server.exe", "llama-server-impl.dll", "llama.dll", "ggml.dll", "ggml-cpu-haswell.dll",
              "ggml-vulkan.dll", "ggml-rpc.dll", "llama-cli.exe", "llama-cli-impl.dll", "LICENSE-LLVM-OpenMP", "libomp.dll"):
        (src / n).write_bytes(b"x")
    graph = {"llama-server.exe": ["llama-server-impl.dll", "KERNEL32.dll"], "llama-server-impl.dll": ["llama.dll"],
             "llama.dll": ["ggml.dll"], "ggml-cpu-haswell.dll": ["libomp.dll"]}
    monkeypatch.setattr(buildlib, "pe_imports", lambda p: graph.get(Path(p).name, []))
    info = buildlib.prune_llama(src, tmp_path / "out")
    assert info["files"] == sorted(["LICENSE-LLVM-OpenMP", "ggml-cpu-haswell.dll", "ggml-vulkan.dll", "ggml.dll",
                                    "libomp.dll", "llama-server-impl.dll", "llama-server.exe", "llama.dll"])
    assert "ggml-rpc.dll" in info["dropped"] and "llama-cli.exe" in info["dropped"]


# ---- split zip ----------------------------------------------------------------------------------------------

def _tree(root: Path) -> dict[str, bytes]:
    (root / "models").mkdir(parents=True)
    files = {"DocAssist.exe": os.urandom(5000), "models/모델 시험.gguf": os.urandom(12345), "읽어보기.txt": "안내".encode()}
    for rel, data in files.items():
        (root / rel).write_bytes(data)
    return files


def test_split_zip_roundtrip(tmp_path):
    src = tmp_path / "DocAssist_9.9.9"
    files = _tree(src)
    parts, sha = buildlib.write_split_zip(src, tmp_path / "t", "x.zip", 4096, src.name)
    assert [p.name for p in parts] == [f"x.zip.{i:03d}" for i in range(1, len(parts) + 1)] and len(parts) >= 4
    assert all(p.stat().st_size == 4096 for p in parts[:-1])
    joined = tmp_path / "joined.zip"
    joined.write_bytes(b"".join(p.read_bytes() for p in parts))
    assert buildlib.sha256_file(joined) == sha
    with zipfile.ZipFile(joined) as z:
        assert z.testzip() is None
        assert all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist())
        for rel, data in files.items():
            assert z.read(f"{src.name}/{rel}") == data


def test_split_writer_seek_back_across_parts(tmp_path):
    w = buildlib.SplitWriter(tmp_path / "a.bin", 10)
    w.write(b"0123456789abcdefghij0123")
    w.seek(8)
    w.write(b"XYZ")  # crosses the 1st/2nd part boundary
    w.seek(0, 2)
    w.write(b"!")
    w.close()
    assert b"".join(p.read_bytes() for p in w.parts()) == b"01234567XYZbcdefghij0123!"


@windows_only
def test_self_test_bat_runs_the_exe_next_to_it(tmp_path):
    """자가점검.bat must start the DocAssist.exe in its own folder even when cmd does not search the
    current directory (NoDefaultCurrentDirectoryInExePath) and the path has Korean, spaces and ."""
    import shutil

    folder = tmp_path / "배포 본 (시험)" / "DocAssist_9.9.9"
    folder.mkdir(parents=True)
    # stand-in exe: cmd.exe ignores the self-test arguments and exits 0 on empty input
    shutil.copy2(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cmd.exe", folder / "DocAssist.exe")
    bat = folder / "자가점검.bat"
    bat.write_bytes(buildlib.self_test_bat().encode("utf-8"))
    env = {**os.environ, "DOCASSIST_NOPAUSE": "1", "NoDefaultCurrentDirectoryInExePath": "1"}
    r = subprocess.run(["cmd.exe", "/d", "/c", str(bat)], capture_output=True, env=env, cwd=str(tmp_path),
                       stdin=subprocess.DEVNULL, timeout=60)
    out = r.stdout.decode("utf-8", "replace")
    assert r.returncode == 0, out
    assert "결과: 통과" in out and "is not recognized" not in out

    (folder / "DocAssist.exe").unlink()
    r = subprocess.run(["cmd.exe", "/d", "/c", str(bat)], capture_output=True, env=env, cwd=str(tmp_path),
                       stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 1 and "같은 폴더에 있어야" in r.stdout.decode("utf-8", "replace")


@windows_only
def test_join_bat_in_korean_folder_with_spaces(tmp_path):
    """Run the generated 합치기.bat like a double click in a Korean path with spaces, compare hashes,
    then make sure a damaged part is refused with the Korean message."""
    src = tmp_path / "src" / "DocAssist_9.9.9"
    files = _tree(src)
    work = tmp_path / "전송 시험" / "받은 파일 모음"
    parts, sha = buildlib.write_split_zip(src, work, "DocAssist_9.9.9.zip", 4096, src.name)
    bat = work / "합치기.bat"
    bat.write_bytes(buildlib.join_bat("DocAssist_9.9.9.zip", src.name, [p.name for p in parts], sha, 0.1).encode("utf-8"))
    env = {**os.environ, "DOCASSIST_NOPAUSE": "1"}
    r = subprocess.run(["cmd.exe", "/d", "/c", str(bat)], capture_output=True, env=env, cwd=str(tmp_path))
    out = r.stdout.decode("utf-8", "replace")
    assert r.returncode == 0, out
    assert "다 됐습니다." in out and "DocAssist.exe 를 두 번 누르면" in out
    for rel, data in files.items():
        assert (work / src.name / rel).read_bytes() == data
    assert not (work / "DocAssist_9.9.9.zip").exists()  # joined zip removed after extraction
    # running again with the folder present: stop and explain
    r = subprocess.run(["cmd.exe", "/d", "/c", str(bat)], capture_output=True, env=env, cwd=str(tmp_path))
    assert r.returncode == 1 and "이미" in r.stdout.decode("utf-8", "replace")
    # damaged part: refuse, nothing extracted
    import shutil

    shutil.rmtree(work / src.name)
    with open(parts[1], "r+b") as f:
        f.seek(10)
        b = f.read(1)
        f.seek(10)
        f.write(bytes([b[0] ^ 0xFF]))
    r = subprocess.run(["cmd.exe", "/d", "/c", str(bat)], capture_output=True, env=env, cwd=str(tmp_path))
    out = r.stdout.decode("utf-8", "replace")
    assert r.returncode == 1 and "손상" in out
    assert not (work / src.name).exists() and not (work / "DocAssist_9.9.9.zip").exists()
    # a missing part is named
    parts[2].unlink()
    r = subprocess.run(["cmd.exe", "/d", "/c", str(bat)], capture_output=True, env=env, cwd=str(tmp_path))
    assert r.returncode == 1 and parts[2].name in r.stdout.decode("utf-8", "replace")
