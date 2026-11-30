"""Build the double-click distribution: dist/DocAssist_<version>/DocAssist.exe (+ transfer set).

    python tools/build_dist.py --vendor-root C:\\path\\to\\poc\\vendor --gguf C:\\path\\to\\model.gguf

Options
  --out dist            output folder
  --llama cpu|vulkan|cuda  llama.cpp build to bundle (default cpu: an office PC without a graphics card;
                         vulkan/cuda for a GPU PC, with the CPU fallback)
  --vendor-root DIR     folder with kordoc/node_modules and llama/<build> (default <repo>/vendor)
  --node PATH           node.exe to bundle (default: node on PATH)
  --gguf PATH           judgment model (default: first *.gguf in <repo>/models or <vendor-root>/../models)
  --no-model            leave the model out (model items are then 판단 유보)
  --split-mb 500        transfer set part size; 0 = no transfer set
  --stage-only          stage + verify + license scan, no PyInstaller
  --python PATH         base interpreter for the build venv (default: this one, a python.org build preferred)
  --kordoc-models DIR   kordoc model cache to export PP-OCR from (default KORDOC_MODEL_CACHE or ~/.cache/kordoc/models)
  --test-transfer       also run 합치기.bat on the real transfer set (needs about 2x its size free)
  --keep-stage          keep build/stage after the build

Steps: build venv (runtime requirements + PyInstaller only) -> stage node, pruned kordoc node_modules,
PP-OCR models, pruned llama.cpp, VC++ runtime, fictional sample bundles -> verify the staged engines
(kordoc scenarios, llama-server on the CPU, and on the GPU for a GPU build) -> license scan -> PyInstaller onefile -> bundle check
(no PyMuPDF/MuPDF) -> dist folder (model hardlinked) -> SHA256SUMS -> transfer set + 합치기.bat test.
Nothing here contacts the network except pip installing the pinned packages into the build venv.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import string
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "packaging"
sys.path.insert(0, str(PKG))

import buildlib  # noqa: E402
import kordoc_verify  # noqa: E402

PYINSTALLER = "pyinstaller==6.21.0"
BUILD_ONLY_DISTS = {"pip", "setuptools", "wheel", "pyinstaller", "pyinstaller-hooks-contrib", "altgraph", "pefile",
                    "pywin32-ctypes", "packaging"}
EXCLUDES = ["tkinter", "_tkinter", "fitz", "pymupdf", "PyMuPDF", "playwright", "pytest", "_pytest", "PIL", "numpy",
            "IPython", "matplotlib", "samples", "tests"]
VC_RUNTIME = ["msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "msvcp140_atomic_wait.dll", "vcruntime140.dll",
              "vcruntime140_1.dll"]
RUNTIME_TMPDIR = r"%LOCALAPPDATA%\DocAssist\runtime"
SAMPLE_BUNDLES = ["제출서류_2026-0731.zip", "제출서류_2026-0802.zip", "추가제출_2026-0731.zip"]
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


def say(msg: str) -> None:
    print(msg, flush=True)


def fail(msg: str) -> None:
    say(f"[중단] {msg}")
    sys.exit(1)


def version() -> str:
    ns: dict = {}
    exec((ROOT / "docassist" / "__init__.py").read_text(encoding="utf-8"), ns)
    return ns["__version__"]


def dir_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def free_port(preferred: int) -> int:
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---- build venv ---------------------------------------------------------------------------------------

def pick_python(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    here = Path(sys.base_prefix)
    if not (here / "conda-meta").exists():
        return Path(sys.executable)
    # conda Python pulls extra DLLs into a PyInstaller bundle; prefer a python.org 3.13 when available
    cands = [Path.home() / ".pyenv" / "pyenv-win" / "versions",
             Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python"]
    for base in cands:
        if base.is_dir():
            for d in sorted(base.iterdir(), reverse=True):
                exe = d / "python.exe"
                if exe.is_file() and ("3.13" in d.name or d.name.lower().startswith("python313")):
                    return exe
    return Path(sys.executable)


def ensure_venv(base_python: Path, venv: Path) -> Path:
    reqs = buildlib.runtime_requirements(ROOT / "requirements.txt") + [PYINSTALLER]
    stamp = venv / ".docassist_requirements.txt"
    py = venv / "Scripts" / "python.exe"
    want = "\n".join(reqs) + f"\nbase={base_python}\n"
    if not (py.exists() and stamp.exists() and stamp.read_text(encoding="utf-8") == want):
        if venv.exists():
            shutil.rmtree(venv)
        say(f"빌드용 가상 환경을 만듭니다: {venv} (기반 {base_python})")
        subprocess.run([str(base_python), "-m", "venv", str(venv)], check=True)
        subprocess.run([str(py), "-m", "pip", "install", "--disable-pip-version-check", "-q", *reqs], check=True)
        stamp.write_text(want, encoding="utf-8")
    listing = subprocess.run([str(py), "-m", "pip", "list", "--format", "json"], capture_output=True, text=True,
                             check=True).stdout
    names = {d["name"].lower() for d in json.loads(listing)}
    bad = sorted(names & buildlib.DENY_PYTHON - {"pyinstaller"})
    if bad:
        fail(f"빌드 환경에 들어가면 안 되는 패키지가 있습니다: {bad}. build/venv 를 지우고 다시 실행하세요.")
    return py


PY_META_SCRIPT = r"""
import json, sys
from importlib import metadata
out = []
for d in metadata.distributions():
    m = d.metadata
    files = []
    for f in (d.files or []):
        s = str(f).replace("\\", "/")
        base = s.rsplit("/", 1)[-1].upper()
        if ".dist-info/" in s and (base.startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS")) or "/licenses/" in s):
            files.append(str(d.locate_file(f)))
    out.append({"name": m["Name"], "version": m["Version"], "license_expression": m.get("License-Expression"),
                "license": (m.get("License") or "")[:2000], "classifiers": m.get_all("Classifier") or [],
                "files": files})
print(json.dumps(out))
"""


def python_components(venv_py: Path) -> list[buildlib.Component]:
    r = subprocess.run([str(venv_py), "-I", "-c", PY_META_SCRIPT], capture_output=True, text=True, check=True)
    comps = []
    for m in json.loads(r.stdout):
        if m["name"].lower() in BUILD_ONLY_DISTS:
            continue
        comps.append(buildlib.Component("python", m["name"], m["version"], buildlib.python_dist_license(m),
                                        files=[Path(f) for f in m["files"]]))
    return comps


# ---- staging -------------------------------------------------------------------------------------------

def find_llama(vendor_root: Path, variant: str) -> Path:
    base = vendor_root / "llama"
    def build_no(d: Path) -> int:  # by build number, not by name: b12024 is newer than b8793
        m = re.search(r"b(\d+)", d.name.lower())
        return int(m.group(1)) if m else -1

    hits = sorted((d for d in base.iterdir() if d.is_dir() and variant in d.name.lower()
                   and (d / "llama-server.exe").is_file()), key=lambda d: (build_no(d), d.name)) if base.is_dir() else []
    if not hits:
        fail(f"{base} 에서 {variant} 빌드의 llama-server.exe 를 찾지 못했습니다. --vendor-root 를 확인하세요.")
    return hits[-1]


def find_gguf(explicit: str | None, vendor_root: Path) -> Path | None:
    if explicit:
        p = Path(explicit)
        if not p.is_file():
            fail(f"모델 파일이 없습니다: {p}")
        return p
    for d in (ROOT / "models", vendor_root.parent / "models"):
        if d.is_dir():
            g = sorted(d.glob("*.gguf"))
            if g:
                return g[0]
    return None


def ensure_samples() -> Path:
    out = ROOT / "samples" / "out"
    if not all((out / n).is_file() for n in SAMPLE_BUNDLES) or not (out / "_work").is_dir():
        say("가상 사례 묶음을 만듭니다 (python -m samples.make_samples)")
        subprocess.run([sys.executable, "-m", "samples.make_samples"], cwd=str(ROOT), check=True)
    return out


def stage_runtime(stage: Path, vendor_root: Path, node: Path, llama_src: Path, kordoc_models: Path,
                  report: dict) -> None:
    if stage.exists():
        shutil.rmtree(stage)
    vendor = stage / "vendor"
    # node
    (vendor / "node").mkdir(parents=True)
    shutil.copy2(node, vendor / "node" / "node.exe")
    # kordoc node_modules (pruned)
    t = time.perf_counter()
    nm_src = vendor_root / "kordoc" / "node_modules"
    st = buildlib.prune_node_modules(nm_src, vendor / "kordoc" / "node_modules")
    report["node_modules"] = {"packages": st.packages, "files": st.files, "mb": round(st.bytes / 1e6, 1),
                              "source_files": st.source_files, "source_mb": round(st.source_bytes / 1e6, 1),
                              "dropped_packages": len(st.dropped_packages), "seconds": round(time.perf_counter() - t, 1)}
    say(f"  kordoc node_modules {st.source_files}개 {st.source_bytes / 1e6:.0f} MB -> {st.files}개 {st.bytes / 1e6:.0f} MB")
    # PP-OCR models via kordoc's own sideload command
    cli = vendor / "kordoc" / "node_modules" / "kordoc" / "dist" / "cli.js"
    env = {**os.environ, "KORDOC_OFFLINE": "1", "KORDOC_MODEL_CACHE": str(kordoc_models)}
    r = subprocess.run([str(vendor / "node" / "node.exe"), str(cli), "models", "--export", str(vendor / "kordoc_models")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    if r.returncode != 0 or not (vendor / "kordoc_models" / "ppocr").is_dir():
        fail("PP-OCR 모델을 내보내지 못했습니다. 인터넷이 되는 PC에서 kordoc 로 OCR 을 한 번 실행해 모델을 받은 뒤 "
             f"--kordoc-models 로 그 캐시를 지정하세요. ({r.stderr.strip()[-200:]})")
    for extra in (vendor / "kordoc_models").iterdir():
        if extra.name != "ppocr":
            shutil.rmtree(extra) if extra.is_dir() else extra.unlink()
    # llama.cpp (pruned)
    info = buildlib.prune_llama(llama_src, vendor / "llama" / llama_src.name)
    report["llama"] = {"build": llama_src.name, "files": len(info["files"]), "mb": round(info["bytes"] / 1e6, 1),
                       "dropped": info["dropped"]}
    say(f"  llama.cpp {llama_src.name}: {len(info['files'])}개 파일 {info['bytes'] / 1e6:.0f} MB")
    # VC++ runtime next to the native parts that need it (app-local deployment)
    sysdir = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    ort = vendor / "kordoc" / "node_modules" / "onnxruntime-node" / "bin" / "napi-v6" / "win32" / "x64"
    copied = []
    for dll in VC_RUNTIME:
        src = sysdir / dll
        if src.is_file():
            for dst_dir in (vendor / "llama" / llama_src.name, ort):
                if dst_dir.is_dir():
                    shutil.copy2(src, dst_dir / dll)
            copied.append(dll)
    report["vc_runtime"] = copied
    # fictional sample bundles
    samples = ensure_samples()
    (stage / "samples" / "out").mkdir(parents=True)
    for n in SAMPLE_BUNDLES:
        shutil.copy2(samples / n, stage / "samples" / "out" / n)
    # bundle marker (lets a later launch recognise a stale extraction folder as ours)
    (stage / "docassist_bundle.json").write_text(json.dumps({"name": "DocAssist", "version": version(),
                                                               "built": time.strftime("%Y-%m-%dT%H:%M:%S")}),
                                                   encoding="utf-8")


def verify_kordoc(stage: Path, vendor_root: Path, node: Path, kordoc_models: Path, work: Path, report: dict) -> None:
    samples = ensure_samples()
    edge = EDGE if Path(EDGE).exists() else None
    say("  kordoc 원본으로 기준 결과를 만드는 중")
    base = kordoc_verify.run_checks(node, vendor_root / "kordoc" / "node_modules" / "kordoc" / "dist" / "cli.js",
                                    samples, work / "original", model_cache=kordoc_models, edge=edge)
    say("  정리한 kordoc 사본을 같은 시나리오로 점검하는 중")
    staged = kordoc_verify.run_checks(stage / "vendor" / "node" / "node.exe",
                                      stage / "vendor" / "kordoc" / "node_modules" / "kordoc" / "dist" / "cli.js",
                                      samples, work / "staged", model_cache=stage / "vendor" / "kordoc_models",
                                      edge=edge, extra_env={"PATH": r"C:\Windows\System32;C:\Windows"})
    same = {k: base["digests"].get(k) == staged["digests"].get(k) for k in base["digests"]}
    report["kordoc_verify"] = {"original": base["checks"], "staged": staged["checks"], "same_results": same,
                               "timings": staged["timings"], "errors": staged["errors"] + base["errors"]}
    if not base["ok"]:
        fail(f"원본 kordoc 점검이 실패했습니다: {base['errors']}")
    if not staged["ok"] or not all(same.values()):
        fail(f"정리한 kordoc 사본이 원본과 다르게 동작합니다: {staged['errors']} {same}")
    say("  kordoc 점검 통과: " + ", ".join(k for k, v in staged["checks"].items() if v))


def verify_llama(stage: Path, llama_name: str, gguf: Path, report: dict, cpu_only: bool = False) -> None:
    """The pruned llama-server answers on the CPU, and on the GPU too unless the build is a CPU build."""
    exe = stage / "vendor" / "llama" / llama_name / "llama-server.exe"
    results = {}
    modes = (("cpu", 0),) if cpu_only else (("gpu", 99), ("cpu", 0))
    for label, ngl in modes:
        port = free_port(8181)
        args = [str(exe), "-m", str(gguf), "--host", "127.0.0.1", "--port", str(port), "-ngl", str(ngl), "-c", "2048",
                "--no-webui", "-np", "1"]
        if ngl == 0:
            args += ["--device", "none"]
        env = {k: v for k, v in os.environ.items() if not k.upper().endswith("_PROXY")}
        env["PATH"] = r"C:\Windows\System32;C:\Windows"
        t0 = time.perf_counter()
        with tempfile.TemporaryFile() as logf:
            p = subprocess.Popen(args, stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(exe.parent),
                                 env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            ok, text, ready = False, "", None
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                while time.perf_counter() - t0 < 180 and p.poll() is None:
                    try:
                        with opener.open(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                            if r.status == 200:
                                ready = round(time.perf_counter() - t0, 1)
                                break
                    except OSError:
                        time.sleep(0.5)
                if ready is not None:
                    req = urllib.request.Request(f"http://127.0.0.1:{port}/completion",
                                                 data=json.dumps({"prompt": "1+1=", "n_predict": 4}).encode(),
                                                 headers={"Content-Type": "application/json"})
                    with opener.open(req, timeout=120) as r:
                        text = json.loads(r.read().decode("utf-8")).get("content", "")
                    ok = True
            finally:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        p.wait(timeout=5)
                logf.seek(0)
                tail = logf.read().decode("utf-8", "replace")[-800:]
        results[label] = {"ok": ok, "ready_s": ready, "answer": text.strip()[:40]}
        if not ok:
            fail(f"정리한 llama-server 가 {label} 모드로 답하지 않습니다. 기록: {tail}")
        say(f"  llama-server {label} 점검 통과 (준비 {ready}초)")
    report["llama_verify"] = results


# ---- licenses ------------------------------------------------------------------------------------------

NOTICE_HEADER = """DocAssist {version} THIRD_PARTY_NOTICES
이 프로그램에 함께 들어 있는 다른 소프트웨어·모델과 그 사용 조건입니다. 원문은 licenses 폴더에 있습니다.

Third-party software and models distributed with DocAssist {version}, with their licenses.
License texts are in the licenses/ folder next to this file. PyMuPDF is used only to build the
fictional samples and is not part of this distribution.
"""


def license_scan(stage: Path, venv_py: Path, llama_src: Path, node: Path, gguf: Path | None, out_dir: Path,
                 report: dict) -> None:
    lic = PKG / "licenses"
    allow = json.loads((PKG / "license_allowlist.json").read_text(encoding="utf-8"))
    comps: list[buildlib.Component] = []
    comps += buildlib.scan_node(stage / "vendor" / "kordoc" / "node_modules",
                                extra_texts={"@img/sharp-win32-x64": [lic / "LGPL-3.0.txt", lic / "GPL-3.0.txt"]})
    comps += python_components(venv_py)
    base = Path(subprocess.run([str(venv_py), "-I", "-c", "import sys; print(sys.base_prefix)"], capture_output=True,
                               text=True, check=True).stdout.strip())
    pyver = subprocess.run([str(venv_py), "-I", "-c", "import platform; print(platform.python_version())"],
                           capture_output=True, text=True, check=True).stdout.strip()
    comps.append(buildlib.Component("binary", "Python", pyver, "PSF-2.0", files=[base / "LICENSE.txt"],
                                    note="(includes OpenSSL Apache-2.0, SQLite public domain, libffi MIT, zlib)"))
    pyi_copying = next(Path(venv_py).parent.parent.glob("Lib/site-packages/pyinstaller-*.dist-info/licenses/COPYING.txt"),
                       None)
    comps.append(buildlib.Component("binary", "PyInstaller bootloader", PYINSTALLER.split("==")[1],
                                    "GPL-2.0-or-later WITH Bootloader-exception",
                                    files=[pyi_copying] if pyi_copying else []))
    node_lic = node.parent / "LICENSE"
    if not node_lic.is_file():
        node_lic = next(iter(sorted(lic.glob("node-*-LICENSE.txt"))), node_lic)
    nver = subprocess.run([str(node), "--version"], capture_output=True, text=True).stdout.strip().lstrip("v")
    if f"v{nver}" not in node_lic.name and node_lic.parent == lic:
        say(f"  주의: 묶은 node {nver} 와 저장된 라이선스 원문({node_lic.name})의 버전이 다릅니다")
    comps.append(buildlib.Component("binary", "Node.js", nver, "MIT", files=[node_lic],
                                    note="(includes the third-party notices of its bundled libraries)"))
    comps.append(buildlib.Component("binary", "llama.cpp", llama_src.name, "MIT", files=[lic / "llama.cpp-LICENSE.txt"]))
    omp = llama_src / "LICENSE-LLVM-OpenMP"
    comps.append(buildlib.Component("binary", "LLVM OpenMP runtime (libomp.dll)", "", "Apache-2.0 WITH LLVM-exception",
                                    files=[omp] if omp.is_file() else []))
    if report.get("vc_runtime"):
        comps.append(buildlib.Component("binary", "Microsoft Visual C++ runtime", "14.x",
                                        "LicenseRef-Microsoft-VC-Redistributable"))
    comps.append(buildlib.Component("model", "PP-OCRv5 mobile det + korean rec (PaddleOCR)", "", "Apache-2.0",
                                    files=[lic / "PaddleOCR-LICENSE.txt"], note="(via kordoc models)"))
    if gguf is not None:
        # named by the file that is shipped; the Qwen3-4B family is Apache-2.0 (text kept in packaging/licenses)
        comps.append(buildlib.Component("model", f"Qwen3-4B ({gguf.name})", "", "Apache-2.0",
                                        files=[lic / "Qwen3-4B-Instruct-2507-LICENSE.txt"]))
    # the screen font bundled with the package's web files; its licence text is kept in packaging/licenses
    comps.append(buildlib.Component("data", "Pretendard", "1.3.9", "OFL-1.1", files=[lic / "Pretendard-OFL-1.1.txt"]))
    bad = buildlib.apply_verdicts(comps, allow)
    report["licenses"] = {
        "components": len(comps),
        "allowlisted": [f"{c.kind}:{c.name}" for c in comps if c.allowlisted],
        "by_license": _count(c.license for c in comps),
        "problems": [f"{c.kind}:{c.name} {c.version} -> {c.license or 'UNKNOWN'}" for c in bad],
    }
    if bad:
        fail("허용되지 않거나 알 수 없는 라이선스가 있습니다. 대상을 빼거나, 이유를 적어 "
             f"packaging/license_allowlist.json 에 올리세요: {report['licenses']['problems']}")
    out_dir.mkdir(parents=True, exist_ok=True)
    if (out_dir / "licenses").exists():
        shutil.rmtree(out_dir / "licenses")
    buildlib.write_notices(comps, out_dir / "THIRD_PARTY_NOTICES.txt", out_dir / "licenses",
                           NOTICE_HEADER.format(version=version()))
    say(f"  라이선스 점검 통과: {len(comps)}개 구성 요소, 허용 목록 {len(report['licenses']['allowlisted'])}건")


def _count(items) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in items:
        out[i or "UNKNOWN"] = out.get(i or "UNKNOWN", 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


# ---- PyInstaller -----------------------------------------------------------------------------------------

def make_icon(path: Path) -> None:
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        fail("아이콘을 그리려면 Pillow 가 필요합니다: pip install pillow")
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # favicon design (16 px grid): dark rounded square rx 3, light inner square 4..12 rx 1
    u = size / 16
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=int(3 * u), fill="#1B1F27")
    d.rounded_rectangle([int(4 * u), int(4 * u), int(12 * u) - 1, int(12 * u) - 1], radius=int(1 * u), fill="#F7F4EC")
    img.save(path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def version_file(path: Path, ver: str) -> None:
    nums = tuple(int(x) for x in (ver.split(".") + ["0", "0", "0"])[:4])
    text = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
                    subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('041204B0', [
      StringStruct('CompanyName', 'DocAssist'),
      StringStruct('FileDescription', '서류 검토 보조'),
      StringStruct('FileVersion', '{ver}'),
      StringStruct('InternalName', 'DocAssist'),
      StringStruct('LegalCopyright', 'DocAssist. Third-party notices: THIRD_PARTY_NOTICES.txt'),
      StringStruct('OriginalFilename', 'DocAssist.exe'),
      StringStruct('ProductName', 'DocAssist'),
      StringStruct('ProductVersion', '{ver}')])]),
    VarFileInfo([VarStruct('Translation', [0x0412, 1200])])
  ]
)
"""
    path.write_text(text, encoding="utf-8")


def docassist_datas_and_modules() -> tuple[list[list[str]], list[str]]:
    datas, modules = [], []
    pkg = ROOT / "docassist"
    for p in sorted(pkg.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        rel = p.relative_to(ROOT)
        if p.suffix == ".py":
            parts = list(rel.with_suffix("").parts)
            if parts[-1] == "__init__":
                parts = parts[:-1]
            modules.append(".".join(parts))
        elif p.suffix not in (".pyc", ".pyo"):
            datas.append([str(p), str(rel.parent)])
    return datas, modules


def run_pyinstaller(venv_py: Path, stage: Path, build: Path, icon: Path, vfile: Path) -> Path:
    datas, modules = docassist_datas_and_modules()
    datas += [[str(stage / "vendor"), "vendor"], [str(stage / "samples"), "samples"],
              [str(stage / "docassist_bundle.json"), "."]]
    hidden = modules + ["uvicorn.logging", "uvicorn.loops.auto", "uvicorn.loops.asyncio", "uvicorn.protocols.http.auto",
                        "uvicorn.protocols.http.h11_impl", "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on",
                        "uvicorn.lifespan.off", "watchdog.observers.read_directory_changes", "watchdog.observers.polling"]
    cfg = {"entry": str(PKG / "launch.py"), "src_root": str(ROOT), "datas": datas, "hiddenimports": hidden,
           "excludes": EXCLUDES, "icon": str(icon), "version_file": str(vfile), "runtime_tmpdir": RUNTIME_TMPDIR,
           "name": "DocAssist"}
    cfg_path = build / "pyi_build.json"
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    work, distp = build / "pyi" / "work", build / "pyi" / "dist"
    for d in (work, distp):
        if d.exists():
            shutil.rmtree(d)
    env = {**os.environ, "DOCASSIST_BUILD_JSON": str(cfg_path), "PYTHONUTF8": "1"}
    log = build / "pyinstaller.log"
    with open(log, "w", encoding="utf-8") as lf:
        r = subprocess.run([str(venv_py), "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
                            "--distpath", str(distp), "--workpath", str(work), str(PKG / "docassist.spec")],
                           cwd=str(build), env=env, stdout=lf, stderr=subprocess.STDOUT)
    exe = distp / "DocAssist.exe"
    if r.returncode != 0 or not exe.is_file():
        fail(f"PyInstaller 빌드가 실패했습니다. 기록: {log}")
    return exe


ARCHIVE_LIST_SCRIPT = r"""
import json, sys
from PyInstaller.archive.readers import CArchiveReader
r = CArchiveReader(sys.argv[1])
names = list(r.toc.keys())
pyz = [n for n in names if n.endswith(".pyz")]
mods = []
for n in pyz:
    try:
        mods += list(r.open_embedded_archive(n).toc.keys())
    except Exception as e:
        mods.append("!error " + repr(e))
print(json.dumps({"entries": names, "modules": mods}))
"""


def check_bundle(venv_py: Path, exe: Path, report: dict) -> None:
    r = subprocess.run([str(venv_py), "-I", "-c", ARCHIVE_LIST_SCRIPT, str(exe)], capture_output=True, text=True)
    if r.returncode != 0:
        fail(f"묶음 내용을 읽지 못했습니다: {r.stderr.strip()[-300:]}")
    data = json.loads(r.stdout)
    names = data["entries"] + data["modules"]
    bad = buildlib.forbidden_entries(names)
    need = ["vendor/node/node.exe", "docassist/web/index.html", "docassist/criteria/example_event_v0.yaml",
            "docassist/web/fonts/PretendardVariable.woff2", "docassist/web/fonts/OFL.txt",
            "docassist_bundle.json", "vendor/kordoc_models/ppocr/det.onnx", "samples/out/제출서류_2026-0731.zip"]
    norm = {n.replace("\\", "/") for n in data["entries"]}
    missing = [n for n in need if n not in norm]
    mods = set(data["modules"])
    for m in ("docassist.routes_app", "docassist.__main__", "uvicorn.lifespan.on", "docassist.model_server"):
        if m not in mods:
            missing.append(m)
    report["bundle"] = {"entries": len(data["entries"]), "modules": len(data["modules"]), "forbidden": bad,
                        "missing": missing, "selftest_module": "docassist.selftest" in mods}
    if bad:
        fail(f"묶음에 PyMuPDF/MuPDF(AGPL) 흔적이 있습니다: {bad[:10]}")
    if missing:
        fail(f"묶음에 꼭 있어야 할 파일이 빠졌습니다: {missing}")
    say(f"  묶음 점검 통과: 항목 {len(data['entries'])}개, 파이썬 모듈 {len(data['modules'])}개, PyMuPDF 없음")


# ---- dist folder and transfer set -----------------------------------------------------------------------

def assemble(out: Path, exe: Path, gguf: Path | None, notices_dir: Path, ver: str, report: dict) -> Path:
    folder = out / f"DocAssist_{ver}"
    folder.mkdir(parents=True, exist_ok=True)
    for child in folder.iterdir():
        if child.name == "DocAssist_data":
            say(f"  주의: {child} 는 시험 실행 자료라 그대로 두고 배포 묶음에서는 뺍니다")
            continue
        try:
            shutil.rmtree(child) if child.is_dir() else child.unlink()
        except OSError:
            fail(f"{child} 를 지우지 못했습니다. 이전 배포본의 DocAssist.exe 가 켜져 있으면 끈 뒤 다시 실행하세요.")
    shutil.copy2(exe, folder / "DocAssist.exe")
    (folder / "models").mkdir()
    if gguf is not None:
        dst = folder / "models" / gguf.name
        try:
            os.link(gguf, dst)
            report["model_link"] = "hardlink"
        except OSError:
            say("  주의: 모델을 하드링크하지 못해 복사합니다 (다른 드라이브)")
            shutil.copy2(gguf, dst)
            report["model_link"] = "copy"
    shutil.copytree(ROOT / "extension", folder / "extension", ignore=shutil.ignore_patterns("*.zip", "__pycache__"))
    shutil.copy2(notices_dir / "THIRD_PARTY_NOTICES.txt", folder / "THIRD_PARTY_NOTICES.txt")
    shutil.copytree(notices_dir / "licenses", folder / "licenses")
    (folder / "자가점검.bat").write_bytes(buildlib.self_test_bat().encode("utf-8"))
    tpl = string.Template((PKG / "templates" / "읽어보기.txt").read_text(encoding="utf-8"))
    note = "" if gguf is not None else " (이 배포본에는 없습니다. 모델 판정 항목은 판단 유보로 둡니다)"
    (folder / "읽어보기.txt").write_text(tpl.substitute(version=ver, model_note=note).replace("\n", "\r\n"),
                                       encoding="utf-8-sig")
    files = [p for p in folder.rglob("*") if p.is_file() and "DocAssist_data" not in p.relative_to(folder).parts
             and p.name != "SHA256SUMS.txt"]
    buildlib.write_sha256sums(folder, files, folder / "SHA256SUMS.txt")
    return folder


def dist_files(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if p.is_file() and "DocAssist_data" not in p.relative_to(folder).parts]


def make_transfer(folder: Path, out: Path, ver: str, split_mb: int, report: dict) -> Path:
    tdir = out / f"DocAssist_{ver}_전송본"
    if tdir.exists():
        shutil.rmtree(tdir)
    tdir.mkdir(parents=True)
    zip_name = f"DocAssist_{ver}.zip"
    t = time.perf_counter()
    staging = folder
    if (folder / "DocAssist_data").exists():  # never ship test data: zip a clean view of the folder
        staging = out / f".transfer_view_{ver}"
        if staging.exists():
            shutil.rmtree(staging)
        for f in dist_files(folder):
            dst = staging / f.relative_to(folder)
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.link(f, dst)
    try:
        parts, zip_sha = buildlib.write_split_zip(staging, tdir, zip_name, split_mb * 1_000_000, folder.name)
    finally:
        if staging != folder:
            shutil.rmtree(staging, ignore_errors=True)
    total = sum(p.stat().st_size for p in parts)
    need_gb = round(total * 2 / 1e9 + 0.1, 1)
    bat = buildlib.join_bat(zip_name, folder.name, [p.name for p in parts], zip_sha, need_gb)
    (tdir / "합치기.bat").write_bytes(bat.encode("utf-8"))
    sums = [f"{buildlib.sha256_file(p)} *{p.name}" for p in parts]
    sums.append(f"{zip_sha} *{zip_name}  (합친 파일)")
    (tdir / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")
    tpl = string.Template((PKG / "templates" / "전송본_안내.txt").read_text(encoding="utf-8"))
    (tdir / "전송본_안내.txt").write_text(
        tpl.substitute(version=ver, part_mb=split_mb, parts=len(parts), zip_name=zip_name, last_part=parts[-1].name,
                       folder=folder.name, need_gb=need_gb, zip_sha=zip_sha).replace("\n", "\r\n"), encoding="utf-8-sig")
    report["transfer"] = {"parts": len(parts), "part_mb": split_mb, "zip_mb": round(total / 1e6, 1),
                          "zip_sha256": zip_sha, "seconds": round(time.perf_counter() - t, 1)}
    say(f"  전송본: 조각 {len(parts)}개 ({total / 1e6:.0f} MB, {split_mb} MB 단위)")
    return tdir


def run_join_test(transfer_dir: Path, source_folder: Path, label: str) -> dict:
    """Copy (hardlink) the transfer set into a temp folder whose path has Korean letters and spaces,
    double-click equivalent run of 합치기.bat, then compare every extracted file's SHA-256."""
    base = Path(tempfile.mkdtemp(prefix="da_join_"))
    work = base / "전송 시험 폴더" / "받은 파일 모음"
    work.mkdir(parents=True)
    try:
        for f in transfer_dir.iterdir():
            try:
                os.link(f, work / f.name)
            except OSError:
                shutil.copy2(f, work / f.name)
        t = time.perf_counter()
        r = subprocess.run(["cmd.exe", "/d", "/c", str(work / "합치기.bat")], capture_output=True,
                           env={**os.environ, "DOCASSIST_NOPAUSE": "1"}, cwd=str(base))
        out_text = r.stdout.decode("utf-8", "replace")
        extracted = work / source_folder.name
        mism = []
        for f in dist_files(source_folder):
            e = extracted / f.relative_to(source_folder)
            if not e.is_file() or buildlib.sha256_file(e) != buildlib.sha256_file(f):
                mism.append(str(f.relative_to(source_folder)))
        leftover_zip = any(p.suffix == ".zip" for p in work.iterdir())
        res = {"label": label, "returncode": r.returncode, "seconds": round(time.perf_counter() - t, 1),
               "files_checked": len(dist_files(source_folder)), "mismatches": mism, "joined_zip_removed": not leftover_zip,
               "korean_ok": "다 됐습니다." in out_text, "path": str(work)}
        if r.returncode != 0 or mism or "다 됐습니다." not in out_text:
            res["output"] = out_text[-1500:]
        return res
    finally:
        shutil.rmtree(base, ignore_errors=True)


def synthetic_join_test(out_build: Path, ver: str) -> dict:
    """Small stand-in for the real set (same generator, same 합치기.bat) with Korean names and a
    multi-part split, plus a corrupted-part run that must stop with the Korean message."""
    src = out_build / "join_test" / f"DocAssist_{ver}"
    if src.parent.exists():
        shutil.rmtree(src.parent)
    (src / "models").mkdir(parents=True)
    (src / "DocAssist.exe").write_bytes(os.urandom(300_000))
    (src / "models" / "모델 시험.gguf").write_bytes(os.urandom(700_000))
    (src / "읽어보기.txt").write_text("가상 시험 파일\r\n", encoding="utf-8-sig")
    tdir = out_build / "join_test" / "전송본"
    tdir.mkdir()
    zip_name = f"DocAssist_{ver}.zip"
    parts, sha = buildlib.write_split_zip(src, tdir, zip_name, 256 * 1024, src.name)
    (tdir / "합치기.bat").write_bytes(buildlib.join_bat(zip_name, src.name, [p.name for p in parts], sha, 0.1).encode("utf-8"))
    good = run_join_test(tdir, src, "synthetic")
    good["parts"] = len(parts)
    # corrupt one part: the batch must refuse and say so
    with open(parts[1], "r+b") as f:
        f.seek(100)
        b = f.read(1)
        f.seek(100)
        f.write(bytes([b[0] ^ 0xFF]))
    bad = run_join_test(tdir, src, "synthetic-corrupted")
    shutil.rmtree(src.parent, ignore_errors=True)
    return {"ok": good["returncode"] == 0 and not good["mismatches"] and good["korean_ok"] and good["joined_zip_removed"],
            "good": good,
            "corrupted_refused": bad["returncode"] == 1 and "손상" in bad.get("output", ""),
            "corrupted": {k: v for k, v in bad.items() if k != "output"}}


# ---- main --------------------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="DocAssist 배포본 만들기")
    ap.add_argument("--out", default="dist")
    ap.add_argument("--llama", choices=["cpu", "vulkan", "cuda"], default="cpu")
    ap.add_argument("--vendor-root", default=str(ROOT / "vendor"))
    ap.add_argument("--node", default=shutil.which("node") or "")
    ap.add_argument("--gguf")
    ap.add_argument("--no-model", action="store_true")
    ap.add_argument("--split-mb", type=int, default=500)
    ap.add_argument("--stage-only", action="store_true")
    ap.add_argument("--python")
    ap.add_argument("--kordoc-models", default=os.environ.get("KORDOC_MODEL_CACHE")
                    or str(Path.home() / ".cache" / "kordoc" / "models"))
    ap.add_argument("--test-transfer", action="store_true")
    ap.add_argument("--keep-stage", action="store_true")
    args = ap.parse_args(argv)

    t_all = time.perf_counter()
    ver = version()
    out = (ROOT / args.out) if not Path(args.out).is_absolute() else Path(args.out)
    build = ROOT / "build"
    stage = build / "stage"
    vendor_root = Path(args.vendor_root)
    node = Path(args.node) if args.node else None
    if node is None or not node.is_file():
        fail("node.exe 를 찾지 못했습니다. --node 로 node.exe 경로를 지정하세요.")
    if not (vendor_root / "kordoc" / "node_modules" / "kordoc" / "dist" / "cli.js").is_file():
        fail(f"{vendor_root}\\kordoc\\node_modules 에 kordoc 이 없습니다. vendor/kordoc 에서 npm install 을 하거나 "
             "--vendor-root 를 지정하세요.")
    kordoc_models = Path(args.kordoc_models)
    llama_src = find_llama(vendor_root, args.llama)
    gguf = None if args.no_model else find_gguf(args.gguf, vendor_root)
    if gguf is None and not args.no_model:
        fail("판정 모델(GGUF)을 찾지 못했습니다. --gguf 로 지정하거나 --no-model 로 모델 없이 만드세요.")
    report: dict = {"version": ver, "llama": None, "started": time.strftime("%Y-%m-%dT%H:%M:%S")}

    say(f"DocAssist {ver} 배포본을 만듭니다")
    say("[1/7] 빌드 환경")
    venv_py = ensure_venv(pick_python(args.python), build / "venv")
    report["python"] = subprocess.run([str(venv_py), "-c", "import sys; print(sys.version.split()[0])"],
                                      capture_output=True, text=True).stdout.strip()

    say("[2/7] 실행 부품 모으기")
    stage_runtime(stage, vendor_root, node, llama_src, kordoc_models, report)

    say("[3/7] 부품 점검")
    verify_kordoc(stage, vendor_root, node, kordoc_models, build / "kordoc_check", report)
    shutil.rmtree(build / "kordoc_check", ignore_errors=True)
    verify_gguf = gguf or find_gguf(args.gguf, vendor_root)  # --no-model still checks llama when a model exists
    if verify_gguf is not None:
        verify_llama(stage, llama_src.name, verify_gguf, report, cpu_only=args.llama == "cpu")
    else:
        say("  모델 파일이 없어 llama-server 응답 점검은 건너뜁니다")

    say("[4/7] 라이선스 점검")
    notices = build / "notices"
    license_scan(stage, venv_py, llama_src, node, gguf, notices, report)
    report["stage_mb"] = round(dir_size(stage) / 1e6, 1)
    report["stage_files"] = sum(1 for p in stage.rglob("*") if p.is_file())
    if args.stage_only:
        (build / "build_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        say(f"부품 준비까지 마쳤습니다 ({report['stage_files']}개 파일, {report['stage_mb']} MB). 기록: {build / 'build_report.json'}")
        return 0

    say("[5/7] 실행 파일 만들기 (PyInstaller, 몇 분 걸립니다)")
    icon, vfile = build / "DocAssist.ico", build / "version_info.txt"
    make_icon(icon)
    version_file(vfile, ver)
    t = time.perf_counter()
    exe = run_pyinstaller(venv_py, stage, build, icon, vfile)
    report["pyinstaller_s"] = round(time.perf_counter() - t, 1)
    check_bundle(venv_py, exe, report)

    say("[6/7] 배포 폴더")
    folder = assemble(out, exe, gguf, notices, ver, report)
    shutil.rmtree(build / "pyi", ignore_errors=True)
    if not args.keep_stage:
        shutil.rmtree(stage, ignore_errors=True)
    report["exe_mb"] = round((folder / "DocAssist.exe").stat().st_size / 1e6, 1)
    total = sum(p.stat().st_size for p in dist_files(folder))
    model_b = gguf.stat().st_size if gguf else 0
    report["dist_mb"] = round(total / 1e6, 1)
    report["dist_mb_without_model"] = round((total - model_b) / 1e6, 1)
    say(f"  {folder}: DocAssist.exe {report['exe_mb']} MB, 폴더 {report['dist_mb']} MB (모델 제외 {report['dist_mb_without_model']} MB)")

    say("[7/7] 전송본")
    if args.split_mb > 0:
        tdir = make_transfer(folder, out, ver, args.split_mb, report)
        report["join_test_synthetic"] = synthetic_join_test(build, ver)
        if not report["join_test_synthetic"]["ok"] or not report["join_test_synthetic"]["corrupted_refused"]:
            fail(f"합치기.bat 시험이 실패했습니다: {json.dumps(report['join_test_synthetic'], ensure_ascii=False)[:1500]}")
        say("  합치기.bat 시험(한글·띄어쓰기 경로, 손상 조각 거부) 통과")
        if args.test_transfer:
            need = report["transfer"]["zip_mb"] * 2.2 * 1e6
            if shutil.disk_usage(tempfile.gettempdir()).free < need + 5e9:
                say("  빈 공간이 모자라 실제 전송본 합치기 시험은 건너뜁니다")
            else:
                say("  실제 전송본으로 합치기.bat 시험 중")
                res = run_join_test(tdir, folder, "real")
                report["join_test_real"] = res
                if res["returncode"] != 0 or res["mismatches"]:
                    fail(f"실제 전송본 합치기 시험이 실패했습니다: {json.dumps(res, ensure_ascii=False)[:1500]}")
                say(f"  실제 전송본 합치기 통과 ({res['files_checked']}개 파일 해시 일치, {res['seconds']}초)")
    else:
        say("  --split-mb 0: 전송본을 만들지 않습니다")

    report["total_s"] = round(time.perf_counter() - t_all, 1)
    (out / f"build_report_{ver}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    say(f"다 만들었습니다 ({report['total_s']}초). 기록: {out / f'build_report_{ver}.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
