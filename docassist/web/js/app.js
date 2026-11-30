/* «프로그램» block inside the home screen's «자세히» drawer, and the first-use card. Owner: stream S3-dist.
 *   가상 사례 불러오기  POST /api/app/load-samples  (fictional practice cases, loaded once)
 *   프로그램 끄기       POST /api/app/quit          (stops the local server and the judgment model)
 *   처음 사용 안내      GET/POST /api/app/first-use: one card on the home screen («가상 사례 불러오기» opens the
 *                      first fictional case) and the legend of the marks. Shown until it is closed or used
 *                      (remembered in the data folder on this PC); «처음 사용 안내» in the top bar shows it again.
 *   예시 서류로 써 보기  the text button of step 2 on the home screen does the same thing; shown while the example
 *                      standard is in force and the fictional cases are bundled.
 */
(function () {
  "use strict";

  // ---- first-use card --------------------------------------------------------------
  // Legend lines; the chip labels themselves come from the app's vocabulary (GET /api/review/vocab).
  const LEGEND = {
    met: "서류에서 기준을 확인했습니다",
    mismatch: "서류끼리 같은 사실을 다르게 적었습니다",
    supplement: "빠지거나 부족해 보완 자료를 요청할 항목입니다",
    defer: "기계가 정하지 않고 담당자에게 넘긴 항목입니다. 확정 전에 담당자 판단을 넣습니다",
  };
  const OCR_LINE = "스캔·사진에서 글자 인식으로 읽은 값입니다. 원본과 대조하세요";
  const PENDING_LINE = "판정 모델이 아직 판정하는 항목입니다. 끝나면 저절로 바뀝니다";
  const UNREVIEWED_LINE = "기준 문서에서 뽑은 뒤 아직 확인하지 않은 확인항목입니다. «검토 기준»에서 확인합니다";

  async function legendHtml() {
    let vocab = null;
    try {
      vocab = await DA.api("/api/review/vocab");
    } catch (e) {
      /* fall back to the labels the screen itself uses */
    }
    const verdicts = (vocab && vocab.verdicts) || DA.VERDICT_ORDER.map((code) => ({ code, label: DA.verdictLabel(code) }));
    const ocr = (vocab && vocab.ocr_mark) || DA.OCR_MARK;
    const rows = verdicts.map((v) => `<div><dt><span class="chip ${DA.esc(v.code)}">${DA.esc(v.label)}</span></dt>
        <dd>${DA.esc(LEGEND[v.code] || "")}</dd></div>`);
    rows.push(`<div><dt><i class="ocr-mark">${DA.esc(ocr)}</i></dt><dd>${DA.esc(OCR_LINE)}</dd></div>`);
    rows.push(`<div><dt><span class="chip pending">판정 중</span></dt><dd>${DA.esc(PENDING_LINE)}</dd></div>`);
    rows.push(`<div><dt><i class="mark-unreviewed">${DA.esc(DA.UNREVIEWED_MARK || "검수 전")}</i></dt><dd>${DA.esc(UNREVIEWED_LINE)}</dd></div>`);
    return `<dl class="fu-legend" aria-label="판정 표시 안내">${rows.join("")}</dl>`;
  }

  function hideCard() {
    const card = document.getElementById("first-use");
    if (card) card.remove();
  }

  async function remember(seen) {
    try {
      await DA.api("/api/app/first-use", { json: { seen } });
    } catch (e) {
      /* not remembered: the card simply shows again next time */
    }
  }

  // The card belongs to the home view: it leaves the page while a case is open (so its sample chips never mix
  // with a case's live marks) and comes back on the home view until it is closed or used.
  const homeShown = () => {
    const home = document.getElementById("view-home");
    return !!home && !home.hidden && !DA.state.caseId;
  };

  // A three-step strip under the hero: 1 load the fictional case, 2 look at the items to check on its summary,
  // 3 confirm the opinion draft. Its button is not filled: the one filled button of the home screen is «파일 선택».
  async function showCard(samplesBundled) {
    const view = document.getElementById("view-home");
    const home = document.getElementById("home-body") || view;
    if (!view || !home || document.getElementById("first-use") || !homeShown()) return;
    const card = document.createElement("section");
    card.id = "first-use";
    card.className = "first-use";
    card.setAttribute("aria-labelledby", "first-use-title");
    card.innerHTML = `<div class="fu-head"><h2 id="first-use-title">처음 사용 안내</h2>
        <button type="button" class="fu-close" id="fu-close">닫기</button></div>
      <p class="fu-lead">가상 사례 하나로 화면을 먼저 둘러보세요. 실제 자료가 아니며, 자료는 이 PC 밖으로 나가지 않습니다.</p>
      <ol class="fu-steps">
        <li class="fu-step now"><span class="fu-n" aria-hidden="true">1</span><div><b>가상 사례 불러오기</b>
          <p>연습용 건 하나를 목록에 넣고 판정 요약을 엽니다</p>
          <button type="button" class="btn" id="fu-load"${samplesBundled === false ? " disabled" : ""}>가상 사례 불러오기</button>
          ${samplesBundled === false ? '<p class="fu-note">가상 사례 파일이 없습니다. 배포본을 다시 받아 실행하세요.</p>' : ""}</div></li>
        <li class="fu-step"><span class="fu-n" aria-hidden="true">2</span><div><b>확인할 항목 보기</b>
          <p>«확인할 항목부터 보기»를 누르고, 항목마다 «근거 보기»로 원문을 읽은 뒤 담당자 판단을 넣습니다</p></div></li>
        <li class="fu-step"><span class="fu-n" aria-hidden="true">3</span><div><b>의견 초안 확정</b>
          <p>«의견 초안»에서 «확정 전에 할 일»이 모두 끝나면 «확정 · 이력 기록»을 누릅니다</p></div></li>
      </ol>`;
    home.insertBefore(card, home.firstChild);
    card.querySelector("#fu-close").addEventListener("click", () => {
      hideCard();
      remember(true);
    });
    const load = card.querySelector("#fu-load");
    load.addEventListener("click", () => loadFirstSample(load));
    const legend = await legendHtml();
    if (!homeShown() || !card.isConnected) { // a case was opened (or this card closed) meanwhile
      card.remove();
      return;
    }
    card.insertAdjacentHTML("beforeend", legend);
  }

  // «가상 사례 불러오기» (first-use card) and «예시 서류로 써 보기» (home, step 2) do the same thing.
  let loadingSample = false;
  async function loadFirstSample(btn) {
    if (loadingSample) return;
    loadingSample = true;
    const html = btn.innerHTML; // the text button carries an arrow
    btn.disabled = true;
    btn.textContent = "불러오는 중";
    DA.toast("가상 사례를 정리하고 판정하는 중입니다. 잠시 기다려 주세요.");
    try {
      const r = await DA.api("/api/app/load-samples?first=1", { method: "POST" });
      await remember(true);
      hideCard();
      if (r.open) {
        DA.toast("가상 사례를 열었습니다. 판정 결과와 근거를 둘러보세요.");
        DA.openCase(r.open, "judge");
      } else {
        DA.toast(r.message);
        DA.refresh();
      }
    } catch (e) {
      DA.toast(e.message, "error");
    }
    loadingSample = false;
    if (btn.isConnected) { // the home screen keeps its button for the next visit
      btn.disabled = false;
      btn.innerHTML = html;
    }
  }

  // «예시 서류로 써 보기»: only while the example standard is in force and the fictional cases are bundled. With
  // the user's own standard in force the example papers would be judged against a table they were not made for.
  let samplesBundled = null;
  async function showTryExample(criteria) {
    const btn = document.getElementById("try-example");
    if (!btn) return;
    if (!btn.dataset.wired) {
      btn.dataset.wired = "1";
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        loadFirstSample(btn);
      });
    }
    if (!criteria || !criteria.example) {
      btn.hidden = true;
      return;
    }
    if (samplesBundled == null) {
      try {
        samplesBundled = !!(await DA.api("/api/app/first-use")).samples;
      } catch (e) {
        samplesBundled = null; // asked again the next time the home screen is drawn
      }
    }
    const now = DA.state.criteria;
    btn.hidden = !(samplesBundled && now && now.example);
  }

  async function firstUse() {
    try {
      const st = await DA.api("/api/app/first-use");
      if (st.show && homeShown()) showCard(st.samples);
    } catch (e) {
      /* token missing: the server shows its own page */
    }
  }

  function wireGuide() {
    const btn = document.getElementById("guide-btn");
    if (!btn || btn.dataset.wired) return;
    btn.dataset.wired = "1";
    btn.addEventListener("click", async () => {
      if (document.getElementById("view-home").hidden) document.getElementById("home-btn").click();
      let samples = true;
      try {
        samples = (await DA.api("/api/app/first-use")).samples;
      } catch (e) {
        /* show the card anyway */
      }
      await showCard(samples);
      window.scrollTo(0, 0);
    });
  }

  function style() {
    if (document.getElementById("app-style")) return;
    const st = document.createElement("style");
    st.id = "app-style";
    st.textContent = [
      ".app-block { margin-top: 14px; padding: 14px 16px; border: 1px solid var(--line); border-radius: var(--radius-lg); background: var(--card); }",
      ".app-block h3 { font-size: 15px; margin: 0 0 8px; }",
      ".app-row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-top: 8px; }",
      ".app-row p { margin: 0; flex: 1 1 280px; font-size: 14px; }",
      "#app-where { margin: 12px 0 0; font-size: 13px; overflow-wrap: anywhere; }",
      ".btn.quiet { font-weight: 600; padding: 7px 14px; color: var(--mis-ink); }",
      ".app-off { max-width: 560px; margin: 18vh auto 0; padding: 32px 28px; text-align: center; background: var(--card);",
      "  border: 1px solid var(--line); border-radius: 20px; box-shadow: var(--shadow-2); }",
      ".app-off h1 { font-size: 24px; margin-bottom: 10px; }",
    ].join("\n");
    document.head.appendChild(st);
  }

  async function loadSamples(btn) {
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = "불러오는 중";
    DA.toast("가상 사례를 정리하고 판정하는 중입니다. 잠시 기다려 주세요.");
    try {
      const r = await DA.api("/api/app/load-samples", { method: "POST" });
      DA.toast(r.message);
      DA.refresh();
    } catch (e) {
      DA.toast(e.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = label;
    }
  }

  function showOff(message) {
    document.title = "서류 검토 보조 · 꺼짐";
    document.body.innerHTML =
      `<main class="app-off"><h1>프로그램을 껐습니다</h1><p class="muted">${DA.esc(message)}</p></main>`;
  }

  async function quit(btn) {
    if (!window.confirm("프로그램을 끕니다. 판정 모델과 문서 엔진도 함께 꺼집니다. 끌까요?")) return;
    btn.disabled = true;
    try {
      const r = await DA.api("/api/app/quit", { method: "POST" });
      showOff(r.message || "다시 쓰려면 DocAssist.exe를 실행하세요.");
    } catch (e) {
      btn.disabled = false;
      DA.toast(e.message, "error");
    }
  }

  function mount() {
    const body = document.getElementById("advanced-body");
    if (!body || document.getElementById("app-block")) return;
    style();
    const sec = document.createElement("section");
    sec.id = "app-block";
    sec.className = "app-block";
    sec.innerHTML = `<h3>프로그램</h3>
      <div class="app-row">
        <p class="muted">연습용 가상 사례를 모두 목록에 넣습니다. 이미 넣었으면 다시 넣지 않습니다.</p>
        <button class="btn" type="button" id="app-samples">가상 사례 불러오기</button>
      </div>
      <div class="app-row">
        <p class="muted">판정 모델과 문서 엔진을 모두 끄고 프로그램을 닫습니다.</p>
        <button class="btn quiet" type="button" id="app-quit">프로그램 끄기</button>
      </div>
      <p class="muted" id="app-where"></p>`;
    body.appendChild(sec);
    DA.api("/api/app/info").then((i) => {
      document.getElementById("app-where").textContent = `자료 폴더 ${i.home} · 판 ${i.version}`;
    }).catch(() => {});
    const samples = document.getElementById("app-samples");
    samples.addEventListener("click", () => loadSamples(samples));
    const off = document.getElementById("app-quit");
    off.addEventListener("click", () => quit(off));
  }

  if (window.DA && DA.on) {
    DA.on("home:loaded", mount);
    DA.on("home:loaded", firstUse);
    DA.on("case:loaded", hideCard);
    DA.on("criteria:shown", showTryExample);
  }
  document.addEventListener("DOMContentLoaded", mount);
  document.addEventListener("DOMContentLoaded", wireGuide);
})();
