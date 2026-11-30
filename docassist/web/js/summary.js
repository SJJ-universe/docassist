/* Case summary: the default landing of a case. Owner: foundation (screens).
 *
 * The answer first: how many items the reviewer has to look at, four count tiles (충족 / 불일치 / 보완 필요 /
 * 판단 유보) that filter the list, a ring of all items, the missing papers, and one primary button. Each item to
 * check is a row with its one-line reason, «근거 보기» (opens the evidence page with the passage marked, through
 * review.js) and the reviewer's decision right there (POST /api/judgments/{id}/override, with a reason, like the
 * «수정» form of the judgment table). The final judgment stays with the reviewer, and the screen says so.
 *
 * Registered as DA.registerView("summary"); core.js draws it into #case-summary while the case is in summary
 * mode, from the same data as the detail panes. It follows the background judge through "judgments:update".
 */
(function () {
  "use strict";
  const { esc } = DA;

  const ORDER = DA.VERDICT_ORDER; // met, mismatch, supplement, defer
  const TODO = new Set(["mismatch", "supplement", "defer"]);
  const CAPTION = {
    met: "서류에서 기준을 확인함",
    mismatch: "서류끼리 다르게 적음",
    supplement: "보완을 요청할 항목",
    defer: "담당자 판단이 필요함",
  };
  const S = {
    caseId: null, node: null, ctx: null, vocab: null, filter: "todo",
    deciding: null, pick: null, note: "", busy: false, shown: null, first: true,
  };

  const label = (v) => {
    const hit = S.vocab && (S.vocab.verdicts || []).find((x) => x.code === v);
    return (hit && hit.label) || DA.verdictLabel(v);
  };
  const decided = (j) => !!(j.override && j.override.verdict);
  const waiting = (j) => !!j.pending && !decided(j);
  // what the confirm gate asks a decision for: a machine 판단 유보, or a decision a re-run dropped
  const needsDecision = (j) => !waiting(j) && !decided(j) && (j.verdict === "defer" || !!j.reask);
  // the list «확인할 항목»: what is not 충족 now, plus what the reviewer has already decided on it (shown as
  // «판단함» at the end, so a decision never makes a row vanish)
  const isTodo = (j) => waiting(j) || TODO.has(DA.verdictOf(j)) || needsDecision(j) || (decided(j) && TODO.has(j.verdict));

  function rank(j) {
    if (needsDecision(j)) return 0;
    if (waiting(j)) return 1;
    if (decided(j)) return 4;
    return { mismatch: 2, supplement: 3, defer: 3 }[DA.verdictOf(j)] || 5;
  }

  function rowsFor(js) {
    const order = new Map(js.map((j, i) => [j.id, i]));
    let rows;
    if (S.filter === "all") rows = js.slice();
    else if (S.filter === "todo") rows = js.filter(isTodo).sort((a, b) => rank(a) - rank(b) || order.get(a.id) - order.get(b.id));
    else rows = js.filter((j) => !waiting(j) && DA.verdictOf(j) === S.filter);
    return rows;
  }

  async function ensureVocab() {
    if (S.vocab) return;
    try {
      S.vocab = await DA.api("/api/review/vocab");
    } catch (e) {
      S.vocab = { verdicts: [] };
    }
  }

  // ---- pieces ----------------------------------------------------------------------------------
  function donut(s) {
    const total = s.total || 0;
    const R = 54;
    const C = 2 * Math.PI * R;
    const parts = ORDER.filter((v) => s[v]).map((v) => [v, s[v]]);
    if (s.pending) parts.push(["pending", s.pending]);
    const gap = parts.length > 1 ? 2.5 : 0;
    let at = 0;
    const segs = parts
      .map(([v, n]) => {
        const len = (C * n) / (total || 1);
        const seg = `<circle class="seg ${v}" cx="70" cy="70" r="${R}" stroke-dasharray="${Math.max(0.01, len - gap).toFixed(2)} ${(C - len + gap).toFixed(2)}"
          stroke-dashoffset="${(-at).toFixed(2)}"></circle>`;
        at += len;
        return seg;
      })
      .join("");
    const aria = `확인항목 ${total}개 중 ` + ORDER.map((v) => `${label(v)} ${s[v] || 0}`).join(", ") + (s.pending ? `, 판정 중 ${s.pending}` : "");
    return `<figure class="sm-donut" role="img" aria-label="${esc(aria)}">
        <svg viewBox="0 0 140 140" aria-hidden="true"><circle class="track" cx="70" cy="70" r="${R}"></circle>
          <g transform="rotate(-90 70 70)">${segs}</g></svg>
        <figcaption><b class="num" data-roll="total">${total}</b><span>확인항목</span></figcaption>
      </figure>`;
  }

  function tiles(s) {
    return `<div class="sm-tiles" role="group" aria-label="판정별 개수 · 누르면 목록을 거릅니다">${ORDER.map(
      (v) => `<button type="button" class="sm-tile ${v}${S.filter === v ? " on" : ""}" data-filter="${v}" aria-pressed="${S.filter === v}">
          <span class="sm-tile-lab"><i class="dot" aria-hidden="true"></i>${esc(label(v))}</span>
          <b class="num" data-roll="${v}">${s[v] || 0}</b>
          <small>${esc(CAPTION[v])}</small>
        </button>`
    ).join("")}</div>`;
  }

  function headline(js, s) {
    const todo = DA.todoCount(s);
    if (!s.total) return "아직 판정 결과가 없습니다";
    if (todo) return `확인할 항목 ${todo}건이 있습니다`;
    if (s.pending) return "모델이 남은 항목을 판정하고 있습니다";
    return "모든 항목 충족";
  }

  function evidenceGroups(j) {
    const groups = [];
    for (const e of j.evidence || []) {
      const g = groups.find((x) => x.doc_id === e.doc_id && x.page === e.page);
      if (g) g.ocr = g.ocr || !!e.ocr;
      else groups.push({ ...e, ocr: !!e.ocr });
    }
    return groups;
  }

  function decideHtml(j) {
    if (waiting(j)) {
      return `<p class="sm-hold">${DA.icon("refresh")}판정 모델이 판정하는 중입니다. 끝나면 판단할 수 있습니다</p>`;
    }
    const cur = decided(j) ? j.override.verdict : null;
    const btns = ORDER.map(
      (v) => `<button type="button" class="sm-dv ${v}" data-v="${v}" aria-pressed="${S.deciding === j.id ? S.pick === v : cur === v}">${esc(label(v))}</button>`
    ).join("");
    return `<div class="sm-decide" role="group" aria-label="${esc(j.title)} 담당자 판단">
        <span class="sm-dlab">${decided(j) ? "다시 판단" : "담당자 판단"}</span><div class="sm-dvs">${btns}</div>
      </div>`;
  }

  function noteForm(j) {
    return S.deciding === j.id && !waiting(j)
      ? `<form class="sm-note" data-note-for="${j.id}">
          <label><span>판단 사유 · ${esc(label(S.pick))}</span>
            <input type="text" name="note" maxlength="300" required minlength="2" value="${esc(S.note)}"
              placeholder="예: 배치표 2쪽에서 추가 인원을 확인함" aria-label="판단 사유"></label>
          <div class="sm-note-btns">
            <button type="submit" class="btn tone"${S.busy ? " disabled" : ""}>${S.busy ? "저장하는 중…" : "판단 저장"}</button>
            <button type="button" class="btn ghost" data-act="cancel-note">취소</button>
          </div>
          <p class="sm-note-hint">사유는 판정 이력에 함께 기록합니다. 의견 초안에는 담당자 판단으로 들어갑니다.</p>
        </form>`
      : "";
  }

  // «서류가 없습니다» only for a finding that a paper is missing (`absent`) and the case lists that paper as
  // missing: «내용 없음» over a submitted paper is not a missing paper
  function paperMissing(j) {
    const miss = ((S.ctx && S.ctx.data && S.ctx.data.missing_docs) || []).filter((m) => !m.in_file && !m.unread);
    return (j.absent || []).some((k) => miss.some((m) => m.doc_type === k));
  }

  // what the confirm gate counts as «검수 전 기준»: a settled machine verdict on an item nobody checked, with no
  // reviewer decision on it
  const gateUnreviewed = (j) => !!j.unreviewed && !j.pending && j.verdict !== "defer" && !decided(j);

  function rowHtml(j) {
    const v = DA.verdictOf(j);
    const wait = waiting(j);
    const need = needsDecision(j);
    const chip = wait ? '<span class="chip pending">판정 중</span>' : `<span class="chip ${esc(v)}">${esc(label(v))}</span>`;
    const groups = evidenceGroups(j);
    const first = groups[0];
    const ev = first
      ? `<button type="button" class="btn sm-ev" data-ev="0">${DA.icon("eye")}근거 보기
           <span class="sm-ev-where">${esc(first.filename)} ${esc(first.page)}쪽${groups.length > 1 ? ` 외 ${groups.length - 1}곳` : ""}</span></button>${
           groups.some((g) => g.ocr) ? DA.ocrMark() : ""}`
      : `<span class="sm-noev">${DA.icon("file")}근거 쪽 없음${paperMissing(j) ? " · 서류가 없습니다" : ""}</span>`;
    const ov = decided(j)
      ? `<p class="sm-ov"><b>담당자 판단</b><span class="chip ${esc(j.override.verdict)}">${esc(label(j.override.verdict))}</span>
           <span class="sm-ov-note">${esc(j.override.note || "")}</span>
           ${j.override.verdict !== j.verdict && !j.pending ? `<span class="sm-ov-was">기계 판정 ${esc(label(j.verdict))}</span>` : ""}</p>`
      : "";
    const reask = j.reask && !decided(j)
      ? '<p class="sm-reask">판정 근거가 바뀌어 이전 판단을 지웠습니다 · 다시 판단해 주세요</p>' : "";
    const tag = need ? '<span class="sm-tag need">판단 필요</span>' : decided(j) ? `<span class="sm-tag done">${DA.icon("check")}판단함</span>` : "";
    return `<article class="sm-row ${wait ? "pending" : esc(v)}${need ? " need" : ""}${decided(j) ? " decided" : ""}" data-jid="${j.id}" data-row="${esc(j.item_id)}">
        <div class="sm-row-top">
          ${chip}
          <h3>${esc(j.title)}</h3>
          <span class="sm-id">${esc(j.item_id)}${j.area ? ` · ${esc(j.area)}` : ""}</span>
          ${j.unreviewed ? DA.unreviewedMark() : ""}
          ${tag}
        </div>
        <p class="sm-reason">${esc(j.reason || "")}</p>
        ${reask}${ov}
        <div class="sm-row-foot"><div class="sm-row-act">${ev}</div>${decideHtml(j)}</div>
        ${noteForm(j)}
      </article>`;
  }

  function missingHtml(d) {
    const miss = d.missing_docs || [];
    if (!miss.length) {
      return `<section class="sm-card sm-missing ok"><h2>${DA.icon("check")}빠진 서류 없음</h2>
        <p class="muted">기준표의 필수 서류가 모두 들어왔습니다.</p></section>`;
    }
    return `<section class="sm-card sm-missing"><h2>${DA.icon("alert")}<span>빠진 서류 <span class="num">${miss.length}</span>개</span></h2>
      <ul>${miss.map((m) => `<li><b>${esc(m.label)}</b><span>${m.in_file
        ? `합본 파일 ${esc(m.in_file)} ${esc(m.page)}쪽에 있을 수 있음 · 원문 확인`
        : m.unread ? "읽지 못한 서류나 쪽에 있을 수 있음 · 원문 확인"
          : "기준표 필수 서류 · 보완 요청 대상"}</span></li>`).join("")}</ul></section>`;
  }

  function nextHtml(d, js) {
    const need = js.filter(needsDecision).length;
    const wait = js.filter(waiting).length;
    const confirmed = d.case && d.case.status === "confirmed";
    let body;
    if (confirmed) {
      body = `<p>이 건의 검토 의견을 확정했습니다. 확정본과 이력은 의견 초안 칸에 있습니다.</p>
        <button type="button" class="btn" data-act="opinion">${DA.icon("pen")}확정한 의견 보기</button>`;
    } else if (need || wait) {
      body = `<ol class="sm-path">
          <li class="${need ? "now" : "done"}">${need ? `판단 필요 항목 ${need}건에 담당자 판단을 넣습니다` : "판단 필요 항목을 모두 판단했습니다"}</li>
          ${wait ? `<li class="now">판정 중인 ${wait}건은 판정 모델이 끝내면 채워집니다</li>` : ""}
          <li>의견 초안에서 할 일을 확인하고 확정합니다</li>
        </ol>
        <button type="button" class="btn" data-act="opinion">${DA.icon("pen")}의견 초안 미리 보기</button>`;
    } else {
      body = `<ol class="sm-path"><li class="done">판단이 필요한 항목이 없습니다</li>
          <li class="now">의견 초안을 읽고 «확정 · 이력 기록»을 누릅니다</li></ol>
        <button type="button" class="btn" data-act="opinion">${DA.icon("pen")}의견 초안 보기</button>`;
    }
    return `<section class="sm-card sm-next"><h2>다음 할 일</h2>${body}</section>`;
  }

  function listHead(js, rows) {
    const s = S.ctx.data.summary || {};
    const title = S.filter === "todo" ? "확인할 항목" : S.filter === "all" ? "모든 확인항목" : `${label(S.filter)} 항목`;
    // in «확인할 항목» the count is the headline's (current verdict not 충족); rows still 판정 중 and rows the
    // reviewer has decided are counted beside it
    const todo = S.filter === "todo";
    const shown = todo ? rows.filter((r) => !waiting(r) && TODO.has(DA.verdictOf(r))).length : rows.length;
    const pend = todo ? rows.filter(waiting).length : 0;
    const done = todo ? rows.filter(decided).length : 0;
    const toggles = [
      S.filter !== "todo" ? '<button type="button" class="btn ghost sm-f" data-filter="todo">확인할 항목만</button>' : "",
      S.filter !== "all" ? `<button type="button" class="btn ghost sm-f" data-filter="all">모두 보기 <span class="num">${s.total || js.length}</span></button>` : "",
    ].join("");
    return `<div class="sm-list-head"><h2 id="sm-list-title">${esc(title)} <span class="num">${shown}</span>${
        pend ? `<small class="sm-pend-n">판정 중 <span class="num">${pend}</span></small>` : ""}${
        done ? `<small class="sm-done-n">판단함 <span class="num">${done}</span></small>` : ""}</h2>
      <div class="sm-filters">${toggles}</div></div>`;
  }

  // ---- render ---------------------------------------------------------------------------------
  function render(node, ctx) {
    if (S.caseId !== ctx.caseId) {
      Object.assign(S, { caseId: ctx.caseId, filter: "todo", deciding: null, pick: null, note: "", busy: false, shown: null, first: true });
    }
    S.node = node;
    S.ctx = ctx;
    if (!S.vocab) {
      // the labels come from the app's vocabulary; the first paint waits for it (a local call)
      ensureVocab().then(() => S.ctx && DA.state.mode === "summary" && S.node && paint());
      return;
    }
    paint();
  }

  // A repaint (e.g. while the model fills in items) keeps the keyboard focus where it was.
  function focusKey(node) {
    const a = document.activeElement;
    if (!a || !node.contains(a)) return null;
    const row = a.closest("[data-jid]");
    const own = a.id ? `#${a.id}` : a.dataset.v ? `.sm-dv[data-v="${a.dataset.v}"]` : a.dataset.filter
      ? `[data-filter="${a.dataset.filter}"]` : a.dataset.act ? `[data-act="${a.dataset.act}"]` : a.name
      ? `[name="${a.name}"]` : a.classList.contains("sm-ev") ? ".sm-ev" : null;
    if (!own) return null;
    return { sel: (row && !a.id ? `.sm-row[data-jid="${row.dataset.jid}"] ` : "") + own,
      caret: typeof a.selectionStart === "number" ? a.selectionStart : null };
  }

  function paint() {
    const node = S.node;
    const d = S.ctx.data;
    const focus = focusKey(node);
    const js = d.judgments || [];
    const s = d.summary || {};
    const list = node.querySelector(".sm-rows");
    const keepScroll = node.scrollTop;
    const listScroll = list ? list.scrollTop : 0;
    const rows = rowsFor(js);
    const need = js.filter(needsDecision).length;
    const wait = js.filter(waiting).length;
    const replaced = new Set((d.documents || []).map((x) => x.supersedes).filter(Boolean));
    const docs = (d.documents || []).filter((x) => !replaced.has(x.id)).length;
    const table = (d.scope && d.scope.table) || "";
    // the built-in fictional example standard is in force: said in the heading, so nobody takes it for a real one
    const example = !!(d.criteria && d.criteria.example);
    const unrev = js.filter(gateUnreviewed).length;
    const confirmed = d.case && d.case.status === "confirmed";
    // the headline and the button speak of the same items: while anything is listed under «확인할 항목» the one
    // primary button goes there; once no decision is owed the opinion draft is offered beside it
    const todo = DA.todoCount(s);
    const toList = !confirmed && (need || wait || todo);
    const goLabel = confirmed ? "확정한 의견 보기" : toList ? "확인할 항목부터 보기" : "의견 초안 보기";
    const alsoOpinion = toList && !need && !wait;
    const sub = [`서류 ${docs}개`, (d.missing_docs || []).length ? `빠진 서류 ${(d.missing_docs || []).length}개` : "빠진 서류 없음",
      s.pending ? `모델 판정 중 ${s.pending}건` : "", table ? `기준 ${table}` : ""].filter(Boolean);
    node.innerHTML = `<div class="sm${S.first ? " sm-anim" : ""}">
        <section class="sm-band" aria-labelledby="sm-head">
          <div class="sm-glow" aria-hidden="true"></div>
          ${donut(s)}
          <div class="sm-answer">
            <p class="sm-case"><span class="sm-case-name">${esc(d.case.case_no ? `건 ${d.case.case_no}` : "건 번호 없음")} · ${esc(d.case.title)}</span>${
              example ? DA.exampleMark() : ""}</p>
            <h1 class="sm-head" id="sm-head">${esc(headline(js, s))}</h1>
            <p class="sm-sub">${sub.map(esc).join('<span class="sep" aria-hidden="true"></span>')}</p>
            <div class="sm-go">
              <button type="button" class="btn primary btn-lg" id="summary-go">${esc(goLabel)}${DA.icon("chevron")}</button>
              ${alsoOpinion ? `<button type="button" class="btn" id="summary-opinion" data-act="opinion">${DA.icon("pen")}의견 초안 보기</button>` : ""}
              <button type="button" class="btn" id="summary-detail">${DA.icon("panes")}전체 보기</button>
            </div>
          </div>
          ${tiles(s)}
        </section>
        ${unrev ? `<p class="sm-unrev">${DA.unreviewedMark()}<span>검수 전 기준으로 판정한 항목이 ${unrev}건 있습니다. «검토 기준»에서 기준을 확인하고 다시 판정하거나, 그 항목에 담당자 판단을 넣으면 의견을 확정할 수 있습니다.</span>
            <button type="button" class="btn ghost" data-act="packs">${DA.icon("book")}검토 기준 열기</button></p>` : ""}
        <div class="sm-grid">
          <section class="sm-card sm-list" aria-labelledby="sm-list-title">
            ${listHead(js, rows)}
            <div class="sm-rows">${rows.length ? rows.map(rowHtml).join("") : `<p class="sm-empty">${
              S.filter === "todo" ? "확인할 항목이 없습니다. 모든 항목이 충족입니다." : "이 판정의 항목이 없습니다."}</p>`}</div>
          </section>
          <aside class="sm-side">
            ${nextHtml(d, js)}
            ${missingHtml(d)}
            <p class="sm-owner">${DA.icon("user-check")}<span>기계 판정은 검토를 돕는 참고입니다. 최종 판단은 담당자가 내립니다.</span></p>
          </aside>
        </div>
      </div>`;
    // counts roll up from what was shown before
    const prev = S.shown || {};
    node.querySelectorAll("[data-roll]").forEach((el) => {
      const k = el.dataset.roll;
      const to = Number(el.textContent) || 0;
      el.dataset.shown = String(prev[k] == null ? 0 : prev[k]);
      el.textContent = el.dataset.shown;
      DA.rollUp(el, to, 480);
    });
    S.shown = Object.fromEntries(["total", ...ORDER].map((k) => [k, k === "total" ? s.total || 0 : s[k] || 0]));
    S.first = false;
    if (keepScroll) node.scrollTop = keepScroll;
    const newList = node.querySelector(".sm-rows");
    if (newList && listScroll) newList.scrollTop = listScroll;
    wire(node);
    if (focus) {
      const el = node.querySelector(focus.sel);
      if (el) {
        el.focus({ preventScroll: true });
        if (focus.caret != null && typeof el.setSelectionRange === "function") el.setSelectionRange(focus.caret, focus.caret);
      }
    }
  }

  function goFirst() {
    const node = S.node;
    const target = node.querySelector(".sm-row.need") || node.querySelector(".sm-row.pending") || node.querySelector(".sm-row");
    if (!target) return;
    target.scrollIntoView({ block: "center", behavior: DA.reducedMotion() ? "auto" : "smooth" });
    target.classList.remove("spot");
    void target.offsetWidth; // restart the highlight
    target.classList.add("spot");
    const f = target.querySelector(".sm-dv:not(:disabled)") || target.querySelector(".sm-ev");
    if (f) f.focus({ preventScroll: true });
  }

  function wire(node) {
    const d = S.ctx.data;
    const js = d.judgments || [];
    const byId = (id) => js.find((j) => j.id === Number(id));
    node.querySelector("#summary-detail").addEventListener("click", () => DA.setStep("judge"));
    node.querySelector("#summary-go").addEventListener("click", () => {
      const need = js.some(needsDecision) || js.some(waiting) || DA.todoCount(d.summary || {}) > 0;
      if (d.case.status === "confirmed" || !need) return DA.setStep("opinion");
      if (S.filter !== "todo") {
        S.filter = "todo";
        paint();
      }
      goFirst();
    });
    node.querySelectorAll("[data-filter]").forEach((b) =>
      b.addEventListener("click", () => {
        const f = b.dataset.filter;
        S.filter = S.filter === f && ORDER.includes(f) ? "todo" : f;
        S.deciding = null;
        paint();
        const head = node.querySelector("#sm-list-title");
        if (head && b.classList.contains("sm-tile")) node.querySelector(`.sm-tile[data-filter="${f}"]`)?.focus();
      })
    );
    node.querySelectorAll("[data-act=opinion]").forEach((b) => b.addEventListener("click", () => DA.setStep("opinion")));
    node.querySelectorAll("[data-act=packs]").forEach((b) => b.addEventListener("click", () => DA.openPacks()));
    node.querySelectorAll(".sm-row").forEach((row) => {
      const j = byId(row.dataset.jid);
      if (!j) return;
      const ev = row.querySelector(".sm-ev");
      if (ev) ev.addEventListener("click", () => {
        const g = evidenceGroups(j)[0];
        if (DA.review && DA.review.openItemEvidence) DA.review.openItemEvidence(j.item_id, g, "summary");
      });
      row.querySelectorAll(".sm-dv").forEach((b) =>
        b.addEventListener("click", () => {
          if (S.deciding !== j.id) S.note = (j.override && j.override.note) || "";
          S.deciding = j.id;
          S.pick = b.dataset.v;
          paint();
          const input = node.querySelector(`[data-note-for="${j.id}"] input[name=note]`);
          if (input) input.focus();
        })
      );
      const form = row.querySelector(".sm-note");
      if (form) {
        form.note.addEventListener("input", (e) => (S.note = e.target.value));
        form.querySelector("[data-act=cancel-note]").addEventListener("click", () => {
          S.deciding = null;
          S.note = "";
          paint();
          const back = node.querySelector(`.sm-row[data-jid="${j.id}"] .sm-dv[data-v="${S.pick}"]`);
          if (back) back.focus();
        });
        form.addEventListener("keydown", (e) => {
          if (e.key === "Escape") form.querySelector("[data-act=cancel-note]").click();
        });
        form.addEventListener("submit", (e) => {
          e.preventDefault();
          save(j, S.pick, form.note.value);
        });
      }
    });
  }

  async function save(j, verdict, note) {
    note = (note || "").trim();
    if (note.length < 2) {
      DA.toast("판단 사유를 한 줄 적어 주세요. 이력에 함께 기록합니다.", "error");
      const input = S.node.querySelector(`[data-note-for="${j.id}"] input[name=note]`);
      if (input) input.focus();
      return;
    }
    S.busy = true;
    paint();
    try {
      await DA.api(`/api/judgments/${j.id}/override`, { json: { verdict, note } });
      S.deciding = null;
      S.note = "";
      S.busy = false;
      DA.toast(`${j.item_id} «${label(verdict)}» 판단을 저장하고 이력에 기록했습니다.`);
      await DA.refresh();
    } catch (e) {
      S.busy = false;
      DA.toast(e.message, "error");
      if (e.status === 409 && !/판정하는 중/.test(e.message)) {
        // the row was replaced by a re-run, the case is outdated or being changed: show what is there now
        S.deciding = null;
        await DA.refresh();
        return;
      }
      paint();
    }
  }

  DA.registerView("summary", { render });
  // «요약에서 판단 넣기» (opinion pane): the list «확인할 항목» whatever tile was pressed before, then its first
  // item; waits for the labels on a first paint (a deep link to step 05 never drew the summary)
  async function showTodo() {
    await ensureVocab();
    if (!S.node || !S.ctx || DA.state.mode !== "summary") return;
    S.filter = "todo";
    S.deciding = null;
    paint();
    goFirst();
  }

  DA.summary = { goFirst: () => S.node && DA.state.mode === "summary" && goFirst(), showTodo };

  // review.js polls while model items are 판정 중; the summary follows (an open reason form is kept)
  DA.on("judgments:update", (data) => {
    if (!S.ctx || !data || !data.case || data.case.id !== S.caseId || S.ctx.mode !== "summary") return;
    if (DA.state.mode !== "summary") return;
    S.ctx = { ...S.ctx, data };
    if (S.busy) return;
    paint();
  });
})();
