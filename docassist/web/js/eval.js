/* «비교평가(평가용)» block inside the home screen's «자세히» drawer. Owner: stream S3.
 * Evaluation sessions only (담당자 비교평가); the default screens do not change.
 *   - reviewer name: GET/POST /api/eval/reviewer. When set, overrides, opinion edits/confirmations
 *     and supplements are recorded under this name, and active review time is recorded.
 *   - active review time: while a case view is visible and the window focused, the seconds are
 *     counted here and sent every 25 s (POST /api/cases/{id}/review/beat). Nothing is sent while the
 *     name is empty.
 *   - «비교평가 기록 내보내기»: GET /api/eval/export, saved under a Korean file name.
 */
(function () {
  "use strict";
  const BEAT_MS = 25000;
  const TICK_MS = 1000;
  const S = { reviewer: "", caseId: null, activeMs: 0, lastTick: Date.now(), loaded: false };

  function style() {
    if (document.getElementById("eval-style")) return;
    const st = document.createElement("style");
    st.id = "eval-style";
    st.textContent = [
      ".eval-block { margin-top: 14px; padding: 14px 16px; border: 1px solid var(--line); border-radius: var(--radius); background: var(--card); }",
      ".eval-block h3 { font-size: 14px; margin: 0 0 4px; }",
      ".eval-block p { margin: 0 0 10px; }",
      ".eval-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 8px; }",
      ".eval-row input { font: inherit; padding: 6px 10px; border: 1px solid var(--line); border-radius: 6px; min-width: 12em; background: var(--bg); color: inherit; }",
    ].join("\n");
    document.head.appendChild(st);
  }

  // ---- reviewer name ---------------------------------------------------------------
  async function loadReviewer() {
    try {
      const r = await DA.api("/api/eval/reviewer");
      S.reviewer = r.reviewer || "";
      S.loaded = true;
    } catch (e) {
      /* no token yet: the shell shows its own message */
    }
    paintStatus();
  }

  function paintStatus() {
    const st = document.getElementById("eval-status");
    const input = document.getElementById("eval-name");
    if (input && document.activeElement !== input) input.value = S.reviewer;
    if (!st) return;
    st.textContent = S.reviewer
      ? `기록 중 · 담당자 «${S.reviewer}» · 판정 수정과 의견 확정이 이 이름으로 남고, 건 화면을 보는 시간을 셉니다.`
      : "꺼짐 · 이름을 넣으면 비교평가 기록을 시작합니다.";
  }

  async function saveReviewer() {
    const input = document.getElementById("eval-name");
    const name = (input.value || "").trim();
    try {
      flush();
      const r = await DA.api("/api/eval/reviewer", { json: { name } });
      S.reviewer = r.reviewer || "";
      DA.toast(S.reviewer ? `비교평가 기록을 «${S.reviewer}» 이름으로 시작합니다.` : "비교평가 기록을 껐습니다.");
    } catch (e) {
      DA.toast(e.message, "error");
    }
    paintStatus();
  }

  // ---- export ------------------------------------------------------------------------
  async function exportLog() {
    flush();
    try {
      const data = await DA.api("/api/eval/export");
      const d = new Date();
      const p = (n) => String(n).padStart(2, "0");
      const who = (data.reviewer || "이름없음").replace(/\s+/g, "_").replace(/[\\/:*?"<>|]/g, "");
      const name = `비교평가기록_${who}_${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}.json`;
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
      DA.toast(`${name} 파일로 저장했습니다. 진행 담당자에게 전달하세요.`);
    } catch (e) {
      DA.toast(e.message, "error");
    }
  }

  // ---- active review time ----------------------------------------------------------
  function caseVisible() {
    const view = document.getElementById("view-case");
    return !!(DA.state.caseId && view && !view.hidden);
  }

  function send(caseId, seconds) {
    if (!S.reviewer || !caseId) return;
    fetch(`/api/cases/${encodeURIComponent(caseId)}/review/beat`, {
      method: "POST",
      credentials: "same-origin",
      keepalive: true,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ active_seconds: Math.round(seconds * 10) / 10 }),
    }).catch(() => {
      /* server closed: the time of this beat is lost, the next one carries on */
    });
  }

  function flush() {
    if (S.caseId && S.activeMs > 0) send(S.caseId, S.activeMs / 1000);
    S.activeMs = 0;
  }

  function tick() {
    const now = Date.now();
    const dt = Math.min(now - S.lastTick, 2 * TICK_MS); // a sleeping laptop does not count
    S.lastTick = now;
    if (!S.reviewer) return;
    const open = caseVisible() ? DA.state.caseId : null;
    if (open !== S.caseId) {
      flush();
      S.caseId = open;
      if (open) send(open, 0); // first open of this case by this reviewer
    }
    if (open && document.visibilityState === "visible" && document.hasFocus()) S.activeMs += dt;
    if (S.activeMs >= BEAT_MS) flush();
  }

  // ---- mount ---------------------------------------------------------------------------
  function mount() {
    const body = document.getElementById("advanced-body");
    if (!body || document.getElementById("eval-block")) return;
    style();
    const sec = document.createElement("section");
    sec.id = "eval-block";
    sec.className = "eval-block";
    sec.innerHTML = `<h3>비교평가(평가용)</h3>
      <p class="muted">담당자 비교평가 때만 씁니다. 평소 검토에는 비워 두세요.</p>
      <div class="eval-row">
        <label for="eval-name">평가용 담당자 이름</label>
        <input id="eval-name" type="text" maxlength="40" autocomplete="off" placeholder="예: 담당자A">
        <button class="btn" type="button" id="eval-save">저장</button>
      </div>
      <p class="muted" id="eval-status"></p>
      <button class="btn" type="button" id="eval-export">비교평가 기록 내보내기</button>`;
    body.appendChild(sec);
    document.getElementById("eval-save").addEventListener("click", saveReviewer);
    document.getElementById("eval-name").addEventListener("keydown", (e) => {
      if (e.key === "Enter") saveReviewer();
    });
    document.getElementById("eval-export").addEventListener("click", exportLog);
    paintStatus();
  }

  if (window.DA && DA.on) DA.on("home:loaded", mount);
  document.addEventListener("DOMContentLoaded", () => {
    mount();
    loadReviewer();
    setInterval(tick, TICK_MS);
    document.addEventListener("visibilitychange", () => document.visibilityState === "hidden" && flush());
    window.addEventListener("blur", flush);
    window.addEventListener("pagehide", flush);
  });
})();
