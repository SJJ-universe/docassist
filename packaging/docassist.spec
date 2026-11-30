# PyInstaller spec for DocAssist.exe (onefile, console). Driven by tools/build_dist.py, which writes
# the build description to the JSON file named by DOCASSIST_BUILD_JSON:
#   entry           launcher script (packaging/launch.py)
#   src_root        repository root (docassist package lives here)
#   datas           [[source, dest_dir], ...] (staged vendor tree, samples, docassist non-Python files)
#   hiddenimports   every docassist submodule plus dynamically imported uvicorn/watchdog parts
#   excludes        modules that must never be bundled
#   icon, version_file, runtime_tmpdir, name
# ruff: noqa
import json
import os

cfg = json.load(open(os.environ["DOCASSIST_BUILD_JSON"], encoding="utf-8"))

a = Analysis(
    [cfg["entry"]],
    pathex=[cfg["src_root"]],
    binaries=[],
    datas=[tuple(d) for d in cfg["datas"]],
    hiddenimports=cfg["hiddenimports"],
    hookspath=[],
    runtime_hooks=[],
    excludes=cfg["excludes"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=cfg["name"],
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    icon=cfg["icon"],
    version=cfg["version_file"],
    runtime_tmpdir=cfg["runtime_tmpdir"],
)
