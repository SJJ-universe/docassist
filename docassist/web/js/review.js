/* Left pane (inbox, case, document chips, missing documents) and middle pane
 * (01 classification, 02 document view with extracted values, 03 evidence search,
 * 04 judgment table with code/model evidence and reviewer override). Owner: stream S1.
 *
 * Evidence links and document chips open the document viewer at the page with the
 * exact block highlighted. Other panes can do the same with
 *   DA.emit("doc:open", { docId, page, blockId })
 * Only this stream's panes are re-rendered on local state changes, so an opinion being
 * edited in the right pane is never thrown away.
 */
(function () {
  "use strict";
  const { esc } = DA;

  const S = {
    caseId: null,
    viewer: null,          // { docId, page, blockId, from } shown in the middle pane
    pages: {},             // docId -> /api/docs/{id}/pages payload
    vocab: null,
    inbox: null,
    search: { q: "", results: null, busy: false },
    editing: null,         // judgment id whose override form is open
    stats: null,
    suggest: null,         // search words offered under the search box: evidence words of the table in force
  };

  const METHOD_LABEL = { rule: "규칙", model: "모델", manual: "직접 지정" };
  const GUARD_LABEL = {
    scan: "코드 판정 · 스캔 값 대조 필요", scope: "코드 판정 · 기준표 대상 밖",
    missing: "코드 판정 · 찾을 서류 없음", merged: "코드 판정 · 합본 파일 확인 필요",
  };

  // ---- small helpers -------------------------------------------------------
  function ctxNow() {
    return { caseId: DA.state.caseId, data: DA.state.data, step: DA.state.step, refresh: DA.refresh };
  }
  function rerender() {
    const ctx = ctxNow();
    if (!ctx.data) return;
    renderDocs(document.getElementById("pane-docs"), ctx);
    renderMain(document.getElementById("pane-main"), ctx);
  }
  function fieldLabel(key) {
    return (S.vocab && S.vocab.field_keys[key] && S.vocab.field_keys[key].label) || key;
  }
  function fieldKind(key) {
    return (S.vocab && S.vocab.field_keys[key] && S.vocab.field_keys[key].kind) || "text";
  }
  function fmtDate(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || "");
    return m ? `${+m[1]}. ${+m[2]}. ${+m[3]}.` : iso;
  }
  function fmtMoney(n) {
    n = +n;
    const eok = Math.floor(n / 1e8);
    const man = Math.floor((n % 1e8) / 1e4);
    const parts = [];
    if (eok) parts.push(`${eok}억`);
    if (man) parts.push(man % 1000 === 0 ? `${man / 1000}천만` : `${man.toLocaleString("ko-KR")}만`);
    return parts.length ? parts.join(" ") + " 원" : `${n.toLocaleString("ko-KR")}원`;
  }
  function fmtValue(key, value) {
    const kind = fieldKind(key);
    if (kind === "date") return fmtDate(value);
    if (kind === "bool") return value === "true" ? "예" : value === "false" ? "아니오" : value;
    if (kind !== "int" || value == null || value === "" || !Number.isFinite(+value)) return value;
    // the unit of a number comes from the server's vocabulary (`unit` of the field key): 원 is written as
    // money, any other unit follows the number, and a number without a unit stays as it is
    const unit = (S.vocab && S.vocab.field_keys[key] && S.vocab.field_keys[key].unit) || "";
    if (unit === "원") return fmtMoney(value);
    return `${value}${unit}`;
  }
  // The order papers are listed in: the server's (`doc_order`, else the order of its paper types); a paper type
  // the vocabulary does not know (a paper named by the user's own standards) comes after them.
  function docRank(type) {
    const order = (S.vocab && (S.vocab.doc_order || (S.vocab.doc_types || []).map((t) => t.code))) || [];
    const i = order.indexOf(type);
    return i < 0 ? order.length : i;
  }
  function docById(data, id) {
    return (data.documents || []).find((d) => d.id === id);
  }
  function currentDocs(data) {
    const replaced = new Set((data.documents || []).map((d) => d.supersedes).filter(Boolean));
    return (data.documents || []).filter((d) => !replaced.has(d.id));
  }
  function caseLine(data) {
    const c = data.case;
    const name = ((data.fields || []).find((f) => f.key === "event_name") || {}).value || c.title;
    return `${c.case_no ? "건 " + c.case_no + " · " : ""}${name}`;
  }
  async function ensureVocab() {
    if (S.vocab) return;
    try {
      S.vocab = await DA.api("/api/review/vocab");
    } catch (e) {
      S.vocab = { field_keys: {}, doc_types: [], verdicts: [] };
    }
  }
  // Search words offered on step 03: the first evidence word of each check item of the table in force
  // (GET /api/criteria), six at most. They follow the standards, so no word of an example is written here.
  async function loadSuggest() {
    const words = [];
    try {
      const t = await DA.api("/api/criteria");
      for (const it of t.items || []) {
        if (it.enabled === false) continue;
        const w = (it.evidence || []).map((x) => String(x).trim()).find((x) => x.length >= 2 && /[^0-9:.\s]/.test(x));
        if (w && !words.includes(w)) words.push(w);
        if (words.length >= 6) break;
      }
    } catch (e) {
      /* no suggestions: the search box works without them */
    }
    return words;
  }
  async function ensureInbox() {
    if (S.inbox) return;
    try {
      S.inbox = await DA.api("/api/watch");
      const el = document.querySelector("[data-rv=inbox-path]");
      if (el) {
        el.textContent = S.inbox.inbox;
        el.title = S.inbox.inbox;
      }
    } catch (e) {
      S.inbox = { inbox: "", running: false };
    }
  }

  // ---- open a document at a block ----------------------------------------
  function openDoc(docId, page, blockId, context) {
    const step = DA.state.step;
    S.viewer = { docId, page: page || null, blockId: blockId || null, from: step, context: context || null };
    if (step === "classify") {
      S.viewer.from = "extract";
      DA.setStep("extract");   // re-renders every pane once
      return;
    }
    rerender();
  }
  DA.on("doc:open", (p) => p && p.docId && openDoc(p.docId, p.page, p.blockId));

  DA.on("case:loaded", (data) => {
    if (data.case.id !== S.caseId) {
      S.caseId = data.case.id;
      S.viewer = null;
      S.pages = {};
      S.search = { q: "", results: null, busy: false };
      S.editing = null;
      S.stats = null;
      S.suggest = null; // the table in force may have changed since the last case
    } else {
      S.pages = {}; // documents may have changed (supplement, doc type)
      S.suggestOld = true; // and another standard may be in force: the words are read again when step 03 is drawn
    }
  });
  DA.on("step", (step) => {
    // the step bar closes an evidence view opened from another step
    if (S.viewer) {
      if (step === "extract") S.viewer.from = "extract";
      else if (S.viewer.from !== step) S.viewer = null;
    }
    S.editing = null;
  });
  // back on the summary: an evidence view opened from it is done with
  DA.on("mode", (mode) => {
    if (mode === "summary" && S.viewer && S.viewer.origin === "summary") S.viewer = null;
  });

  // «근거 보기» on the summary: the detail view opens at the evidence page with the passage marked and the item's
  // judgment above it; «요약으로 돌아가기» goes back.
  function openItemEvidence(itemId, ev, origin) {
    const j = ((DA.state.data && DA.state.data.judgments) || []).find((x) => x.item_id === itemId);
    if (!ev || !ev.doc_id) return;
    S.viewer = {
      docId: ev.doc_id, page: ev.page || null, blockId: ev.block_id == null ? null : ev.block_id, from: "judge",
      context: j ? itemContext(j, evidenceBlocks(j, ev.doc_id)) : null, origin: origin || null,
    };
    S.editing = null;
    DA.setStep("judge");
  }

  // ---- left pane -----------------------------------------------------------
  function renderDocs(node, ctx) {
    const d = ctx.data;
    const active = S.viewer && S.viewer.docId;
    const docs = [...(d.documents || [])].sort(
      (a, b) => docRank(a.doc_type) - docRank(b.doc_type) || a.version - b.version
    );
    const replaced = new Set(docs.map((x) => x.supersedes).filter(Boolean));
    const chips = docs
      .map((doc) => {
        const old = replaced.has(doc.id);
        const method = METHOD_LABEL[doc.doc_type_method] || "";
        const conf = doc.doc_type_conf != null && doc.doc_type_method !== "manual" ? ` ${(+doc.doc_type_conf).toFixed(2)}` : "";
        const merged = (doc.parts || []).length ? ` · 합본 서류 ${doc.parts.length}종` : "";
        const meta = doc.parse_ok
          ? `${doc.page_count || 1}쪽 · ${method}${conf}${merged}${old ? " · 보완자료로 바뀜" : ""}`
          : esc(doc.parse_error || "읽지 못함");
        return `<button type="button" class="rv-file${doc.id === active ? " act" : ""}${old ? " old" : ""}${merged ? " merged" : ""}" data-doc="${esc(doc.id)}"
            title="${esc(doc.rel_path || doc.filename)}">
          <span class="nm">${esc(doc.filename)}</span>
          <span class="ty">${doc.version > 1 ? '<i class="v2">보완</i>' : ""}${esc(doc.doc_type_tag)}</span>
          <span class="mt">${meta}</span>
        </button>`;
      })
      .join("");
    const missing = (d.missing_docs || [])
      .map(
        (m) => `<div class="rv-file miss" data-missing="${esc(m.doc_type)}">
          <span class="nm">${esc(m.label)}</span><span class="ty">빠진 서류</span>
          <span class="mt">${m.in_file
            ? `합본 파일 ${esc(m.in_file)} ${esc(m.page)}쪽에 있을 수 있음 · 원문 확인`
            : "기준표 필수 서류 · 보완 요청 대상"}</span></div>`
      )
      .join("");
    const inbox = S.inbox ? S.inbox.inbox : "";
    node.innerHTML = `
      <div class="rv-inbox">
        <p class="rv-ph">받은 서류 폴더</p>
        <div class="rv-inbox-row">
          <span class="rv-path" data-rv="inbox-path" title="${esc(inbox)}">${esc(inbox || "확인 중")}</span>
          <button type="button" class="rv-mini" data-act="open-inbox">폴더 열기</button>
        </div>
      </div>
      <div class="rv-case">
        <p>${esc(caseLine(d))}</p>
        <small>자동 정리 · 원본 보존 · 서류 종류 판정</small>
      </div>
      <p class="rv-ph rv-gap">제출 서류 · 원문 근거</p>
      <div class="rv-files">${chips}${missing}</div>
      <p class="rv-note">원본 파일은 바꾸지 않고 사본으로 작업합니다. 서류 이름을 누르면 원문이 열립니다.</p>`;
    node.querySelectorAll("[data-doc]").forEach((b) => b.addEventListener("click", () => openDoc(b.dataset.doc)));
    node.querySelector("[data-act=open-inbox]").addEventListener("click", async () => {
      try {
        const r = await DA.api("/api/watch", { json: { action: "open" } });
        DA.toast(`받은 서류 폴더를 열었습니다. 이 폴더에 넣은 자료는 자동으로 정리됩니다.`);
        if (r.inbox) S.inbox = { ...(S.inbox || {}), inbox: r.inbox };
      } catch (e) {
        DA.toast(e.message, "error");
      }
    });
    if (!S.inbox) ensureInbox();
  }

  // ---- middle pane: routing ---------------------------------------------
  function renderMain(node, ctx) {
    const step = ctx.step;
    if (!S.vocab) {
      node.innerHTML = '<p class="rv-ph">불러오는 중</p>';
      ensureVocab().then(() => renderMain(node, ctxNow()));
      return;
    }
    if (step === "extract") {
      if (!S.viewer || !docById(ctx.data, S.viewer.docId)) {
        const docs = currentDocs(ctx.data);
        const first = docs.find((x) => x.doc_type === "plan") || docs[0];
        S.viewer = first ? { docId: first.id, page: null, blockId: null, from: "extract" } : null;
      }
      return renderViewer(node, ctx, false);
    }
    if (S.viewer && S.viewer.from === step && docById(ctx.data, S.viewer.docId)) return renderViewer(node, ctx, true);
    if (step === "classify") return renderClassify(node, ctx);
    if (step === "index") return renderSearch(node, ctx);
    return renderJudge(node, ctx); // judge and opinion
  }

  // ---- 01 classification -------------------------------------------------
  function renderClassify(node, ctx) {
    const d = ctx.data;
    const docs = currentDocs(d);
    const options = (sel) =>
      S.vocab.doc_types.map((t) => `<option value="${esc(t.code)}"${t.code === sel ? " selected" : ""}>${esc(t.label)}</option>`).join("");
    const mergedNote = (doc) =>
      (doc.parts || []).length
        ? `<p class="rv-merged">이 파일에 서류 ${doc.parts.length}종이 들어 있습니다 · ${esc(
            doc.parts.map((p) => `${p.page}쪽 ${p.label}`).join(" · "))}. 서류별로 나눠 다시 넣거나 원문을 확인하세요.</p>`
        : "";
    const rows = docs
      .map(
        (doc) => `<div class="rv-crow">
          <button type="button" class="rv-link" data-doc="${esc(doc.id)}">${esc(doc.filename)}</button>
          <span class="rv-sub" title="${esc(doc.rel_path || "")}">${esc(doc.rel_path || "")}</span>
          <label class="rv-select"><span class="sr">서류 종류</span>
            <select data-doctype="${esc(doc.id)}">${options(doc.doc_type)}</select></label>
          <span class="rv-how ${doc.doc_type_method === "manual" ? "manual" : ""}">${esc(METHOD_LABEL[doc.doc_type_method] || "규칙")}${
            doc.doc_type_method !== "manual" && doc.doc_type_conf != null ? ` · ${(+doc.doc_type_conf).toFixed(2)}` : ""
          }</span>
          ${mergedNote(doc)}
        </div>`
      )
      .join("");
    const missing = (d.missing_docs || []).map((m) => `<span class="chip missing">${esc(m.label)}</span>`).join(" ");
    node.innerHTML = `
      <p class="rv-ph">자동 분류 · 서류 종류 판정</p>
      <div class="rv-classify">
        <div class="rv-crow th"><span>파일</span><span></span><span>서류 종류</span><span>판정 방식</span></div>
        ${rows || '<p class="muted">들어온 서류가 없습니다.</p>'}
      </div>
      <div class="rv-missing-box">
        <b>빠진 서류</b>
        ${missing || '<span class="muted">없음 · 기준표 필수 서류가 모두 들어왔습니다.</span>'}
      </div>
      <p class="rv-note">서류 종류가 틀렸으면 목록에서 고르세요. 바로 다시 판정하고 이력에 남깁니다.</p>`;
    node.querySelectorAll("[data-doc]").forEach((b) => b.addEventListener("click", () => openDoc(b.dataset.doc)));
    node.querySelectorAll("[data-doctype]").forEach((sel) =>
      sel.addEventListener("change", async () => {
        sel.disabled = true;
        try {
          await DA.api(`/api/docs/${encodeURIComponent(sel.dataset.doctype)}/doctype`, { json: { doc_type: sel.value } });
          DA.toast("서류 종류를 바꾸고 다시 판정했습니다. 이력에 남겼습니다.");
          await DA.refresh();
        } catch (e) {
          sel.disabled = false;
          DA.toast(e.message, "error");
        }
      })
    );
  }

  // ---- 02 document viewer -------------------------------------------------
  // Marks per character (found values, masked personal data, the part read by OCR) and the OCR ranges of table
  // cells: text.js (DA.text), which converts the server's code-point offsets to the UTF-16 offsets of JavaScript
  // strings (an emoji or a CJK Extension B character is two units).
  const { markRanges, cellSpans } = DA.text;

  function blockHtml(b, raws) {
    let masked = 0;
    let inner;
    if (b.table && b.table.length) {
      const spans = cellSpans(b.table, b.ocr_spans);
      const rows = b.table
        .map((r, i) => {
          const cells = r
            .map((c, ci) => {
              const m = markRanges(c || "", raws, spans[i][ci]);
              masked += m.masked;
              return i === 0 ? `<th>${m.html}</th>` : `<td>${m.html}</td>`;
            })
            .join("");
          return `<tr>${cells}</tr>`;
        })
        .join("");
      inner = `<table class="rv-dtable">${rows}</table>`;
    } else {
      const m = markRanges(b.text || "", raws, b.ocr_spans);
      masked += m.masked;
      inner = b.kind === "heading" ? `<h4>${m.html}</h4>` : `<p>${m.html.replace(/\n/g, "<br>")}</p>`;
    }
    const label = masked ? '<span class="rv-masklab">개인정보 가림</span>' : "";
    return { html: inner + label + (b.ocr ? DA.ocrMark() : ""), masked };
  }

  function renderViewer(node, ctx, overlay) {
    const v = S.viewer;
    if (!v) {
      node.innerHTML = '<p class="rv-ph">문서 추출 · 근거 색인</p><p class="muted">열 수 있는 서류가 없습니다.</p>';
      return;
    }
    if (v.context && v.context.itemId) {
      // drawn again from fresh data (e.g. a full redraw after a new run): show the item's judgment as it is now
      const j = (ctx.data.judgments || []).find((x) => x.item_id === v.context.itemId);
      if (j) v.context = itemContext(j, evidenceBlocks(j, v.docId));
    }
    const doc = docById(ctx.data, v.docId);
    const back = overlay
      ? `<button type="button" class="rv-back" data-act="back">${DA.icon("back")}${
          v.origin === "summary" ? "요약으로 돌아가기" : v.from === "index" ? "검색 결과로 돌아가기" : "판정표로 돌아가기"}</button>`
      : "";
    node.innerHTML = `
      <div class="rv-head"><p class="rv-ph">${overlay ? "근거 원문" : "문서 추출 · 근거 색인"}</p>${back}</div>
      ${v.context ? ctxHtml(v.context) : ""}
      <div class="rv-doc">
        <div class="rv-dh"><span>${esc(doc.filename)} <i class="rv-tag">${esc(doc.doc_type_tag)}</i></span><span class="rv-pg">${doc.page_count || 1}쪽</span></div>
        <div class="rv-pages" data-rv="pages"><p class="muted rv-loading">원문을 불러오는 중</p></div>
        <div class="rv-stat" data-rv="stat"></div>
      </div>
      <div class="rv-values" data-rv="values"></div>`;
    const backBtn = node.querySelector("[data-act=back]");
    if (backBtn)
      backBtn.addEventListener("click", () => {
        const toSummary = S.viewer && S.viewer.origin === "summary";
        S.viewer = null;
        if (toSummary) return DA.showSummary();
        rerender();
      });
    const fields = (ctx.data.fields || []).filter((f) => f.doc_id === doc.id);
    renderValues(node.querySelector("[data-rv=values]"), fields, doc);
    loadPages(doc.id).then((p) => {
      if (!S.viewer || S.viewer.docId !== doc.id || !node.contains(node.querySelector("[data-rv=pages]"))) return;
      fillPages(node, p, fields);
    });
  }

  async function loadPages(docId) {
    if (S.pages[docId]) return S.pages[docId];
    try {
      S.pages[docId] = await DA.api(`/api/docs/${encodeURIComponent(docId)}/pages`);
    } catch (e) {
      DA.toast(e.message, "error");
      S.pages[docId] = { pages: [] };
    }
    return S.pages[docId];
  }

  function fillPages(node, p, fields) {
    const v = S.viewer;
    const rawsBy = {};
    for (const f of fields) {
      if (f.block_id == null) continue;
      (rawsBy[f.block_id] = rawsBy[f.block_id] || []).push(f.raw || f.value);
    }
    let tables = 0;
    let blocks = 0;
    let masked = 0;
    const html = (p.pages || [])
      .map((pg) => {
        const inner = pg.blocks
          .map((b) => {
            blocks += 1;
            if (b.kind === "table") tables += 1;
            const r = blockHtml(b, rawsBy[b.id] || []);
            masked += r.masked;
            const has = rawsBy[b.id] ? " has" : "";
            const focus = v && v.blockId === b.id ? " focus" : v && v.context && v.context.blockIds.includes(b.id) ? " ev" : "";
            return `<div class="rv-blk${has}${focus}${b.ocr ? " ocr" : ""}" id="rv-blk-${b.id}" data-block="${b.id}">${r.html}</div>`;
          })
          .join("");
        return `<section class="rv-page" data-page="${pg.page}"><div class="rv-pnum">${pg.page}쪽</div>${inner}</section>`;
      })
      .join("");
    const pagesEl = node.querySelector("[data-rv=pages]");
    pagesEl.innerHTML = html || '<p class="muted">이 서류에서 읽은 글이 없습니다. 원본 파일을 직접 확인하세요.</p>';
    node.querySelector("[data-rv=stat]").innerHTML =
      `<span>추출 쪽 <b>${(p.pages || []).length}</b></span><span>표 <b>${tables}</b></span>` +
      `<span>색인 문장 <b>${blocks}</b></span><span>가림 <b>${masked}</b></span>` +
      `<span>찾은 값 <b>${fields.length}</b></span>`;
    const target =
      (v && v.blockId && pagesEl.querySelector(`#rv-blk-${v.blockId}`)) ||
      (v && v.page && pagesEl.querySelector(`[data-page="${v.page}"]`));
    if (target) scrollWithin(pagesEl, target, false);
  }

  // Bring a block to the middle of the page box only: the item's judgment above the page and the
  // «돌아가기» button stay where they are.
  function scrollWithin(box, el, smooth) {
    const top = el.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop;
    const to = Math.max(0, top - (box.clientHeight - Math.min(el.offsetHeight, box.clientHeight)) / 2);
    if (smooth && !DA.reducedMotion()) box.scrollTo({ top: to, behavior: "smooth" });
    else box.scrollTop = to;
  }

  function renderValues(el, fields, doc) {
    if (!fields.length) {
      el.innerHTML = `<p class="rv-ph">이 서류에서 찾은 값</p><p class="muted small">찾은 값이 없습니다.</p>`;
      return;
    }
    const sorted = [...fields].sort((a, b) => (a.block_id || 0) - (b.block_id || 0));
    el.innerHTML =
      `<p class="rv-ph">이 서류에서 찾은 값</p><div class="rv-vlist">` +
      sorted
        .map(
          (f) => `<button type="button" class="rv-val${fieldKind(f.key) === "pii" ? " pii" : ""}${f.ocr ? " ocr" : ""}" data-block="${f.block_id}" data-page="${f.page}">
            <span class="k">${esc(fieldLabel(f.key))}</span>
            <span class="v">${esc(fmtValue(f.key, f.value))}${f.ocr ? DA.ocrMark() : ""}</span>
            <span class="c" title="추출 확신도">${(+f.confidence).toFixed(2)}</span>
          </button>`
        )
        .join("") +
      `</div>`;
    el.querySelectorAll(".rv-val").forEach((b) =>
      b.addEventListener("click", () => {
        S.viewer = { ...S.viewer, docId: doc.id, blockId: +b.dataset.block, page: +b.dataset.page };
        const node = document.getElementById("pane-main");
        node.querySelectorAll(".rv-blk.focus").forEach((x) => x.classList.remove("focus"));
        const t = node.querySelector(`#rv-blk-${b.dataset.block}`);
        if (t) {
          t.classList.add("focus");
          const box = node.querySelector("[data-rv=pages]");
          if (box) scrollWithin(box, t, true);
          else t.scrollIntoView({ block: "center", behavior: "smooth" });
        }
      })
    );
  }

  // ---- 03 evidence search ------------------------------------------------
  function hlTerms(text, q) {
    const terms = q.split(/\s+/).filter((t) => t.length >= 2);
    let html = esc(text);
    for (const t of terms) html = html.split(esc(t)).join(`<mark>${esc(t)}</mark>`);
    return html;
  }

  function renderSearch(node, ctx) {
    const s = S.search;
    if (!S.suggest || S.suggestOld) {
      // drawn with the words at hand (none the first time); new ones are drawn when they arrive and differ,
      // unless a word is being typed
      S.suggest = S.suggest || [];
      S.suggestOld = false;
      const cid = ctx.caseId;
      loadSuggest().then((words) => {
        if (DA.state.caseId !== cid || words.join("\n") === S.suggest.join("\n")) return;
        S.suggest = words;
        const pane = document.getElementById("pane-main");
        const typed = pane.querySelector(".rv-search input");
        if (!pane.querySelector(".rv-suggest") || DA.state.step !== "index" || (typed && typed.value !== S.search.q)) return;
        renderMain(pane, ctxNow());
      });
    }
    const suggest = S.suggest;
    const results = s.results
      ? s.results.results.length
        ? s.results.results
            .map(
              (e) => `<button type="button" class="rv-hit" data-doc="${esc(e.doc_id)}" data-page="${e.page}" data-block="${e.block_id}">
                <span class="where">${esc(e.filename)} · ${e.page}쪽</span>
                <span class="snip">${hlTerms(e.snippet, s.results.query)}</span>
              </button>`
            )
            .join("")
        : '<p class="muted">찾은 근거가 없습니다. 다른 낱말로 찾아 보세요.</p>'
      : '<p class="muted">찾을 낱말을 넣으면 서류 전체에서 근거 문장과 쪽을 찾습니다.</p>';
    const chans = s.results ? s.results.channels.map((c) => ({ trigram: "글자 조각", words: "낱말", semantic: "의미" }[c] || c)).join(" · ") : "";
    node.innerHTML = `
      <p class="rv-ph">근거 색인 · 검색</p>
      <form class="rv-search" data-rv="search">
        <input type="search" name="q" value="${esc(s.q)}" placeholder="${esc(suggest.length ? `예: ${suggest[0]}` : "찾을 낱말")}" aria-label="찾을 낱말">
        <button type="submit" class="btn tone"${s.busy ? " disabled" : ""}>찾기</button>
      </form>
      <div class="rv-suggest">${suggest.map((q) => `<button type="button" class="rv-mini" data-q="${esc(q)}">${esc(q)}</button>`).join("")}</div>
      <div class="rv-hits">${results}</div>
      <p class="rv-note">${chans ? `검색 방식 ${esc(chans)} · ` : ""}가려진 개인정보는 찾지 않습니다. 결과를 누르면 원문 쪽이 열립니다.</p>`;
    const run = async (q) => {
      q = (q || "").trim();
      if (!q) return DA.toast("찾을 낱말을 입력하세요.", "error");
      S.search = { q, results: s.results, busy: true };
      try {
        S.search.results = await DA.api(`/api/search?case_id=${encodeURIComponent(ctx.caseId)}&q=${encodeURIComponent(q)}&k=8`);
      } catch (e) {
        DA.toast(e.message, "error");
      }
      S.search.busy = false;
      if (DA.state.step === "index") renderMain(node, ctxNow());
    };
    node.querySelector("[data-rv=search]").addEventListener("submit", (e) => {
      e.preventDefault();
      run(e.target.q.value);
    });
    node.querySelectorAll("[data-q]").forEach((b) => b.addEventListener("click", () => run(b.dataset.q)));
    node.querySelectorAll(".rv-hit").forEach((b) =>
      b.addEventListener("click", () => openDoc(b.dataset.doc, +b.dataset.page, +b.dataset.block))
    );
  }

  // ---- 04 judgments --------------------------------------------------------
  function evidenceLinks(j) {
    // one link per document page; the viewer highlights every evidence block on it
    const groups = [];
    for (const e of j.evidence || []) {
      const g = groups.find((x) => x.doc_id === e.doc_id && x.page === e.page);
      if (g) {
        g.snips.push(e.snippet);
        g.ocr = g.ocr || !!e.ocr;
      } else groups.push({ ...e, snips: [e.snippet], ocr: !!e.ocr });
    }
    if (!groups.length) return "";
    return (
      '<div class="rv-evs"><span class="rv-evlab">근거</span>' +
      groups
        .map(
          (e) => `<button type="button" class="rv-ev${e.ocr ? " ocr" : ""}" data-item="${esc(j.item_id)}" data-doc="${esc(e.doc_id)}" data-page="${e.page}"
            data-block="${e.block_id == null ? "" : e.block_id}" title="${esc(e.snips.join(" / "))}">${esc(e.filename)} ${e.page}쪽${e.ocr ? DA.ocrMark() : ""}</button>`
        )
        .join("") +
      "</div>"
    );
  }

  // The judgment shown above an evidence view. It keeps the item's id, so polling can refresh it when a
  // pending item is decided while the reviewer reads (a pending item without override shows «판정 중»).
  function itemContext(j, blockIds) {
    const waiting = !!j.pending && !(j.override && j.override.verdict);
    return { itemId: j.item_id, label: `${j.item_id} ${j.title}`, reason: j.reason, verdict: DA.verdictOf(j),
      pending: waiting, blockIds };
  }

  function ctxHtml(c) {
    const chip = c.pending
      ? '<span class="chip pending">판정 중</span>'
      : `<span class="chip ${esc(c.verdict)}">${esc(DA.verdictLabel(c.verdict))}</span>`;
    return `<div class="rv-ctx">${chip}
              <b>${esc(c.label)}</b><span>${esc(c.reason)}</span></div>`;
  }

  function evidenceBlocks(j, docId) {
    return (j.evidence || []).filter((e) => e.doc_id === docId && e.block_id != null).map((e) => e.block_id);
  }

  function openEvidence(btn) {
    const j = (DA.state.data.judgments || []).find((x) => x.item_id === btn.dataset.item);
    const docId = btn.dataset.doc;
    const context = j ? itemContext(j, evidenceBlocks(j, docId)) : null;
    openDoc(docId, +btn.dataset.page, btn.dataset.block ? +btn.dataset.block : null, context);
  }

  function basisCell(j) {
    if (j.pending) {
      return `<div class="rv-model off pending"><p class="lab">로컬 모델 · 판정 중<b>–</b></p>
        <div class="track"></div><p class="rv-reason">${esc(j.reason)}</p></div>`;
    }
    if (j.method === "model" && !(j.guard && j.probability == null)) {
      const thr = j.threshold != null ? +j.threshold : null;
      if (j.probability == null) {
        return `<div class="rv-model off"><p class="lab">로컬 모델 · 선택지 확률<b>–</b></p>
          <div class="track">${thr != null ? `<span class="thr" style="left:${thr * 100}%"></span>` : ""}</div>
          <p class="rv-reason">${esc(j.reason)}</p></div>`;
      }
      const p = +j.probability;
      const pct = Math.max(0, Math.min(100, p * 100));
      const thrHtml = thr != null ? `<span class="thr" style="left:${thr * 100}%"></span><span class="thrl${thr > 0.88 ? " end" : thr < 0.12 ? " start" : ""}" style="left:${thr * 100}%">문턱 ${thr.toFixed(2)}</span>` : "";
      return `<div class="rv-model${thr != null && p < thr ? " below" : ""}"><p class="lab">로컬 모델 · 선택지 확률<b>${p.toFixed(2)}</b></p>
        <div class="track"><i style="width:${pct}%"></i>${thrHtml}</div>
        <p class="rv-reason">${esc(j.reason)}</p></div>`;
    }
    if (j.method === "rule" || j.guard) {
      // why a code guard held the item for a person (server: models.Judgment.guard)
      const what = GUARD_LABEL[j.guard] || "코드 판정";
      return `<span class="rv-rule${j.guard ? " held" : ""}"><small>${what}</small>${esc(j.reason)}</span>`;
    }
    return `<p class="rv-reason">${esc(j.reason)}</p>`;
  }

  function verdictCell(j) {
    const v = DA.verdictOf(j);
    const ov = j.override;
    if (j.pending) {
      // no machine verdict to correct yet (the server refuses an override until the model has decided)
      return `<div class="rv-verdict">${
        ov
          ? `<span class="chip ${esc(v)}">${esc(DA.verdictLabel(v))}</span><span class="rv-ov">모델 판정 중</span>`
          : '<span class="chip pending">판정 중</span>'
      }</div>`;
    }
    return `<div class="rv-verdict">
      <span class="chip ${esc(v)}">${esc(DA.verdictLabel(v))}</span>
      ${ov ? `<span class="rv-ov">원래 ${esc(DA.verdictLabel(j.verdict))}</span>` : ""}
      <button type="button" class="rv-edit" data-edit="${j.id}" aria-label="${esc(j.title)} 판정 수정">${ov ? "다시 수정" : "수정"}</button>
    </div>`;
  }

  function overrideForm(j) {
    const cur = DA.verdictOf(j);
    const opts = S.vocab.verdicts
      .map(
        (v) => `<label class="rv-opt"><input type="radio" name="ov-${j.id}" value="${esc(v.code)}"${v.code === cur ? " checked" : ""}>
          <span class="chip ${esc(v.code)}">${esc(v.label)}</span></label>`
      )
      .join("");
    return `<form class="rv-ovform" data-ovform="${j.id}">
      <p class="rv-ovtitle">판정 수정 · ${esc(j.title)}</p>
      <div class="rv-opts">${opts}</div>
      <input type="text" name="note" maxlength="300" placeholder="수정 사유 (예: 배치표 2쪽에 추가 인원 기재 확인)" value="${esc((j.override && j.override.note) || "")}" aria-label="수정 사유">
      <div class="btn-row">
        <button type="submit" class="btn tone">저장 · 이력 기록</button>
        <button type="button" class="btn" data-act="cancel">닫기</button>
        ${j.override ? '<button type="button" class="btn" data-act="clear">원래 판정으로</button>' : ""}
      </div>
    </form>`;
  }

  function rowHtml(j) {
    return `<div class="rv-tr${j.override ? " overridden" : ""}${j.pending ? " pending" : ""}" data-item="${esc(j.item_id)}">
          <div class="q"><p>${esc(j.title)}</p><small><i>${esc(j.item_id)}</i> ${esc(j.area || "")}${
            j.unreviewed ? DA.unreviewedMark() : ""}</small></div>
          <div class="ev">${basisCell(j)}${
            j.override ? `<p class="rv-ovnote"><b>담당자 수정</b>${esc(j.override.note || "")}</p>` : ""
          }${
            // a re-run invalidated the reviewer's decision (server: judge.carry_plan); the gate asks for a new one
            j.reask && !(j.override && j.override.verdict)
              ? '<p class="rv-ovnote reask"><b>담당자 판단 다시 필요</b>판정 근거가 바뀌어 이전 판단을 지웠습니다 · «수정»에서 다시 판단해 주세요</p>'
              : ""
          }${evidenceLinks(j)}</div>
          ${verdictCell(j)}
          ${S.editing === j.id ? overrideForm(j) : ""}
        </div>`;
  }

  function wireRows(root, node) {
    root.querySelectorAll(".rv-ev").forEach((b) => b.addEventListener("click", () => openEvidence(b)));
    root.querySelectorAll("[data-edit]").forEach((b) =>
      b.addEventListener("click", () => {
        const id = +b.dataset.edit;
        S.editing = S.editing === id ? null : id;
        renderJudge(node, ctxNow());
        const f = node.querySelector(`[data-ovform="${id}"] input[name=note]`);
        if (f) f.focus();
      })
    );
  }

  function renderJudge(node, ctx) {
    const js = ctx.data.judgments || [];
    if (!js.length) {
      node.innerHTML = '<p class="rv-ph">기준별 판정</p><p class="muted">아직 판정 결과가 없습니다. 검토할 서류를 넣으면 자동으로 판정합니다.</p>';
      return;
    }
    // what the table in force is for (server: scope), else its title, else the plain word
    const table = (ctx.data.scope && ctx.data.scope.table) || (ctx.data.criteria && ctx.data.criteria.title) || "기준";
    node.innerHTML = `
      <p class="rv-ph">기준별 판정 · ${esc(table)}</p>
      <div class="rv-table">
        <div class="rv-tr th"><span>확인항목</span><span>판정 근거</span><span>판정</span></div>
        ${js.map(rowHtml).join("")}
      </div>
      <p class="rv-sum">${esc(DA.summaryText(ctx.data.summary))}</p>
      <p class="rv-note">숫자·날짜·제출 여부는 코드가 판정하고, 의미 판단은 로컬 모델 확률이 문턱보다 낮으면 판단 유보로 둡니다. 근거를 누르면 원문 쪽이 열립니다.</p>`;
    wireRows(node, node);
    const form = node.querySelector("[data-ovform]");
    if (form) {
      const id = +form.dataset.ovform;
      const send = async (payload, msg) => {
        try {
          await DA.api(`/api/judgments/${id}/override`, { json: payload });
          S.editing = null;
          DA.toast(msg);
          await DA.refresh();
        } catch (e) {
          DA.toast(e.message, "error");
          if (e.status === 409 && !/판정하는 중/.test(e.message)) {
            // the row was replaced by a re-run, the case is outdated or being changed: show what is there now
            S.editing = null;
            await DA.refresh();
          }
        }
      };
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        const picked = form.querySelector("input[type=radio]:checked");
        send({ verdict: picked ? picked.value : null, note: form.note.value }, "판정을 수정하고 이력에 남겼습니다.");
      });
      form.querySelector("[data-act=cancel]").addEventListener("click", () => {
        S.editing = null;
        renderJudge(node, ctxNow());
      });
      const clear = form.querySelector("[data-act=clear]");
      if (clear) clear.addEventListener("click", () => send({ verdict: null, note: form.note.value }, "원래 판정으로 되돌리고 이력에 남겼습니다."));
    }
  }

  // ---- model items judged in the background: poll while any is 판정 중 -----------------------
  // GET /api/cases/{id} every 2 s while the case view shows a case with pending items. Changed rows
  // are replaced in place, so the scroll position, an open override form and an open evidence view
  // stay as they are; other panes update through the "judgments:update" event.
  const POLL_MS = 2000;
  let pollTimer = null;

  function caseVisible(cid) {
    return !!cid && DA.state.caseId === cid && !document.getElementById("view-case").hidden;
  }

  function schedulePoll() {
    const cid = DA.state.caseId;
    if (pollTimer || !caseVisible(cid) || !DA.hasPending(DA.state.data)) return;
    pollTimer = setTimeout(() => pollOnce(cid), POLL_MS);
  }

  async function pollOnce(cid) {
    pollTimer = null;
    const base = DA.state.data;
    if (!caseVisible(cid)) return schedulePoll(); // left the view or opened another case
    let fresh = null;
    try {
      fresh = await DA.api(`/api/cases/${encodeURIComponent(cid)}`);
    } catch (e) {
      /* keep the screen as it is and try again on the next tick */
    }
    // a full refresh (e.g. after an override) may have drawn newer data meanwhile: keep that
    if (fresh && caseVisible(cid) && DA.state.data === base) applyFresh(base, fresh);
    schedulePoll();
  }

  function runOf(data) {
    const js = (data && data.judgments) || [];
    return js.length ? js[0].run_id : null;
  }

  function applyFresh(old, fresh) {
    if (!runOf(old) || runOf(old) !== runOf(fresh) || old.judgments.length !== fresh.judgments.length) {
      return DA.refresh(); // judged again elsewhere (another window, the folder watcher): draw it all again
    }
    DA.state.data = fresh;
    if (JSON.stringify(old.judgments) === JSON.stringify(fresh.judgments)) return; // the model is still busy
    const node = document.getElementById("pane-main");
    const table = node.querySelector(".rv-table");
    if (table) {
      const top = node.scrollTop;
      const before = {};
      old.judgments.forEach((j) => (before[j.id] = JSON.stringify(j)));
      for (const j of fresh.judgments) {
        if (before[j.id] === JSON.stringify(j) || S.editing === j.id) continue;
        const row = [...table.querySelectorAll(".rv-tr[data-item]")].find((r) => r.dataset.item === j.item_id);
        if (!row) continue;
        const tmp = document.createElement("div");
        tmp.innerHTML = rowHtml(j).trim();
        const next = tmp.firstElementChild;
        row.replaceWith(next);
        wireRows(next, node);
      }
      const sum = node.querySelector(".rv-sum");
      if (sum) sum.textContent = DA.summaryText(fresh.summary);
      node.scrollTop = top;
    }
    refreshViewerContext(node, fresh);
    DA.emit("judgments:update", fresh);
  }

  // An evidence view opened from an item: show the item's current judgment (e.g. «판정 중» -> 충족).
  function refreshViewerContext(node, fresh) {
    const c = S.viewer && S.viewer.context;
    if (!c || !c.itemId) return;
    const j = fresh.judgments.find((x) => x.item_id === c.itemId);
    if (!j) return;
    const next = itemContext(j, c.blockIds);
    if (next.verdict === c.verdict && next.reason === c.reason && next.pending === c.pending) return;
    S.viewer.context = next;
    const el = node.querySelector(".rv-ctx");
    if (el) el.outerHTML = ctxHtml(next);
  }

  DA.on("case:loaded", () => setTimeout(schedulePoll, 0)); // after the panes are drawn

  // ---- home: inbox line under the drop zone + refresh when the watcher ingests ----------
  let homeTimer = null;
  let ledgerSig = null;

  function ledgerSignature(st) {
    return (st.recent || []).map((r) => `${r.sha256}:${r.status}`).join("|");
  }

  async function renderHomeInbox() {
    const drop = document.getElementById("drop");
    if (!drop) return;
    let el = document.getElementById("rv-home-inbox");
    if (!el) {
      el = document.createElement("div");
      el.id = "rv-home-inbox";
      el.className = "rv-home-inbox";
      // inside the hero, under its three facts; right after the drop zone otherwise
      const slot = document.getElementById("hero-inbox-slot");
      if (slot) slot.appendChild(el);
      else drop.insertAdjacentElement("afterend", el);
    }
    let st;
    try {
      st = await DA.api("/api/watch");
    } catch (e) {
      el.hidden = true;
      return;
    }
    S.inbox = st;
    ledgerSig = ledgerSignature(st);
    const err = (st.recent || []).find((r) => r.status === "error");
    el.hidden = false;
    el.innerHTML = `${DA.icon("folder")}<span>받은 서류 폴더에 넣어도 자동으로 정리합니다</span>
      <span class="rv-path" title="${esc(st.inbox)}">${esc(st.inbox)}</span>
      <button type="button" class="rv-mini" data-act="open-inbox">폴더 열기</button>
      ${err ? `<span class="rv-home-err">${esc(err.name)} · ${esc(err.message)}</span>` : ""}`;
    el.querySelector("[data-act=open-inbox]").addEventListener("click", async () => {
      try {
        await DA.api("/api/watch", { json: { action: "open" } });
      } catch (e) {
        DA.toast(e.message, "error");
      }
    });
    if (!homeTimer) {
      homeTimer = setInterval(async () => {
        if (document.getElementById("view-home").hidden) {
          clearInterval(homeTimer);
          homeTimer = null;
          return;
        }
        try {
          const now = await DA.api("/api/watch");
          if (ledgerSignature(now) !== ledgerSig) {
            ledgerSig = ledgerSignature(now);
            if ((now.recent || []).some((r) => r.status === "done")) DA.toast("받은 서류 폴더의 자료를 정리했습니다.");
            DA.refresh(); // no case open: reloads the case list and this line
          }
        } catch (e) {
          /* server closed: the shell shows its own message on the next action */
        }
      }, 4000);
    }
  }
  DA.on("home:loaded", renderHomeInbox);
  // core's loadHome does not emit home:loaded while the case list is empty
  document.addEventListener("DOMContentLoaded", () => renderHomeInbox());

  DA.registerPane("docs", { render: renderDocs });
  DA.registerPane("main", { render: renderMain });
  DA.review = { openDoc, openItemEvidence, state: S };
})();
