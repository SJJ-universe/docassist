"""S3-net: Windows Sandbox harness (tools/sandbox_offline.py) without starting a sandbox: the generated
configuration has no network and a read-only distribution, and the control scripts are well formed."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("sandbox_offline", ROOT / "tools" / "sandbox_offline.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["sandbox_offline"] = mod
    spec.loader.exec_module(mod)
    return mod


sb = _load()


def test_config_has_no_network_and_read_only_dist(tmp_path):
    xml = sb.build_config(tmp_path / "dist", tmp_path / "ctl", tmp_path / "out", memory=8192)
    assert "<Networking>Disable</Networking>" in xml and "<MemoryInMB>8192</MemoryInMB>" in xml
    assert "{" not in xml and "<!--" not in xml
    assert f"<HostFolder>{tmp_path / 'dist'}</HostFolder>" in xml
    assert r"<Command>cmd.exe /c C:\DAControl\run.cmd</Command>" in xml
    blocks = xml.split("<MappedFolder>")[1:]
    ro = {b.split("<SandboxFolder>")[1].split("<")[0]: "<ReadOnly>true</ReadOnly>" in b for b in blocks}
    assert ro == {r"C:\DocAssist": True, r"C:\DAControl": True, r"C:\DAOut": False}


@pytest.mark.parametrize("bad", [
    "<Configuration><Networking>Default</Networking></Configuration>",
    "<Configuration><Networking>Disable</Networking><MappedFolders><MappedFolder><HostFolder>x</HostFolder>"
    r"<SandboxFolder>C:\DocAssist</SandboxFolder><ReadOnly>false</ReadOnly></MappedFolder></MappedFolders></Configuration>",
])
def test_config_check_refuses_network_or_writable_dist(bad):
    with pytest.raises(ValueError):
        sb.check_config(bad)


def test_control_scripts(tmp_path):
    sb.write_control(tmp_path, r'"C:\DocAssist\DocAssist.exe" self-test --out C:\DAOut\selftest')
    run = (tmp_path / "run.cmd").read_bytes()
    assert b"\r\n" in run
    text = run.decode("ascii")
    assert r'call "C:\DocAssist\DocAssist.exe" self-test --out C:\DAOut\selftest' in text
    assert r">C:\DAOut\done.txt echo %errorlevel%" in text  # redirection first: "echo 0> f" would misfire
    assert text.index("netcheck.ps1") < text.index("NETWORK_DOWN=1") < text.index("call ")
    ps = (tmp_path / "netcheck.ps1").read_text(encoding="utf-8-sig")
    # the confirmation attempts run only inside the branch where no address and no route exist
    branch = ps.split("if ($down) {", 1)[1].split("} else {", 1)[0]
    assert "Test-NetConnection 1.1.1.1 -Port 443" in branch and "Resolve-DnsName example.com" in branch
    assert ps.count("= Test-NetConnection") == 1 and ps.count("Resolve-DnsName example.com -DnsOnly") == 1
    assert ps.rstrip().endswith('"NETWORK_DOWN=$([int]$down)"')


@pytest.mark.skipif(os.name != "nt", reason="Windows batch file")
def test_standin_payload_writes_its_record(tmp_path):
    d = sb.make_standin(tmp_path / "dist")
    out = tmp_path / "out dir"
    subprocess.run(["cmd.exe", "/d", "/c", str(d / "standin.cmd"), str(out)], check=True, timeout=60,
                   capture_output=True)
    text = (out / "standin.txt").read_text(encoding="mbcs", errors="replace")
    assert text.startswith("DocAssist sandbox stand-in payload")
    assert "args:" in text and "computer:" in text
