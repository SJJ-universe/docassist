"""True no-network run in Windows Sandbox (샌드박스 오프라인 시험).

    python tools/sandbox_offline.py --dist <folder with DocAssist.exe> [--out DIR] [--timeout 1800]
    python tools/sandbox_offline.py --standin [--out DIR]       # proves the harness with a tiny payload
    python tools/sandbox_offline.py --dist <folder> --dry-run   # only writes the .wsb and scripts

The sandbox is started from tools/sandbox_offline.wsb with <Networking>Disable</Networking>: it has no
network adapter, so nothing can leave whatever any program inside tries. The distribution is mapped
read-only (C:\\DocAssist), the output folder writable (C:\\DAOut), the control scripts read-only
(C:\\DAControl). At logon run.cmd

  1. writes network_check.txt: adapters, non-loopback IP addresses and default routes; only when none
     exist (so no packet can leave) it also runs Test-NetConnection 1.1.1.1 -Port 443 and
     Resolve-DnsName example.com, which must fail; the last line is NETWORK_DOWN=1|0
  2. runs the payload only when NETWORK_DOWN=1: `DocAssist.exe self-test --out C:\\DAOut\\selftest`
     (or the stand-in), then writes done.txt with its exit code.

The host waits for done.txt, then stops the sandbox it started (wsb stop --id <its id>) and writes
샌드박스_오프라인_시험_<yyyymmdd_HHMM>.md (Korean). The sandbox opens a window on the desktop; one run
takes a few minutes. Windows Sandbox and its `wsb` CLI must be available (Windows 11 24H2+).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "sandbox_offline.wsb"
SANDBOX_OUT = r"C:\DAOut"

NETCHECK_PS1 = r"""$ErrorActionPreference = 'Continue'
"=== network adapters ==="
$adapters = @(Get-NetAdapter -ErrorAction SilentlyContinue)
if ($adapters.Count -eq 0) { "(none)" } else { $adapters | Format-Table Name, Status, InterfaceDescription -AutoSize | Out-String -Width 200 }
"=== non-loopback IP addresses ==="
$ips = @(Get-NetIPAddress -ErrorAction SilentlyContinue | Where-Object {
  $_.IPAddress -notlike '127.*' -and $_.IPAddress -ne '::1' -and $_.IPAddress -notlike 'fe80*' -and $_.IPAddress -notlike '169.254.*' })
if ($ips.Count -eq 0) { "(none)" } else { $ips | Format-Table InterfaceAlias, IPAddress -AutoSize | Out-String -Width 200 }
$routes = @(Get-NetRoute -DestinationPrefix '0.0.0.0/0', '::/0' -ErrorAction SilentlyContinue)
"default routes: $($routes.Count)"
$down = ($ips.Count -eq 0) -and ($routes.Count -eq 0)
if ($down) {
  # Confirmation attempts run only after the check above found no address and no route: nothing can leave.
  $tcp = Test-NetConnection 1.1.1.1 -Port 443 -InformationLevel Quiet -WarningAction SilentlyContinue
  "Test-NetConnection 1.1.1.1 -Port 443 succeeded: $tcp"
  try { Resolve-DnsName example.com -DnsOnly -ErrorAction Stop | Out-Null; $dns = $true } catch { $dns = $false }
  "Resolve-DnsName example.com succeeded: $dns"
  if ($tcp -or $dns) { $down = $false }
} else {
  "network present: confirmation attempts and the payload are skipped"
}
"whoami: $(whoami)"
"computer: $env:COMPUTERNAME"
"NETWORK_DOWN=$([int]$down)"
"""

# Redirections go first (">file echo x"): "echo 0> file" would redirect handle 0 instead of writing "0".
RUN_CMD = r"""@echo off
setlocal
if exist C:\DAOut\started.txt exit /b 0
>C:\DAOut\started.txt echo started %date% %time%
powershell -NoProfile -ExecutionPolicy Bypass -File C:\DAControl\netcheck.ps1 > C:\DAOut\network_check.txt 2>&1
findstr /c:"NETWORK_DOWN=1" C:\DAOut\network_check.txt >nul
if errorlevel 1 (
  >C:\DAOut\done.txt echo 90
  exit /b 90
)
cd /d C:\DocAssist
call {COMMAND} > C:\DAOut\payload_output.txt 2>&1
>C:\DAOut\done.txt echo %errorlevel%
"""

STANDIN_CMD = r"""@echo off
rem Stand-in for "DocAssist.exe self-test --out <dir>": proves the sandbox harness end to end.
set "OUT=%~1"
if not exist "%OUT%" mkdir "%OUT%"
>"%OUT%\standin.txt" echo DocAssist sandbox stand-in payload
>>"%OUT%\standin.txt" echo args: %*
>>"%OUT%\standin.txt" whoami
>>"%OUT%\standin.txt" echo computer: %COMPUTERNAME%
>>"%OUT%\standin.txt" ipconfig
exit /b 0
"""


def build_config(dist: Path, control: Path, out: Path, memory: int = 8192) -> str:
    xml = TEMPLATE.read_text(encoding="utf-8")
    xml = re.sub(r"<!--.*?-->\s*", "", xml, flags=re.S)
    xml = xml.replace("{DIST}", str(dist)).replace("{CONTROL}", str(control)).replace("{OUT}", str(out))
    xml = xml.replace("{MEMORY}", str(int(memory)))
    check_config(xml)
    return xml


def check_config(xml: str) -> None:
    """Refuse any configuration that would give the sandbox a network or a writable distribution."""
    if not re.search(r"<Networking>\s*Disable\s*</Networking>", xml):
        raise ValueError("sandbox config must disable networking")
    blocks = re.findall(r"<MappedFolder>(.*?)</MappedFolder>", xml, flags=re.S)
    dist = [b for b in blocks if r"<SandboxFolder>C:\DocAssist</SandboxFolder>" in b]
    if not dist or "<ReadOnly>true</ReadOnly>" not in dist[0]:
        raise ValueError("the distribution must be mapped read-only")


def write_control(control: Path, command: str) -> None:
    control.mkdir(parents=True, exist_ok=True)
    (control / "netcheck.ps1").write_text(NETCHECK_PS1, encoding="utf-8-sig")
    (control / "run.cmd").write_text(RUN_CMD.replace("{COMMAND}", command).replace("\n", "\r\n"), encoding="ascii")


def _wsb(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["wsb", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


def running_ids() -> list[str]:
    p = _wsb("list", "--raw", timeout=60)
    ids: list[str] = []
    try:
        data = json.loads(p.stdout or "{}")  # {"WindowsSandboxEnvironments": [{"Id": ...}, ...]}
        items = data.get("WindowsSandboxEnvironments", []) if isinstance(data, dict) else data
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict) and (it.get("Id") or it.get("id")):
                ids.append(str(it.get("Id") or it.get("id")))
            elif isinstance(it, str):
                ids.append(it)
    except json.JSONDecodeError:
        ids = re.findall(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", p.stdout or "")
    return ids


def start(xml: str) -> str:
    p = _wsb("start", "--raw", "--config", xml, timeout=300)
    text = (p.stdout or "") + (p.stderr or "")
    try:
        data = json.loads(p.stdout or "{}")
        sid = data.get("Id") or data.get("id")
        if sid:
            return str(sid)
    except json.JSONDecodeError:
        pass
    m = re.search(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", text)
    if p.returncode != 0 or not m:
        raise RuntimeError(f"샌드박스를 시작하지 못했습니다: {text.strip()[:300]}")
    return m.group(0)


def run(dist: Path, entry: str, args: str, out: Path, timeout: int, memory: int, dry_run: bool = False,
        label: str = "") -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    for stale in ("started.txt", "done.txt", "network_check.txt", "payload_output.txt", "alive.txt"):
        (out / stale).unlink(missing_ok=True)
    control = out / "_control"  # mapped read-only as C:\DAControl; kept so the .wsb can be reopened by hand
    command = f'"C:\\DocAssist\\{entry}" {args}'.strip()
    write_control(control, command)
    xml = build_config(dist.resolve(), control, out.resolve(), memory)
    (out / "docassist_offline.wsb").write_text(xml, encoding="utf-8")
    report: dict[str, Any] = {"kind": "docassist-sandbox", "label": label, "dist": str(dist), "entry": entry,
                              "command": command, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "config": xml}
    if dry_run:
        report.update(ok=None, note="dry run: config and scripts written, sandbox not started")
        return report
    before = set(running_ids())
    if before:
        raise RuntimeError("이미 실행 중인 Windows 샌드박스가 있습니다. 그 창을 닫은 뒤 다시 실행하세요.")
    sid = start(xml)
    report["sandbox_id"] = sid
    print(f"샌드박스를 시작했습니다(id {sid}). 결과를 기다립니다 ...", flush=True)
    t0 = time.time()
    steps: list[dict[str, Any]] = []
    report["steps"] = steps
    connect: subprocess.Popen | None = None

    def note(step: str, p: subprocess.CompletedProcess | None = None, **extra: Any) -> None:
        rec = {"t": round(time.time() - t0, 1), "step": step, **extra}
        if p is not None:
            rec.update(rc=p.returncode, out=((p.stdout or "") + (p.stderr or "")).strip()[:300])
        steps.append(rec)

    def wait_for(name: str, seconds: float) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if (out / name).exists():
                return True
            time.sleep(2)
        return (out / name).exists()

    try:
        # 1. the sandbox boots headless; a System exec works without a user session: probe the mapping
        (out / "alive.txt").unlink(missing_ok=True)
        alive = False
        while time.time() - t0 < 240 and not alive:
            p = _wsb("exec", "--id", sid, "-c", r"cmd.exe /c echo alive> C:\DAOut\alive.txt", "-r", "System", timeout=120)
            alive = wait_for("alive.txt", 4)
            note("probe", p, alive=alive)
            if not alive:
                time.sleep(5)
        if not alive:  # mapped folders from --config not applied: share them now
            for host, box, write in ((dist.resolve(), r"C:\DocAssist", False), (control, r"C:\DAControl", False),
                                     (out.resolve(), r"C:\DAOut", True)):
                note("share", _wsb("share", "--id", sid, "-f", str(host), "-s", box, *(["-w"] if write else []),
                                   timeout=120))
            p = _wsb("exec", "--id", sid, "-c", r"cmd.exe /c echo alive> C:\DAOut\alive.txt", "-r", "System", timeout=120)
            alive = wait_for("alive.txt", 10)
            note("probe_after_share", p, alive=alive)
        report["folders_mapped"] = alive
        if alive:
            # 2. a user session (the window on the desktop) runs the LogonCommand as the sandbox user
            connect = subprocess.Popen(["wsb", "connect", "--id", sid], stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
            note("connect")
            if not wait_for("started.txt", 120):
                p = _wsb("exec", "--id", sid, "-c", r"cmd.exe /c C:\DAControl\run.cmd", "-r", "ExistingLogin",
                         timeout=timeout)
                note("exec_user", p)
            if not wait_for("started.txt", 10):
                p = _wsb("exec", "--id", sid, "-c", r"cmd.exe /c C:\DAControl\run.cmd", "-r", "System", timeout=timeout)
                note("exec_system", p)
            wait_for("done.txt", max(0.0, timeout - (time.time() - t0)))
            note("done" if (out / "done.txt").exists() else "timeout")
    finally:
        stop = _wsb("stop", "--id", sid, timeout=180)
        report["stopped"] = stop.returncode == 0
        note("stop", stop)
        if connect is not None and connect.poll() is None:
            try:
                connect.wait(timeout=30)  # the remote-desktop window closes with the sandbox
            except subprocess.TimeoutExpired:
                connect.terminate()  # our own wsb connect process only
    report["seconds"] = round(time.time() - t0, 1)
    done = (out / "done.txt").read_text(encoding="utf-8", errors="replace").strip() if (out / "done.txt").exists() else ""
    net = (out / "network_check.txt").read_text(encoding="utf-8", errors="replace") if (out / "network_check.txt").exists() else ""
    report["network_check"] = net
    report["network_down"] = "NETWORK_DOWN=1" in net
    report["payload_exit"] = int(done) if done.lstrip("-").isdigit() else None
    report["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    report["ok"] = bool(report["network_down"] and report["payload_exit"] == 0)
    return report


def render_markdown(r: dict[str, Any], out: Path) -> str:
    L = ["# 샌드박스 오프라인 시험 · 서류 검토 보조(DocAssist)", ""]
    L.append(f"- 실행: {r.get('started')} ~ {r.get('finished', '')} ({r.get('seconds', 0)}초) · {r.get('label') or ''}")
    L.append(f"- 판정: **{'통과' if r.get('ok') else '확인 필요'}**")
    L.append("- 방법: 네트워크 장치가 없는 Windows 샌드박스(<Networking>Disable</Networking>)에서 배포본을 읽기 전용으로 "
             "연결해 실행했습니다. 결과 폴더만 쓰기 가능하게 연결했습니다.")
    L.append(f"- 실행한 명령: `{r.get('command')}`")
    L.append(f"- 폴더 연결: {'확인됨' if r.get('folders_mapped') else '확인 안 됨'} · 진행: "
             + " → ".join(s["step"] for s in r.get("steps", [])))
    L.append(f"- 샌드박스 종료: {'완료' if r.get('stopped') else '확인 필요(작업 표시줄의 Windows 샌드박스 창을 닫으세요)'}")
    L += ["", "## 샌드박스 안의 네트워크 확인", "", "```", (r.get("network_check") or "(기록 없음)").strip(), "```", ""]
    L.append("네트워크 장치·주소·기본 경로가 하나도 없을 때만 1.1.1.1:443 연결과 example.com 이름 조회를 시도했고, "
             "둘 다 실패해야 NETWORK_DOWN=1입니다. 이 상태에서만 배포본을 실행했습니다.")
    standin = out / "selftest" / "standin.txt"
    if standin.exists():
        L += ["", "## 대역 실행 결과(stand-in)", "", "```", standin.read_text(encoding="utf-8", errors="replace").strip()[:3000],
              "```"]
    reports = sorted((out / "selftest").glob("자가점검_결과_*.md")) if (out / "selftest").exists() else []
    if reports:
        text = reports[-1].read_text(encoding="utf-8", errors="replace")
        concl = [ln for ln in text.splitlines() if ln.startswith("결론")]
        L += ["", "## 자가점검 결과(샌드박스 안)", "", f"- 보고서: `{reports[-1].relative_to(out)}`",
              f"- {concl[-1] if concl else '결론 줄 없음'}"]
    L += ["", "## 결론", ""]
    if r.get("ok"):
        what = "대역 실행 파일(stand-in)이" if r.get("entry") == "standin.cmd" else "배포본 자가점검이"
        L.append(f"결론: 통과 · 네트워크 장치가 없는 샌드박스에서 {what} 끝까지 실행되었습니다(종료 코드 0).")
    else:
        L.append(f"결론: 확인 필요 · 네트워크 없음 확인 {'예' if r.get('network_down') else '아니오'}, "
                 f"실행 종료 코드 {r.get('payload_exit')}. 결과 폴더를 전산 담당자에게 전달하세요.")
    L.append("")
    return "\n".join(L)


def make_standin(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "standin.cmd").write_text(STANDIN_CMD.replace("\n", "\r\n"), encoding="ascii")
    return folder


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Windows 샌드박스(네트워크 없음) 시험")
    ap.add_argument("--dist", help="DocAssist.exe 가 있는 배포본 폴더")
    ap.add_argument("--entry", default="DocAssist.exe")
    ap.add_argument("--args", default=rf"self-test --out {SANDBOX_OUT}\selftest")
    ap.add_argument("--standin", action="store_true", help="작은 대역 실행 파일로 시험 장치만 확인")
    ap.add_argument("--out", default="", help="결과 폴더 (기본: ./샌드박스_오프라인_시험_<날짜_시각>)")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--memory", type=int, default=8192)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    stamp = time.strftime("%Y%m%d_%H%M")
    out = Path(args.out) if args.out else Path.cwd() / f"샌드박스_오프라인_시험_{stamp}"
    if args.standin:
        dist = make_standin(Path(tempfile.mkdtemp(prefix="da_wsb_standin_")))
        entry, cmd_args, label, timeout = "standin.cmd", rf"{SANDBOX_OUT}\selftest", "대역 실행(stand-in)", min(args.timeout, 600)
    else:
        if not args.dist or not (Path(args.dist) / args.entry).is_file():
            print("배포본 폴더에서 DocAssist.exe 를 찾지 못했습니다. --dist 로 폴더를 지정하세요.")
            return 2
        dist, entry, cmd_args, label, timeout = Path(args.dist), args.entry, args.args, "배포본", args.timeout
    if shutil.which("wsb") is None and not args.dry_run:
        print("Windows 샌드박스 명령(wsb)을 찾지 못했습니다. Windows 기능에서 «Windows 샌드박스»를 켠 뒤 다시 실행하세요.")
        return 2
    try:
        report = run(dist, entry, cmd_args, out, timeout, args.memory, args.dry_run, label)
    except (RuntimeError, ValueError, subprocess.TimeoutExpired, OSError) as e:
        print(f"샌드박스 시험을 진행하지 못했습니다: {e}")
        return 1
    finally:
        if args.standin:
            shutil.rmtree(dist, ignore_errors=True)
    md = out / f"샌드박스_오프라인_시험_{stamp}.md"
    if report.get("ok") is not None:
        md.write_text(render_markdown(report, out), encoding="utf-8")
    (out / f"샌드박스_오프라인_시험_{stamp}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                                         encoding="utf-8")
    if report.get("ok") is None:
        print(f"설정만 만들었습니다: {out / 'docassist_offline.wsb'}")
        return 0
    print("결론:", "통과" if report["ok"] else "확인 필요", f"· 기록: {md}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
