"""Self-test (자가점검): the whole workflow on the bundled fictional samples, then deliberate external
connection attempts that must all be refused inside this program.

    python -m docassist.selftest [--out DIR] [--no-model] [--require-model]
    DocAssist.exe self-test [--out DIR]          (the launcher dispatches here)

It runs in-process and headless: the app is driven through its HTTP API with an in-process client
(no browser, no listening socket), on a temporary data folder that is deleted afterwards. The
reviewer's own data folder is never opened. Written for 전산 담당자 to run on any PC with the network
cable unplugged; the report (Korean markdown + JSON) lands in --out (default
./자가점검_결과_<yyyymmdd_HHMM>). Exit code 0 only when every step and every expected outcome passed.

Steps: ingest -> judge (local model when available) -> evidence search -> reviewer decision on each
판단 유보 item (kept 판단 유보 with a note: the confirm gate asks for one) -> opinion draft / edit /
confirm / export HWPX + PDF -> supplement re-review -> autofill API on the fictional mock form ->
pairing code -> deliberate external attempts (netguard.probe_all) -> audit records.
"""

from __future__ import annotations

import argparse
import html.parser
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from . import __version__, config, netguard

SAMPLE_NAMES = {
    "case_0731": "제출서류_2026-0731.zip",
    "case_0802": "제출서류_2026-0802.zip",
    "supplement_0731": "추가제출_2026-0731.zip",
}
# Expected verdict counts for the fictional cases (docs/ARCHITECTURE.md, README).
EXPECTED_MODEL = {
    "0731": {"met": 11, "mismatch": 1, "supplement": 1, "defer": 1},
    "0802": {"met": 14, "mismatch": 0, "supplement": 0, "defer": 0},
    "0731_after": {"met": 13, "mismatch": 0, "supplement": 0, "defer": 1},
}
# Without a model the model-judged items stay 판단 유보 («판정 모델 미연결»), except where a code-first
# guard decides alone (0802: the night-programme item has no night event, so it is met by code).
EXPECTED_NO_MODEL = {
    "0731": {"met": 9, "mismatch": 1, "supplement": 1, "defer": 3},
    "0802": {"met": 12, "mismatch": 0, "supplement": 0, "defer": 2},
    "0731_after": {"met": 11, "mismatch": 0, "supplement": 0, "defer": 3},
}
VERDICT_KO = {"met": "충족", "mismatch": "불일치", "supplement": "보완 필요", "defer": "판단 유보"}
EXTENSION_ORIGIN = "chrome-extension://" + "abcdefghijklmnop" * 2  # fictional extension id


def _say(msg: str) -> None:
    try:
        print(msg, flush=True)
    except (OSError, UnicodeEncodeError):  # a console without Korean glyphs must not stop the test
        pass


def _counts_text(c: dict[str, int]) -> str:
    return " · ".join(f"{VERDICT_KO[k]} {c.get(k, 0)}" for k in ("met", "mismatch", "supplement", "defer"))


class StepFailed(Exception):
    """A step's check did not hold. The message is Korean and says what was seen."""


class Runner:
    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []
        self.expected: list[dict[str, Any]] = []

    def step(self, sid: str, title: str, fn: Callable[[], str | tuple[str, dict[str, Any]]]) -> Any:
        _say(f"  - {title} ...")
        t0 = time.perf_counter()
        rec: dict[str, Any] = {"id": sid, "title": title}
        try:
            out = fn()
            summary, detail = (out, {}) if isinstance(out, str) else out
            rec.update(ok=True, summary=summary, detail=detail)
        except StepFailed as e:
            rec.update(ok=False, summary=str(e))
        except Exception as e:  # noqa: BLE001 - every failure becomes a report line
            rec.update(ok=False, summary="예상하지 못한 문제로 이 단계를 끝내지 못했습니다. 보고서 폴더를 담당자에게 전달하세요.",
                       error=type(e).__name__, trace=traceback.format_exc(limit=6)[-1500:])
        rec["seconds"] = round(time.perf_counter() - t0, 2)
        self.steps.append(rec)
        _say(f"    {'통과' if rec['ok'] else '실패'} · {rec['summary']} ({rec['seconds']}초)")
        return rec

    def expect(self, what: str, expected: dict[str, int], actual: dict[str, int]) -> bool:
        ok = all(int(actual.get(k, 0)) == v for k, v in expected.items())
        self.expected.append({"what": what, "expected": expected, "actual": {k: actual.get(k, 0) for k in expected},
                              "expected_text": _counts_text(expected), "actual_text": _counts_text(actual), "ok": ok})
        return ok


# ---- helpers -----------------------------------------------------------------------------------

def _need(cond: bool, msg: str) -> None:
    if not cond:
        raise StepFailed(msg)


def _json(resp) -> Any:  # noqa: ANN001 - httpx.Response
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code >= 400:
        msg = body.get("error") if isinstance(body, dict) else None
        raise StepFailed(f"요청이 거절되었습니다({resp.status_code}): {msg or '응답 없음'}")
    return body


def find_samples() -> dict[str, Path]:
    """Bundled fictional bundles; in development build them when missing."""
    out = config.APP_ROOT / "samples" / "out"
    found = {k: out / v for k, v in SAMPLE_NAMES.items()}
    if all(p.is_file() for p in found.values()):
        return found
    if getattr(sys, "frozen", False):
        raise StepFailed("가상 사례 자료(samples/out)가 배포본에 없습니다. 배포본을 다시 받아 설치하세요.")
    from samples import make_samples  # development only (needs PyMuPDF)

    built = make_samples.build()
    return {k: Path(built[k]) for k in SAMPLE_NAMES}


class _FormScan(html.parser.HTMLParser):
    """Read the fictional mock form like the side panel does: controls with their labels."""

    def __init__(self) -> None:
        super().__init__()
        self.title = ""
        self.signature = ""
        self.labels: dict[str, str] = {}
        self.controls: list[dict[str, Any]] = []
        self._in_title = False
        self._label_for: str | None = None
        self._label_text: list[str] = []
        self._legend: list[str] | None = None
        self._last_legend = ""
        self._select: dict[str, Any] | None = None
        self._option: dict[str, str] | None = None
        self._wrap_label = False  # <label><input type=radio>텍스트</label>
        self._radio: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs_list}
        if tag == "title":
            self._in_title = True
        elif tag == "meta" and a.get("name") == "da-form":
            self.signature = a.get("content", "")
        elif tag == "label" and a.get("for"):
            self._label_for, self._label_text = a["for"], []
        elif tag == "label":
            self._wrap_label = True
        elif tag == "legend":
            self._legend = []
        elif tag in ("input", "select", "textarea"):
            ctl = {"tag": tag, "id": a.get("id", ""), "name": a.get("name", ""),
                   "type": (a.get("type") or ("select" if tag == "select" else "text")).lower(),
                   "placeholder": a.get("placeholder", ""), "autocomplete": a.get("autocomplete", ""),
                   "aria": a.get("aria-label", ""), "value": a.get("value", ""), "legend": self._last_legend,
                   "options": [], "text": ""}
            self.controls.append(ctl)
            if tag == "select":
                self._select = ctl
            if self._wrap_label and ctl["type"] in ("radio", "checkbox"):
                self._radio = ctl
        elif tag == "option" and self._select is not None:
            self._option = {"value": a.get("value", ""), "text": ""}

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag == "label" and self._label_for is not None:
            self.labels[self._label_for] = "".join(self._label_text).strip()
            self._label_for = None
        elif tag == "label":
            self._wrap_label, self._radio = False, None
        elif tag == "legend" and self._legend is not None:
            self._last_legend = "".join(self._legend).strip()
            self._legend = None
        elif tag == "option" and self._option is not None and self._select is not None:
            self._select["options"].append(self._option)
            self._option = None
        elif tag == "select":
            self._select = None
        elif tag == "fieldset":
            self._last_legend = ""

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if self._label_for is not None:
            self._label_text.append(data)
        if self._legend is not None:
            self._legend.append(data)
        if self._option is not None:
            self._option["text"] += data.strip()
        if self._radio is not None:
            self._radio["text"] += data.strip()

    def page(self, url: str) -> dict[str, Any]:
        fields, radios = [], {}
        for c in self.controls:
            if c["type"] in ("submit", "button", "hidden", "reset"):
                continue
            if c["type"] == "radio":
                g = radios.setdefault(c["name"], {"selector": f'input[name="{c["name"]}"]', "label": c["legend"],
                                                  "name": c["name"], "id": "", "type": "radio", "tag": "input",
                                                  "options": []})
                g["options"].append({"value": c["value"], "text": c["text"] or c["value"]})
                continue
            label = self.labels.get(c["id"]) or c["aria"] or c["placeholder"] or c["text"] or c["name"]
            fields.append({"selector": f"#{c['id']}" if c["id"] else f'[name="{c["name"]}"]', "label": label,
                           "name": c["name"], "id": c["id"], "type": "select" if c["tag"] == "select" else c["type"],
                           "tag": c["tag"], "placeholder": c["placeholder"], "autocomplete": c["autocomplete"],
                           "options": c["options"]})
        return {"url": url, "title": self.title.strip(), "signature": self.signature,
                "fields": fields + list(radios.values())}


def _environment() -> dict[str, Any]:
    from . import kordoc_bridge, model_server, opinion

    env: dict[str, Any] = {
        "app_version": __version__,
        "frozen": bool(getattr(sys, "frozen", False)),
        "python": platform.python_version(),
        "windows": platform.platform(),
        "machine": platform.machine(),
    }
    try:
        p = subprocess.run(kordoc_bridge.node_command(["--version"]), capture_output=True, text=True, timeout=30)
        env["node"] = p.stdout.strip()
        env["kordoc"] = kordoc_bridge.run_cli(["--version"], timeout=60).stdout.strip()
    except Exception:  # noqa: BLE001
        env.setdefault("node", "")
        env.setdefault("kordoc", "")
    env["node_guard"] = kordoc_bridge.guard_path().is_file()
    edge = Path(opinion.EDGE)
    env["edge"] = ""
    if edge.is_file():
        vers = sorted((d.name for d in edge.parent.iterdir() if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", d.name)),
                      key=lambda v: [int(x) for x in v.split(".")])
        env["edge"] = vers[-1] if vers else "설치됨"
    binary, model = model_server.find_binary(), model_server.find_model()
    env["llama_server"] = binary.parent.name if binary else ""
    env["model_file"] = model.name if model else ""
    if binary:
        try:
            p = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=30,
                               cwd=str(binary.parent), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            m = re.search(r"version:\s*(\S+(?:\s*\([0-9a-f]+\))?)", (p.stdout or "") + (p.stderr or ""))
            env["llama_server_version"] = m.group(1) if m else ""
        except Exception:  # noqa: BLE001
            env["llama_server_version"] = ""
    return env


def _start_model(timeout: float) -> dict[str, Any]:
    from . import llm, model_server

    info: dict[str, Any] = {"used": False, "started_here": False, "state": "", "name": ""}
    st = model_server.manager.start()
    info["started_here"] = bool(st.get("managed"))
    info["name"] = st.get("model_name") or ""
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = model_server.manager.status()
        if st["state"] in ("ready", "not_installed", "blocked", "error"):
            break
        if st["state"] == "offline" and not model_server.manager.managed:
            break
        time.sleep(1.0)
    info["state"] = st["state"]
    info["message"] = st.get("message", "")
    info["url"] = st.get("url", "")
    info["used"] = st["state"] == "ready"
    try:
        llm.get_client().reset()
    except Exception:  # noqa: BLE001
        pass
    return info


# ---- the run -------------------------------------------------------------------------------------

def run(out_dir: Path, use_model: bool = True, require_model: bool = False, model_timeout: float = 240.0) -> dict[str, Any]:
    from fastapi.testclient import TestClient

    from . import judge, model_server
    from .app import create_app

    netguard.install()
    guard_start = netguard.status()["blocked_total"]
    started = time.time()
    R = Runner()
    report: dict[str, Any] = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": "docassist-selftest"}

    prev_settings = config._settings  # noqa: SLF001
    saved_env = {k: os.environ.pop(k) for k in ("DOCASSIST_INBOX",) if k in os.environ}
    tmp = Path(tempfile.mkdtemp(prefix="da_selftest_"))
    s = config.Settings(home=tmp / "home", token=secrets.token_urlsafe(24))
    config.set_settings(s)
    judge.load_criteria.cache_clear()
    model_info: dict[str, Any] = {"used": False, "state": "skipped", "name": ""}
    try:
        _say("[1/4] 환경 확인")
        R.step("environment", "실행 환경 확인", lambda: _env_step(report))
        if use_model:
            _say("[2/4] 판정 모델 준비 (이 PC 안에서만 동작)")
            model_info = _start_model(model_timeout)
            _say(f"    판정 모델: {'사용' if model_info['used'] else '사용하지 않음'} · {model_info.get('message', '')}")
        report["model"] = model_info
        expected = EXPECTED_MODEL if model_info["used"] else EXPECTED_NO_MODEL
        if require_model and not model_info["used"]:
            R.steps.append({"id": "model", "title": "판정 모델 연결", "ok": False, "seconds": 0,
                            "summary": "판정 모델을 쓰지 못했습니다. models 폴더의 GGUF 파일과 vendor/llama 폴더를 확인하세요."})

        _say("[3/4] 업무 흐름 점검 (가상 사례)")
        client = TestClient(create_app())
        client.headers["X-DA-Token"] = s.token
        ctx: dict[str, Any] = {"guard_start": guard_start}
        R.step("samples", "가상 사례 자료 확인", lambda: _samples_step(ctx))
        if "samples" in ctx:
            _workflow(R, client, ctx, expected)

        _say("[4/4] 외부 접속 차단 점검 (일부러 외부 접속을 시도해 차단되는지 확인)")
        R.step("netguard", "외부 접속 차단 장치", lambda: _guard_step(ctx))
        R.step("probes", "일부러 시도한 외부 접속 차단", lambda: _probe_step(ctx))
        R.step("records", "차단 기록 저장(감사 기록·로그 파일)", lambda: _records_step(ctx, s))
        report["attempts"] = ctx.get("probes", [])
    finally:
        if model_server.manager.managed:
            model_server.manager.stop()
        config.set_settings(prev_settings)  # type: ignore[arg-type]
        judge.load_criteria.cache_clear()
        os.environ.update(saved_env)
        shutil.rmtree(tmp, ignore_errors=True)

    st = netguard.status()
    report["steps"] = R.steps
    report["expected"] = R.expected
    mine = max(0, st["blocked_total"] - guard_start)  # this run only (the counter is process-wide)
    report["blocked"] = st["recent"][:mine]
    report["blocked_total"] = mine
    report["children"] = st["children"]
    report["seconds"] = round(time.time() - started, 1)
    report["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    failed = [x["title"] for x in R.steps if not x["ok"]] + [x["what"] for x in R.expected if not x["ok"]]
    report["ok"] = not failed
    n_attempts = len(report.get("attempts", []))
    if report["ok"]:
        report["conclusion"] = (f"결론: 통과 · 업무 흐름 전체가 이 PC 안에서 끝났고, 일부러 시도한 외부 접속 "
                                f"{n_attempts}건은 모두 프로그램 안에서 차단되어 기록되었습니다.")
    else:
        report["conclusion"] = (f"결론: 확인 필요 · 통과하지 못한 항목: {', '.join(failed)}. "
                                "이 보고서 폴더를 담당자에게 전달하세요.")
    return report


def _env_step(report: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    env = _environment()
    report["environment"] = env
    _need(bool(env.get("kordoc")), "문서 엔진(kordoc)을 실행하지 못했습니다. 배포본의 vendor 폴더를 확인하세요.")
    _need(bool(env.get("node_guard")), "문서 엔진 차단 장치 파일이 없습니다. 배포본을 다시 받아 설치하세요.")
    return f"문서 엔진 {env.get('kordoc')} · node {env.get('node')} · Edge {env.get('edge') or '없음'}", env


def _samples_step(ctx: dict[str, Any]) -> str:
    ctx["samples"] = find_samples()
    return ", ".join(p.name for p in ctx["samples"].values())


def _upload(client, url: str, path: Path):  # noqa: ANN001
    with open(path, "rb") as f:
        return client.post(url, files=[("files", (path.name, f, "application/zip"))])


def _summary(client, cid: str) -> dict[str, Any]:  # noqa: ANN001
    return _json(client.get(f"/api/cases/{cid}"))


DECIDE_TIMEOUT_S = 600   # the running app judges model items in the background (10-35 s per case on a CPU)


def _decided(client, cid: str, timeout: float = DECIDE_TIMEOUT_S, poll: float = 0.5) -> dict[str, Any]:  # noqa: ANN001
    """GET /api/cases/{cid} once no item is 판정 중 any more. The app started by tools/offline_check.py judges
    model items in the background, so counts and the opinion are read only after that has finished (the
    in-process self-test is synchronous: the first read already has every item decided)."""
    end = time.monotonic() + timeout
    while True:
        data = _summary(client, cid)
        if not any(j.get("pending") for j in data.get("judgments") or []):
            return data
        if time.monotonic() >= end:
            raise StepFailed(f"판정 모델이 {int(timeout)}초 안에 판정을 마치지 못했습니다(판정 중 "
                             f"{data['summary'].get('unfinished', 0)}건). 판정 모델 상태를 확인한 뒤 다시 점검하세요.")
        time.sleep(poll)


DECISION_NOTE = "자가점검: 원문 확인 · 판단 유보 유지"


def _decide_deferred(client, cid: str, note: str = DECISION_NOTE) -> int:  # noqa: ANN001
    """Record a reviewer decision on every 판단 유보 item without one (the opinion's confirm gate asks for it).
    The decision keeps 판단 유보 with a note, so the verdict counts the self-test expects stay the same."""
    n = 0
    for j in _summary(client, cid)["judgments"]:
        if j["verdict"] == "defer" and not (j.get("override") or {}).get("verdict"):
            _json(client.post(f"/api/judgments/{j['id']}/override", json={"verdict": "defer", "note": note}))
            n += 1
    return n


def _workflow(R: Runner, client, ctx: dict[str, Any], expected: dict[str, dict[str, int]]) -> None:  # noqa: ANN001
    smp = ctx["samples"]

    def ingest_0731() -> str:
        cid = _json(_upload(client, "/api/ingest", smp["case_0731"]))["case_ids"][0]
        ctx["c0731"] = cid
        data = _decided(client, cid)  # every item decided (the running app judges model items afterwards)
        missing = [m["doc_type"] for m in data["missing_docs"]]
        ctx["0731_before"] = data["summary"]
        _need(len(data["documents"]) == 5, f"서류 {len(data['documents'])}개를 읽었습니다(기대 5개).")
        _need(missing == ["qualification"], f"빠진 서류 판정이 다릅니다: {missing}")
        return f"서류 {len(data['documents'])}개 · 빠진 서류: 교육 이수 확인서 · {_counts_text(data['summary'])}"

    def ingest_0802() -> str:
        cid = _json(_upload(client, "/api/ingest", smp["case_0802"]))["case_ids"][0]
        ctx["c0802"] = cid
        data = _decided(client, cid)
        ctx["0802"] = data["summary"]
        _need(not data["missing_docs"], "빠진 서류가 없어야 하는데 있다고 판정했습니다.")
        return f"서류 {len(data['documents'])}개 · {_counts_text(data['summary'])}"

    def judged() -> str:
        a = R.expect("2026-0731 판정", expected["0731"], ctx["0731_before"])
        b = R.expect("2026-0802 판정", expected["0802"], ctx["0802"])
        v = {j["item_id"]: j["verdict"] for j in _summary(client, ctx["c0731"])["judgments"]}
        _need(v.get("B-02") == "mismatch" and v.get("C-02") == "supplement",
              f"2026-0731 B-02·C-02 판정이 다릅니다: {v.get('B-02')}, {v.get('C-02')}")
        _need(a and b, "판정 결과가 기대와 다릅니다. 아래 «기대 결과와 비교»를 보세요.")
        return f"2026-0731 {_counts_text(ctx['0731_before'])} / 2026-0802 {_counts_text(ctx['0802'])}"

    R.step("ingest_0731", "자료 넣기 · 2026-0731 (분류·추출·색인·판정)", ingest_0731)
    if "c0731" not in ctx:
        return
    R.step("ingest_0802", "자료 넣기 · 2026-0802", ingest_0802)
    if "c0802" in ctx:
        R.step("judge", "기준 판정 결과", judged)
    cid = ctx["c0731"]

    def search() -> str:
        items = _json(client.get("/api/search", params={"case_id": cid, "q": "보험 기간", "k": 5}))["results"]
        _need(bool(items), "근거를 찾지 못했습니다.")
        first = items[0]
        _need(bool(first.get("filename")) and int(first.get("page") or 0) >= 1, "근거에 파일·쪽 위치가 없습니다.")
        return f"«보험 기간» 근거 {len(items)}건 · 첫 근거 {first['filename']} {first['page']}쪽"

    def opinion_flow() -> tuple[str, dict[str, Any]]:
        decided = _decide_deferred(client, cid)  # before the draft, so the draft states the decisions
        d = _json(client.post(f"/api/cases/{cid}/opinion/draft"))["opinion"]
        _need(bool(d and d["items"]), "의견 초안이 비어 있습니다.")
        items = [{k: it.get(k) for k in ("kind", "head", "body", "item_ids", "missing")} for it in d["items"]]
        items[0]["body"] = "자가점검 수정 · " + items[0]["body"]
        e = _json(client.put(f"/api/cases/{cid}/opinion",
                             json={"items": items, "base_version": d["version"], "actor": "자가점검"}))["opinion"]
        _need(e["version"] == d["version"] + 1, "수정본이 새 판으로 저장되지 않았습니다.")
        # like the screen: the fingerprint of the judgments the edited version was shown with (judge.seen_key)
        c = _json(client.post(f"/api/cases/{cid}/opinion/confirm",
                              json={"version": e["version"], "actor": "자가점검", "seen": e["seen"]}))
        ex = c.get("export") or {}
        _need(bool(ex.get("ok")), f"출력에 실패했습니다: {' / '.join(ex.get('errors') or ['원인 불명'])}")
        hwpx = client.get(ex["hwpx"]["url"])
        pdf = client.get(ex["pdf"]["url"])
        _need(hwpx.status_code == 200 and hwpx.content[:2] == b"PK", "HWPX 파일을 내려받지 못했습니다.")
        _need(pdf.status_code == 200 and pdf.content[:5] == b"%PDF-", "PDF 파일을 내려받지 못했습니다.")
        return (f"판단 유보 {decided}건 담당자 판단 기록 → 초안 {len(d['items'])}항목 → 수정 제{e['version']}판 → 확정 → "
                f"HWPX {len(hwpx.content) // 1024}KB · PDF {len(pdf.content) // 1024}KB",
                {"hwpx": ex["hwpx"]["name"], "pdf": ex["pdf"]["name"], "decided": decided})

    def supplement() -> str:
        res = _json(_upload(client, f"/api/cases/{cid}/supplement", smp["supplement_0731"]))
        resolved = sorted(x["item_id"] for x in res["judgments"]["resolved"])
        after = _decided(client, cid)  # the re-review is synchronous; this only guards the count check
        ok = R.expect("2026-0731 보완 후 판정", expected["0731_after"], after["summary"])
        _need("B-02" in resolved and "C-02" in resolved, f"보완 후 해소 항목이 다릅니다: {resolved}")
        _need(not after["missing_docs"], "보완 후에도 빠진 서류가 남아 있습니다.")
        _need(ok, "보완 후 판정 결과가 기대와 다릅니다.")
        return f"해소 {', '.join(resolved)} · 빠진 서류 0 · {_counts_text(after['summary'])}"

    def autofill() -> str:
        page = client.get("/mock/apply")
        _need(page.status_code == 200, "시험용 가상 신청 화면을 열지 못했습니다.")
        scan = _FormScan()
        scan.feed(page.text)
        form = scan.page("http://127.0.0.1/mock/apply")
        maps = _json(client.get("/api/autofill/fieldmaps"))
        # the map of the mock form, whatever its version (mock_v1, mock_v2, ...)
        mock_id = next((m["id"] for m in maps if str(m["id"]).startswith("mock_")), None)
        _need(mock_id is not None, "가상 화면 칸 대응표가 없습니다.")
        out = _json(client.post("/api/autofill/match", json={"case_id": cid, "page": form}))
        by = {r["selector"]: r for r in out["results"]}
        _need((out.get("fieldmap") or {}).get("id") == mock_id, "가상 화면을 알아보지 못했습니다.")
        _need(by.get("#ev_name", {}).get("value") == "한마음 가을 축제", "행사명 칸 값이 다릅니다.")
        _need(by.get("#manager_tel", {}).get("action") == "leave_empty", "개인정보 칸을 비워 두지 않았습니다.")
        for sel in ("#login_id", "#login_pw", "#agree_privacy"):
            _need(by.get(sel, {"action": "leave_empty"})["action"] == "leave_empty", f"보호 칸 {sel}을 건드렸습니다.")
        entries = [{"selector": r["selector"], "field_key": r.get("field_key"), "label": r.get("label", ""),
                    "value": str(r.get("value") or ""), "confidence": r.get("confidence"), "action": r["action"],
                    "status": "filled" if r["action"] == "fill" else "skipped", "note": r.get("note", "")}
                   for r in out["results"]]
        _json(client.post("/api/autofill/log", json={"case_id": cid, "page_url": form["url"], "fieldmap": mock_id,
                                                     "entries": entries}))
        log = _json(client.get("/api/autofill/log", params={"case_id": cid}))
        _need(bool(log), "입력 기록이 남지 않았습니다.")
        c = out["counts"]
        _need(c.get("filled", 0) >= 8, f"채운 칸이 {c.get('filled', 0)}개뿐입니다(기대 8개 이상).")
        return (f"칸 {c.get('total', 0)}개 · 채움 {c.get('filled', 0)}(확인 필요 {c.get('flag', 0)}) · "
                f"빈칸 {c.get('empty', 0)} · 첨부 없음 {c.get('no_attachment', 0)} · 보호 칸 {c.get('protected', 0)}개 제외 · "
                f"입력 기록 {len(log)}건")

    def pairing() -> str:
        code = _json(client.post("/api/autofill/pair-code"))["code"]
        _need(bool(re.fullmatch(r"\d{6}", str(code))), "연결 번호가 6자리 숫자가 아닙니다.")
        r = client.post("/pair", json={"code": code}, headers={"Origin": EXTENSION_ORIGIN, "X-DA-Token": ""})
        body = _json(r)
        _need(body.get("token") == client.headers.get("X-DA-Token"), "연결 번호로 접속 정보를 받지 못했습니다.")
        again = client.post("/pair", json={"code": code}, headers={"Origin": EXTENSION_ORIGIN, "X-DA-Token": ""})
        _need(again.status_code == 401, "한 번 쓴 연결 번호가 다시 통했습니다.")
        _need(body.get("engine", "").startswith("http://127.0.0.1:"), "연결 주소가 이 PC(127.0.0.1)가 아닙니다.")
        return "6자리 번호 발급 → 확장 연결 성공 → 같은 번호 재사용 거절"

    R.step("search", "근거 검색", search)
    R.step("opinion", "검토 의견 초안·수정·확정·출력(HWPX·PDF)", opinion_flow)
    R.step("supplement", "보완자료 재검토(전후 비교)", supplement)
    R.step("autofill", "자동 채우기 API · 시험용 가상 화면", autofill)
    R.step("pairing", "확장 연결 번호", pairing)


def _guard_step(ctx: dict[str, Any]) -> str:
    st = netguard.status()
    ctx["guard_before"] = st["blocked_total"]
    during = st["blocked_total"] - ctx.get("guard_start", 0)  # the counter is process-wide
    _need(st["installed"], "외부 접속 차단 장치가 켜지지 않았습니다. 프로그램을 다시 실행하세요.")
    _need(during == 0, f"업무 흐름 중에 외부 접속 시도가 {during}건 있었습니다(모두 차단됨). "
                       "보고서의 차단 기록을 담당자에게 전달하세요.")
    kids = ", ".join(sorted({c["program"] for c in st["children"]})) or "없음"
    return f"켜짐 · 업무 흐름 중 외부 접속 시도 0건 · 실행된 보조 프로그램: {kids}"


def _probe_step(ctx: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    rows = netguard.probe_all()
    ctx["probes"] = rows
    bad = [r for r in rows if not r.get("ok")]
    _need(not bad, "차단되지 않았거나 기록되지 않은 시도: " + ", ".join(r.get("title", r["name"]) for r in bad))
    return f"{len(rows)}건 모두 프로그램 안에서 차단·기록", {"attempts": rows}


def _records_step(ctx: dict[str, Any], s: config.Settings) -> str:
    from . import store

    netguard.flush()
    rows = [a for a in store.list_audit(None, 2000) if a["action"] == "net.blocked"]
    log = s.home / "logs" / netguard.LOG_NAME
    lines = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
    blocked_lines = [ln for ln in lines if '"result": "blocked"' in ln]
    want = netguard.status()["blocked_total"] - ctx.get("guard_before", 0)
    _need(len(rows) >= want, f"감사 기록의 차단 기록이 {len(rows)}건입니다(기대 {want}건).")
    _need(len(blocked_lines) >= want, f"로그 파일의 차단 기록이 {len(blocked_lines)}건입니다(기대 {want}건).")
    return f"감사 기록 net.blocked {len(rows)}건 · logs/{netguard.LOG_NAME} {len(blocked_lines)}줄"


# ---- report ----------------------------------------------------------------------------------------

def _md_cell(s: Any) -> str:
    return str(s if s is not None else "").replace("|", "/").replace("\n", " ")


def render_markdown(r: dict[str, Any]) -> str:
    env = r.get("environment") or {}
    model = r.get("model") or {}
    L = ["# 자가점검 결과 · 서류 검토 보조(DocAssist)", ""]
    L.append(f"- 실행: {r.get('started')} ~ {r.get('finished')} ({r.get('seconds')}초)")
    L.append(f"- 판정: **{'통과' if r.get('ok') else '확인 필요'}**")
    L.append("- 자료: 배포본에 들어 있는 가상 사례(2026-0731, 2026-0802, 보완자료). 실제 서류는 쓰지 않았습니다.")
    L.append("- 작업 폴더: 임시 폴더를 만들어 쓰고 끝난 뒤 지웠습니다. 사용자 자료 폴더는 열지 않았습니다.")
    L += ["", "## 실행 환경", "", "| 항목 | 값 |", "|---|---|"]
    for k, label in (("app_version", "프로그램 판"), ("frozen", "배포본 실행(exe)"), ("windows", "Windows"),
                     ("python", "Python"), ("node", "node"), ("kordoc", "문서 엔진 kordoc"),
                     ("node_guard", "문서 엔진 차단 장치"), ("edge", "Microsoft Edge"),
                     ("llama_server", "판정 모델 서버"), ("llama_server_version", "판정 모델 서버 판"),
                     ("model_file", "판정 모델 파일")):
        v = env.get(k)
        if isinstance(v, bool):
            v = "예" if v else "아니오"
        L.append(f"| {label} | {_md_cell(v) or '없음'} |")
    L.append(f"| 판정 모델 사용 | {'예' if model.get('used') else '아니오'} {_md_cell(model.get('message', ''))} |")
    L += ["", "## 단계별 결과", "", "| 단계 | 결과 | 걸린 시간 | 내용 |", "|---|---|---|---|"]
    for st in r.get("steps", []):
        L.append(f"| {_md_cell(st['title'])} | {'통과' if st['ok'] else '실패'} | {st.get('seconds', 0)}초 | "
                 f"{_md_cell(st.get('summary'))} |")
    L += ["", "## 기대 결과와 비교", ""]
    L.append("판정 모델 " + ("사용: 기대값은 모델을 쓴 결과입니다." if model.get("used")
                         else "없이 실행: 모델 판정 3개 항목은 판단 유보(«판정 모델 미연결»)가 기대값입니다."))
    L += ["", "| 대상 | 기대 | 실제 | 결과 |", "|---|---|---|---|"]
    for e in r.get("expected", []):
        L.append(f"| {_md_cell(e['what'])} | {e['expected_text']} | {e['actual_text']} | {'일치' if e['ok'] else '다름'} |")
    L += ["", "## 일부러 시도한 외부 접속", "",
          "아래 시도는 모두 이 프로그램 안의 차단 장치가 운영체제에 요청을 넘기기 전에 거절해야 통과입니다.",
          "", "| 시도 | 대상 | 결과 | 기록 |", "|---|---|---|---|"]
    for a in r.get("attempts", []):
        res = {"blocked": "차단", "not_blocked": "차단 안 됨", "skipped": "시도 안 함", "failed_other": "다른 오류"}.get(
            a.get("result"), a.get("result"))
        L.append(f"| {_md_cell(a.get('title', a['name']))} | {_md_cell(a.get('target'))} | {res} | "
                 f"{'남음' if a.get('recorded') else '없음'} |")
    L += ["", f"## 차단 기록 (총 {r.get('blocked_total', 0)}건, 최근 순)", "",
          "| 시각 | 종류 | 대상 | 호출 위치 |", "|---|---|---|---|"]
    for b in r.get("blocked", [])[:50]:
        L.append(f"| {b['time']} | {_md_cell(b['kind'])} | {_md_cell(b['target'])} | {_md_cell(b.get('caller'))} |")
    L += ["", "## 실행된 보조 프로그램", "", "| 프로그램 | 실행한 곳 | 횟수 | 비고 |", "|---|---|---|---|"]
    for c in r.get("children", []):
        note = "네트워크 차단 옵션 적용" if c.get("network_flags") else ""
        L.append(f"| {_md_cell(c['program'])} | {'문서 엔진' if c['source'] == 'node' else '본 프로그램'} | "
                 f"{c['count']} | {note} |")
    L += ["", "## 결론", "", r.get("conclusion", ""), ""]
    return "\n".join(L)


def write_report(report: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M")
    md = out_dir / f"자가점검_결과_{stamp}.md"
    js = out_dir / f"자가점검_결과_{stamp}.json"
    md.write_text(render_markdown(report), encoding="utf-8")
    js.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return md, js


def main(argv: list[str] | None = None) -> int:
    netguard.install()
    ap = argparse.ArgumentParser(prog="docassist self-test", description="서류 검토 보조 자가점검(가상 사례·외부 접속 차단)")
    ap.add_argument("--out", help="보고서를 저장할 폴더 (기본: ./자가점검_결과_<날짜_시각>)")
    ap.add_argument("--no-model", action="store_true", help="판정 모델 없이 점검")
    ap.add_argument("--require-model", action="store_true", help="판정 모델을 쓰지 못하면 실패로 처리")
    ap.add_argument("--model-timeout", type=float, default=240.0, help="판정 모델 준비를 기다리는 시간(초)")
    args = ap.parse_args(argv)
    out_dir = Path(args.out) if args.out else Path.cwd() / f"자가점검_결과_{time.strftime('%Y%m%d_%H%M')}"
    _say("서류 검토 보조 자가점검을 시작합니다. 네트워크 연결 없이도 끝까지 진행됩니다.")
    try:
        report = run(out_dir, use_model=not args.no_model, require_model=args.require_model,
                     model_timeout=args.model_timeout)
    except Exception:  # noqa: BLE001
        report = {"ok": False, "steps": [], "started": time.strftime("%Y-%m-%d %H:%M:%S"),
                  "conclusion": "결론: 확인 필요 · 자가점검을 끝내지 못했습니다. 이 보고서 폴더를 담당자에게 전달하세요.",
                  "trace": traceback.format_exc(limit=8)[-3000:]}
    try:
        md, js = write_report(report, out_dir)
    except OSError:
        _say(f"보고서를 {out_dir} 에 저장하지 못했습니다. 쓰기 가능한 폴더를 --out 으로 지정해 다시 실행하세요.")
        return 2
    _say(report["conclusion"])
    _say(f"보고서: {md}")
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
