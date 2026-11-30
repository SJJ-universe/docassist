"""Capture the screens of the program (development tool, fictional data only).

Starts `python -m docassist --no-browser` on a loopback port with a private, fresh data folder, walks the
first-time path and the standards screen with Playwright (Chromium) and writes one picture per screen.
Texts of the example (case names, paper names, item titles) are read from the running program, never written here.

    python tools/capture_screens.py --home <fresh temp folder>                    # 1920x1080 -> docs/screens/v050
    python tools/capture_screens.py --home <fresh temp folder> --size 1366x768 --out <any folder>
    python tools/capture_screens.py --home <fresh temp folder> --model            # with the local judgment model
    python tools/capture_screens.py --serve --home <temp folder>                  # only the server, until Ctrl+C

Without `--model` no judgment model is started: the model items are held as 판단 유보 and say so. With
`--model` the model comes from the environment (never bundled, never downloaded here):
    DOCASSIST_LLAMA_BIN   path of llama-server.exe
    DOCASSIST_LLAMA_GGUF  path of the .gguf model
    DOCASSIST_LLAMA_NGL   optional; 0 = CPU only

Only processes started here are stopped (the app is asked to quit; it stops its own llama-server). The walk's
report (layout notes per screen) and facts are written into the data folder, not next to the pictures.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TOKEN = "capture-screens"
SAMPLES = ROOT / "samples" / "out"
STANDARDS = SAMPLES / "standards"
DEFAULT_SIZE = "1920x1080"
NOTE = "근거 쪽 원문에서 해당 내용을 확인함"  # the reason a person writes with a decision (goes to the history)


# ---- server -----------------------------------------------------------------------------------

def call(base: str, path: str, method: str = "GET", body: dict | None = None, timeout: float = 120):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"X-DA-Token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - loopback only
        return json.loads(r.read().decode("utf-8"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(home: Path, port: int, llm_port: int, model: bool) -> tuple[subprocess.Popen, str]:
    env = {**os.environ, "DOCASSIST_HOME": str(home), "DOCASSIST_PORT": str(port), "DOCASSIST_TOKEN": TOKEN,
           "DOCASSIST_LLM_URL": f"http://127.0.0.1:{llm_port}/v1", "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"}
    if model:
        for key in ("DOCASSIST_LLAMA_BIN", "DOCASSIST_LLAMA_GGUF"):
            if not os.environ.get(key) or not Path(os.environ[key]).is_file():
                raise SystemExit(f"--model: {key} must point at an existing file")
    else:  # no model: nothing is started, and the address of the model is a port nobody listens on
        for key in ("DOCASSIST_LLAMA_BIN", "DOCASSIST_LLAMA_GGUF", "DOCASSIST_LLAMA_NGL"):
            env.pop(key, None)
    home.mkdir(parents=True, exist_ok=True)
    log = open(home / "capture_server.log", "ab")
    proc = subprocess.Popen([sys.executable, "-m", "docassist", "--no-browser"], cwd=ROOT, env=env,
                            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 60
    while time.time() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"server exited (code {proc.returncode}); see {home / 'capture_server.log'}")
        try:
            if call(base, "/api/health", timeout=3)["ok"]:
                return proc, base
        except (OSError, urllib.error.URLError):
            time.sleep(0.4)
    stop_server(proc, base)
    raise SystemExit("server did not start in 60 s")


def wait_model(base: str, seconds: float = 300) -> dict:
    t0 = time.time()
    st: dict = {}
    while time.time() - t0 < seconds:
        st = call(base, "/api/model/status")
        if st["state"] == "ready":
            st["waited_s"] = round(time.time() - t0, 1)
            return st
        if st["state"] in ("error", "not_installed", "blocked"):
            break
        time.sleep(1)
    raise SystemExit("model not ready: " + json.dumps(st, ensure_ascii=False))


def stop_server(proc: subprocess.Popen, base: str) -> None:
    """Ask the app to quit (it stops the llama-server it started); terminate our own process as a fallback."""
    try:
        call(base, "/api/app/quit", method="POST", timeout=20)
    except Exception:  # noqa: BLE001 - fall through to terminate
        pass
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


def wait_judged(base: str, seconds: float = 600) -> float:
    """Until no listed case has a model item still 판정 중. Returns the seconds waited."""
    t0 = time.time()
    while time.time() - t0 < seconds:
        cases = call(base, "/api/cases")
        if cases and all(not (c.get("summary") or {}).get("unfinished") for c in cases):
            return round(time.time() - t0, 1)
        time.sleep(1)
    raise SystemExit("judging did not finish")


# ---- checks on a screen ------------------------------------------------------------------------

CHECK_JS = """(model) => {
  const out = [];
  const de = document.documentElement;
  if (de.scrollWidth > de.clientWidth + 1) out.push(`sideways scroll ${de.scrollWidth} > ${de.clientWidth}`);
  const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && !el.closest('[hidden]'); };
  for (const el of document.querySelectorAll('main:not([hidden]) *, header *')) {
    if (!vis(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.right > window.innerWidth + 1 && !el.closest('.mesh, .sm-glow, .toast')) {
      out.push(`past right edge: ${el.tagName}.${el.className}`.slice(0, 120));
      break;
    }
  }
  for (const el of document.querySelectorAll('main:not([hidden]) .btn, main:not([hidden]) .text-btn, main:not([hidden]) .chip, header button')) {
    if (vis(el) && el.scrollWidth > el.clientWidth + 1) out.push(`clipped text: ${el.textContent.trim().slice(0, 40)}`);
  }
  // one filled button on every screen (none while the stage is working)
  const filled = [...document.querySelectorAll('.btn.primary, .btn.solid')].filter((b) => b.offsetParent !== null);
  const working = !!document.querySelector('.stage.working, .stage:not(.failed)');
  if (filled.length !== 1 && !(working && filled.length === 0)) {
    out.push(`filled buttons: ${filled.length} (${filled.map((b) => b.textContent.trim()).join(' / ')})`);
  }
  // the threshold label of a model row keeps clear of the probability number
  for (const m of document.querySelectorAll('main:not([hidden]) .rv-model')) {
    const a = m.querySelector('.thrl'), b = m.querySelector('.lab b');
    if (!a || !b || !vis(a)) continue;
    const x = a.getBoundingClientRect(), y = b.getBoundingClientRect();
    if (!(x.right <= y.left || y.right <= x.left || x.bottom <= y.top || y.bottom <= x.top)) out.push('threshold label meets the number');
  }
  if (model && document.body.innerText.includes('판정 모델 미연결')) out.push('text «판정 모델 미연결» on screen');
  return out;
}"""


# The pictures are shipped: the path of this run's private data folder (a temp folder under the user's name) is
# shown as the folder a person has next to the program.
SHOWN_HOME = r"C:\DocAssist\DocAssist_data"
MASK_JS = """([home, shown]) => {
  for (const el of document.querySelectorAll('.rv-path, #app-where, [data-rv=inbox-path]')) {
    if (el.textContent.includes(home)) el.textContent = el.textContent.split(home).join(shown);
    else if ((el.title || '').includes(home)) el.textContent = el.title.split(home).join(shown);
    if (el.title) el.title = el.title.split(home).join(shown);
  }
}"""


class Shooter:
    def __init__(self, page, out: Path, model: bool, home: Path, settle: float = 0.9) -> None:
        self.page, self.out, self.model, self.settle = page, out, model, settle
        self.home = str(home.resolve())
        self.report: dict[str, list[str]] = {}
        out.mkdir(parents=True, exist_ok=True)

    def shot(self, name: str, settle: float | None = None, allow_pending: bool = False) -> None:
        self.page.mouse.move(2, 2)  # no card or button is left in its hover state
        self.page.wait_for_timeout(int((self.settle if settle is None else settle) * 1000))
        self.page.evaluate(MASK_JS, [self.home, SHOWN_HOME])
        notes = self.page.evaluate(CHECK_JS, self.model)
        if not allow_pending and self.page.locator("main:not([hidden]) .chip.pending:visible:not(.fu-legend .chip)").count():
            notes.append("an item is 판정 중")
        self.page.screenshot(path=str(self.out / f"{name}.png"))
        self.report[name] = notes
        print(f"  {name}: {notes or 'ok'}", flush=True)


def hide_toast(page) -> None:
    """A toast of an earlier step is not part of the next screen."""
    page.evaluate("() => { const t = document.getElementById('toast'); if (t) t.hidden = true; }")


def refused_zip(folder: Path) -> Path:
    """A bundle without any paper the program reads (fictional): the upload is refused with a next step."""
    p = folder / "빈_제출서류.zip"
    with zipfile.ZipFile(p, "w"):
        pass  # no entries: nothing to sort into a case
    return p


def judgment_facts(detail: dict) -> list[dict]:
    return [{"item": j["item_id"], "title": j["title"], "method": j.get("method"), "verdict": j["verdict"],
             "probability": j.get("probability"), "reason": j.get("reason")} for j in detail["judgments"]]


def decide(page, row, verdict: str = "defer") -> str:
    """A person's decision on a row of the summary, with a reason. Returns the item id."""
    item = row.get_attribute("data-row")
    row.locator(f'.sm-dv[data-v="{verdict}"]').click()
    page.locator(f'.sm-row[data-row="{item}"] input[name=note]').fill(NOTE)
    return item


# ---- the walk ----------------------------------------------------------------------------------

def walk(page, base: str, sh: Shooter, work: Path, facts: dict) -> None:
    page.goto(f"{base}/?t={TOKEN}")
    page.wait_for_selector("#drop")
    page.wait_for_selector("#first-use .fu-legend")
    page.wait_for_selector("#try-example:not([hidden])")
    page.wait_for_selector("#model-status", state="attached")

    # home on first use: step 1 with the example standard, step 2 with the one filled button
    sh.shot("01_home_first_use")
    page.focus("#drop")
    sh.shot("02_home_keyboard_focus")
    page.evaluate("() => document.activeElement && document.activeElement.blur()")

    # the first-time path: «예시 서류로 써 보기» opens the summary of the first fictional case
    page.click("#try-example")
    page.wait_for_selector("#summary-go", timeout=180000)
    facts["judge_wait_first_s"] = wait_judged(base)
    page.wait_for_function("() => !document.querySelector('#case-summary .chip.pending')", timeout=60000)
    hide_toast(page)
    page.evaluate("() => { const n = document.getElementById('case-summary'); if (n) n.scrollTop = 0; window.scrollTo(0, 0); }")
    sh.shot("03_summary", settle=1.4)
    first = call(base, "/api/cases")[0]["id"]
    detail = call(base, f"/api/cases/{first}")
    facts["first_case"] = {"case_no": detail["case"]["case_no"], "title": detail["case"]["title"],
                           "criteria": detail.get("criteria"), "summary": detail["summary"],
                           "judgments": judgment_facts(detail)}

    # the person's decision on the first item that needs one
    page.click("#summary-go")
    page.wait_for_timeout(700)
    item = decide(page, page.locator(".sm-row.need").first)
    facts["decided_item"] = item
    sh.shot("04_summary_decision")
    page.locator(f'.sm-row[data-row="{item}"] form.sm-note button[type=submit]').click()
    page.wait_for_selector(f'.sm-row[data-row="{item}"].decided')
    hide_toast(page)

    # detail: the evidence page of an item, the judgment table, the opinion with what «확정» waits for
    ev_row = page.locator(".sm-row.mismatch:has(.sm-ev)").first
    if not ev_row.count():
        ev_row = page.locator(".sm-row:has(.sm-ev)").first
    ev_row.locator(".sm-ev").click()
    page.wait_for_selector(".rv-pages .rv-blk")
    sh.shot("05_evidence", settle=1.4)
    page.click("[data-act=back]")
    page.wait_for_selector("#summary-detail")
    page.click("#summary-detail")
    page.wait_for_selector("#pane-main .rv-table")
    sh.shot("06_judge_table", settle=1.2)
    if page.locator(".rv-model .thrl").count():  # a model row with its threshold label (only with --model)
        page.locator(".rv-model .thrl").first.scroll_into_view_if_needed()
        sh.shot("06b_judge_model_row")
    page.click('#steps button[data-step="index"]')
    page.wait_for_selector(".rv-suggest .rv-mini")
    page.locator(".rv-suggest .rv-mini").first.click()
    page.wait_for_selector(".rv-hit")
    sh.shot("07_evidence_search")
    page.click('#steps button[data-step="opinion"]')
    page.wait_for_selector("#pane-opinion .op-confirm", timeout=120000)
    page.wait_for_timeout(1500)
    hide_toast(page)
    sh.shot("08_opinion_gate", settle=1.2)

    # the walk to a confirmed opinion: every owed decision, then confirm
    page.click("#summary-btn")
    page.wait_for_selector("#summary-go")
    for _ in range(len(detail["judgments"])):
        need = page.locator(".sm-row.need")
        if not need.count():
            break
        it = decide(page, need.first)
        page.locator(f'.sm-row[data-row="{it}"] form.sm-note button[type=submit]').click()
        page.wait_for_selector(f'.sm-row[data-row="{it}"].decided')
    page.click('#steps button[data-step="opinion"]')
    page.wait_for_selector("#pane-opinion .op-confirm")
    for _ in range(6):  # the gate's own buttons, one at a time, until the confirm button opens
        page.wait_for_timeout(1200)
        if page.locator("#pane-opinion .op-confirm:not([disabled])").count():
            break
        btn = page.locator("#pane-opinion .op-redraft:not([disabled]), #pane-opinion .op-gate button:not([disabled])").first
        if not btn.count():
            break
        btn.click()
    facts["gate_open"] = bool(page.locator("#pane-opinion .op-confirm:not([disabled])").count())
    if not facts["gate_open"]:
        facts["gate_text"] = page.locator("#pane-opinion").inner_text()[-900:]
    hide_toast(page)
    sh.shot("09_opinion_ready", settle=1.2)
    if facts["gate_open"]:
        page.click("#pane-opinion .op-confirm")
        page.wait_for_selector("#pane-opinion .op-confirm:has-text('확정됨')", timeout=120000)
        page.wait_for_timeout(1500)
        sh.shot("10_opinion_confirmed", settle=1.2)
    hide_toast(page)

    # processing: the second fictional case through a real upload
    second_zip = sorted(p for p in SAMPLES.glob("제출서류_2026-*.zip"))[1]
    page.click("#home-btn")
    page.wait_for_selector("#case-list .case-item")
    with page.expect_response(lambda r: "/api/ingest" in r.url, timeout=300000):
        page.set_input_files("#file-input", str(second_zip))
        page.wait_for_selector(".stage.working")
        sh.shot("11_processing", settle=0.7, allow_pending=True)
    page.wait_for_function("() => document.querySelectorAll('.stage .st.done').length === 5", timeout=60000)
    sh.shot("12_processing_done", settle=0.45, allow_pending=True)
    page.wait_for_selector("#summary-go", timeout=60000)
    facts["judge_wait_second_s"] = wait_judged(base)
    second = [c for c in call(base, "/api/cases") if c["id"] != first][0]["id"]
    d2 = call(base, f"/api/cases/{second}")
    facts["second_case"] = {"case_no": d2["case"]["case_no"], "title": d2["case"]["title"], "summary": d2["summary"],
                            "judgments": judgment_facts(d2)}
    page.wait_for_function("() => !document.querySelector('#case-summary .chip.pending')", timeout=60000)
    hide_toast(page)
    sh.shot("13_summary_second_case", settle=1.4)

    # a refused upload: the stage says what to do next
    page.click("#home-btn")
    page.wait_for_selector("#case-list .case-item")
    page.set_input_files("#file-input", str(refused_zip(work)))
    page.wait_for_selector(".stage.failed", timeout=60000)
    sh.shot("14_processing_refused", settle=1.0)
    page.click(".stage [data-act=again]")
    page.wait_for_selector("#case-list .case-item")
    hide_toast(page)

    # home with cases, «자세히»
    page.evaluate("() => window.scrollTo(0, 0)")
    sh.shot("15_home_cases", settle=1.2)
    page.click("#advanced > summary")
    page.wait_for_selector("#model-status")
    page.wait_for_timeout(1200)
    facts["model_status_text"] = page.locator("#model-status").inner_text()
    page.evaluate("() => document.getElementById('advanced').scrollIntoView({block: 'start'})")
    page.evaluate("() => window.scrollBy(0, -80)")
    sh.shot("16_advanced")
    page.click("#advanced > summary")

    # 검토 기준: from step 1 of the home screen; the fictional standards sample is read into check items
    page.evaluate("() => window.scrollTo(0, 0)")
    page.click("#criteria-add")
    page.wait_for_selector("#pk-drop")
    sh.shot("17_standards", settle=1.2)
    files = [str(sorted(STANDARDS.glob(pat))[0]) for pat in ("*.xlsx", "*.pdf") if sorted(STANDARDS.glob(pat))]
    page.set_input_files("#pk-input", files)
    page.wait_for_selector(".pk-editor .pk-item", timeout=180000)
    hide_toast(page)
    page.evaluate("() => window.scrollTo(0, 0)")
    sh.shot("18_standards_found", settle=1.2)
    facts["standards_head"] = page.locator(".pk-ed-head").inner_text()
    facts["standards_problems"] = page.locator(".pk-problems").inner_text() if page.locator(".pk-problems").count() else ""
    # one item: its source clause and the edit form (a number item when there is one)
    item_id = page.evaluate(r"""() => {
      const items = [...document.querySelectorAll('.pk-item')].map((li) => ({
        id: li.dataset.item, way: (li.querySelector('.pk-way') || {}).textContent || '',
        src: (li.querySelector('[data-act=source]') || {}).textContent || '' }));
      const pick = items.find((i) => /숫자 기준/.test(i.way) && /\.pdf/.test(i.src))
        || items.find((i) => /숫자 기준|비율 기준/.test(i.way)) || items[1] || items[0];
      return pick.id;
    }""")
    page.locator(f'.pk-item[data-item="{item_id}"] [data-act=source]').click()
    page.locator(f'.pk-item[data-item="{item_id}"] [data-act=edit]').click()
    page.wait_for_selector(f'[data-edit-for="{item_id}"]')
    page.evaluate("(id) => { const el = document.querySelector(`.pk-item[data-item=\"${id}\"]`); el.scrollIntoView({block: 'start'});"
                  " window.scrollBy(0, -110); }", item_id)
    sh.shot("19_standards_edit_item")
    page.locator(f'[data-edit-for="{item_id}"] [data-act=cancel-edit]').click()
    page.locator(".pk-editor [data-act=apply]").scroll_into_view_if_needed()
    page.locator(".pk-editor [data-act=apply]").click()
    page.wait_for_function("() => /검토하고 있습니다/.test(document.querySelector('.pk-apply')?.innerText || '')", timeout=120000)
    facts["apply_toast"] = page.locator("#toast").inner_text()
    hide_toast(page)
    sh.shot("20_standards_applied", settle=1.2)

    # the own standard is in force: no example mark on the home screen, «다시 판정» on the cases
    page.click("#home-btn")
    page.wait_for_selector("#case-list .case-item")
    page.wait_for_function("() => document.getElementById('criteria-example').hidden")
    page.evaluate("() => window.scrollTo(0, 0)")
    sh.shot("21_home_own_standard")
    page.locator(f'.case-item[data-id="{second}"]').click()
    page.wait_for_selector("#summary-go")
    page.wait_for_selector("#case-banner:not([hidden])")
    sh.shot("22_case_rejudge_banner", settle=1.4)

    # back to the example standard (the data folder is left as a person would leave it)
    call(base, "/api/packs/builtin/apply", method="POST")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", default=DEFAULT_SIZE)
    ap.add_argument("--home", required=True, help="fresh private data folder (DOCASSIST_HOME)")
    ap.add_argument("--out", default=str(ROOT / "docs" / "screens" / "v050"),
                    help=f"folder of the pictures; a size other than {DEFAULT_SIZE} gets a subfolder of its name")
    ap.add_argument("--port", type=int, default=0, help="0 = a free port")
    ap.add_argument("--llm-port", type=int, default=0, help="0 = a free port")
    ap.add_argument("--model", action="store_true", help="start the local judgment model named by the environment")
    ap.add_argument("--serve", action="store_true", help="start the server and keep it running")
    ap.add_argument("--serve-seconds", type=int, default=0, help="with --serve: stop after this many seconds (0 = Ctrl+C)")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    home = Path(args.home)
    if not args.serve and home.exists() and any(home.iterdir()):
        raise SystemExit(f"{home} is not empty: the walk needs a fresh data folder")
    if len(list(SAMPLES.glob("제출서류_2026-*.zip"))) < 2:
        from samples import make_samples

        make_samples.build()
    if not list(STANDARDS.glob("*.xlsx")) or not list(STANDARDS.glob("*.pdf")):
        from samples import make_standards

        make_standards.build()

    proc, base = start_server(home, args.port or free_port(), args.llm_port or free_port(), args.model)
    facts: dict = {"size": args.size, "base": base, "home": str(home), "model": None}
    try:
        if args.model:
            st = wait_model(base)
            facts["model"] = {k: st.get(k) for k in ("state", "message", "url", "model_name", "binary", "device", "cpu_fallback", "waited_s")}
            print("model:", json.dumps(facts["model"], ensure_ascii=False), flush=True)
        if args.serve:
            print(f"serving {base}/?t={TOKEN}  (data folder {home})", flush=True)
            t0 = time.time()
            try:
                while proc.poll() is None and (not args.serve_seconds or time.time() - t0 < args.serve_seconds):
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
            return 0

        from playwright.sync_api import sync_playwright

        w, h = (int(x) for x in args.size.split("x"))
        out = Path(args.out) if args.size == DEFAULT_SIZE else Path(args.out) / args.size
        work = home / "_capture_work"
        work.mkdir(exist_ok=True)
        errors: list[str] = []
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": w, "height": h})
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
            # the refused upload answers 422 on purpose; anything else is an error
            page.on("console", lambda m: errors.append(f"console: {m.text}")
                    if m.type == "error" and "422" not in m.text else None)
            page.on("dialog", lambda d: d.accept())
            sh = Shooter(page, out, args.model, home)
            try:
                walk(page, base, sh, work, facts)
            finally:
                try:
                    page.screenshot(path=str(home / "last_screen.png"))
                except Exception:  # noqa: BLE001
                    pass
                (home / "report.json").write_text(json.dumps(
                    {"size": args.size, "model": facts.get("model"), "screens": sh.report, "errors": errors},
                    ensure_ascii=False, indent=1), encoding="utf-8")
                (home / "facts.json").write_text(json.dumps(facts, ensure_ascii=False, indent=1), encoding="utf-8")
                browser.close()
        shutil.rmtree(work, ignore_errors=True)
        print("errors:", errors or "none")
        print("layout notes:", {k: v for k, v in sh.report.items() if v} or "none")
        print("report:", home / "report.json")
        return 0
    finally:
        stop_server(proc, base)
        print("server stopped", flush=True)


if __name__ == "__main__":
    sys.exit(main())
