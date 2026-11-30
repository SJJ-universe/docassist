/* Side panel logic of the local AI helper (로컬 AI 도우미).
 *
 * Steps (one primary button at a time):
 *   connect   6-digit code from the review screen -> POST /pair -> session token (X-DA-Token)
 *   불러오기   GET /api/autofill/cases/{id}: documents + extracted values with file and page
 *   칸 짝짓기  content.js scan of the active tab -> POST /api/autofill/match
 *   채우기     content.js fill({results}) -> POST /api/autofill/log
 * The panel talks only to the local engine (127.0.0.1). The person presses the site's
 * own buttons (save, submit) and handles login and consent.
 */
(function () {
  "use strict";

  const DEFAULT_ENGINE = "http://127.0.0.1:8765";
  const ENGINE_RE = /^http:\/\/(127\.0\.0\.1|localhost):\d{2,5}$/;
  const MAX_ATTACH = 15 * 1024 * 1024;
  const MSG = {
    offline: "이 PC의 서류 검토 보조 프로그램이 꺼져 있습니다. 바탕화면의 실행 파일을 연 뒤 다시 누르세요.",
    expired: "연결이 끊겼습니다. 검토 화면 «자세히 → 확장 연결»에서 새 번호를 받아 다시 연결하세요.",
    noTab: "채울 화면을 찾지 못했습니다. 시험용 신청 화면(127.0.0.1:8765/mock/apply)을 연 탭에서 다시 누르세요.",
    noAccess: "이 화면에는 채울 수 없습니다. 시험용 신청 화면(127.0.0.1:8765/mock/apply)을 연 탭에서 다시 누르세요.",
    noCase: "아직 검토 건이 없습니다. 검토 화면에 신청 자료를 먼저 넣으세요.",
    generic: "처리하지 못했습니다. 잠시 후 다시 누르세요.",
  };
  const $ = (id) => document.getElementById(id);
  const esc = (s) =>
    String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const hasChrome = typeof chrome !== "undefined" && chrome.storage;

  const state = { engine: DEFAULT_ENGINE, token: "", caseId: "", view: null, match: null, fill: null, step: "load", tabId: null };

  class UserError extends Error {}

  // ---- storage (token only in session storage: gone when the browser closes) ----------
  async function loadSettings() {
    if (!hasChrome) return;
    const local = await chrome.storage.local.get(["engine", "caseId"]);
    if (local.engine && ENGINE_RE.test(local.engine)) state.engine = local.engine;
    if (local.caseId) state.caseId = local.caseId;
    if (chrome.storage.session) {
      const ses = await chrome.storage.session.get(["token", "tokenEngine"]);
      if (ses.token && ses.tokenEngine === state.engine) state.token = ses.token;
    }
  }
  async function saveLocal(obj) {
    if (hasChrome) await chrome.storage.local.set(obj);
  }
  async function saveToken(token) {
    state.token = token;
    if (hasChrome && chrome.storage.session) await chrome.storage.session.set({ token, tokenEngine: state.engine });
  }

  // ---- engine API --------------------------------------------------------------------
  async function api(path, opts = {}) {
    const headers = {};
    if (state.token) headers["X-DA-Token"] = state.token;
    let body;
    if (opts.json !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(opts.json);
    }
    let res;
    try {
      res = await fetch(state.engine + path, { method: body ? "POST" : opts.method || "GET", headers, body, credentials: "omit" });
    } catch (e) {
      throw new UserError(MSG.offline);
    }
    if (res.status === 401 && path !== "/pair") {
      await saveToken("");
      showConnect();
      throw new UserError(MSG.expired);
    }
    if (opts.raw) {
      if (!res.ok) throw new UserError(MSG.generic);
      return res;
    }
    const type = res.headers.get("content-type") || "";
    const data = type.includes("json") ? await res.json() : null;
    if (!res.ok) {
      const m = data && (data.error || data.detail);
      throw new UserError(typeof m === "string" ? m : MSG.generic);
    }
    return data;
  }

  // ---- tab access ------------------------------------------------------------------------
  async function targetTab() {
    if (!hasChrome || !chrome.tabs) throw new UserError(MSG.noTab);
    const self = chrome.tabs.getCurrent ? await chrome.tabs.getCurrent() : null;
    const web = (t) => t && t.url && /^https?:\/\//.test(t.url);
    if (!self) {
      // Real side panel: the tab the person is looking at.
      const [cur] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      if (!cur) throw new UserError(MSG.noTab);
      if (!web(cur)) throw new UserError(MSG.noAccess);
      return cur;
    }
    // Panel opened as its own tab (preview, tests): the most recently used page we may fill.
    const tabs = (await chrome.tabs.query({})).filter((t) => web(t) && t.id !== self.id);
    tabs.sort((a, b) => (b.active - a.active) || (b.lastAccessed || 0) - (a.lastAccessed || 0));
    if (!tabs.length) throw new UserError(MSG.noTab);
    return tabs[0];
  }

  async function inTab(tabId, func, args) {
    try {
      await chrome.scripting.executeScript({ target: { tabId }, files: ["content.js"] });
      const [res] = await chrome.scripting.executeScript({ target: { tabId }, func, args: args || [] });
      return res ? res.result : null;
    } catch (e) {
      throw new UserError(MSG.noAccess);
    }
  }

  // ---- rendering ------------------------------------------------------------------------
  function setStep(step) {
    state.step = step;
    const order = ["load", "extract", "match", "fill", "done"];
    const at = order.indexOf(step);
    document.querySelectorAll(".spipe span").forEach((el) => {
      const i = order.indexOf(el.dataset.step);
      el.classList.toggle("on", i === at);
      el.classList.toggle("done", i < at);
    });
  }

  function showError(msg) {
    const el = $("err");
    el.textContent = msg || "";
    el.hidden = !msg;
  }

  function busy(on, label) {
    const b = $("main-btn");
    b.disabled = on;
    if (label) b.textContent = label;
  }

  function showConnect() {
    $("connect").hidden = false;
    $("work").hidden = true;
    $("main-btn").hidden = true;
    $("sum").hidden = true;
    $("prog").hidden = true;
    $("toast").hidden = true;
    setStep("load");
    setTimeout(() => $("pair-code").focus(), 0);
  }

  function showWork() {
    $("connect").hidden = true;
    $("work").hidden = false;
    $("main-btn").hidden = false;
  }

  function resetCase() {
    state.view = null;
    state.match = null;
    state.fill = null;
    $("files").hidden = true;
    $("files").innerHTML = "";
    $("rows").innerHTML = "";
    $("rows-lab").hidden = true;
    $("place").hidden = false;
    $("sum").hidden = true;
    $("prog").hidden = true;
    $("toast").hidden = true;
    busy(false, "신청 자료 불러오기");
    setStep("load");
  }

  function renderFiles(view) {
    const docs = view.documents
      .map((d) => `<div class="sfile"><b>${esc(d.filename)}</b><span>${d.page_count ? esc(d.page_count) + "쪽" : esc(d.doc_tag)}</span></div>`)
      .join("");
    const missing = (view.missing_docs || [])
      .map((m) => `<div class="sfile miss"><b>${esc(m.label)}</b><span>자료 없음</span></div>`)
      .join("");
    const title = `${view.case.case_no ? view.case.case_no + " · " : ""}${view.case.title || ""}`;
    $("files").innerHTML = `<p class="slab">불러온 자료 · ${esc(title)}</p>${docs}${missing}`;
    $("files").hidden = false;
    $("place").hidden = true;
  }

  function renderValues(view) {
    $("rows-lab").textContent = "추출한 값 · 근거 쪽";
    $("rows-lab").hidden = false;
    if (!view.values.length) {
      $("rows").innerHTML = '<p class="help">이 건에서 추출한 값이 아직 없습니다. 검토 화면에서 자료를 확인하세요.</p>';
      return;
    }
    $("rows").innerHTML = view.values
      .map((v) => {
        const val = v.masked ? "가림 처리된 개인정보" : esc(v.display);
        return `<div class="srow${v.masked ? " low" : ""}"><span class="k">${esc(v.label)}</span>
          <span class="val">${val}<small>${esc(v.source)}</small></span><span class="pr"></span></div>`;
      })
      .join("");
  }

  // Empty rows show their reason in the value column; flagged rows get a note line below.
  function rowValue(r, o) {
    if (o && o.status !== "filled" && o.status !== "attached") return esc(o.note || r.note || "빈칸 유지");
    if (r.type === "file") return r.attach ? `${esc(r.attach.filename)} · 첨부` : esc(r.note || "첨부 없음");
    if (r.action === "leave_empty") return esc(r.note || "빈칸 유지");
    return esc(r.display || r.value);
  }

  function rowSource(r) {
    if (r.type === "file") return "";
    if (r.action === "leave_empty" && r.candidates && r.candidates.length > 1 && r.confidence === 0) return `후보 ${r.candidates.length}개`;
    return r.evidence && r.evidence.source ? r.evidence.source : "";
  }

  function renderMatch(match, outcome) {
    const byStatus = {};
    (outcome || []).forEach((o) => (byStatus[o.selector] = o));
    $("rows-lab").textContent = "추출한 값 · 근거 쪽 · 칸 짝짓기 확률";
    $("rows-lab").hidden = false;
    $("rows").innerHTML = match.results
      .map((r) => {
        const o = byStatus[r.selector];
        const st = o ? o.status : "";
        const cls = r.action === "flag" ? " warn" : r.action === "leave_empty" ? " low" : "";
        const put = st === "filled" || st === "attached";
        const tag = o ? (put ? '<span class="tag">입력</span>' : '<span class="tag off">빈칸</span>') : "";
        const showNote = r.action === "flag" && r.note && (!o || put);
        return `<div class="srow${cls}" data-selector="${esc(r.selector)}" data-action="${esc(r.action)}" data-status="${esc(st)}">
          <span class="k" title="${esc(r.label)}">${esc(r.label || r.key_label)}</span>
          <span class="val" title="${esc(r.note || "")}">${tag}${rowValue(r, o)}<small>${esc(rowSource(r))}</small></span>
          <span class="pr">${r.type === "file" ? "" : Number(r.confidence || 0).toFixed(2)}</span>
          ${showNote ? `<span class="nt">${esc(r.note)}</span>` : ""}
        </div>`;
      })
      .join("");
  }

  function countsFrom(outcome, match) {
    const c = { fill: 0, flag: 0, blank: 0, noatt: 0, total: outcome.length };
    const action = {};
    match.results.forEach((r) => (action[r.selector] = r.action));
    outcome.forEach((o) => {
      if (o.status === "filled" || o.status === "attached") {
        c.fill += 1;
        if (action[o.selector] === "flag") c.flag += 1;
      } else if (o.status === "no_attachment") c.noatt += 1;
      else c.blank += 1;
    });
    return c;
  }

  function renderCounts(c) {
    $("n-fill").textContent = c.fill;
    $("n-flag").textContent = c.flag;
    $("n-blank").textContent = c.blank;
    $("n-noatt").textContent = c.noatt;
    $("prog-n").textContent = `${c.fill} / ${c.total}`;
    $("prog").hidden = false;
    $("sum").hidden = false;
  }

  // ---- actions ---------------------------------------------------------------------------
  async function pair(e) {
    e.preventDefault();
    showError("");
    const code = $("pair-code").value.replace(/\D/g, "");
    if (code.length !== 6) return showError("연결 번호 6자리를 넣으세요.");
    $("pair-btn").disabled = true;
    try {
      const r = await api("/pair", { json: { code } });
      await saveToken(r.token);
      $("pair-code").value = "";
      await loadCases();
    } catch (err) {
      showError(err instanceof UserError ? err.message : MSG.generic);
    } finally {
      $("pair-btn").disabled = false;
    }
  }

  async function loadCases() {
    const cases = await api("/api/autofill/cases");
    showWork();
    const sel = $("case-select");
    if (!cases.length) {
      sel.innerHTML = "";
      sel.disabled = true;
      $("place").textContent = MSG.noCase;
      $("main-btn").hidden = true;
      return;
    }
    sel.disabled = false;
    sel.innerHTML = cases
      .map((c) => `<option value="${esc(c.id)}">${esc(c.case_no ? c.case_no + " · " : "")}${esc(c.title || "")} · 값 ${esc(c.value_count)}개</option>`)
      .join("");
    if (!cases.some((c) => c.id === state.caseId)) state.caseId = cases[0].id;
    sel.value = state.caseId;
    await saveLocal({ caseId: state.caseId });
    resetCase();
  }

  async function loadAndMatch() {
    showError("");
    busy(true, "불러오는 중");
    try {
      setStep("extract");
      const view = await api(`/api/autofill/cases/${encodeURIComponent(state.caseId)}`);
      state.view = view;
      renderFiles(view);
      renderValues(view);

      setStep("match");
      const tab = await targetTab();
      state.tabId = tab.id;
      const page = await inTab(tab.id, () => window.DAFill.scan());
      if (!page || !page.fields || !page.fields.length) throw new UserError("이 화면에서 채울 칸을 찾지 못했습니다. 신청서 입력 화면을 연 뒤 다시 누르세요.");
      state.match = await api("/api/autofill/match", { json: { case_id: state.caseId, page } });
      renderMatch(state.match);
      setStep("fill");
      busy(false, "화면 칸 채우기");
    } catch (err) {
      setStep(state.view ? "match" : "load");
      busy(false, state.view ? "신청 자료 다시 불러오기" : "신청 자료 불러오기");
      if (state.view) state.match = null;
      showError(err instanceof UserError ? err.message : MSG.generic);
    }
  }

  function toBase64(buf) {
    const bytes = new Uint8Array(buf);
    let bin = "";
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  }

  async function attachData(results) {
    for (const r of results) {
      if (r.type !== "file" || !r.attach) continue;
      try {
        const res = await api(`/api/autofill/files/${encodeURIComponent(r.attach.doc_id)}`, { raw: true });
        const buf = await res.arrayBuffer();
        if (buf.byteLength > MAX_ATTACH) continue;
        r.attach_data = { filename: r.attach.filename, type: res.headers.get("content-type") || "", b64: toBase64(buf) };
      } catch (e) {
        /* content script marks it «첨부 없음» */
      }
    }
  }

  async function fillScreen() {
    showError("");
    busy(true, "채우는 중");
    try {
      const results = state.match.results.map((r) => ({ ...r }));
      await attachData(results);
      const outcome = await inTab(state.tabId, (plan) => window.DAFill.fill(plan), [{ results }]);
      if (!Array.isArray(outcome)) throw new UserError(MSG.noAccess);
      state.fill = outcome;
      renderMatch(state.match, outcome);
      renderCounts(countsFrom(outcome, state.match));
      setStep("done");
      const tab = await chrome.tabs.get(state.tabId).catch(() => null);
      await api("/api/autofill/log", {
        json: {
          case_id: state.caseId,
          page_url: (tab && tab.url) || "",
          fieldmap: state.match.fieldmap ? state.match.fieldmap.id : null,
          entries: outcome.map((o) => ({ ...o, value: o.value || "", confidence: o.confidence == null ? null : o.confidence })),
        },
      });
      $("toast").hidden = false;
      busy(false, "신청 자료 다시 불러오기");
    } catch (err) {
      busy(false, "화면 칸 채우기");
      showError(err instanceof UserError ? err.message : MSG.generic);
    }
  }

  function mainAction() {
    if (state.step === "fill" && state.match) return fillScreen();
    return loadAndMatch();
  }

  // ---- wiring -------------------------------------------------------------------------------
  async function init() {
    await loadSettings();
    const q = new URLSearchParams(location.search).get("engine");
    if (q && ENGINE_RE.test(q) && q !== state.engine) {
      state.engine = q;
      state.token = "";
      await saveLocal({ engine: q });
    }
    $("engine").value = state.engine;
    $("host").textContent = state.engine.replace(/^http:\/\//, "");

    $("pair-form").addEventListener("submit", pair);
    $("main-btn").addEventListener("click", mainAction);
    $("case-select").addEventListener("change", async (e) => {
      state.caseId = e.target.value;
      await saveLocal({ caseId: state.caseId });
      resetCase();
    });
    $("engine-save").addEventListener("click", async () => {
      const v = $("engine").value.trim().replace(/\/+$/, "");
      if (!ENGINE_RE.test(v)) return showError("이 PC 주소만 쓸 수 있습니다. 예: http://127.0.0.1:8765");
      state.engine = v;
      $("host").textContent = v.replace(/^http:\/\//, "");
      await saveLocal({ engine: v });
      await saveToken("");
      showError("");
      showConnect();
    });
    $("disconnect").addEventListener("click", async () => {
      await saveToken("");
      showConnect();
    });

    if (!state.token) return showConnect();
    try {
      await loadCases();
    } catch (err) {
      if (!$("connect").hidden) return;
      showWork();
      showError(err instanceof UserError ? err.message : MSG.generic);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
