/* Shell: API access, event bus, views and routing. Owner: foundation.
 *
 * Views (one <main> each): "home" (step 1 the standards, step 2 the papers, then the case list), "process" (the stage shown while a
 * dropped bundle is sorted and judged), "case" (summary or the three detail panes) and "packs" (검토 기준).
 *
 * Stream modules register renderers:
 *   DA.registerPane("docs" | "main" | "opinion", { render(node, ctx) })   the three detail panes
 *   DA.registerView("summary" | "packs", { render(node, ctx) })           whole views
 *   ctx = { caseId, data (GET /api/cases/{id}), step, mode, refresh }
 * A case opens on its summary (mode "summary"); «전체 보기» or a step of the step bar shows the detail panes
 * (mode "detail"). Both are drawn from the same data, so switching is instant.
 * Events: "case:loaded" (data), "step" (name), "mode" ("summary" | "detail"), "doc:open" ({docId, page, blockId}),
 *   "judgments:update" (data): review.js polls the open case while model items are 판정 중 and patches the
 *   judgment table in place; other panes and the summary update from the fresh data.
 */
(function () {
  "use strict";

  const DA = (window.DA = {
    state: { caseId: null, data: null, step: "judge", mode: "summary", fresh: null },
    panes: {},
    views: {},
    listeners: {},
  });

  DA.esc = (s) =>
    String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  DA.on = (ev, fn) => (DA.listeners[ev] = DA.listeners[ev] || []).push(fn);
  DA.emit = (ev, payload) => (DA.listeners[ev] || []).forEach((fn) => fn(payload));

  // One icon sprite lives in index.html; panes draw icons with it.
  DA.icon = (name, cls) => `<svg class="ic${cls ? " " + cls : ""}" aria-hidden="true"><use href="#i-${name}"></use></svg>`;

  DA.OFFLINE_MSG = "프로그램에 연결하지 못했습니다. 서류 검토 보조가 켜져 있는지 확인한 뒤 다시 누르세요.";
  DA.UPLOAD_BUSY_MSG = "앞서 넣은 자료를 정리하는 중입니다. 끝난 뒤 다시 넣으세요.";

  DA.api = async (path, opts = {}) => {
    const init = { credentials: "same-origin", ...opts };
    if (opts.json !== undefined) {
      init.method = init.method || "POST";
      init.headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
      init.body = JSON.stringify(opts.json);
      delete init.json;
    }
    let res;
    let body;
    try {
      res = await fetch(path, init);
      const type = res.headers.get("content-type") || "";
      body = type.includes("application/json") ? await res.json() : await res.text();
    } catch (e) {
      // the program is not running any more (or the connection broke): the browser's own words («Failed to fetch»)
      // never reach the screen
      const err = new Error(DA.OFFLINE_MSG);
      err.code = "offline";
      err.status = 0;
      throw err;
    }
    if (!res.ok) {
      const msg = (body && (body.error || body.detail)) || "처리하지 못했습니다. 잠시 후 다시 시도하세요.";
      const err = new Error(typeof msg === "string" ? msg : "처리하지 못했습니다. 잠시 후 다시 시도하세요.");
      err.code = (body && typeof body.code === "string" && body.code) || ""; // e.g. "changed": reload the case
      err.status = res.status;
      throw err;
    }
    return body;
  };

  let toastTimer = null;
  DA.toast = (msg, kind) => {
    const t = document.getElementById("toast");
    t.textContent = msg;
    t.className = "toast" + (kind === "error" ? " error" : "");
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (t.hidden = true), kind === "error" ? 7000 : 3500);
  };

  DA.registerPane = (slot, impl) => (DA.panes[slot] = impl);
  DA.registerView = (name, impl) => (DA.views[name] = impl);

  const VERDICT_ORDER = ["met", "mismatch", "supplement", "defer"];
  const VERDICT_LABEL = { met: "충족", mismatch: "불일치", supplement: "보완 필요", defer: "판단 유보" };
  DA.VERDICT_ORDER = VERDICT_ORDER;
  DA.verdictLabel = (v) => VERDICT_LABEL[v] || v;
  // Mark on values, evidence and blocks read from a scan or photo (server: models.OCR_MARK).
  DA.OCR_MARK = "스캔 인식";
  DA.ocrMark = () =>
    `<i class="ocr-mark" title="스캔·사진에서 글자 인식으로 읽었습니다. 원본과 대조하세요">${DA.OCR_MARK}</i>`;
  // Mark on judgments of an item drawn from a standards document that nobody checked yet
  // (server: judgment `unreviewed`, criteria pack item `reviewed: false`).
  DA.UNREVIEWED_MARK = "검수 전";
  DA.unreviewedMark = () =>
    `<i class="mark-unreviewed" title="기준 문서에서 뽑은 뒤 아직 아무도 확인하지 않은 확인항목입니다. «검토 기준»에서 확인하세요">${DA.UNREVIEWED_MARK}</i>`;
  DA.verdictOf = (j) => (j.override && j.override.verdict) || j.verdict;
  DA.summaryText = (s) => {
    if (!s || !s.total) return "판정 전";
    const line = `확인항목 ${s.total}건 · ` + VERDICT_ORDER.map((v) => `${VERDICT_LABEL[v]} ${s[v] || 0}`).join(" · ");
    return s.pending ? `${line} · 모델 판정 중 ${s.pending}건` : line;
  };
  // Items the reviewer looks at first: every item whose current verdict is not 충족.
  DA.todoCount = (s) => (s ? (s.mismatch || 0) + (s.supplement || 0) + (s.defer || 0) : 0);
  // Model items judged in the background (server: docassist.model_queue) are placeholders with
  // `pending: true` until the model has decided them. summary.unfinished counts every placeholder (also one
  // carrying a reviewer override); the screen polls and the opinion waits while it is above 0.
  DA.unfinished = (summary) => (summary && summary.unfinished) || 0;
  DA.hasPending = (data) =>
    !!data && (DA.unfinished(data.summary) > 0 || (data.judgments || []).some((j) => j.pending));

  DA.reducedMotion = () => window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  // Counts roll up from the number shown before (0 the first time) to the new one.
  DA.rollUp = (el, to, ms) => {
    if (!el) return;
    const from = Number(el.dataset.shown || 0);
    el.dataset.shown = String(to);
    if (DA.reducedMotion() || from === to) {
      el.textContent = String(to);
      return;
    }
    const t0 = performance.now();
    const dur = ms || 420;
    const step = (now) => {
      const k = Math.min(1, (now - t0) / dur);
      const eased = 1 - Math.pow(1 - k, 3);
      el.textContent = String(Math.round(from + (to - from) * eased));
      if (k < 1 && el.isConnected) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  };
  // created_at may come as epoch seconds or an ISO string
  DA.fmtDay = (v) => {
    if (v == null || v === "") return "";
    const d = typeof v === "number" ? new Date(v * 1000) : new Date(v);
    if (isNaN(d.getTime())) return String(v);
    return `${d.getFullYear()}. ${d.getMonth() + 1}. ${d.getDate()}.`;
  };
  const wait = (ms) => new Promise((r) => setTimeout(r, DA.reducedMotion() ? 0 : ms));

  // ---- offline chip, live from the in-process guard (GET /api/netguard) -----
  const NET_KIND = {
    connect: "연결", sendto: "전송", sendmsg: "전송", bind: "외부 대기", dns: "이름 조회", "dns.reverse": "이름 조회",
    browser: "브라우저 열기", fetch: "요청", "net.connect": "연결", "tls.connect": "연결", "http.request": "요청",
    "https.request": "요청", "http2.connect": "연결", "dns.lookup": "이름 조회", "dns.resolve": "이름 조회",
    "udp.send": "전송", "udp.connect": "연결", listen: "외부 대기", websocket: "연결",
  };
  const netKind = (k) =>
    String(k).startsWith("node.") ? `문서 엔진 ${NET_KIND[k.slice(5)] || "접속"}` : NET_KIND[k] || "접속";

  function renderNetLog(st) {
    const body = document.getElementById("advanced-body");
    if (!body) return;
    let sec = document.getElementById("net-log");
    if (!sec) {
      sec = document.createElement("section");
      sec.id = "net-log";
      sec.className = "net-log";
      body.appendChild(sec);
    }
    const rows = (st.recent || []).slice(0, 10);
    sec.innerHTML =
      "<h3>외부 접속 차단 기록</h3>" +
      (rows.length
        ? `<p class="muted">이 PC 밖으로 나가려던 접속 ${st.blocked_total}건을 프로그램 안에서 막았습니다. 밖으로 보낸 자료는 없습니다.</p>
           <ol>${rows.map((r) => `<li>${DA.esc(r.time)} · ${DA.esc(netKind(r.kind))} · <span class="target">${DA.esc(r.target)}</span></li>`).join("")}</ol>`
        : '<p class="muted">차단 기록 없음 · 이 PC 밖으로 나간 접속이 없습니다.</p>');
  }

  DA.netguard = async () => {
    const chip = document.getElementById("offline-chip");
    if (!chip) return;
    try {
      const st = await DA.api("/api/netguard");
      chip.textContent = st.chip.text;
      chip.classList.toggle("blocked", st.blocked_total > 0);
      chip.classList.toggle("off", !st.installed);
      const base = st.installed
        ? "AI 처리와 자료 저장은 이 PC 안에서만 이루어집니다"
        : "외부 접속 차단 장치가 꺼져 있습니다. 프로그램을 닫고 다시 실행하세요.";
      const recent = (st.recent || []).slice(0, 5).map((r) => `${r.time.slice(11, 16)} ${netKind(r.kind)} ${r.target}`);
      chip.title = recent.length ? `${base}\n최근 차단:\n${recent.join("\n")}` : base;
      renderNetLog(st);
    } catch (e) {
      /* keep the static text */
    }
  };
  DA.on("home:loaded", () => DA.netguard());
  setInterval(() => document.visibilityState === "visible" && DA.netguard(), 30000);

  // ---- views -------------------------------------------------------------
  const VIEWS = ["home", "process", "case", "packs"];
  function show(view) {
    for (const v of VIEWS) {
      const el = document.getElementById(`view-${v}`);
      if (!el) continue;
      el.hidden = v !== view;
      // the stage and the standards screen are drawn fresh each time they open
      if (v !== view && (v === "process" || v === "packs")) el.innerHTML = "";
    }
    const home = document.getElementById("home-btn");
    const packs = document.getElementById("packs-btn");
    if (home) home.toggleAttribute("aria-current", false);
    if (packs) packs.toggleAttribute("aria-current", false);
    if (view === "home" && home) home.setAttribute("aria-current", "page");
    if (view === "packs" && packs) packs.setAttribute("aria-current", "page");
    if (view !== "case") document.getElementById("case-title").textContent = "";
    window.scrollTo(0, 0);
  }
  DA.show = show;

  async function loadHome(opts) {
    // a running upload owns the screen: start-up routing and the list's own reloads wait for it; the reviewer's
    // «검토 건 목록» still goes home
    if (uploading && !(opts && opts.force) && !document.getElementById("view-process").hidden) return;
    show("home");
    DA.state.caseId = null;
    document.getElementById("case-title").textContent = "";
    renderCriteriaStrip();
    if (await renderCaseList()) DA.emit("home:loaded");
  }
  DA.loadHome = loadHome;

  // While a listed case still has model items 판정 중, reload the list (only the list) every few seconds.
  let listTimer = null;
  function homeVisible() {
    return !document.getElementById("view-home").hidden && !DA.state.caseId;
  }

  // The verdict bar of a case card: one segment per verdict (and the items still 판정 중).
  function verdictBar(s) {
    if (!s || !s.total) return '<span class="vbar" aria-hidden="true"></span>';
    const segs = VERDICT_ORDER.filter((v) => s[v]).map((v) => `<i class="${v}" style="flex-grow:${s[v]}"></i>`);
    if (s.pending) segs.push(`<i class="pending" style="flex-grow:${s.pending}"></i>`);
    return `<span class="vbar" role="img" aria-label="${DA.esc(DA.summaryText(s))}" title="${DA.esc(DA.summaryText(s))}">${segs.join("")}</span>`;
  }

  function todoLine(s) {
    if (!s || !s.total) return '<b class="ci-todo">판정 전</b>';
    const n = DA.todoCount(s);
    if (!n && !s.pending) return '<b class="ci-todo clear">모든 항목 충족</b>';
    if (!n) return `<b class="ci-todo">모델 판정 중 ${s.pending}건</b>`;
    return `<b class="ci-todo">확인할 항목 ${n}건</b>`;
  }

  let delArmed = null; // the case whose «목록에서 지우기» was pressed once
  let delTimer = null;
  async function renderCaseList() {
    const list = document.getElementById("case-list");
    let cases;
    try {
      cases = await DA.api("/api/cases");
    } catch (e) {
      list.innerHTML = `<div class="empty">${DA.esc(e.message)}</div>`;
      return true;
    }
    if (!homeVisible()) return false; // a case was opened meanwhile
    document.getElementById("case-count").textContent = cases.length ? `${cases.length}건` : "";
    if (!cases.length) {
      list.innerHTML = '<div class="empty">아직 검토 건이 없습니다. 위 칸에 받은 서류를 넣으면 건별로 정리됩니다.</div>';
      return true;
    }
    const fresh = DA.state.fresh || new Set();
    list.innerHTML = cases
      .map(
        (c) => `<div class="case-wrap"><button class="case-item${fresh.has(c.id) ? " fresh" : ""}" type="button" data-id="${DA.esc(c.id)}">
          <span class="ci-top"><span class="no">${DA.esc(c.case_no || "건 번호 없음")}</span>
            <span class="ci-flags">${fresh.has(c.id) ? '<span class="ci-new">방금 넣음</span>' : ""}${
              c.status === "confirmed" ? `<span class="ci-done">${DA.icon("check")}의견 확정</span>` : ""}${
              DA.unfinished(c.summary) ? '<span class="chip pending">판정 중</span>' : ""}${
              c.rejudge ? '<span class="chip pending">기준 바뀜 · 다시 판정</span>' : ""}${
              c.missing_count ? `<span class="chip missing">빠진 서류 ${c.missing_count}</span>` : ""}</span></span>
          <span class="title">${DA.esc(c.title)}</span>
          ${verdictBar(c.summary)}
          <span class="ci-foot">${todoLine(c.summary)}
            <span class="meta">서류 ${c.doc_count}개 · 확인항목 ${(c.summary && c.summary.total) || 0}건</span></span>
        </button>
        <button type="button" class="case-del" data-del="${DA.esc(c.id)}" title="잘못 넣었거나 필요 없는 건을 목록에서 지웁니다. 내보낸 의견 파일은 남습니다.">${
          delArmed === c.id ? "한 번 더 누르면 지웁니다" : "목록에서 지우기"}</button></div>`
      )
      .join("");
    list.querySelectorAll(".case-item").forEach((b) => b.addEventListener("click", () => openCase(b.dataset.id)));
    // «목록에서 지우기»: two presses (the second within a few seconds), so a slip of the hand removes nothing
    list.querySelectorAll(".case-del").forEach((b) => b.addEventListener("click", async () => {
      const id = b.dataset.del;
      if (delArmed !== id) {
        delArmed = id;
        clearTimeout(delTimer);
        delTimer = setTimeout(() => {
          delArmed = null;
          if (homeVisible()) renderCaseList();
        }, 5000);
        b.textContent = "한 번 더 누르면 지웁니다";
        b.classList.add("armed");
        return;
      }
      clearTimeout(delTimer);
      delArmed = null;
      b.disabled = true;
      try {
        await DA.api(`/api/cases/${encodeURIComponent(id)}`, { method: "DELETE" });
        DA.toast("건을 목록에서 지웠습니다. 내보낸 의견 파일은 그대로 있습니다.");
      } catch (e) {
        DA.toast(e.message, "error");
      }
      if (homeVisible()) renderCaseList();
    }));
    if (!listTimer && cases.some((c) => DA.unfinished(c.summary))) {
      listTimer = setTimeout(() => {
        listTimer = null;
        if (homeVisible()) renderCaseList();
      }, 3000);
    }
    return true;
  }

  // ---- the example standard ------------------------------------------------------------
  // The built-in table is a fictional example (server: `example: true` on the table). While it is in force the
  // screens say so with one mark, drawn from that flag and never from the table's title: step 1 of the home
  // screen, the summary heading of a case, the head of the opinion draft (the opinion file carries its own line).
  DA.EXAMPLE_MARK = "예시 기준(가상)";
  DA.exampleMark = () =>
    `<i class="mark-example" title="프로그램에 들어 있는 가상의 예시 기준입니다. 실제 기준이 아닙니다">${DA.EXAMPLE_MARK}</i>`;
  // What the built-in table is called: the mark while it is an example, a plain name otherwise.
  DA.builtinName = (example) => (example ? DA.EXAMPLE_MARK : "기본 기준");
  // The title next to the mark: a closing «(예시·가상)» of the title would say the same thing twice.
  DA.plainTitle = (title, example) =>
    example ? String(title || "").replace(/\s*[(（][^()（）]*(?:예시|가상)[^()（）]*[)）]\s*$/, "") : String(title || "");

  // ---- the standards in use (home, step 1): GET /api/packs, else the built-in table (GET /api/criteria) ----
  DA.activeCriteria = async () => {
    try {
      const r = await DA.api("/api/packs");
      const packs = (r.packs || []).length;
      const active = r.active && (r.packs || []).find((p) => p.id === r.active);
      // the items in use: an item switched off is not judged, so it is not counted as a check item of the standards
      if (active) {
        return { title: active.title, items: active.enabled != null ? active.enabled : active.items, pack: true,
          reviewed: active.reviewed, enabled: active.enabled, example: false, packs };
      }
      const b = r.builtin || {};
      return { title: b.title, items: b.items, pack: false, example: !!b.example, packs };
    } catch (e) {
      const t = await DA.api("/api/criteria");
      return { title: t.title, items: (t.items || []).length, pack: false, example: !!t.example, packs: 0 };
    }
  };

  async function renderCriteriaStrip() {
    const title = document.getElementById("criteria-title");
    const count = document.getElementById("criteria-count");
    const mark = document.getElementById("criteria-example");
    const note = document.getElementById("criteria-note");
    if (!title) return;
    let c = null;
    try {
      c = await DA.activeCriteria();
      title.textContent = DA.plainTitle(c.title, c.example) || DA.builtinName(c.example);
      const unreviewed = c.pack && c.enabled != null && c.reviewed != null ? Math.max(0, c.enabled - c.reviewed) : 0;
      count.innerHTML = `확인항목 <span class="num">${DA.esc(c.items != null ? c.items : "–")}</span>개${
        unreviewed ? ` <span class="cs-flag">검수 전 ${unreviewed}개</span>` : ""}`;
      if (mark) mark.hidden = !c.example;
      if (note) {
        note.hidden = !c.example;
        note.textContent = !c.example ? ""
          : c.packs ? "지금은 예시 기준으로 검토합니다. 넣어 둔 기준 문서는 «기준 문서 넣기»에서 적용합니다."
            : "기준 문서가 아직 없습니다. 예시 기준으로 바로 써 볼 수 있습니다.";
      }
    } catch (e) {
      title.textContent = "기준표를 읽지 못했습니다";
      count.textContent = "«기준 문서 넣기»를 눌러 다시 확인하세요";
      if (mark) mark.hidden = true;
      if (note) note.hidden = true;
    }
    DA.state.criteria = c;
    DA.emit("criteria:shown", c);
  }
  DA.renderCriteriaStrip = renderCriteriaStrip;

  // ---- case: summary (default landing) or detail panes ------------------------
  function caseHash() {
    const id = encodeURIComponent(DA.state.caseId);
    return DA.state.mode === "detail" ? `#case=${id}&view=detail&step=${DA.state.step}` : `#case=${id}`;
  }

  async function openCase(caseId, step, mode) {
    DA.state.caseId = caseId;
    if (step) DA.state.step = step;
    DA.state.mode = mode === "detail" ? "detail" : "summary";
    DA.state.fresh = null;
    applyMode();
    show("case");
    history.replaceState(null, "", caseHash());
    await DA.refresh();
  }

  function applyMode() {
    const view = document.getElementById("view-case");
    const summary = DA.state.mode === "summary";
    view.classList.toggle("is-summary", summary);
    view.classList.toggle("is-detail", !summary);
    const tab = document.getElementById("summary-btn");
    if (tab) tab.setAttribute("aria-pressed", summary ? "true" : "false");
    document.querySelectorAll("#steps button").forEach((b) =>
      b.setAttribute("aria-current", !summary && b.dataset.step === DA.state.step ? "step" : "false"));
  }

  DA.refresh = async () => {
    if (!DA.state.caseId) {
      // no case open: the case list is reloaded, but only where it is showing. A late answer for a case the
      // reviewer has left (a «다시 판정» that finished while «검토 기준» is open) never takes the screen away.
      const home = document.getElementById("view-home");
      return home && !home.hidden ? loadHome() : undefined;
    }
    try {
      const data = await DA.api(`/api/cases/${encodeURIComponent(DA.state.caseId)}`);
      DA.state.data = data;
      const c = data.case;
      document.getElementById("case-title").textContent = `${c.case_no ? c.case_no + " · " : ""}${c.title}`;
      renderBanner(data);
      DA.emit("case:loaded", data);
      renderPanes();
    } catch (e) {
      DA.toast(e.message, "error");
    }
  };
  DA.openCase = openCase;

  // Case banner, two kinds of line:
  //  - the latest judgment run no longer matches the documents, the program version or the criteria table
  //    (server: judge.freshness), so the opinion cannot be confirmed until «다시 판정»;
  //  - the criteria table does not cover the type the documents state (or none is stated), so its
  //    type-specific items were held as 판단 유보 (server: judge.case_scope, guard «scope»).
  function renderBanner(data) {
    const el = document.getElementById("case-banner");
    if (!el) return;
    const rows = [];
    const fr = data && data.freshness;
    const confirmed = data && data.case && data.case.status === "confirmed";
    if (fr && !fr.ok && !confirmed) {
      rows.push(`<b>${DA.esc(fr.message)}</b>
        <button type="button" class="rv-mini" data-act="rejudge">다시 판정</button>`);
    }
    const sc = data && data.scope;
    if (sc && sc.status !== "match" && sc.message) {
      const held = (data.judgments || []).filter((j) => j.guard === "scope").map((j) => `${j.item_id} ${j.title}`);
      rows.push(`<b>${DA.esc(sc.message)}</b>` +
        (held.length ? `<span>판단 유보로 둔 항목 · ${DA.esc(held.join(" · "))}</span>` : ""));
    }
    if (!rows.length) {
      el.hidden = true;
      el.innerHTML = "";
      return;
    }
    el.innerHTML = rows.map((r) => `<div class="cb-row">${r}</div>`).join("");
    el.hidden = false;
    const btn = el.querySelector("[data-act=rejudge]");
    if (btn) btn.addEventListener("click", () => DA.rejudge(btn));
  }

  // «다시 판정»: missing documents, values and judgments again for the open case (POST /api/cases/{id}/refresh).
  DA.rejudge = async (btn) => {
    const cid = DA.state.caseId;
    if (!cid) return;
    if (btn) {
      btn.disabled = true;
      btn.textContent = "다시 판정하는 중…";
    }
    try {
      await DA.api(`/api/cases/${encodeURIComponent(cid)}/refresh`, { method: "POST" });
      if (DA.state.caseId === cid) DA.toast("다시 판정했습니다. 판정표를 확인하세요.");
    } catch (e) {
      DA.toast(e.message, "error");
    }
    if (DA.state.caseId === cid) await DA.refresh();
  };

  DA.setStep = (step) => {
    DA.state.step = step;
    DA.state.mode = "detail";
    applyMode();
    if (DA.state.caseId) history.replaceState(null, "", caseHash());
    document.querySelectorAll("#steps button").forEach((b) => b.classList.toggle("active", b.dataset.step === step));
    DA.emit("mode", "detail");
    DA.emit("step", step);
    renderPanes();
  };

  // «요약»: back to the answer-first view of the open case.
  DA.showSummary = () => {
    if (!DA.state.caseId) return;
    DA.state.mode = "summary";
    applyMode();
    history.replaceState(null, "", caseHash());
    DA.emit("mode", "summary");
    renderPanes();
    const node = document.getElementById("case-summary");
    if (node) node.scrollTop = 0;
  };
  DA.showDetail = (step) => DA.setStep(step || DA.state.step || "judge");

  function renderPanes() {
    const ctx = { caseId: DA.state.caseId, data: DA.state.data, step: DA.state.step, mode: DA.state.mode, refresh: DA.refresh };
    if (!ctx.data) return;
    const steps = ["classify", "extract", "index", "judge", "opinion"];
    const reached = steps.indexOf(DA.state.step);
    document.querySelectorAll("#steps button").forEach((b) => {
      b.classList.toggle("active", b.dataset.step === DA.state.step);
      b.classList.toggle("done", steps.indexOf(b.dataset.step) <= reached);
    });
    for (const [slot, el] of [["docs", "pane-docs"], ["main", "pane-main"], ["opinion", "pane-opinion"]]) {
      const pane = DA.panes[slot];
      const node = document.getElementById(el);
      if (pane && pane.render) {
        try {
          pane.render(node, ctx);
        } catch (err) {
          node.innerHTML = `<p class="muted">이 칸을 그리지 못했습니다. 화면을 새로 고치세요.</p>`;
          console.error(err);
        }
      }
    }
    const view = DA.views.summary;
    const node = document.getElementById("case-summary");
    if (view && view.render && node && ctx.mode === "summary") {
      try {
        view.render(node, ctx);
      } catch (err) {
        node.innerHTML = `<p class="muted">요약을 그리지 못했습니다. «전체 보기»로 판정표를 여세요.</p>`;
        console.error(err);
      }
    } else if (node) {
      node.innerHTML = ""; // drawn again from fresh data when «요약» is pressed; nothing stale stays in the page
    }
  }

  // ---- 검토 기준 (standards) -------------------------------------------------
  // opts.focusDrop: the keyboard lands on the drop zone of the standards screen (home, step 1);
  // opts.files: standards files dropped on step 1 of the home screen are read there at once
  DA.openPacks = async (opts) => {
    DA.state.caseId = null;
    show("packs");
    history.replaceState(null, "", "#packs");
    const view = DA.views.packs;
    const node = document.getElementById("view-packs");
    if (!view || !view.render) return;
    await view.render(node, { refresh: DA.refresh });
    if (node.hidden || !opts) return; // left the screen while it loaded
    if (opts.files && opts.files.length && DA.packs) return DA.packs.upload(opts.files);
    if (opts.focusDrop) {
      const drop = node.querySelector("#pk-drop");
      if (drop) drop.focus();
    }
  };

  // ---- upload: the processing stage ---------------------------------------------
  const STAGE = [
    { key: "classify", name: "자동 분류", icon: "layers" },
    { key: "extract", name: "문서 추출", icon: "extract" },
    { key: "index", name: "근거 색인", icon: "index" },
    { key: "judge", name: "기준 판정", icon: "scale" },
    { key: "opinion", name: "의견 초안", icon: "pen" },
  ];

  function stageHtml(nFiles) {
    return `<section class="stage working" aria-labelledby="stage-title">
      <div class="mesh" aria-hidden="true"><i></i><i></i><i></i></div>
      <div class="stage-inner">
        <h1 class="stage-title" id="stage-title">검토할 서류를 정리하고 있습니다</h1>
        <p class="stage-sub">파일 ${nFiles}개를 이 PC 안에서 건별로 나누고 서류 종류를 가린 뒤 기준표로 판정합니다. 원본 파일은 바꾸지 않습니다.</p>
        <div class="stage-rail">
          <div class="stage-track" aria-hidden="true"><b></b></div>
          <ol class="stage-steps">
            ${STAGE.map((s) => `<li class="st" data-st="${s.key}"><span class="st-node">${DA.icon(s.icon)}</span>
              <span class="st-name">${s.name}</span><span class="st-count" data-count></span></li>`).join("")}
          </ol>
        </div>
        <p class="stage-note" data-note>정리 중</p>
        <div class="stage-actions" data-actions></div>
      </div>
    </section>`;
  }

  // What each step did, from the new case(s): one case in detail, several as totals.
  async function stageCounts(ids) {
    if (ids.length === 1) {
      const d = await DA.api(`/api/cases/${encodeURIComponent(ids[0])}`);
      const replaced = new Set((d.documents || []).map((x) => x.supersedes).filter(Boolean));
      const docs = (d.documents || []).filter((x) => !replaced.has(x.id));
      const s = d.summary || {};
      return {
        one: true, docs: docs.length, missing: (d.missing_docs || []).length, fields: (d.fields || []).length,
        pages: docs.reduce((n, x) => n + (Number(x.page_count) || 1), 0), total: s.total || 0,
        pending: s.pending || 0, todo: DA.todoCount(s),
      };
    }
    const all = await DA.api("/api/cases");
    const mine = all.filter((c) => ids.includes(c.id));
    const sum = (f) => mine.reduce((n, c) => n + (Number(f(c)) || 0), 0);
    return {
      one: false, cases: ids.length, docs: sum((c) => c.doc_count), missing: sum((c) => c.missing_count),
      total: sum((c) => c.summary && c.summary.total), pending: sum((c) => c.summary && c.summary.pending),
      todo: sum((c) => DA.todoCount(c.summary)),
    };
  }

  function stepLines(c, model) {
    // without a judgment model nothing «follows»: the items the model would judge are left for the person
    const later = model === false ? `담당자가 판단할 항목 ${c.pending}건` : `모델 판정 ${c.pending}건은 이어서`;
    const warn = (t) => `<span class="warn">${t}</span>`;
    return {
      classify: `서류 ${c.docs}개 분류${c.missing ? warn(`빠진 서류 ${c.missing}개`) : ""}`,
      extract: c.one ? `값 ${c.fields}개 추출` : `${c.cases}건에서 값 추출`,
      index: c.one ? `${c.pages}쪽 색인` : `${c.cases}건 색인`,
      judge: `확인항목 ${c.total}개 판정${c.pending ? `<span>${later}</span>` : ""}`,
      opinion: c.todo ? `확인할 항목 ${c.todo}건<span>확인한 뒤 작성</span>` : "확인한 뒤 작성",
    };
  }

  let uploading = false;
  async function upload(files) {
    if (!files || !files.length) return;
    if (uploading) return DA.toast(DA.UPLOAD_BUSY_MSG, "error"); // never ignored without a word
    uploading = true;
    clearTimeout(listTimer);
    listTimer = null;
    DA.state.caseId = null;
    show("process");
    const view = document.getElementById("view-process");
    view.innerHTML = stageHtml(files.length);
    // the stage's own elements: they stay valid even if the reviewer leaves the stage meanwhile
    const stage = view.querySelector(".stage");
    const el = {
      title: stage.querySelector(".stage-title"), sub: stage.querySelector(".stage-sub"),
      note: stage.querySelector("[data-note]"), track: stage.querySelector(".stage-track b"),
      items: [...stage.querySelectorAll(".st")], act: stage.querySelector("[data-actions]"),
    };
    const onStage = () => stage.isConnected && !view.hidden;
    const fd = new FormData();
    for (const f of files) fd.append("files", f, f.name);
    let r;
    try {
      r = await DA.api("/api/ingest?dedupe=1", { method: "POST", body: fd });
    } catch (e) {
      uploading = false;
      DA.toast(e.message, "error");
      if (!onStage()) return;
      stage.classList.remove("working");
      stage.classList.add("failed");
      el.title.textContent = "정리하지 못했습니다";
      el.note.textContent = "";
      el.sub.insertAdjacentHTML("afterend", `<p class="stage-error">${DA.esc(e.message)}</p>`);
      el.act.innerHTML = '<button type="button" class="btn primary" data-act="again">검토할 서류 다시 넣기</button>';
      const again = el.act.querySelector("[data-act=again]");
      again.addEventListener("click", () => {
        history.replaceState(null, "", "#");
        loadHome();
      });
      again.focus();
      return;
    }
    const n = r.case_ids.length;
    // `r.model` false: no judgment model is connected, so nothing is filled in later (never promised)
    const noModel = r.model === false;
    const existing = (r.existing || []).length;
    const unread = r.unread || [];
    const made = n - existing;
    let done = existing && !made
      ? "이미 넣은 서류입니다. 목록에 있는 건을 엽니다."
      : existing ? `새로 ${made}건을 정리했습니다. ${existing}건은 이미 넣은 서류라 다시 만들지 않았습니다.`
      : `${n}건으로 정리했습니다.`;
    if (r.pending) done += noModel ? " 판정 모델이 없어 일부 항목은 담당자가 판단합니다." : " 모델 판정 항목은 이어서 채웁니다.";
    if (unread.length) done += ` 읽지 못한 파일 ${unread.length}개(${unread[0]}${unread.length > 1 ? " 등" : ""})는 건으로 만들지 않았습니다.`;
    let counts = null;
    try {
      counts = await stageCounts(r.case_ids);
    } catch (e) {
      /* the counts are a courtesy: open the case anyway */
    }
    stage.classList.remove("working");
    const lines = counts ? stepLines(counts, r.model) : {};
    for (let i = 0; i < el.items.length && onStage(); i += 1) {
      el.items[i].classList.add("done");
      el.items[i].querySelector("[data-count]").innerHTML = lines[el.items[i].dataset.st] || "";
      el.track.style.width = `${(i / (el.items.length - 1)) * 100}%`;
      await wait(260);
    }
    el.title.textContent = existing && !made ? "이미 넣은 서류입니다. 그 건을 엽니다"
      : n === 1 ? "정리했습니다. 건을 엽니다" : `${n}건으로 정리했습니다`;
    el.note.textContent = r.pending
      ? noModel ? "판정 모델이 연결되어 있지 않아, 모델이 볼 항목은 «판단 유보»로 두고 담당자가 판단합니다"
        : "모델 판정 항목은 «판정 중»으로 두고 끝나는 대로 채웁니다"
      : n === 1 ? "판정 요약을 엽니다" : "목록에서 새로 넣은 건을 표시했습니다";
    DA.toast(done);
    if (onStage()) await wait(900);
    uploading = false;
    if (!onStage()) {
      // the reviewer went elsewhere meanwhile (e.g. «검토 기준»): do not take the screen away; the list shows the case
      if (homeVisible()) renderCaseList();
      return;
    }
    if (n === 1) return openCase(r.case_ids[0]);
    DA.state.fresh = new Set(r.case_ids);
    return loadHome();
  }
  DA.upload = upload;
  DA.uploading = () => uploading;

  function wireHome() {
    const drop = document.getElementById("drop");
    const input = document.getElementById("file-input");
    document.getElementById("pick-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      input.click();
    });
    drop.addEventListener("keydown", (e) => {
      if ((e.key === "Enter" || e.key === " ") && e.target === drop) {
        e.preventDefault();
        input.click();
      }
    });
    input.addEventListener("change", () => upload(input.files).then(() => (input.value = "")));
    ["dragenter", "dragover"].forEach((ev) =>
      drop.addEventListener(ev, (e) => {
        e.preventDefault();
        drop.classList.add("over");
      })
    );
    ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, () => drop.classList.remove("over")));
    drop.addEventListener("drop", (e) => {
      e.preventDefault();
      upload(e.dataTransfer.files);
    });
    // a file dropped beside a drop zone must not make the browser open it and leave the program
    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("drop", (e) => {
      if (!e.defaultPrevented) {
        e.preventDefault();
        if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) DA.toast("파일은 점선 칸 안에 놓으세요.");
      }
    });
    document.getElementById("home-btn").addEventListener("click", () => {
      history.replaceState(null, "", "#");
      loadHome({ force: true });
    });
    const packs = document.getElementById("packs-btn");
    if (packs) packs.addEventListener("click", () => DA.openPacks());
    // step 1: «기준 문서 넣기» opens the standards screen at its drop zone; a file dropped on the card goes there too
    const add = document.getElementById("criteria-add");
    if (add) add.addEventListener("click", () => DA.openPacks({ focusDrop: true }));
    const card = document.getElementById("step-criteria");
    if (card) {
      ["dragenter", "dragover"].forEach((ev) =>
        card.addEventListener(ev, (e) => {
          e.preventDefault();
          card.classList.add("over");
        })
      );
      ["dragleave", "drop"].forEach((ev) => card.addEventListener(ev, () => card.classList.remove("over")));
      card.addEventListener("drop", (e) => {
        e.preventDefault();
        const files = e.dataTransfer && e.dataTransfer.files;
        if (files && files.length) DA.openPacks({ files });
      });
    }
    document.getElementById("summary-btn").addEventListener("click", () => DA.showSummary());
    document.querySelectorAll("#steps button").forEach((b) => b.addEventListener("click", () => DA.setStep(b.dataset.step)));
  }

  function route() {
    const h = location.hash;
    const m = h.match(/case=([^&]+)/);
    if (m) {
      const detail = /[#&]view=detail/.test(h);
      const st = (h.match(/[#&]step=([a-z]+)/) || [])[1];
      return openCase(decodeURIComponent(m[1]), st, detail ? "detail" : "summary");
    }
    if (/^#packs/.test(h)) return DA.openPacks();
    return loadHome();
  }

  document.addEventListener("DOMContentLoaded", async () => {
    wireHome();
    try {
      const h = await DA.api("/api/health");
      document.getElementById("host-label").textContent = h.host;
      DA.netguard();
    } catch (e) {
      /* token missing: the server shows its own page */
    }
    route();
  });
})();
