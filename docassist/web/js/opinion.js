/* Right pane: review opinion draft, edit, confirm with history, export, supplement re-review.
 * Owner: stream S2a.
 *
 * Shared helper for other panes (S1's judgment table may call it):
 *   DA.probBar(judgment, {dist: true}) -> HTML string, "" for non-model judgments.
 *   Shows the chosen verdict's probability as a bar with the threshold marker (문턱) and,
 *   optionally, the renormalised distribution over the four verdicts. Styles: opinion.css (.probbar).
 */
(function () {
  "use strict";
  const { esc } = DA;

  // ---- shared: model probability bar ------------------------------------------
  const ORDER = ["met", "mismatch", "supplement", "defer"];
  DA.probBar = function (j, opts) {
    if (!j || j.method !== "model" || j.probability == null) return "";
    const p = Math.max(0, Math.min(1, Number(j.probability)));
    const t = j.threshold == null ? null : Math.max(0, Math.min(1, Number(j.threshold)));
    const low = t != null && p < t;
    const dist =
      opts && opts.dist && j.probs
        ? `<p class="probbar-dist">${ORDER.filter((v) => v in j.probs)
            .map((v) => `${esc(DA.verdictLabel(v))} ${Number(j.probs[v]).toFixed(2)}`)
            .join(" · ")}</p>`
        : "";
    const thr =
      t == null
        ? ""
        : `<span class="probbar-thr" style="left:${(t * 100).toFixed(1)}%"></span>` +
          `<span class="probbar-thrl${t > 0.88 ? " end" : t < 0.12 ? " start" : ""}" style="left:${(t * 100).toFixed(1)}%">문턱 ${t.toFixed(2)}</span>`;
    return `<div class="probbar${low ? " low" : ""}" role="img"
        aria-label="로컬 모델 선택지 확률 ${p.toFixed(2)}${t != null ? `, 문턱 ${t.toFixed(2)}` : ""}">
        <p class="probbar-lab"><span>로컬 모델 · 선택지 확률</span><b>${p.toFixed(2)}</b></p>
        <div class="probbar-track"><i style="width:${(p * 100).toFixed(1)}%"></i>${thr}</div>${dist}
      </div>`;
  };

  // ---- pane state -----------------------------------------------------------------
  const S = {
    caseId: null, dataRef: null, node: null, ctx: null, loadSeq: 0,
    opinion: null, versions: [], viewing: null, loaded: false,
    editing: false, edit: null, busy: "", supplement: null, drafting: false, historyOpen: false,
  };

  const ACTOR = { reviewer: "담당자", system: "자동" };
  const actorLabel = (a) => ACTOR[a] || a || "";
  const KIND_CLASS = { request: "request", check: "check", resolved: "resolved", note: "note" };

  function fmtTime(ts) {
    if (!ts) return "";
    const d = new Date(ts * 1000);
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}. ${d.getMonth() + 1}. ${d.getDate()}. ${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  function judgmentsById() {
    const m = {};
    ((S.ctx && S.ctx.data && S.ctx.data.judgments) || []).forEach((j) => (m[j.item_id] = j));
    return m;
  }

  // Every request remembers the case it was made for; a late answer for another case is dropped
  // (the reviewer may switch cases while a supplement re-review or an export is still running).
  const sameCase = (cid) => cid === S.caseId;
  // Model items still 판정 중 (background judging): the server refuses a draft until they are decided.
  const pendingNow = () => DA.hasPending(S.ctx && S.ctx.data);
  const WAIT_LABEL = "모델 판정이 끝나면 초안을 만들 수 있습니다";
  // The reviewer is looking at «05 의견 초안»: only then is a first draft written without being asked. Behind the
  // summary (a case opened after another case's step 05) nothing is drafted.
  const onStep = () => !!S.ctx && S.ctx.step === "opinion" && S.ctx.mode !== "summary";

  async function load(opts) {
    if (!S.caseId) return;
    const cid = S.caseId;
    const n = ++S.loadSeq;
    const id = encodeURIComponent(cid);
    let ok = false;
    try {
      const [op, sup] = await Promise.all([
        DA.api(`/api/cases/${id}/opinion${S.viewing ? `?version=${S.viewing}` : ""}`),
        DA.api(`/api/cases/${id}/supplements`),
      ]);
      if (!sameCase(cid) || n !== S.loadSeq) return;
      S.opinion = op.opinion;
      S.versions = op.versions || [];
      if (!S.supplement && sup && sup.length) S.supplement = sup[0];
      S.loaded = true;
      ok = true;
    } catch (e) {
      if (!sameCase(cid) || n !== S.loadSeq) return;
      DA.toast(e.message, "error");
    }
    if (ok && !S.opinion && !S.viewing && onStep() && !(opts && opts.noDraft) && !pendingNow()) {
      return draft();
    }
    paint();
  }

  async function draft() {
    if (S.drafting) return;
    if (pendingNow()) return paint(); // the button is disabled; the server would refuse anyway
    const cid = S.caseId;
    S.drafting = true;
    paint();
    try {
      const r = await DA.api(`/api/cases/${encodeURIComponent(cid)}/opinion/draft`, { method: "POST" });
      if (!sameCase(cid)) return;
      S.opinion = r.opinion;
      S.versions = r.versions;
      S.viewing = null;
      S.loaded = true;
    } catch (e) {
      if (!sameCase(cid)) return;
      DA.toast(e.message, "error");
    } finally {
      if (sameCase(cid)) S.drafting = false;
    }
    paint();
  }

  // ---- actions ----------------------------------------------------------------------
  function startEdit() {
    if (!S.opinion) return;
    S.editing = true;
    S.edit = S.opinion.items.map((it) => ({ kind: it.kind, head: it.head, body: it.body,
      item_ids: it.item_ids, missing: it.missing }));
    paint();
    const first = S.node.querySelector(".op-edit textarea");
    if (first) first.focus();
  }

  // Runs one opinion action for the current case; `apply(result)` runs only if the case is unchanged.
  async function act(kind, request, apply) {
    const cid = S.caseId;
    S.busy = kind;
    paint();
    try {
      const r = await request(encodeURIComponent(cid));
      if (!sameCase(cid)) return;
      S.busy = "";
      if (apply(r) === "done") return;
    } catch (e) {
      if (!sameCase(cid)) return;
      DA.toast(e.message, "error");
      if (e.code === "changed" || e.code === "busy" || e.code === "not_latest") {
        // the judgments changed after this screen was drawn (or are being changed): draw it again, so the
        // reviewer confirms what is now there
        S.busy = "";
        DA.refresh();
        return;
      }
    }
    S.busy = "";
    paint();
  }

  // What this screen shows (server: judge.seen_key): the judgment table's data, else the opinion view. Sent with
  // «확정» and «문구 확인함»; the server refuses it when the judgments changed after the screen was drawn.
  const shownSeen = () => (S.ctx && S.ctx.data && S.ctx.data.seen) || (S.opinion && S.opinion.seen) || "";

  const saveEdit = () =>
    act("save", (id) => DA.api(`/api/cases/${id}/opinion`, {
      method: "PUT", json: { items: S.edit, base_version: S.opinion.version },
    }), (r) => {
      S.opinion = r.opinion;
      S.versions = r.versions;
      S.editing = false;
      S.edit = null;
      DA.toast(`수정본을 제${r.opinion.version}판으로 저장했습니다. 이전 판은 이력에 남아 있습니다.`);
    });

  const confirm = () =>
    S.opinion && act("confirm", (id) => DA.api(`/api/cases/${id}/opinion/confirm`, {
      method: "POST", json: { version: S.opinion.version, seen: shownSeen() },
    }), (r) => {
      S.opinion = r.opinion;
      S.versions = r.versions;
      const errs = (r.export && r.export.errors) || [];
      if (errs.length) DA.toast(`확정·이력 기록 완료 · ${errs[0]}`, "error");
      else DA.toast("확정·이력 기록 완료 · 검토의견서 HWPX·PDF 저장 · 아래 «HWPX 받기»·«PDF 받기»로 받으세요 · 외부 전송 0건");
    });

  // The gate's own actions. «다시 판정»: the judgments were made by an older version, with an older criteria
  // table or before the documents changed. «문구 확인함»: the reviewer re-read text written before that.
  const rejudge = () =>
    act("rejudge", (id) => DA.api(`/api/cases/${id}/refresh`, { method: "POST" }), () => {
      DA.toast("다시 판정했습니다. 판정표를 확인한 뒤 확정하세요.");
      DA.refresh(); // reloads judgments; the pane repaints through render
      return "done";
    });

  const acknowledge = () =>
    S.opinion && act("ack", (id) => DA.api(`/api/cases/${id}/opinion/ack`, {
      method: "POST", json: { version: S.opinion.version, seen: shownSeen() },
    }), (r) => {
      S.opinion = r.opinion;
      S.versions = r.versions;
      DA.toast(`담당자 문구를 다시 확인했습니다. 제${r.opinion.version}판으로 남겼습니다.`);
    });

  // «원문 대조 확인함» / «원본 확인함»: documents whose re-read after an upgrade failed were compared with their
  // originals, or files the engine could not read at all were read in their original form. Only the documents
  // this blocker names, with the revision the view was drawn at: the server refuses a screen drawn
  // before a change («changed») or during one («busy»), and a request naming nothing.
  const verifyDocs = (code) => {
    const body = S.opinion && DA.text.verifyBody(S.opinion.confirm_gate, code, S.opinion.input_rev);
    if (!body) return;
    return act("verify", (id) => DA.api(`/api/cases/${id}/documents/verify`, { method: "POST", json: body }), (r) => {
      // a replay (everything already acknowledged) records nothing new
      const n = (r && Array.isArray(r.verified) && r.verified.length) || 0;
      DA.toast(n ? `서류 ${n}건을 원본과 대조했다고 기록했습니다.` : "이미 원본 확인으로 기록된 서류입니다.");
      DA.refresh(); // reloads the case; the pane repaints through render
      return "done";
    });
  };

  const exportFiles = () =>
    S.opinion && act("export", (id) => DA.api(`/api/cases/${id}/opinion/export`, {
      method: "POST", json: { version: S.opinion.version },
    }), (r) => {
      S.opinion = r.opinion;
      S.versions = r.versions;
      const errs = r.export.errors || [];
      if (errs.length) DA.toast(errs[0], "error");
      else DA.toast("검토의견서 HWPX·PDF 저장 · 아래 «HWPX 받기»·«PDF 받기»로 받으세요 · 외부 전송 0건");
    });

  function putSupplement(files) {
    if (!files || !files.length) return;
    const fd = new FormData();
    for (const f of files) fd.append("files", f, f.name);
    return act("supplement", (id) => DA.api(`/api/cases/${id}/supplement`, { method: "POST", body: fd }), (r) => {
      S.supplement = r;
      S.viewing = null;
      S.editing = false;
      const c = r.counts;
      DA.toast(`보완자료 반영 · 해소 ${c.resolved + c.missing_resolved} · 남음 ${c.still_open} · 의견 제${r.opinion_version}판 작성`);
      DA.refresh(); // reloads documents and judgments; the pane repaints through render
      return "done";
    });
  }

  async function viewVersion(v) {
    S.viewing = S.versions.length && v === S.versions[0].version ? null : v;
    S.editing = false;
    await load({ noDraft: true });
  }

  async function redraft() {
    S.viewing = null;
    S.editing = false;
    await draft();
  }

  // ---- rendering -------------------------------------------------------------------
  function citeButtons(it) {
    if (!it.citations || !it.citations.length) {
      return it.uncited ? '<p class="op-cites warn">근거 쪽 표시 없음 · 확정 전에 원문 위치를 적어 주세요</p>' : "";
    }
    const cites = it.citations
      .map((c) =>
        c.ok
          ? `<button type="button" class="op-cite" data-doc="${esc(c.doc_id)}" data-page="${c.page}"
               title="${esc(c.filename)} ${c.page}쪽 열기">${esc(c.text)}</button>`
          : `<span class="op-cite bad" title="제출 서류에서 찾지 못한 쪽">${esc(c.text)} · 찾지 못함</span>`
      )
      .join('<span class="op-sep">·</span>');
    return `<p class="op-cites"><span class="op-cites-lab">근거</span>${cites}</p>`;
  }

  function itemView(it, js) {
    const bars = (it.kind === "resolved" ? [] : it.item_ids || []).map((id) => DA.probBar(js[id])).join("");
    const ack = it.needs_ack
      ? '<p class="op-cites warn">자료가 바뀌기 전에 적은 문구 · 내용을 확인한 뒤 «문구 확인함»</p>' : "";
    return `<li class="op-item ${KIND_CLASS[it.kind] || "note"}">
        <p class="op-item-head">${esc(it.head)}</p>
        ${it.text ? `<p class="op-item-body">${esc(it.text)}</p>` : ""}
        ${bars}
        ${citeButtons(it)}
        ${ack}
      </li>`;
  }

  // The example of a citation in the edit hint: two citations this opinion already makes, else the names of
  // two papers of this case. Paper names come from the case, never from the program.
  function citeExample() {
    const made = [];
    for (const it of (S.opinion && S.opinion.items) || []) {
      for (const c of it.citations || []) if (c.ok && c.text && !made.includes(c.text)) made.push(c.text);
    }
    if (!made.length) {
      const docs = (S.ctx && S.ctx.data && S.ctx.data.documents) || [];
      for (const d of docs) {
        const t = `${String(d.filename || "").replace(/\.[^.]+$/, "")} 1쪽`;
        if (d.filename && !made.includes(t)) made.push(t);
      }
    }
    return made.length ? `(${made.slice(0, 2).join(" · ")})` : "(서류 이름 1쪽)";
  }

  function editView() {
    return `<div class="op-edit">
      <p class="op-hint">문장 끝 괄호에 근거 쪽을 적습니다 · 예: ${esc(citeExample())}</p>
      ${S.edit
        .map(
          (it, i) => `<div class="op-edit-item" data-i="${i}">
            <input class="op-edit-head" type="text" value="${esc(it.head)}" aria-label="항목 제목 ${i + 1}"
              placeholder="[보완 요청] 제목">
            <textarea class="op-edit-body" rows="3" aria-label="항목 내용 ${i + 1}">${esc(it.body)}</textarea>
            <button type="button" class="link-btn op-del" data-i="${i}">이 항목 빼기</button>
          </div>`
        )
        .join("")}
      <button type="button" class="btn op-add">항목 추가</button>
    </div>`;
  }

  function exportLinks(ex) {
    if (!ex || (!ex.hwpx && !ex.pdf)) return "";
    const a = (f, lab) => (ex[f] ? `<a class="op-file" href="${esc(ex[f].url)}" download>${lab}</a>` : "");
    return `<p class="op-files"><span>저장된 의견서</span>${a("hwpx", "HWPX 받기")}${a("pdf", "PDF 받기")}</p>`;
  }

  function versionTag(op) {
    const st = op.status === "confirmed" ? `확정 ${fmtTime(op.confirmed_at)} · ${actorLabel(op.confirmed_by)}` : "초안";
    return `<span class="op-ver ${op.status === "confirmed" ? "confirmed" : ""}">제${op.version}판 · ${esc(op.kind_label)} · ${esc(st)}</span>`;
  }

  function historyView() {
    if (!S.versions.length) return "";
    const rows = S.versions
      .map((v) => {
        const cur = S.opinion && v.version === S.opinion.version;
        const files = [v.exports.hwpx ? `<a href="${esc(v.exports.hwpx.url)}" download>HWPX</a>` : "",
                       v.exports.pdf ? `<a href="${esc(v.exports.pdf.url)}" download>PDF</a>` : ""].filter(Boolean).join(" ");
        return `<li class="${cur ? "current" : ""}">
            <button type="button" class="op-hist-v" data-v="${v.version}" ${cur ? 'aria-current="true"' : ""}>제${v.version}판</button>
            <span class="op-hist-kind">${esc(v.kind_label)}</span>
            <span class="chip ${v.status === "confirmed" ? "met" : "defer"}">${esc(v.status_label)}</span>
            <span class="op-hist-meta">${esc(fmtTime(v.status === "confirmed" ? v.confirmed_at : v.created_at))} ·
              ${esc(actorLabel(v.status === "confirmed" ? v.confirmed_by : v.actor))} · 항목 ${v.items}${v.note ? ` · ${esc(v.note)}` : ""}</span>
            ${files ? `<span class="op-hist-files">${files}</span>` : ""}
          </li>`;
      })
      .join("");
    return `<details class="op-history" ${S.historyOpen ? "open" : ""}>
        <summary>이력 · ${S.versions.length}개 판</summary>
        <ol class="op-hist">${rows}</ol>
      </details>`;
  }

  function chip(v, label) {
    return v ? `<span class="chip ${esc(v)}">${esc(label)}</span>` : '<span class="muted">없음</span>';
  }

  function supplementView() {
    const r = S.supplement;
    const busy = S.busy === "supplement";
    const drop = `<div class="op-supp-drop" tabindex="0">
        <button type="button" class="btn op-supp-btn" ${busy ? "disabled" : ""}>${busy ? "보완자료 비교 중…" : "보완자료 넣기"}</button>
        <span class="muted">받은 보완자료(zip·HWPX·PDF)를 넣으면 전후를 비교해 다시 판정합니다</span>
        <input type="file" class="op-supp-input" multiple hidden accept=".zip,.hwp,.hwpx,.pdf,.docx,.xlsx">
      </div>`;
    if (!r) return `<section class="op-supp"><h4>보완자료 재검토</h4>${drop}</section>`;
    const j = r.judgments || {};
    const rows = []
      .concat((j.resolved || []).map((e) => ["해소", e]))
      .concat((j.still_open || []).map((e) => ["남음", e]))
      .concat((j.new || []).map((e) => ["새로 생김", e]))
      // a decision the re-run dropped (the reading behind it changed), or one still to be given again: the
      // reviewer decides again, whatever the verdicts (server: compare.judgment_diff, `note`)
      .map(([tag, e]) => `<tr><td>${esc(e.title)}</td><td>${chip(e.before, e.before_label)}</td>
          <td>${chip(e.after, e.after_label)}</td><td class="op-diff-tag ${tag === "해소" ? "ok" : ""}">${
            e.override_dropped || e.reask ? `${tag} · ${esc(e.note || "담당자 판단 다시 필요")}` : tag}</td></tr>`)
      .join("");
    const miss = (r.missing && r.missing.resolved) || [];
    const missRows = miss
      .map((m) => `<tr><td>${esc(m.label)}</td><td><span class="chip missing">빠진 서류</span></td>
          <td><span class="chip met">제출됨</span></td><td class="op-diff-tag ok">해소</td></tr>`)
      .join("");
    const pairs = (r.pairs || [])
      .map((p) => {
        const ch = (p.changes || [])
          .slice(0, 3)
          .map((c) => `<li><span class="op-before">${esc(c.before || "(없음)")}</span>
              <span class="op-arrow" aria-hidden="true">→</span><span class="op-after">${esc(c.after || "(삭제)")}</span></li>`)
          .join("");
        const st = p.stats || {};
        return `<div class="op-pair">
            <p class="op-pair-head"><b>${esc(p.doc_type_label)}</b> ${esc(p.old.filename)} → ${esc(p.new.filename)}
              <span class="muted">${p.error ? esc(p.error) : `바뀐 곳 ${(Number(st.modified) || 0) + (Number(st.added) || 0) + (Number(st.removed) || 0)}`}</span></p>
            ${ch ? `<ul class="op-changes">${ch}</ul>` : ""}
          </div>`;
      })
      .join("");
    const c = r.counts || {};
    return `<section class="op-supp">
        <h4>보완자료 전후 비교 <span class="muted">${esc(r.source || "")} · ${esc(fmtTime(r.created_at))}</span></h4>
        <p class="op-supp-sum">해소 <b>${(Number(c.resolved) || 0) + (Number(c.missing_resolved) || 0)}</b> ·
          남음 <b>${Number(c.still_open) || 0}</b> · 새로 생김 <b>${Number(c.new) || 0}</b> · 의견 제${esc(r.opinion_version)}판 재작성</p>
        ${rows || missRows ? `<table class="op-diff"><thead><tr><th>확인항목</th><th>전</th><th>후</th><th></th></tr></thead>
          <tbody>${rows}${missRows}</tbody></table>` : '<p class="muted">판정 변화가 없습니다.</p>'}
        ${pairs}
        ${drop}
      </section>`;
  }

  function paint() {
    const node = S.node;
    if (!node) return;
    const op = S.opinion;
    const js = judgmentsById();
    const old = op && !op.is_latest;
    const waiting = pendingNow();
    let body;
    if (!S.loaded || S.drafting) {
      body = `<p class="op-wait"><b>${S.drafting ? "작성 중" : "불러오는 중"}</b>판정 결과와 근거 쪽으로 초안을 만들고 있습니다</p>`;
    } else if (!op && waiting) {
      body = `<p class="op-wait"><b>대기</b>판정 모델이 남은 항목을 판정하는 중 · 끝나면 근거 쪽을 인용해 초안 작성</p>
        <button type="button" class="btn op-draft" disabled>${WAIT_LABEL}</button>`;
    } else if (!op) {
      body = `<p class="op-wait"><b>대기</b>판정 완료 후 초안 작성 · 근거 쪽 자동 인용</p>
        <button type="button" class="btn op-draft">지금 초안 작성</button>`;
    } else if (S.editing) {
      body = editView();
    } else {
      const items = op.items.length
        ? `<ol class="op-items">${op.items.map((it) => itemView(it, js)).join("")}</ol>`
        : '<p class="op-empty">보완 요청 사항이 없습니다. 확인 후 확정하세요.</p>';
      const problems = op.check && !op.check.ok
        ? `<p class="op-warn">인용한 쪽을 찾지 못한 항목이 있습니다 · «수정»에서 쪽 표시를 고친 뒤 확정하세요</p>` : "";
      // the standard in force changed after this case was judged: its judgments did not change. A confirmed
      // opinion stays what it was; a draft waits for «다시 판정» (offered on the summary).
      const stale = op.criteria_changed && !old
        ? `<p class="op-note" role="note">${op.status === "confirmed"
            ? "이 의견은 확정할 때의 기준으로 작성되었습니다 · 지금 적용 중인 기준과 다릅니다"
            : "검토 기준이 바뀌었습니다 · 이 건을 «다시 판정»한 뒤 초안을 다시 작성하세요"}</p>`
        : op.stale && !old
        ? `<p class="op-warn">판정이 바뀌었습니다 · 이 의견은 바뀌기 전 판정으로 작성되었습니다
            <button type="button" class="btn op-redraft" ${waiting ? "disabled" : ""}>${waiting ? WAIT_LABEL : "초안 다시 작성"}</button></p>` : "";
      body = `${old ? `<p class="op-old">제${op.version}판을 보고 있습니다 · <button type="button" class="link-btn op-latest">최신 판으로</button></p>` : ""}
        ${stale}${problems}${items}${exportLinks(op.exports)}`;
    }
    const canEdit = op && !old && !S.busy;
    // The server says what still stands between this draft and «확정» (판단 유보 without a reviewer decision,
    // a stale draft, citations); shown where the button is, and the button waits until nothing is left.
    const gate = !S.editing && op && !old && op.status !== "confirmed" && op.confirm_gate && !op.confirm_gate.ok
      ? op.confirm_gate : null;
    const gateAction = (b) => {
      if (b.code === "outdated") {
        return ` <button type="button" class="rv-mini op-rejudge" ${S.busy ? "disabled" : ""}>${
          S.busy === "rejudge" ? "다시 판정하는 중…" : "다시 판정"}</button>`;
      }
      if (b.code === "reack") {
        return ` <button type="button" class="rv-mini op-ack" ${S.busy ? "disabled" : ""}>${
          S.busy === "ack" ? "기록 중…" : "문구 확인함"}</button>`;
      }
      if (b.code === "undecided" || b.code === "redecide") {
        // the summary lists exactly these items with the decision buttons next to them
        return ` <button type="button" class="rv-mini op-tosummary">요약에서 판단 넣기</button>`;
      }
      if (b.code === "unreviewed_criteria") {
        // items drawn from a standards document nobody checked yet are checked on the standards screen
        return ` <button type="button" class="rv-mini op-topacks">검토 기준 열기</button>`;
      }
      if (b.code === "unverified" || b.code === "unreadable") {
        // «원문 대조 확인함» / «원본 확인함»: the reviewer compared (or read) the original files the gate names
        return ` <button type="button" class="rv-mini op-verify" data-code="${esc(b.code)}" ${S.busy ? "disabled" : ""}>${
          S.busy === "verify" ? "기록 중…" : b.code === "unreadable" ? "원본 확인함" : "원문 대조 확인함"}</button>`;
      }
      return "";
    };
    // «원본 확인함» / «원문 대조 확인함» acknowledge exactly the files listed here: every one of them, the first three
    // shown and the rest behind «더 보기» (DA.text.gateFiles, rendered by the tests in node)
    const blockerHtml = (b) => (Array.isArray(b.files) && b.files.length && b.lead
      ? `<li>${esc(b.lead)}${DA.text.gateFiles(b.files)}${gateAction(b)}</li>`
      : `<li>${esc(b.message)}${gateAction(b)}</li>`);
    const gateHtml = gate
      ? `<div class="op-gate" role="status"><b>확정 전에 할 일</b>
           <ol>${gate.blockers.map(blockerHtml).join("")}</ol></div>`
      : "";
    const btns = S.editing
      ? `<button type="button" class="btn op-cancel" ${S.busy ? "disabled" : ""}>취소</button>
         <button type="button" class="btn primary op-save" ${S.busy ? "disabled" : ""}>${S.busy === "save" ? "저장 중…" : "저장"}</button>
         <span></span>`
      : `<button type="button" class="btn op-edit-btn" ${canEdit ? "" : "disabled"}>수정</button>
         <button type="button" class="btn primary op-confirm" ${canEdit && op.status !== "confirmed" && !gate ? "" : "disabled"}
           ${gate ? `title="${esc(gate.blockers[0].message)}"` : ""}>
           ${S.busy === "confirm" ? "기록 중…" : op && op.status === "confirmed" && !old ? "확정됨" : "확정 · 이력 기록"}</button>
         <button type="button" class="btn op-export" ${op && !S.busy ? "" : "disabled"}>${S.busy === "export" ? "저장 중…" : "출력 HWPX·PDF"}</button>`;
    // the built-in fictional example standard is in force: the head of the draft says so
    // the opinion says which table it stands on (server: the snapshot of a confirmed version, else the table the
    // case was judged with); the case payload is the fallback
    const example = op && typeof op.example === "boolean" ? op.example
      : !!(S.ctx && S.ctx.data && S.ctx.data.criteria && S.ctx.data.criteria.example);
    const exampleLine = example && op
      ? `<p class="op-example" role="note">${DA.exampleMark()}<span>${
          op.status === "confirmed" ? "으로 만든 의견입니다" : "으로 만든 초안입니다"}</span></p>`
      : "";
    node.innerHTML = `<div class="op-pane">
        <div class="op-top"><h3>검토 의견 초안 · 편집</h3>${op ? versionTag(op) : ""}</div>
        ${exampleLine}
        <div class="op-body">${body}${S.loaded && !S.editing ? supplementView() : ""}${!S.editing ? historyView() : ""}</div>
        <div class="op-foot">${gateHtml}<div class="op-btns">${btns}</div></div>
      </div>`;
    wire(node);
  }

  function wire(node) {
    const on = (sel, ev, fn) => node.querySelectorAll(sel).forEach((el) => el.addEventListener(ev, fn));
    on(".op-draft", "click", draft);
    on(".op-redraft", "click", redraft);
    on(".op-edit-btn", "click", startEdit);
    on(".op-confirm", "click", confirm);
    on(".op-rejudge", "click", rejudge);
    on(".op-ack", "click", acknowledge);
    on(".op-verify", "click", (e) => verifyDocs(e.currentTarget.dataset.code));
    on(".op-tosummary", "click", () => {
      DA.showSummary();
      if (DA.summary && DA.summary.showTodo) DA.summary.showTodo(); // «확인할 항목» list, then the first item
    });
    on(".op-topacks", "click", () => DA.openPacks());
    on(".op-export", "click", exportFiles);
    on(".op-cancel", "click", () => {
      S.editing = false;
      S.edit = null;
      paint();
    });
    on(".op-save", "click", saveEdit);
    on(".op-add", "click", () => {
      S.edit.push({ kind: "note", head: "[참고]", body: "", item_ids: [], missing: [] });
      paint();
      const ins = node.querySelectorAll(".op-edit-body");
      if (ins.length) ins[ins.length - 1].focus();
    });
    on(".op-del", "click", (e) => {
      S.edit.splice(Number(e.currentTarget.dataset.i), 1);
      paint();
    });
    on(".op-edit-head", "input", (e) => {
      S.edit[Number(e.target.closest(".op-edit-item").dataset.i)].head = e.target.value;
    });
    on(".op-edit-body", "input", (e) => {
      S.edit[Number(e.target.closest(".op-edit-item").dataset.i)].body = e.target.value;
    });
    on(".op-cite", "click", (e) => {
      const b = e.currentTarget;
      if (b.dataset.doc) DA.emit("doc:open", { docId: b.dataset.doc, page: Number(b.dataset.page) });
    });
    on(".op-latest", "click", () => viewVersion(S.versions[0].version));
    on(".op-hist-v", "click", (e) => viewVersion(Number(e.currentTarget.dataset.v)));
    on(".op-history", "toggle", (e) => (S.historyOpen = e.currentTarget.open));
    const input = node.querySelector(".op-supp-input");
    on(".op-supp-btn", "click", () => input && input.click());
    if (input) input.addEventListener("change", () => putSupplement(input.files));
    const drop = node.querySelector(".op-supp-drop");
    if (drop) {
      ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => {
        e.preventDefault();
        e.stopPropagation();
        drop.classList.add("over");
      }));
      ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, () => drop.classList.remove("over")));
      drop.addEventListener("drop", (e) => {
        e.preventDefault();
        e.stopPropagation();
        putSupplement(e.dataTransfer.files);
      });
    }
  }

  DA.registerPane("opinion", {
    render(node, ctx) {
      const caseChanged = S.caseId !== ctx.caseId;
      const dataChanged = S.dataRef !== ctx.data;
      const shown = (c) => !!c && c.step === "opinion" && c.mode !== "summary";
      const stepToOpinion = shown(ctx) && !shown(S.ctx);
      S.node = node;
      S.ctx = ctx;
      if (caseChanged) {
        Object.assign(S, { caseId: ctx.caseId, opinion: null, versions: [], viewing: null, loaded: false,
          editing: false, edit: null, busy: "", supplement: null, drafting: false });
      }
      S.dataRef = ctx.data;
      if (caseChanged || (dataChanged && !S.editing)) {
        paint();
        load();
        return;
      }
      if (stepToOpinion && S.loaded && !S.opinion && !S.viewing && !pendingNow()) {
        draft();
        return;
      }
      paint();
    },
  });

  // review.js polls while model items are 판정 중 and patches its table in place; this pane follows.
  DA.on("judgments:update", (data) => {
    if (!S.ctx || !data || data.case.id !== S.caseId) return;
    const was = pendingNow();
    S.ctx = { ...S.ctx, data };
    S.dataRef = data;
    if (S.editing) return;
    if (was && !pendingNow()) {
      load(); // all decided: refresh the stale flag, and draft now if the reviewer is on step 05
      return;
    }
    paint();
  });

  // ---- 자세히 (home): judgment model status -----------------------------------------
  async function modelStatus() {
    const box = document.getElementById("advanced-body");
    if (!box) return;
    let el = document.getElementById("model-status");
    if (!el) {
      el = document.createElement("div");
      el.id = "model-status";
      el.className = "op-model";
      box.appendChild(el);
    }
    try {
      const st = await DA.api("/api/model/status");
      const canStart = ["offline", "error"].includes(st.state);
      el.innerHTML = `<h3>판정 모델</h3><p><b>${esc(st.message)}</b></p>
        <p class="muted">${st.model_name ? `모델 ${esc(st.model_name)} · ` : ""}주소 ${esc(st.url)} · 판단 유보 문턱 ${Number(st.threshold).toFixed(2)}</p>
        ${canStart ? '<button type="button" class="btn op-model-start">판정 모델 켜기</button>' : ""}
        ${st.managed ? '<button type="button" class="btn op-model-stop">판정 모델 끄기</button>' : ""}`;
      const s1 = el.querySelector(".op-model-start");
      if (s1) s1.addEventListener("click", async () => {
        await DA.api("/api/model/start", { method: "POST" }).catch((e) => DA.toast(e.message, "error"));
        setTimeout(modelStatus, 1500);
      });
      const s2 = el.querySelector(".op-model-stop");
      if (s2) s2.addEventListener("click", async () => {
        await DA.api("/api/model/stop", { method: "POST" }).catch((e) => DA.toast(e.message, "error"));
        modelStatus();
      });
    } catch (e) {
      el.innerHTML = `<h3>판정 모델</h3><p class="muted">판정 모델 상태를 읽지 못했습니다. 화면을 새로 고치세요.</p>`;
    }
  }
  DA.on("home:loaded", modelStatus);
  // core.js does not emit home:loaded while the case list is empty, so also refresh on opening 자세히
  document.addEventListener("DOMContentLoaded", () => {
    const adv = document.getElementById("advanced");
    if (adv) adv.addEventListener("toggle", () => adv.open && modelStatus());
  });
})();
