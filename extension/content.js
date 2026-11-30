/* Content script of the local AI helper (로컬 AI 도우미).
 *
 * Injected on demand by sidepanel.js (chrome.scripting.executeScript) into the tab the
 * person is looking at. Exposes window.DAFill = { version, scan, fill(plan), clear }.
 *
 * Safety contract (tests/test_s2b_extension_static.py reads this source):
 *   - only sets values of input / select / textarea controls and fires "input" and "change"
 *     events so page frameworks notice the new value;
 *   - never presses buttons, never sends a form, never fires pointer or mouse events;
 *   - refuses login, password, consent and other protected controls (also when asked);
 *   - never overwrites a value the person already typed;
 *   - file inputs get a file only when the engine supplied one; otherwise «첨부 없음».
 */
(function () {
  "use strict";
  if (window.DAFill && window.DAFill.version === 1) return;

  // The escaped word is the usual Korean label of a one-time-code box (a code sent by text message).
  const PROTECT_WORDS =
    /로그인|아이디|비밀번호|패스워드|동의|약관|보안문자|\uc778\uc99d\ubc88\ud638|login|password|passwd|consent|agree|captcha|(^|[^a-z])otp([^a-z]|$)/i;
  const PROTECT_TYPES = ["password", "submit", "button", "reset", "image", "hidden", "checkbox"];
  const PROTECT_AUTOCOMPLETE = ["username", "current-password", "new-password", "one-time-code"];
  const STYLE_ID = "da-af-style";
  const NOTE_CLASS = "da-af-note";

  // ---- reading the page --------------------------------------------------------
  const textOf = (el) => ((el && el.textContent) || "").replace(/\s+/g, " ").trim();
  const quote = (s) => String(s).replace(/\\/g, "\\\\").replace(/"/g, '\\"');

  function typeOf(el) {
    const tag = el.tagName.toLowerCase();
    if (tag === "select") return "select";
    if (tag === "textarea") return "textarea";
    return (el.getAttribute("type") || "text").toLowerCase();
  }

  function labelledBy(el) {
    const ids = (el.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean);
    return ids.map((id) => textOf(document.getElementById(id))).filter(Boolean).join(" ");
  }

  function labelOf(el) {
    const aria = (el.getAttribute("aria-label") || "").trim();
    if (aria) return aria;
    const by = labelledBy(el);
    if (by) return by;
    if (el.id) {
      const forLabel = document.querySelector('label[for="' + quote(el.id) + '"]');
      if (forLabel && textOf(forLabel)) return textOf(forLabel);
    }
    if (typeOf(el) !== "radio") {
      const wrap = el.closest("label");
      if (wrap && textOf(wrap)) return textOf(wrap);
    }
    const fs = el.closest("fieldset");
    if (fs) {
      const legend = fs.querySelector("legend");
      if (legend && textOf(legend)) return textOf(legend);
    }
    const group = el.closest('[role="group"]');
    if (group && labelledBy(group)) return labelledBy(group);
    return (el.getAttribute("placeholder") || el.getAttribute("title") || "").trim();
  }

  function optionText(radio) {
    if (radio.id) {
      const l = document.querySelector('label[for="' + quote(radio.id) + '"]');
      if (l && textOf(l)) return textOf(l);
    }
    const wrap = radio.closest("label");
    return wrap ? textOf(wrap) : radio.value;
  }

  function selectorOf(el) {
    if (el.id) return "#" + CSS.escape(el.id);
    const tag = el.tagName.toLowerCase();
    if (el.name) return tag + '[name="' + quote(el.name) + '"]';
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && node !== document.body) {
      let i = 1;
      let sib = node;
      while ((sib = sib.previousElementSibling)) if (sib.tagName === node.tagName) i += 1;
      parts.unshift(node.tagName.toLowerCase() + ":nth-of-type(" + i + ")");
      node = node.parentElement;
    }
    return "body > " + parts.join(" > ");
  }

  function isProtected(el) {
    if (!el || el.closest("[data-da-protect]")) return true;
    if (el.tagName === "BUTTON") return true;
    const type = typeOf(el);
    if (PROTECT_TYPES.includes(type)) return true;
    const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
    if (PROTECT_AUTOCOMPLETE.includes(ac)) return true;
    // every control of a form that holds a password box belongs to a login form
    const form = el.form || el.closest("form");
    if (form && form.querySelector('input[type="password"]')) return true;
    return PROTECT_WORDS.test([labelOf(el), el.name || "", el.id || "", ac].join(" "));
  }

  function scan() {
    const fields = [];
    const radios = new Set();
    document.querySelectorAll("input, select, textarea").forEach((el) => {
      if (isProtected(el)) return;
      const type = typeOf(el);
      if (type === "radio") {
        if (!el.name || radios.has(el.name)) return;
        radios.add(el.name);
        const group = Array.from(document.querySelectorAll('input[type="radio"][name="' + quote(el.name) + '"]'));
        fields.push({
          selector: 'input[name="' + quote(el.name) + '"]', label: labelOf(el), name: el.name, id: "",
          type: "radio", tag: "input", placeholder: "", autocomplete: "",
          options: group.map((r) => ({ value: r.value, text: optionText(r) })),
        });
        return;
      }
      fields.push({
        selector: selectorOf(el), label: labelOf(el), name: el.name || "", id: el.id || "", type,
        tag: el.tagName.toLowerCase(), placeholder: el.getAttribute("placeholder") || "",
        autocomplete: el.getAttribute("autocomplete") || "",
        options: el.tagName === "SELECT" ? Array.from(el.options).map((o) => ({ value: o.value, text: textOf(o) })) : [],
      });
    });
    const meta = document.querySelector('meta[name="da-form"]');
    return { url: location.href, title: document.title, signature: meta ? meta.content : "", fields: fields.slice(0, 400) };
  }

  // ---- writing values ------------------------------------------------------------
  function fire(el) {
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function protoOf(el) {
    if (el.tagName === "SELECT") return HTMLSelectElement.prototype;
    if (el.tagName === "TEXTAREA") return HTMLTextAreaElement.prototype;
    return HTMLInputElement.prototype;
  }

  // Native setter so framework-controlled inputs see a real value change.
  function setValue(el, value) {
    const setter = Object.getOwnPropertyDescriptor(protoOf(el), "value").set;
    setter.call(el, String(value));
    if (String(el.value) !== String(value)) return false; // e.g. a date box refused the format
    fire(el);
    return true;
  }

  function setRadio(group, value) {
    const target = group.find((r) => r.value === String(value));
    if (!target) return false;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "checked").set.call(target, true);
    fire(target);
    return true;
  }

  function hasValue(els, type) {
    if (type === "radio") return els.some((r) => r.checked);
    const el = els[0];
    if (type === "select") return el.selectedIndex > 0 && el.value !== "";
    return String(el.value || "") !== "";
  }

  function sameValue(els, type, value) {
    if (type === "radio") return els.some((r) => r.checked && r.value === String(value));
    return String(els[0].value) === String(value);
  }

  function fileFromData(data) {
    const bin = atob(data.b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
    return new File([bytes], data.filename, { type: data.type || "application/octet-stream" });
  }

  // ---- marking fields for the person -------------------------------------------------
  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;
    const st = document.createElement("style");
    st.id = STYLE_ID;
    st.textContent = [
      '[data-da-state="flag"] { outline: 1.5px dashed #A8432C !important; outline-offset: 2px !important; }',
      '[data-da-state="blank"] { outline: 1.5px dashed #1B1F27 !important; outline-offset: 2px !important; }',
      '[data-da-state="noattach"] { outline: 1.5px dashed #A8432C !important; outline-offset: 2px !important; }',
      "fieldset[data-da-state] { border-radius: 6px; }",
      "." + NOTE_CLASS + ' { margin: 4px 0 0 !important; font: 600 12.5px/1.4 "Pretendard", "Malgun Gothic", sans-serif !important; color: #A8432C !important; }',
      "." + NOTE_CLASS + ".da-af-blank { color: #6E6A60 !important; }",
      "@keyframes da-af-flash { from { background-color: rgba(168, 67, 44, .20); } to { background-color: #fff; } }",
      ".da-af-filled { animation: da-af-flash 1.2s ease-out 1; }",
    ].join("\n");
    (document.head || document.documentElement).appendChild(st);
  }

  function container(el) {
    return el.closest("fieldset, .fld, .form-group, .field, td, li") || el.parentElement;
  }

  function mark(els, kind, note) {
    const radio = typeOf(els[0]) === "radio";
    const box = container(els[0]);
    if (radio && box) box.setAttribute("data-da-state", kind);
    else els.forEach((e) => e.setAttribute("data-da-state", kind));
    if (!note || !box) return;
    let p = Array.from(box.children).find((c) => c.classList && c.classList.contains(NOTE_CLASS));
    if (!p) {
      p = document.createElement("p");
      p.className = NOTE_CLASS;
      p.setAttribute("data-da-note", "");
      box.appendChild(p);
    }
    if (!p.textContent.includes(note)) p.textContent = p.textContent ? p.textContent + " / " + note : note;
    if (kind !== "blank") p.classList.add("da-af-warn");
    p.classList.toggle("da-af-blank", !p.classList.contains("da-af-warn"));
  }

  function flash(els) {
    els.forEach((e) => {
      e.setAttribute("data-da-filled", "");
      e.classList.remove("da-af-filled");
      void e.offsetWidth;
      e.classList.add("da-af-filled");
    });
  }

  function clear() {
    document.querySelectorAll("." + NOTE_CLASS).forEach((n) => n.remove());
    document.querySelectorAll("[data-da-state]").forEach((n) => n.removeAttribute("data-da-state"));
  }

  // ---- one result from the engine ---------------------------------------------------------
  function applyFile(el, r, out) {
    const data = r.attach_data;
    if (r.attach && data && data.b64) {
      try {
        const dt = new DataTransfer();
        dt.items.add(fileFromData(data));
        el.files = dt.files;
        fire(el);
        out.status = "attached";
        out.value = data.filename;
        flash([el]);
        return out;
      } catch (e) {
        out.note = "첨부 파일을 넣지 못해 비워 둠 · 직접 첨부";
      }
    } else if (r.attach) {
      out.note = "첨부 파일을 가져오지 못해 비워 둠 · 직접 첨부";
    }
    out.status = "no_attachment";
    out.note = out.note || r.note || "첨부 없음 · 자료 없음";
    mark([el], "noattach", out.note);
    return out;
  }

  function apply(r) {
    const out = {
      selector: r.selector, field_key: r.field_key || null, label: r.label || "", action: r.action,
      value: "", note: r.note || "", confidence: r.confidence, evidence: r.evidence || null, status: "",
    };
    let els = [];
    try {
      els = Array.from(document.querySelectorAll(r.selector));
    } catch (e) {
      els = [];
    }
    if (!els.length) {
      out.status = "missing";
      return out;
    }
    if (els.some(isProtected)) {
      out.status = "refused";
      return out;
    }
    const type = typeOf(els[0]);
    if (type === "file") return applyFile(els[0], r, out);

    if (r.action === "fill" || r.action === "flag") {
      if (hasValue(els, type) && !sameValue(els, type, r.value)) {
        out.status = "kept";
        out.note = "이미 입력된 값 유지 · 직접 확인";
        mark(els, "blank", out.note);
        return out;
      }
      const ok = type === "radio" ? setRadio(els, r.value) : setValue(els[0], r.value);
      if (!ok) {
        out.status = "rejected";
        out.note = "형식이 맞지 않아 빈칸 유지 · 직접 입력";
        mark(els, "blank", out.note);
        return out;
      }
      out.status = "filled";
      out.value = String(r.value);
      flash(type === "radio" ? els.filter((e) => e.checked) : els);
      if (r.action === "flag") mark(els, "flag", r.note);
      return out;
    }
    out.status = "blank";
    out.note = r.note || "빈칸 유지 · 직접 입력";
    mark(els, "blank", out.note);
    return out;
  }

  function fill(plan) {
    ensureStyle();
    clear();
    const results = (plan && plan.results) || [];
    return results.map(apply);
  }

  window.DAFill = { version: 1, scan, fill, clear, isProtected };
})();
