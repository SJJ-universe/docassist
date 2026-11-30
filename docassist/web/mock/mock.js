/* FICTIONAL mock application screen behaviour.
 * Tabs, buttons that never send anything, and an event monitor that tests read:
 *   window.__mock.submits   number of form submit events (must stay 0 during autofill)
 *   window.__mock.events    [{type, trusted, target, protected}] for click/input/change/submit
 */
(function () {
  "use strict";
  const mock = (window.__mock = { submits: 0, events: [] });
  const msg = document.getElementById("mock_msg");
  const tabs = Array.from(document.querySelectorAll('.steps [role="tab"]'));
  const panels = Array.from(document.querySelectorAll("[data-panel]"));
  const order = tabs.map((t) => t.dataset.tab);

  ["click", "input", "change", "submit"].forEach((type) =>
    document.addEventListener(
      type,
      (e) => {
        const el = e.target;
        mock.events.push({
          type,
          trusted: e.isTrusted,
          target: (el && (el.id || el.name || el.tagName)) || "",
          protected: !!(el && el.closest && el.closest("[data-mock-protected]")),
        });
      },
      true
    )
  );

  function say(text) {
    msg.textContent = text;
    msg.hidden = false;
  }

  function show(name) {
    if (!order.includes(name)) name = order[0];
    tabs.forEach((t) => t.setAttribute("aria-selected", String(t.dataset.tab === name)));
    panels.forEach((p) => (p.hidden = p.dataset.panel !== name));
  }

  tabs.forEach((t) =>
    t.addEventListener("click", () => {
      show(t.dataset.tab);
      history.replaceState(null, "", "#" + t.dataset.tab);
    })
  );
  document.getElementById("btn_prev").addEventListener("click", () => {
    const cur = tabs.findIndex((t) => t.getAttribute("aria-selected") === "true");
    show(order[Math.max(0, cur - 1)]);
  });
  document.getElementById("btn_save").addEventListener("click", () => say("시험 화면: 저장되지 않았습니다"));
  document.getElementById("apply_form").addEventListener("submit", (e) => {
    e.preventDefault();
    mock.submits += 1;
    say("시험 화면: 제출되지 않았습니다");
  });
  document.getElementById("login_form").addEventListener("submit", (e) => {
    e.preventDefault();
    mock.submits += 1;
    say("시험 화면: 로그인하지 않습니다");
  });

  show((location.hash || "").replace("#", "") || "event");
})();
