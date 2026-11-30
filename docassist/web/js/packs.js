/* «검토 기준»: the user drops the standards documents (규정·기준표·지침), looks over the check items the
 * program drew from them, and applies them with one button. Owner: foundation (screens).
 * The built-in table is called by DA.builtinName: «예시 기준(가상)» while the server marks it `example`.
 *
 * API (docassist/routes_packs.py):
 *   GET    /api/packs                       {active, builtin:{id,title,version,items,example}, packs:[...]}
 *   POST   /api/packs  (multipart files, title)  {pack, problems}  a draft, not applied
 *   GET    /api/packs/{id}                  {pack, items:[...], problems, checks:[{kind,label,params}]}
 *   PUT    /api/packs/{id}/items/{item}     title, question, method, check, params, enabled, reviewed ...
 *   POST   /api/packs/{id}/review-all       every enabled item reviewed
 *   POST   /api/packs/{id}/apply            {active, outdated_cases}  («builtin» goes back to the built-in table)
 *   DELETE /api/packs/{id}                  not the active one
 *   GET    /api/packs/template              the spreadsheet template (xlsx)
 *   GET    /api/packs/{id}/export           table.yaml download
 * Nothing here leaves the PC; the documents are copied into the data folder and never changed.
 */
(function () {
  "use strict";
  const { esc } = DA;

  // the four plain ways of checking an item (the API's method_label wins when it gives one)
  const WAYS = [
    { key: "model", label: "AI 판단" },
    { key: "text_present", label: "내용 있음" },
    { key: "doc_present", label: "서류 있음" },
    { key: "number", label: "숫자 기준" },
  ];
  const NUMBER_KINDS = ["number_at_least", "number_at_most", "ratio_at_least"];
  const UNITS = ["명", "원", "시간", "일", "회", "%"];

  const S = {
    node: null, list: null, unavailable: false, open: null, openId: null, fresh: false, problems: null,
    editing: null, sources: new Set(), busy: "", formError: "", confirmDel: null, vocab: null, uploading: false,
    draft: null, // what is typed in the open «고치기» form: {id, v: {field name: value}}; a repaint draws it again
  };
  // the file kinds POST /api/packs reads (kordoc and criteria_pack._build)
  const ACCEPT = ".hwp,.hwpx,.pdf,.docx,.pptx,.xlsx,.xls,.csv,.txt,.md,.yaml,.yml,.zip,.png,.jpg,.jpeg,.webp";

  const wayOf = (it) => {
    if (it.method === "model") return "model";
    if (it.method === "check") return NUMBER_KINDS.includes(it.check) ? "number" : it.check;
    return it.method || "rule";
  };
  const wayLabel = (it) => it.method_label || (WAYS.find((w) => w.key === wayOf(it)) || {}).label || "코드 규칙";
  // the papers an item may name: the pack's own list (built-in types and the standards' extra papers), else the
  // app's vocabulary of document types
  const docTypes = () => {
    const own = S.open && S.open.pack && S.open.pack.doc_types;
    if (Array.isArray(own) && own.length) return own.map((d) => ({ key: d.key, label: d.label }));
    return ((S.vocab && S.vocab.doc_types) || []).filter((d) => d.code !== "other").map((d) => ({ key: d.code, label: d.label }));
  };
  const docLabel = (key) => {
    const t = docTypes().find((d) => d.key === key);
    return (t && t.label) || key || "";
  };
  const words = (v) => (Array.isArray(v) ? v : v ? String(v).split(/[,，、]/) : []).map((x) => String(x).trim()).filter(Boolean);
  const readOnly = () => S.openId === "builtin";

  async function ensureVocab() {
    if (S.vocab) return;
    try {
      S.vocab = await DA.api("/api/review/vocab");
    } catch (e) {
      S.vocab = { doc_types: [] };
    }
  }

  // what the item checks, in one plain line
  function whatLine(it) {
    const p = it.params || {};
    const way = wayOf(it);
    if (way === "model") return it.question || "";
    if (it.check === "text_present") {
      const any = words(p.any);
      const all = words(p.all);
      return [any.length ? `찾을 말 ${any.join(", ")}` : "", all.length ? `모두 있어야 할 말 ${all.join(", ")}` : ""].filter(Boolean).join(" · ");
    }
    if (it.check === "doc_present") return `서류 ${docLabel(p.doc)}`;
    if (it.check === "number_at_least" || it.check === "number_at_most") {
      return `${words(p.label).join("·") || "값"} ${p.value != null ? p.value : "?"}${p.unit || ""} ${it.check === "number_at_most" ? "이하" : "이상"}`;
    }
    if (it.check === "ratio_at_least") {
      // no word of an example here: without the standards' own words the line reads «기준 인원 N명당 1명 이상»
      const per = words(p.per).join("·") || "기준 인원";
      const of = words(p.of).join("·");
      return `${per} ${p.per_count != null ? p.per_count : "?"}명당 ${of ? `${of} ` : ""}1명 이상`;
    }
    return it.question || it.basis || "";
  }

  // ---- data --------------------------------------------------------------------------------------
  async function loadList() {
    try {
      S.list = await DA.api("/api/packs");
      S.unavailable = false;
    } catch (e) {
      S.list = null;
      S.unavailable = e.status === 404 || e.status === 405;
      if (!S.unavailable) DA.toast(e.message, "error");
      try {
        const t = await DA.api("/api/criteria");
        S.builtinFallback = { title: t.title, items: (t.items || []).length, version: t.version, example: !!t.example };
      } catch (e2) {
        S.builtinFallback = null;
      }
    }
  }

  async function openPack(id, opts) {
    S.busy = "open";
    paint();
    try {
      const r = await DA.api(`/api/packs/${encodeURIComponent(id)}`);
      S.open = r;
      S.openId = id;
      S.fresh = !!(opts && opts.fresh);
      S.problems = (opts && opts.problems) || r.problems || [];
      S.editing = null;
      S.draft = null;
      S.formError = "";
      S.sources = new Set();
    } catch (e) {
      DA.toast(e.message, "error");
    }
    S.busy = "";
    paint();
    const ed = S.node.querySelector(".pk-editor");
    if (ed && !(opts && opts.keepScroll)) ed.scrollIntoView({ block: "start", behavior: DA.reducedMotion() ? "auto" : "smooth" });
  }

  async function reloadOpen() {
    if (!S.openId) return;
    try {
      const r = await DA.api(`/api/packs/${encodeURIComponent(S.openId)}`);
      S.open = r;
    } catch (e) {
      DA.toast(e.message, "error");
    }
  }

  async function upload(files) {
    if (!files || !files.length || S.uploading) return;
    if (S.unavailable) return DA.toast("이 판에는 검토 기준 기능이 없습니다. 프로그램을 최신 판으로 바꾼 뒤 다시 여세요.", "error");
    S.uploading = true;
    paint();
    const fd = new FormData();
    for (const f of files) fd.append("files", f, f.name);
    const stem = String(files[0].name).replace(/\.[^.]+$/, "");
    fd.append("title", files.length > 1 ? `${stem} 외 ${files.length - 1}개` : stem);
    try {
      const r = await DA.api("/api/packs", { method: "POST", body: fd });
      S.uploading = false;
      await loadList();
      const id = r.pack && r.pack.id;
      if (id) await openPack(id, { fresh: true, problems: r.problems || [] });
      else paint();
    } catch (e) {
      S.uploading = false;
      DA.toast(e.message, "error");
      paint();
    }
  }

  async function putItem(itemId, body, okMsg) {
    try {
      await DA.api(`/api/packs/${encodeURIComponent(S.openId)}/items/${encodeURIComponent(itemId)}`, { method: "PUT", json: body });
      await reloadOpen();
      await loadList();
      if (okMsg) DA.toast(okMsg);
      return true;
    } catch (e) {
      DA.toast(e.message, "error");
      return e;
    }
  }

  async function apply(id) {
    S.busy = "apply";
    paint();
    try {
      const r = await DA.api(`/api/packs/${encodeURIComponent(id)}/apply`, { method: "POST" });
      const n = Number(r.outdated_cases) || 0;
      const u = Number(r.unreviewed) || 0;
      DA.toast(id === "builtin"
        ? `${builtinShort()}으로 되돌렸습니다.${n ? ` 목록의 검토 건 ${n}건에 «다시 판정»이 표시됩니다.` : ""}`
        : `이 기준으로 검토합니다. 처음 화면에서 검토할 서류를 넣으세요.${n ? ` 목록의 검토 건 ${n}건에 «다시 판정»이 표시됩니다.` : ""}${
          u ? ` 검수 전 항목 ${u}개로 판정한 건은 그 항목을 확인할 때까지 확정할 수 없습니다.` : ""}`);
      await loadList();
      if (S.openId) await reloadOpen();
      DA.renderCriteriaStrip();
    } catch (e) {
      DA.toast(e.message, "error");
    }
    S.busy = "";
    paint();
  }

  async function removePack(id) {
    if (S.confirmDel !== id) {
      S.confirmDel = id;
      paint();
      setTimeout(() => {
        if (S.confirmDel === id) {
          S.confirmDel = null;
          paint();
        }
      }, 4000);
      return;
    }
    S.confirmDel = null;
    try {
      await DA.api(`/api/packs/${encodeURIComponent(id)}`, { method: "DELETE" });
      DA.toast("기준 묶음을 지웠습니다. 넣었던 기준 문서 사본도 함께 지웠습니다.");
      if (S.openId === id) {
        S.open = null;
        S.openId = null;
      }
      await loadList();
    } catch (e) {
      DA.toast(e.message, "error");
    }
    paint();
  }

  // ---- pieces --------------------------------------------------------------------------------------
  // The built-in table: «예시 기준(가상)» while the server marks it as the fictional example, «기본 기준» otherwise.
  const builtinInfo = () => (S.list && S.list.builtin) || S.builtinFallback || {};
  const builtinName = () => DA.builtinName(!!builtinInfo().example);
  const builtinShort = () => (builtinInfo().example ? "예시 기준" : "기본 기준");
  const builtinTag = () => (builtinInfo().example ? DA.exampleMark() : `<span class="tag">${esc(builtinName())}</span>`);

  function activeInfo() {
    if (S.list) {
      const a = S.list.active && (S.list.packs || []).find((p) => p.id === S.list.active);
      // the items in use (an item switched off is not judged); how many are off is said beside it
      if (a) {
        const used = a.enabled != null ? a.enabled : a.items;
        return { title: a.title, items: used, off: Math.max(0, (a.items || 0) - (used || 0)), kind: "기준 묶음", since: a.applied_at };
      }
      const b = S.list.builtin || {};
      return { title: DA.plainTitle(b.title, !!b.example), items: b.items, kind: builtinName() };
    }
    const f = S.builtinFallback || {};
    return { title: DA.plainTitle(f.title, !!f.example) || builtinName(), items: f.items, kind: builtinName() };
  }

  function bandHtml() {
    const a = activeInfo();
    return `<section class="pk-band">
        <div class="mesh" aria-hidden="true"><i></i><i></i><i></i></div>
        <div class="pk-band-inner">
          <div class="pk-intro">
            <h1>검토 기준</h1>
            <p>규정·기준표·지침 문서를 넣으면 확인항목을 뽑아 냅니다. 항목을 확인하고 적용하면 모든 검토 건을 그 기준으로 판정합니다. 문서는 이 PC 밖으로 나가지 않습니다.</p>
          </div>
          <div class="pk-active" aria-label="지금 적용 중인 기준">
            <span class="pk-active-lab"><i class="live" aria-hidden="true"></i>지금 적용 중 · <span class="pk-active-kind">${esc(a.kind)}</span></span>
            <b>${esc(a.title || "")}</b>
            <span>확인항목 <span class="num">${esc(a.items != null ? a.items : "–")}</span>개${a.off ? ` · 사용 안 함 ${a.off}개` : ""}${a.since ? ` · ${esc(DA.fmtDay(a.since))} 적용` : ""}</span>
          </div>
        </div>
      </section>`;
  }

  function dropHtml(compact) {
    if (S.unavailable) {
      return `<section class="pk-drop off" aria-label="기준 문서 넣기">
          <span class="pk-drop-icon">${DA.icon("alert")}</span>
          <h2>이 판에서는 기준 문서를 넣을 수 없습니다</h2>
          <p>프로그램을 최신 판으로 바꾼 뒤 다시 여세요. 지금은 ${esc(builtinName())}으로 검토합니다.</p>
        </section>`;
    }
    const busy = S.uploading;
    // one filled button on the screen: «이 기준으로 검토하기» while an own standard is open, else «파일 선택»
    const filled = !(S.open && !readOnly());
    return `<section class="pk-drop${compact ? " compact" : ""}${busy ? " busy" : ""}" id="pk-drop" tabindex="0" aria-label="기준 문서 넣기">
        <span class="pk-drop-icon">${DA.icon(busy ? "refresh" : "upload")}</span>
        <div class="pk-drop-text">
          <h2>${busy ? "기준 문서를 읽는 중입니다" : compact ? "다른 기준 문서를 넣으려면 여기에 놓으세요" : "기준 문서를 여기에 놓으세요"}</h2>
          <p>${busy ? "표와 조항에서 확인항목을 찾고 있습니다. 문서는 이 PC 안에서만 읽습니다." : "규정·기준표·지침 문서: 한글(HWP·HWPX), PDF, 워드, 엑셀, 그림, zip"}</p>
        </div>
        <div class="pk-drop-acts">
          <button type="button" class="btn${filled ? " primary" : ""}" id="pk-pick"${busy ? " disabled" : ""}>파일 선택</button>
          <a class="pk-template" href="/api/packs/template" download>${DA.icon("download")}엑셀 양식 받기</a>
        </div>
        <input type="file" id="pk-input" multiple hidden accept="${ACCEPT}">
      </section>`;
  }

  function wayOptions(it) {
    const way = wayOf(it);
    return WAYS.map((w) => `<option value="${w.key}"${w.key === way ? " selected" : ""}>${w.label}</option>`).join("");
  }

  function editForm(it) {
    const p = it.params || {};
    const way = S.editWay || wayOf(it);
    const isRule = !WAYS.some((w) => w.key === way); // «정해진 규칙»: a rule of the program, only its title is edited
    const kind = S.editKind || (NUMBER_KINDS.includes(it.check) ? it.check : "number_at_least");
    // what was typed wins over the stored item, so a repaint (another way picked, a refused save) loses nothing
    const typed = S.draft && S.draft.id === String(it.id) ? S.draft.v : {};
    const dv = (name, stored) => (name in typed ? typed[name] : stored == null ? "" : String(stored));
    const doc = dv("doc", p.doc);
    const docOpts = docTypes()
      .map((d) => `<option value="${esc(d.key)}"${d.key === doc ? " selected" : ""}>${esc(d.label)}</option>`).join("");
    const extraDoc = doc && !docTypes().some((d) => d.key === doc)
      ? `<option value="${esc(doc)}" selected>${esc(doc)}</option>` : "";
    const unit = dv("unit", p.unit);
    let fields = "";
    if (way === "model") {
      fields = `<label class="pk-f wide"><span>질문 · AI가 제출 서류에서 확인할 내용</span>
          <textarea name="question" rows="3" maxlength="400">${esc(dv("question", it.question))}</textarea></label>`;
    } else if (way === "text_present") {
      fields = `<label class="pk-f wide"><span>찾을 말 · 쉼표로 나눕니다. 하나라도 있으면 충족</span>
          <input name="any" type="text" value="${esc(dv("any", words(p.any).join(", ")))}" placeholder="예: 안전교육, 비상연락망"></label>`;
    } else if (way === "doc_present") {
      fields = `<label class="pk-f"><span>있어야 할 서류</span><select name="doc">${extraDoc}${docOpts}</select></label>`;
    } else if (way === "number") {
      const ratio = kind === "ratio_at_least";
      fields = `<label class="pk-f"><span>기준 형태</span><select name="kind">
            <option value="number_at_least"${kind === "number_at_least" ? " selected" : ""}>값이 기준값 이상</option>
            <option value="number_at_most"${kind === "number_at_most" ? " selected" : ""}>값이 기준값 이하</option>
            <option value="ratio_at_least"${ratio ? " selected" : ""}>몇 명당 1명 이상</option></select></label>` +
        (ratio
          ? `<label class="pk-f"><span>세는 사람 · 찾을 말</span><input name="of" type="text" required value="${esc(dv("of", words(p.of).join(", ")))}" placeholder="예: 운영요원"></label>
             <label class="pk-f"><span>기준이 되는 사람 · 찾을 말</span><input name="per" type="text" required value="${esc(dv("per", words(p.per).join(", ")))}" placeholder="예: 참가자"></label>
             <label class="pk-f short"><span>몇 명당</span><input name="per_count" type="number" min="1" step="1" required value="${esc(dv("per_count", p.per_count))}"></label>`
          : `<label class="pk-f"><span>찾을 말 · 값 앞에 적힌 이름</span><input name="label" type="text" required value="${esc(dv("label", words(p.label).join(", ")))}" placeholder="예: 대인 배상"></label>
             <label class="pk-f short"><span>기준값</span><input name="value" type="number" step="any" min="0" required value="${esc(dv("value", p.value))}"></label>
             <label class="pk-f short"><span>단위</span><select name="unit">${UNITS.map((u) => `<option${u === unit ? " selected" : ""}>${u}</option>`).join("")}</select></label>`);
    }
    return `<form class="pk-edit" data-edit-for="${esc(it.id)}">
        <div class="pk-edit-grid">
          <label class="pk-f wide"><span>확인항목 제목</span><input name="title" type="text" maxlength="60" required value="${esc(dv("title", it.title))}"></label>
          ${isRule
            ? `<div class="pk-f"><span>확인 방법</span><b class="pk-fixed-way">${esc(wayLabel(it))}</b>
                 <input type="hidden" name="way" value="rule">
                 <small class="muted">프로그램에 들어 있는 규칙으로 판정합니다. 여기서는 제목만 고칩니다.</small></div>`
            : `<label class="pk-f"><span>확인 방법</span><select name="way">${wayOptions({ ...it, method: way === "model" ? "model" : "check",
            check: way === "number" ? kind : way })}</select></label>`}
          ${fields}
        </div>
        ${S.formError ? `<p class="pk-err" role="alert">${DA.icon("alert")}${esc(S.formError)}</p>` : ""}
        <div class="pk-edit-btns">
          <button type="submit" class="btn tone"${S.busy === "save" ? " disabled" : ""}>${S.busy === "save" ? "저장하는 중…" : "저장 · 확인함"}</button>
          <button type="button" class="btn ghost" data-act="cancel-edit">취소</button>
        </div>
      </form>`;
  }

  // what the builder reported about one drawn item (problems carrying `item`): shown on that item's row, never
  // under «읽지 못한 부분», which lists what gave no item at all
  const itemProblems = (id) => (S.problems || []).filter((p) => p.item != null && String(p.item) === String(id));

  function itemHtml(it) {
    const ro = readOnly();
    const on = it.enabled !== false;
    const ok = !!it.reviewed || ro;
    const src = it.source || {};
    const srcOpen = S.sources.has(it.id);
    const where = [src.file, src.page ? `${src.page}쪽` : ""].filter(Boolean).join(" ") || it.basis || "";
    const notes = itemProblems(it.id);
    const scanned = notes.some((n) => /스캔/.test(n.why || ""));
    return `<li class="pk-item${on ? "" : " off"}${ok ? " ok" : ""}" data-item="${esc(it.id)}">
        ${ro ? '<span class="pk-switch ro" aria-hidden="true"></span>' : `<label class="pk-switch" title="${on ? "이 항목으로 판정합니다" : "이 항목은 판정하지 않습니다"}">
          <input type="checkbox" role="switch" data-act="enable"${on ? " checked" : ""} aria-label="${esc(it.title)} 사용">
          <span class="track" aria-hidden="true"><i></i></span><span class="lab">${on ? "사용" : "사용 안 함"}</span></label>`}
        <div class="pk-main">
          <div class="pk-top">
            <b class="pk-title">${esc(it.title)}</b>
            <span class="pk-id">${esc(it.id)}</span>
            <span class="pk-way w-${esc(wayOf(it))}">${esc(wayLabel(it))}</span>
            ${!ok ? DA.unreviewedMark() : ""}
            ${scanned ? '<span class="pk-flag scan" title="스캔 문서의 글자 인식 결과에서 뽑은 항목입니다">스캔 인식</span>' : ""}
          </div>
          <p class="pk-what">${esc(whatLine(it))}</p>
          ${notes.map((n) => `<p class="pk-note" role="note">${DA.icon("alert")}<span>${esc(n.why || "")}</span></p>`).join("")}
          <div class="pk-acts">
            <button type="button" class="pk-link" data-act="source" aria-expanded="${srcOpen}">${DA.icon("quote")}기준 원문${where ? ` <span>${esc(where)}</span>` : ""}</button>
            ${ro ? "" : `<button type="button" class="pk-link" data-act="edit" aria-expanded="${S.editing === it.id}">${DA.icon("pen")}고치기</button>`}
          </div>
          ${srcOpen ? `<blockquote class="pk-source">${src.text ? esc(src.text) : `기준 원문이 없습니다. ${esc(builtinName())}이거나 양식으로 넣은 항목입니다.`}
              ${where ? `<cite>${esc(where)}</cite>` : ""}</blockquote>` : ""}
          ${S.editing === it.id ? editForm(it) : ""}
        </div>
        ${ro ? "" : `<button type="button" class="pk-ok" data-act="review" aria-pressed="${ok}">${DA.icon("check")}${ok ? "확인함" : "확인"}</button>`}
      </li>`;
  }

  function editorHtml() {
    const r = S.open;
    if (!r) return "";
    const pack = r.pack || {};
    const items = r.items || [];
    const ro = readOnly();
    const enabled = items.filter((i) => i.enabled !== false);
    const reviewed = enabled.filter((i) => i.reviewed).length;
    const pct = enabled.length ? Math.round((reviewed / enabled.length) * 100) : 0;
    const groups = [];
    for (const it of items) {
      const area = it.area || "구분 없음";
      let g = groups.find((x) => x.area === area);
      if (!g) groups.push((g = { area, items: [] }));
      g.items.push(it);
    }
    const isActive = S.list ? (S.list.active || "builtin") === S.openId : S.openId === "builtin";
    const ids = new Set(items.map((i) => String(i.id)));
    const problems = (S.problems || []).filter((p) => p.item == null || !ids.has(String(p.item)));
    const sources = (pack.sources || []).map((s) => (typeof s === "string" ? s : s.name)).filter(Boolean);
    const empty = !ro && !items.length;   // nothing was drawn from the documents
    const noneOn = !ro && !enabled.length; // nothing to judge with
    const head = empty ? "확인항목을 찾지 못했습니다"
      : S.fresh ? `확인항목 ${items.length}개를 찾았습니다` : (ro ? DA.plainTitle(pack.title, !!builtinInfo().example) : pack.title) || (ro ? builtinName() : "기준 묶음");
    return `<section class="pk-editor" aria-labelledby="pk-ed-title">
        <header class="pk-ed-head">
          <div>
            <h2 id="pk-ed-title">${esc(head)}</h2>
            <p class="muted">${S.fresh ? `${esc(pack.title || "")} · ` : ""}${sources.length ? `${esc(sources.join(", "))} · ` : ""}${
              ro ? `고칠 수 없는 ${esc(builtinName())}입니다. 바꾸려면 기준 문서를 넣어 새 기준을 만드세요.`
                : empty ? "아래 «읽지 못한 부분»을 확인하고, 엑셀 양식에 항목을 적어 다시 넣으세요."
                  : "항목마다 원문과 확인 방법을 보고 «확인»을 누르세요."}</p>
          </div>
          <button type="button" class="btn ghost" data-act="close">${DA.icon("x")}닫기</button>
        </header>
        ${ro || empty ? "" : `<div class="pk-progress">
          <div class="pk-prog-text"><b>검수 <span class="num">${reviewed}</span> / <span class="num">${enabled.length}</span></b>
            <span class="muted">사용하는 항목 중 확인한 항목${items.length - enabled.length ? ` · 사용 안 함 ${items.length - enabled.length}개` : ""}</span></div>
          <div class="pk-bar" role="progressbar" aria-valuemin="0" aria-valuemax="${enabled.length}" aria-valuenow="${reviewed}" aria-label="검수한 항목"><i style="width:${pct}%"></i></div>
          <button type="button" class="btn" data-act="review-all"${reviewed === enabled.length || S.busy ? " disabled" : ""}>${DA.icon("check")}모두 확인함</button>
        </div>`}
        <div class="pk-groups">${groups.map((g) => `<section class="pk-group">
            <h3>${esc(g.area)} <span class="num">${g.items.length}</span></h3>
            <ul class="pk-items">${g.items.map(itemHtml).join("")}</ul></section>`).join("")}</div>
        ${problems.length ? `<section class="pk-problems"><h3>${DA.icon("alert")}읽지 못한 부분 <span class="num">${problems.length}</span></h3>
            <p class="muted">아래 부분에서는 확인항목을 뽑지 못했습니다. 원문을 직접 읽고, 필요한 항목은 엑셀 양식에 적어 넣으세요.</p>
            <ul>${problems.map((p) => `<li><b>${esc([p.file, p.page ? `${p.page}쪽` : ""].filter(Boolean).join(" "))}</b>
              <span>${esc(p.why || "")}</span>${p.text ? `<q>${esc(String(p.text).slice(0, 160))}</q>` : ""}</li>`).join("")}</ul></section>` : ""}
        ${ro ? "" : `<footer class="pk-apply">
          <div class="pk-apply-text">${isActive
            ? `<b>${DA.icon("check")}이 기준으로 검토하고 있습니다</b><span>항목을 고치면 검토 건에 «다시 판정»이 표시됩니다.</span>`
            : empty
              ? `<b>적용할 확인항목이 없습니다</b><span>위 «엑셀 양식 받기»로 받은 양식에 항목을 적어 넣거나, 확인 항목 표가 있는 기준 문서를 다시 넣으세요.</span>`
            : noneOn
              ? `<b>사용하는 항목이 없습니다</b><span>항목을 하나 이상 «사용»으로 바꾼 뒤 적용하세요.</span>`
            : reviewed < enabled.length
              ? `<b>검수 전 항목 ${enabled.length - reviewed}개</b><span>지금 적용할 수 있지만, 검수 전 항목으로 판정한 건은 그 항목을 확인할 때까지 의견을 확정할 수 없습니다.</span>`
              : `<b>모든 항목을 확인했습니다</b><span>적용하면 검토 건마다 «다시 판정»이 표시되고, 다시 판정하면 이 기준을 씁니다.</span>`}</div>
          <div class="pk-apply-btns">
            <button type="button" class="btn" data-act="revert"${(S.list && !S.list.active) || S.busy ? " disabled" : ""}>${DA.icon("refresh")}${esc(builtinShort())}으로 되돌리기</button>
            <button type="button" class="btn primary btn-lg" data-act="apply"${isActive || noneOn || S.busy ? " disabled" : ""}>${S.busy === "apply" ? "적용하는 중…" : "이 기준으로 검토하기"}</button>
          </div>
        </footer>`}
      </section>`;
  }

  function listHtml() {
    const packs = (S.list && S.list.packs) || [];
    const b = (S.list && S.list.builtin) || S.builtinFallback || {};
    const activeId = (S.list && S.list.active) || "builtin";
    const row = (p, builtin) => {
      const id = builtin ? "builtin" : p.id;
      const active = id === activeId;
      const srcs = builtin ? "프로그램에 들어 있는 기준표" : (p.sources || []).map((s) => (typeof s === "string" ? s : s.name)).join(", ");
      const unrev = !builtin && p.enabled != null && p.reviewed != null ? Math.max(0, p.enabled - p.reviewed) : 0;
      const used = builtin ? (b.items != null ? b.items : "–") : p.enabled != null ? p.enabled : p.items;
      const off = !builtin && p.enabled != null ? Math.max(0, p.items - p.enabled) : 0;
      return `<li class="pk-row${active ? " active" : ""}${S.openId === id ? " open" : ""}" data-pack="${esc(id)}">
          <div class="pk-row-main">
            <b>${esc(builtin ? DA.plainTitle(b.title, !!b.example) || builtinName() : p.title)}</b>
            ${active ? `<span class="pk-live">${DA.icon("check")}사용 중</span>` : ""}
            ${builtin ? builtinTag() : ""}
            <span class="pk-row-src">${esc(srcs)}</span>
          </div>
          <span class="pk-row-n">확인항목 <span class="num">${esc(used)}</span>개${off ? ` · 사용 안 함 ${off}` : ""}${unrev ? ` · <span class="pk-unrev">검수 전 ${unrev}</span>` : ""}</span>
          <span class="pk-row-day">${builtin ? "" : `만든 날 ${esc(DA.fmtDay(p.created_at))}`}</span>
          <span class="pk-row-acts">
            ${S.list ? `<button type="button" class="btn ghost" data-act="open">${DA.icon("eye")}열기</button>` : ""}
            ${S.list ? `<a class="btn ghost" href="/api/packs/${encodeURIComponent(id)}/export" download>${DA.icon("download")}내보내기</a>` : ""}
            ${builtin ? "" : `<button type="button" class="btn ghost danger" data-act="delete"${active ? ' disabled title="사용 중인 기준은 지울 수 없습니다. 다른 기준을 적용한 뒤 지우세요."' : ""}>${DA.icon("trash")}${
                S.confirmDel === id ? "한 번 더 누르면 지웁니다" : "지우기"}</button>`}
          </span>
        </li>`;
    };
    return `<section class="pk-list" aria-labelledby="pk-list-title">
        <div class="pk-list-head"><h2 id="pk-list-title">기준 목록</h2><span class="muted">${esc(builtinName())}과 넣은 기준 묶음 ${packs.length}개</span></div>
        <ul>${row(null, true)}${packs.map((p) => row(p, false)).join("")}</ul>
      </section>`;
  }

  // ---- render ------------------------------------------------------------------------------------
  function paint() {
    const node = S.node;
    if (!node || node.hidden) return; // left the screen while a request ran: it is drawn again on the next open
    const scroll = window.scrollY;
    const focus = focusKey(node);
    node.innerHTML = `<div class="pk">
        ${bandHtml()}
        <div class="pk-body">
          ${dropHtml(!!S.open)}
          ${S.busy === "open" && !S.open ? '<p class="pk-loading">불러오는 중</p>' : ""}
          ${editorHtml()}
          ${listHtml()}
        </div>
      </div>`;
    window.scrollTo(0, scroll);
    wire(node);
    if (focus) {
      // «지우기» is pressed twice, «열기» and «모두 확인함» repaint the screen: the control keeps the focus
      let el = node.querySelector(focus.sel);
      if (!el || el.disabled) el = focus.fallback ? node.querySelector(focus.fallback) : null;
      if (el && !el.disabled) {
        el.focus({ preventScroll: true });
        try {
          if (focus.caret != null && typeof el.setSelectionRange === "function") el.setSelectionRange(focus.caret, focus.caret);
        } catch (e) {
          /* a number field has no caret to set */
        }
      }
    }
  }

  function focusKey(node) {
    const a = document.activeElement;
    if (!a || a === node || !node.contains(a)) return null;
    const item = a.closest("[data-item]");
    const row = a.closest("[data-pack]");
    const scope = item ? `.pk-item[data-item="${CSS.escape(item.dataset.item)}"] `
      : row ? `.pk-row[data-pack="${CSS.escape(row.dataset.pack)}"] ` : "";
    const own = a.dataset.act ? `[data-act="${a.dataset.act}"]` : a.name ? `[name="${a.name}"]` : a.id ? `#${a.id}` : null;
    if (!own) return null;
    let caret = null;
    try {
      caret = typeof a.selectionStart === "number" ? a.selectionStart : null;
    } catch (e) {
      caret = null;
    }
    // a control that is gone or switched off after the repaint hands the focus to the nearest one that stays
    const fallback = item ? `.pk-item[data-item="${CSS.escape(item.dataset.item)}"] [data-act=edit]`
      : row ? `.pk-row[data-pack="${CSS.escape(row.dataset.pack)}"] [data-act=open]`
        : S.openId ? `.pk-row[data-pack="${CSS.escape(S.openId)}"] [data-act=open], .pk-editor [data-act=close]` : null;
    return { sel: scope + own, caret, fallback };
  }

  function wire(node) {
    const drop = node.querySelector("#pk-drop");
    const input = node.querySelector("#pk-input");
    if (drop && input) {
      node.querySelector("#pk-pick").addEventListener("click", (e) => {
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
      ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => {
        e.preventDefault();
        drop.classList.add("over");
      }));
      ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, () => drop.classList.remove("over")));
      drop.addEventListener("drop", (e) => {
        e.preventDefault();
        upload(e.dataTransfer.files);
      });
    }
    const on = (sel, fn) => node.querySelectorAll(sel).forEach((el) => el.addEventListener("click", fn));
    on("[data-act=close]", () => {
      const was = S.openId;
      S.open = null;
      S.openId = null;
      S.editing = null;
      S.draft = null;
      paint();
      if (was) node.querySelector(`.pk-row[data-pack="${CSS.escape(was)}"] [data-act=open]`)?.focus();
    });
    on("[data-act=apply]", () => apply(S.openId));
    on("[data-act=revert]", () => apply("builtin"));
    on("[data-act=review-all]", async () => {
      S.busy = "review";
      paint();
      try {
        await DA.api(`/api/packs/${encodeURIComponent(S.openId)}/review-all`, { method: "POST" });
        await reloadOpen();
        await loadList();
        DA.toast("사용하는 항목을 모두 확인함으로 표시했습니다.");
      } catch (e) {
        DA.toast(e.message, "error");
      }
      S.busy = "";
      paint();
    });
    node.querySelectorAll(".pk-row").forEach((row) => {
      const id = row.dataset.pack;
      const open = row.querySelector("[data-act=open]");
      if (open) open.addEventListener("click", () => openPack(id));
      const del = row.querySelector("[data-act=delete]");
      if (del) del.addEventListener("click", () => removePack(id));
    });
    node.querySelectorAll(".pk-item").forEach((li) => {
      const id = li.dataset.item;
      const it = ((S.open && S.open.items) || []).find((x) => String(x.id) === id);
      if (!it) return;
      const sw = li.querySelector("[data-act=enable]");
      if (sw) sw.addEventListener("change", async () => {
        sw.disabled = true;
        const res = await putItem(id, { enabled: sw.checked }, sw.checked ? `${it.title} 항목을 사용합니다.` : `${it.title} 항목을 판정에서 뺍니다.`);
        paint();
        if (res !== true) return;
        node.querySelector(`.pk-item[data-item="${CSS.escape(id)}"] [data-act=enable]`)?.focus();
      });
      li.querySelector("[data-act=source]").addEventListener("click", () => {
        if (S.sources.has(id)) S.sources.delete(id);
        else S.sources.add(id);
        paint();
        node.querySelector(`.pk-item[data-item="${CSS.escape(id)}"] [data-act=source]`)?.focus();
      });
      const ed = li.querySelector("[data-act=edit]");
      if (ed) ed.addEventListener("click", () => {
        S.editing = S.editing === id ? null : id;
        S.editWay = null;
        S.editKind = null;
        S.draft = null;
        S.formError = "";
        paint();
        node.querySelector(`[data-edit-for="${CSS.escape(id)}"] input[name=title]`)?.focus();
      });
      const rv = li.querySelector("[data-act=review]");
      if (rv) rv.addEventListener("click", async () => {
        rv.disabled = true;
        await putItem(id, { reviewed: !it.reviewed }, it.reviewed ? null : `${it.title} 항목을 확인함으로 표시했습니다.`);
        paint();
        node.querySelector(`.pk-item[data-item="${CSS.escape(id)}"] [data-act=review]`)?.focus();
      });
      const form = li.querySelector(".pk-edit");
      if (form) wireForm(form, it);
    });
  }

  function wireForm(form, it) {
    const id = String(it.id);
    const f = (n) => form.elements.namedItem(n); // not form.title: that is the form's own title attribute
    const val = (n) => (f(n) ? String(f(n).value) : ""); // a field this way of checking does not have reads «»
    // what is typed is kept as it is typed
    const keep = (e) => {
      const n = e.target && e.target.name;
      if (!n || n === "way" || n === "kind") return;
      if (!S.draft || S.draft.id !== id) S.draft = { id, v: {} };
      S.draft.v[n] = e.target.value;
    };
    form.addEventListener("input", keep);
    form.addEventListener("change", keep);
    const fail = (msg, field) => {
      S.busy = "";
      S.formError = msg;
      paint();
      S.node.querySelector(`[data-edit-for="${CSS.escape(id)}"] [name="${field || "title"}"]`)?.focus();
    };
    if (f('way') && f('way').tagName === "SELECT") f('way').addEventListener("change", () => {
      S.editWay = f('way').value;
      paint();
      S.node.querySelector(`[data-edit-for="${CSS.escape(id)}"] select[name=way]`)?.focus();
    });
    if (f('kind')) f('kind').addEventListener("change", () => {
      S.editWay = "number";
      S.editKind = f('kind').value;
      paint();
      S.node.querySelector(`[data-edit-for="${CSS.escape(id)}"] select[name=kind]`)?.focus();
    });
    form.querySelector("[data-act=cancel-edit]").addEventListener("click", () => {
      S.editing = null;
      S.draft = null;
      S.formError = "";
      paint();
      S.node.querySelector(`.pk-item[data-item="${CSS.escape(id)}"] [data-act=edit]`)?.focus();
    });
    form.addEventListener("keydown", (e) => {
      if (e.key === "Escape") form.querySelector("[data-act=cancel-edit]").click();
    });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (S.busy === "save") return;
      const way = val('way');
      const body = { title: val('title').trim(), reviewed: true };
      if (!body.title) return fail("확인항목 제목을 적어 주세요.", "title");
      if (way === "model") {
        body.method = "model";
        body.question = val('question').trim();
      } else if (way === "text_present") {
        body.method = "check";
        body.check = "text_present";
        body.params = { ...(it.check === "text_present" ? it.params : {}), any: words(val('any')) };
      } else if (way === "doc_present") {
        body.method = "check";
        body.check = "doc_present";
        body.params = { doc: val('doc') };
      } else if (way === "number") {
        const kind = val('kind');
        body.method = "check";
        body.check = kind;
        const old = NUMBER_KINDS.includes(it.check) ? it.params || {} : {};
        // an empty field is never read as 0: «0명 이상» would pass every paper
        const num = (n) => (val(n).trim() !== "" && Number.isFinite(Number(val(n))) ? Number(val(n)) : null);
        if (kind === "ratio_at_least") {
          const per = num('per_count');
          if (per == null || per < 1 || !Number.isInteger(per)) return fail("«몇 명당»에 1 이상의 숫자를 적어 주세요(예: 50).", "per_count");
          body.params = { ...old, of: words(val('of')), per: words(val('per')), per_count: per };
          delete body.params.label;
          delete body.params.value;
          delete body.params.unit;
        } else {
          const value = num('value');
          if (value == null || value < 0) return fail("«기준값»에 숫자를 적어 주세요(예: 20). 비워 두면 저장하지 않습니다.", "value");
          body.params = { ...old, label: words(val('label')), value, unit: val('unit') };
          delete body.params.of;
          delete body.params.per;
          delete body.params.per_count;
        }
      }
      // way «rule» (정해진 규칙): only the title and the mark are sent, the rule stays a rule
      S.busy = "save";
      S.formError = "";
      const btn = form.querySelector("button[type=submit]");
      if (btn) {  // the form is not drawn again while it is being saved: what was typed stays in the fields
        btn.disabled = true;
        btn.textContent = "저장하는 중…";
      }
      let res;
      try {
        res = await putItem(id, body, `${body.title} 항목을 고치고 확인함으로 표시했습니다.`);
      } catch (err) {
        res = err;
      }
      S.busy = "";
      if (res === true) {
        S.editing = null;
        S.editWay = null;
        S.editKind = null;
        S.draft = null;
      } else {
        S.formError = (res && res.message) || "저장하지 못했습니다. 값을 확인한 뒤 다시 저장하세요.";
      }
      paint();
      const back = S.node.querySelector(`.pk-item[data-item="${CSS.escape(id)}"] [data-act=edit]`);
      if (res === true && back) back.focus();
      else if (res !== true) S.node.querySelector(`[data-edit-for="${CSS.escape(id)}"] [name=title]`)?.focus();
    });
  }

  DA.registerView("packs", {
    async render(node) {
      S.node = node;
      if (!S.list) node.innerHTML = '<div class="pk"><p class="pk-loading">불러오는 중</p></div>';
      await Promise.all([loadList(), ensureVocab()]);
      if (S.openId && !S.unavailable) await reloadOpen();
      paint();
    },
  });
  DA.packs = { state: S, openPack, upload };
})();
