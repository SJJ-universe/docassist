"""Observed offline run (외부통신 시험기록): start the app, drive the whole workflow over its HTTP API,
and watch every network endpoint of the app's whole process tree while it runs.

    python tools/offline_check.py [--port 8811] [--out DIR] [--no-model]
    python tools/offline_check.py --exe dist\\DocAssist.exe [--port 8811] [--out DIR]

1. Starts `python -m docassist --no-browser` (or the merged `DocAssist.exe --no-browser`) on a free
   loopback port with a temporary data folder and a fresh token.
2. A psutil monitor polls the system connection table every --interval seconds (default 0.15) and
   keeps every endpoint that belongs to the app process tree: python, node (kordoc), llama-server and
   the Edge that kordoc starts for PDF output. Loopback is fine; any other remote address or a socket
   listening on a non-loopback address is a failure. Child command lines are kept too, so the record
   shows that Edge got the offline flags.
3. Drives the workflow (ingest -> judge -> search -> opinion -> HWPX/PDF -> supplement -> autofill ->
   pairing; docassist.selftest's steps over a real HTTP client), then POST /api/netguard/probe: the
   deliberate external attempts run inside the app process and must all be refused there.
4. Stops the app gracefully (CTRL_BREAK), stops only processes of the tree it started, and writes
   외부통신_시험기록_<yyyymmdd_HHMM>.md + .json (Korean) into --out (default: current folder).

Limits (also written into the record): DNS queries are made by the Windows DNS Client service, not by
the process, so a per-process monitor cannot see them (the in-process guard refuses them first);
connections shorter than the poll interval can slip between polls (the guard refuses them before
they exist, and Windows Sandbox without a network adapter is the definitive run:
tools/sandbox_offline.py).
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import platform
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import psutil

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from docassist import netguard, selftest  # noqa: E402

EDGE_FLAGS = ("--host-resolver-rules=", "--proxy-server=http://127.0.0.1:9", "--disable-background-networking")


def is_loopback(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if a.version == 6 and a.ipv4_mapped is not None:
        a = a.ipv4_mapped
    return a.is_loopback


def is_unspecified(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip.split("%", 1)[0]).is_unspecified
    except ValueError:
        return False


def classify(conn: dict[str, Any]) -> str:
    """ok | external | lan_listen | udp_any — one connection row of the monitor."""
    if conn.get("raddr"):
        return "ok" if is_loopback(conn["raddr"][0]) else "external"
    lip = (conn.get("laddr") or ["", 0])[0]
    if conn.get("status") == "LISTEN":
        return "ok" if is_loopback(lip) else "lan_listen"
    if conn.get("type") == "udp" and lip and not is_loopback(lip):
        return "udp_any" if is_unspecified(lip) else "lan_listen"
    return "ok"


class TreeMonitor(threading.Thread):
    """Poll the connection table and keep every endpoint of the process tree rooted at `root_pid`."""

    def __init__(self, root_pid: int, interval: float = 0.15) -> None:
        super().__init__(name="offline-check-monitor", daemon=True)
        self.root_pid = root_pid
        self.interval = interval
        self.stop_event = threading.Event()
        self.procs: dict[int, dict[str, Any]] = {}
        self.conns: dict[tuple, dict[str, Any]] = {}
        self.polls = 0
        self.errors = 0
        self.started = time.time()

    def _tree(self) -> dict[int, psutil.Process]:
        out: dict[int, psutil.Process] = {}
        try:
            root = psutil.Process(self.root_pid)
            out[root.pid] = root
            for c in root.children(recursive=True):
                out[c.pid] = c
        except psutil.Error:
            pass
        return out

    def _note_proc(self, p: psutil.Process) -> None:
        if p.pid in self.procs:
            return
        info: dict[str, Any] = {"pid": p.pid, "first_seen": round(time.time() - self.started, 2)}
        try:
            info["name"] = p.name()
            info["create_time"] = p.create_time()
            info["ppid"] = p.ppid()
            cmd = p.cmdline()
            info["argc"] = len(cmd)
            if info["name"].lower() in ("msedge.exe", "chrome.exe"):
                info["offline_flags"] = all(any(a.startswith(f) for a in cmd) for f in EDGE_FLAGS) and any(
                    a.startswith("--disable-features=") and "msOneAuthWAM" in a for a in cmd)
                info["headless"] = any(a.startswith("--headless") for a in cmd)
                info["type"] = next((a.split("=", 1)[1] for a in cmd if a.startswith("--type=")), "browser")
            if info["name"].lower().startswith("llama-server"):
                info["download_flags"] = [a for a in cmd if a in ("-hf", "--hf-repo", "-mu", "--model-url", "-dr",
                                                                   "--docker-repo", "--rpc")]
                try:
                    info["llama_offline_env"] = p.environ().get("LLAMA_ARG_OFFLINE")
                except psutil.Error:
                    info["llama_offline_env"] = None
        except psutil.Error:
            info.setdefault("name", "?")
        self.procs[p.pid] = info

    def _orphan_of_tree(self, pid: int | None) -> bool:
        """A process seen earlier in the tree whose parent has ended (Windows does not re-parent it)."""
        info = self.procs.get(pid or -1)
        if not info or "create_time" not in info:
            return False
        try:
            return abs(psutil.Process(pid).create_time() - info["create_time"]) < 0.01
        except psutil.Error:
            return False

    def run(self) -> None:
        while not self.stop_event.is_set():
            t0 = time.perf_counter()
            tree = self._tree()
            for p in tree.values():
                self._note_proc(p)
            try:
                table = psutil.net_connections(kind="inet")
            except psutil.Error:
                self.errors += 1
                table = []
            for c in table:
                if c.pid not in tree and not self._orphan_of_tree(c.pid):
                    continue
                kind = "udp" if c.type == socket.SOCK_DGRAM else "tcp"
                laddr = [c.laddr.ip, c.laddr.port] if c.laddr else None
                raddr = [c.raddr.ip, c.raddr.port] if c.raddr else None
                key = (c.pid, kind, tuple(laddr or ()), tuple(raddr or ()), c.status)
                row = self.conns.get(key)
                if row is None:
                    row = self.conns[key] = {
                        "pid": c.pid, "process": self.procs.get(c.pid, {}).get("name", "?"), "type": kind,
                        "laddr": laddr, "raddr": raddr, "status": c.status, "first_seen": round(time.time() - self.started, 2),
                        "polls": 0,
                    }
                    row["class"] = classify(row)
                row["polls"] += 1
            self.polls += 1
            self.stop_event.wait(max(0.0, self.interval - (time.perf_counter() - t0)))

    def stop(self) -> None:
        self.stop_event.set()
        self.join(timeout=5)


def _wait_health(base: str, token: str, proc: subprocess.Popen, timeout: float = 90) -> None:
    deadline = time.time() + timeout
    with httpx.Client(trust_env=False, timeout=3) as c:
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError("앱이 시작 직후 끝났습니다.")
            try:
                if c.get(f"{base}/api/health", headers={"X-DA-Token": token}).json().get("ok"):
                    return
            except (httpx.HTTPError, ValueError):
                pass
            time.sleep(0.3)
    raise RuntimeError("앱이 제시간에 응답하지 않았습니다.")


def _wait_model(client: httpx.Client, timeout: float) -> dict[str, Any]:
    deadline = time.time() + timeout
    st: dict[str, Any] = {}
    while time.time() < deadline:
        st = client.get("/api/model/status").json()
        if st.get("state") in ("ready", "not_installed", "blocked", "error", "offline"):
            if st.get("state") != "offline" or not st.get("managed"):
                break
        time.sleep(1.0)
    return st


def _stop_tree(proc: subprocess.Popen, monitor: TreeMonitor) -> list[str]:
    """Stop the app we started: CTRL_BREAK first (uvicorn shuts down, the model server stops),
    then only the processes of this tree that are still alive, by PID and creation time."""
    notes: list[str] = []
    if proc.poll() is None:
        try:
            proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
            proc.wait(timeout=25)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            notes.append("정상 종료 신호에 응답하지 않아 시작한 프로세스를 끝냈습니다.")
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    time.sleep(1.0)
    for pid, info in monitor.procs.items():
        if pid == proc.pid or "create_time" not in info:
            continue
        try:
            p = psutil.Process(pid)
            if abs(p.create_time() - info["create_time"]) < 0.01:  # still the same process we saw in our tree
                p.terminate()
                notes.append(f"남아 있던 하위 프로세스 {info.get('name')}({pid})를 끝냈습니다.")
        except psutil.Error:
            pass
    return notes


def run(args: argparse.Namespace) -> dict[str, Any]:
    netguard.install()  # the checker itself talks to 127.0.0.1 only
    work = Path(tempfile.mkdtemp(prefix="da_offline_check_"))
    home = work / "home"
    token = secrets.token_urlsafe(24)
    port = args.port
    base = f"http://127.0.0.1:{port}"
    env = {**os.environ, "DOCASSIST_HOME": str(home), "DOCASSIST_PORT": str(port), "DOCASSIST_TOKEN": token,
           "PYTHONUNBUFFERED": "1", "DOCASSIST_INBOX": str(home / "inbox")}
    env["DOCASSIST_MODEL_AUTOSTART"] = "0" if args.no_model else "1"
    if args.exe:
        cmd, cwd, target = [str(Path(args.exe).resolve()), "--no-browser"], str(Path(args.exe).resolve().parent), "exe"
    else:
        cmd, cwd, target = [sys.executable, "-m", "docassist", "--no-browser"], str(ROOT), "dev"
    log = open(work / "app.log", "wb")
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    t_start = time.time()
    print(f"앱을 시작합니다 ({target}, 127.0.0.1:{port}) ...", flush=True)
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
    monitor = TreeMonitor(proc.pid, args.interval)
    monitor.start()
    R = selftest.Runner()
    report: dict[str, Any] = {"kind": "docassist-offline-check", "target": target, "command": [Path(cmd[0]).name, *cmd[1:]],
                              "started": time.strftime("%Y-%m-%d %H:%M:%S"), "interval": args.interval,
                              "host": platform.platform(), "python": platform.python_version()}
    stop_notes: list[str] = []
    try:
        _wait_health(base, token, proc)
        with httpx.Client(base_url=base, headers={"X-DA-Token": token}, trust_env=False, timeout=600) as client:
            model = {"state": "skipped", "used": False}
            if not args.no_model:
                print("판정 모델을 기다립니다 ...", flush=True)
                st = _wait_model(client, args.model_timeout)
                model = {"state": st.get("state"), "used": st.get("state") == "ready", "message": st.get("message"),
                         "name": st.get("model_name"), "url": st.get("url")}
            report["model"] = model
            expected = selftest.EXPECTED_MODEL if model["used"] else selftest.EXPECTED_NO_MODEL
            print("업무 흐름을 실행합니다 ...", flush=True)
            ctx: dict[str, Any] = {}
            R.step("samples", "가상 사례 자료 확인", lambda: selftest._samples_step(ctx))  # noqa: SLF001
            if "samples" in ctx:
                selftest._workflow(R, client, ctx, expected)  # noqa: SLF001
            guard_before = client.get("/api/netguard").json()
            report["guard_before_probe"] = {"installed": guard_before["installed"],
                                            "blocked_total": guard_before["blocked_total"]}
            print("일부러 외부 접속을 시도합니다(앱 안에서 차단되어야 함) ...", flush=True)
            probe = client.post("/api/netguard/probe").json()
            report["attempts"] = probe.get("results", [])
            R.steps.append({"id": "probes", "title": "일부러 시도한 외부 접속 차단(앱 프로세스 안)", "ok": bool(probe.get("ok")),
                            "seconds": 0, "summary": f"{len(report['attempts'])}건 · 모두 차단" if probe.get("ok")
                            else "차단되지 않은 시도가 있습니다"})
            time.sleep(max(1.0, args.interval * 5))  # let the monitor see the tree after the attempts
            status = client.get("/api/netguard").json()
            report["blocked"] = status["recent"]
            report["blocked_total"] = status["blocked_total"]
            report["children"] = status["children"]
    except Exception as e:  # noqa: BLE001
        R.steps.append({"id": "run", "title": "관찰 실행", "ok": False, "seconds": 0,
                        "summary": f"끝까지 진행하지 못했습니다: {e}"})
    finally:
        stop_notes = _stop_tree(proc, monitor)
        monitor.stop()
        log.close()
    report["stop_notes"] = stop_notes
    report["seconds"] = round(time.time() - t_start, 1)
    report["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    report["steps"], report["expected"] = R.steps, R.expected
    report["processes"] = sorted(monitor.procs.values(), key=lambda p: p["first_seen"])
    report["connections"] = sorted(monitor.conns.values(), key=lambda c: c["first_seen"])
    report["polls"] = monitor.polls
    bad = [c for c in report["connections"] if c["class"] in ("external", "lan_listen")]
    report["external_endpoints"] = bad
    report["udp_any"] = [c for c in report["connections"] if c["class"] == "udp_any"]
    edges = [p for p in report["processes"] if p.get("name", "").lower() == "msedge.exe" and p.get("type") == "browser"]
    report["edge_offline_flags"] = all(p.get("offline_flags") for p in edges) if edges else None
    failed = [s["title"] for s in R.steps if not s["ok"]] + [e["what"] for e in R.expected if not e["ok"]]
    if bad:
        failed.append(f"이 PC 밖 주소와의 연결 {len(bad)}건")
    if report["edge_offline_flags"] is False:
        failed.append("Edge 실행 옵션")
    if any(p.get("download_flags") for p in report["processes"]):
        failed.append("llama-server 내려받기 옵션")
    report["ok"] = not failed
    remote = sorted({f"{c['raddr'][0]}:{c['raddr'][1]}" for c in report["connections"] if c.get("raddr")})
    report["remote_endpoints"] = remote
    if report["ok"]:
        report["conclusion"] = (f"결론: 통과 · 관찰한 연결 {len(report['connections'])}건이 모두 이 PC(127.0.0.1) 안이었고, "
                                f"일부러 시도한 외부 접속 {len(report.get('attempts', []))}건은 앱 안에서 모두 차단·기록되었습니다.")
    else:
        report["conclusion"] = f"결론: 확인 필요 · {', '.join(failed)}. 이 기록을 담당자에게 전달하세요."
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    else:
        report["work_dir"] = str(work)
    return report


CLASS_KO = {"ok": "이 PC 안", "external": "이 PC 밖", "lan_listen": "외부 대기", "udp_any": "UDP 모든 주소"}


def _addr(a: list | None) -> str:
    if not a:
        return ""
    return f"[{a[0]}]:{a[1]}" if ":" in str(a[0]) else f"{a[0]}:{a[1]}"


def render_markdown(r: dict[str, Any]) -> str:
    md = selftest._md_cell  # noqa: SLF001
    L = ["# 외부통신 시험기록 · 서류 검토 보조(DocAssist) 관찰 실행", ""]
    L.append(f"- 실행: {r['started']} ~ {r['finished']} ({r['seconds']}초) · 대상 {'배포본(exe)' if r['target'] == 'exe' else '개발 실행'}")
    L.append(f"- 판정: **{'통과' if r['ok'] else '확인 필요'}**")
    L.append(f"- 방법: 앱과 그 하위 프로세스 전체(python, node, llama-server, Edge)의 연결 목록을 "
             f"{int(r['interval'] * 1000)}ms마다 {r['polls']}회 읽어 모든 상대 주소를 기록했습니다.")
    model = r.get("model") or {}
    L.append(f"- 판정 모델: {'사용' if model.get('used') else '사용하지 않음'} {md(model.get('message') or '')}")
    L.append("- 자료: 가상 사례(2026-0731, 2026-0802, 보완자료)만 썼습니다.")
    L += ["", "## 관찰한 상대 주소", ""]
    if r["remote_endpoints"]:
        L.append("연결 상대 주소: " + ", ".join(f"`{x}`" for x in r["remote_endpoints"]))
    L.append("")
    L.append(f"이 PC 밖 주소와의 연결: **{len(r['external_endpoints'])}건**")
    L += ["", "| 프로세스 | 종류 | 내 주소 | 상대 주소 | 상태 | 분류 | 처음 본 시점 |", "|---|---|---|---|---|---|---|"]
    for c in r["connections"][:200]:
        L.append(f"| {md(c['process'])}({c['pid']}) | {c['type']} | {_addr(c['laddr'])} | {_addr(c['raddr'])} | "
                 f"{c['status']} | {CLASS_KO.get(c['class'], c['class'])} | {c['first_seen']}초 |")
    if len(r["connections"]) > 200:
        L.append(f"| … | | | | | | 나머지 {len(r['connections']) - 200}건은 JSON에 있습니다 |")
    L += ["", "## 관찰한 프로세스", "", "| 프로세스 | PID | 상위 PID | 처음 본 시점 | 비고 |", "|---|---|---|---|---|"]
    for p in r["processes"]:
        note = ""
        if "offline_flags" in p:
            note = f"Edge {p.get('type')} · 네트워크 차단 옵션 {'있음' if p['offline_flags'] else '없음'}"
            if p.get("type") != "browser":
                note += "(하위 프로세스는 브라우저 본체의 설정을 따름)"
        if "download_flags" in p:
            note = (f"내려받기 옵션 {'없음' if not p['download_flags'] else ', '.join(p['download_flags'])} · "
                    f"LLAMA_ARG_OFFLINE={p.get('llama_offline_env') or '없음'}")
        L.append(f"| {md(p.get('name'))} | {p['pid']} | {p.get('ppid', '')} | {p['first_seen']}초 | {note} |")
    L += ["", "## 업무 흐름 단계", "", "| 단계 | 결과 | 걸린 시간 | 내용 |", "|---|---|---|---|"]
    for s in r["steps"]:
        L.append(f"| {md(s['title'])} | {'통과' if s['ok'] else '실패'} | {s.get('seconds', 0)}초 | {md(s.get('summary'))} |")
    if r.get("expected"):
        L += ["", "| 대상 | 기대 | 실제 | 결과 |", "|---|---|---|---|"]
        for e in r["expected"]:
            L.append(f"| {md(e['what'])} | {e['expected_text']} | {e['actual_text']} | {'일치' if e['ok'] else '다름'} |")
    L += ["", "## 일부러 시도한 외부 접속 (앱 프로세스 안에서 실행)", "", "| 시도 | 대상 | 결과 |", "|---|---|---|"]
    for a in r.get("attempts", []):
        L.append(f"| {md(a.get('title', a['name']))} | {md(a.get('target'))} | {'차단' if a.get('result') == 'blocked' else md(a.get('result'))} |")
    L += ["", f"## 앱의 차단 기록 (총 {r.get('blocked_total', 0)}건)", "", "| 시각 | 종류 | 대상 | 호출 위치 |", "|---|---|---|---|"]
    for b in r.get("blocked", [])[:50]:
        L.append(f"| {b['time']} | {md(b['kind'])} | {md(b['target'])} | {md(b.get('caller'))} |")
    L += ["", "## 이 관찰의 한계", "",
          f"- 연결 목록은 {int(r['interval'] * 1000)}ms마다 읽습니다. 그보다 짧게 열렸다 닫힌 연결은 놓칠 수 있습니다. "
          "앱 안의 차단 장치가 모든 외부 시도를 연결 전에 막고 기록하므로, 이 관찰은 그 결과를 운영체제 쪽에서 한 번 더 확인하는 역할입니다.",
          "- 이름 조회(DNS)는 Windows의 DNS Client 서비스가 대신 보내므로 프로세스별 연결 목록에 나타나지 않습니다. "
          "앱과 문서 엔진은 이름 조회 자체를 프로그램 안에서 막고 기록합니다.",
          "- Microsoft Edge는 자체 내부 서비스(업데이트·동기화 등)를 갖고 있습니다. 문서 엔진이 Edge를 띄울 때 "
          "주소 해석 차단·차단용 프록시·백그라운드 통신 끄기 옵션을 붙이고, 그 옵션이 붙었는지 위 프로세스 표에서 확인합니다.",
          "- 같은 PC에서 도는 다른 프로그램(예: 프록시)이 대신 밖으로 내보내는 경우는 이 앱의 프로세스가 아니어서 보이지 않습니다. "
          "앱은 시작할 때 프록시 환경 변수를 지웁니다.",
          "- 네트워크 자체가 없는 상태의 최종 확인은 Windows 샌드박스 실행(tools/sandbox_offline.py)으로 합니다.",
          "", "## 결론", "", r["conclusion"], ""]
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="외부통신 시험(관찰 실행)")
    ap.add_argument("--exe", help="배포본 DocAssist.exe 경로 (없으면 개발 실행)")
    ap.add_argument("--port", type=int, default=8811)
    ap.add_argument("--out", default=".", help="기록을 저장할 폴더")
    ap.add_argument("--interval", type=float, default=0.15, help="연결 목록을 읽는 간격(초)")
    ap.add_argument("--no-model", action="store_true")
    ap.add_argument("--model-timeout", type=float, default=240.0)
    ap.add_argument("--keep", action="store_true", help="임시 작업 폴더를 지우지 않음")
    args = ap.parse_args(argv)
    report = run(args)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M")
    md = out / f"외부통신_시험기록_{stamp}.md"
    md.write_text(render_markdown(report), encoding="utf-8")
    (out / f"외부통신_시험기록_{stamp}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str),
                                                    encoding="utf-8")
    print(report["conclusion"])
    print(f"기록: {md}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
