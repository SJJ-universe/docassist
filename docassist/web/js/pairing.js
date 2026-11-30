/* «확장 연결» block inside the home screen's «자세히» drawer. Owner: stream S2b.
 * Issues a 6-digit code (POST /api/autofill/pair-code, cookie session) that the Edge side
 * panel exchanges at POST /pair for the session token. Codes are single use, 5 minutes.
 */
(function () {
  "use strict";
  let timer = null;

  function style() {
    if (document.getElementById("pair-style")) return;
    const st = document.createElement("style");
    st.id = "pair-style";
    st.textContent = [
      ".pair-block { margin-top: 14px; padding: 14px 16px; border: 1px solid var(--line); border-radius: var(--radius); background: var(--card); }",
      ".pair-block h3 { font-size: 14px; margin: 0 0 4px; }",
      ".pair-block p { margin: 0 0 10px; }",
      ".pair-row { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }",
      ".pair-code { font-family: var(--mono); font-size: 28px; letter-spacing: .25em; font-weight: 600; }",
    ].join("\n");
    document.head.appendChild(st);
  }

  function countdown(left, until) {
    clearInterval(timer);
    const tick = () => {
      const s = Math.max(0, Math.round((until - Date.now()) / 1000));
      if (!s) {
        clearInterval(timer);
        left.textContent = "시간이 지났습니다. 새 번호를 받으세요.";
        document.getElementById("pair-code").hidden = true;
        return;
      }
      left.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} 남음 · 한 번만 쓸 수 있습니다`;
    };
    tick();
    timer = setInterval(tick, 1000);
  }

  async function issue() {
    const btn = document.getElementById("pair-btn");
    const code = document.getElementById("pair-code");
    const left = document.getElementById("pair-left");
    btn.disabled = true;
    try {
      const r = await DA.api("/api/autofill/pair-code", { method: "POST" });
      code.textContent = r.code;
      code.hidden = false;
      btn.textContent = "새 번호 받기";
      countdown(left, Date.now() + r.ttl * 1000);
    } catch (e) {
      DA.toast(e.message, "error");
    } finally {
      btn.disabled = false;
    }
  }

  function mount() {
    const body = document.getElementById("advanced-body");
    if (!body || document.getElementById("pair-block")) return;
    style();
    const sec = document.createElement("section");
    sec.id = "pair-block";
    sec.className = "pair-block";
    sec.innerHTML = `<h3>확장 연결</h3>
      <p class="muted">Edge 옆 칸의 «로컬 AI 도우미»를 이 프로그램과 연결합니다. 번호를 받아 도우미의 연결 칸에 넣으세요.</p>
      <div class="pair-row">
        <button class="btn" type="button" id="pair-btn">연결 번호 받기</button>
        <output class="pair-code" id="pair-code" hidden></output>
        <span class="muted" id="pair-left"></span>
      </div>`;
    body.appendChild(sec);
    document.getElementById("pair-btn").addEventListener("click", issue);
  }

  if (window.DA && DA.on) DA.on("home:loaded", mount);
  document.addEventListener("DOMContentLoaded", mount);
})();
