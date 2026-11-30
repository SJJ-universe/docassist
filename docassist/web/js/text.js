/* Pure text helpers shared by the panes (no DOM): marking a document block's text, and the request bodies of the
 * gate's actions. Loaded after core.js as DA.text; tests execute this same file in node (module.exports).
 *
 * Offsets: the server gives OCR spans (`ocr_spans`) as code-point offsets of the block text (Python string
 * indexes). JavaScript strings are UTF-16, where an emoji or a CJK Extension B character takes two units, so the
 * spans are converted (`unitSpans`) before they index a string. A table block's text joins its cells, each
 * stripped as Python's str.strip does, with " | " and its rows with "\n" (server: kordoc_bridge._table_text);
 * `cellSpans` maps the block's spans onto the cells in code points.
 */
(function (root) {
  "use strict";

  const esc = (s) =>
    String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  // personal data masked by the server (pii.MASK «●», a name «김●●», a number «●●●-●●●●»)
  const MASK_RE = /[가-힣]{0,2}●+(?:[-.]●+)*/g;
  // the characters Python's str.isspace strips (str.strip with no argument)
  const PY_SPACE = /^[\t\n\v\f\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]$/;

  // Code-point spans of `text` as UTF-16 unit spans of the same text.
  function unitSpans(text, spans) {
    const map = [0];
    let u = 0;
    for (const ch of String(text || "")) {
      u += ch.length;
      map.push(u);
    }
    const n = map.length - 1;
    const at = (i) => map[Math.max(0, Math.min(n, Number(i) || 0))];
    return (spans || []).map(([s, e]) => [at(s), at(e)]);
  }

  // The block's code-point spans as code-point spans of each raw cell (its own leading spaces included).
  function cellSpans(table, spans) {
    const out = table.map((r) => r.map(() => []));
    if (!spans || !spans.length) return out;
    let pos = 0;
    table.forEach((r, ri) => {
      r.forEach((c, ci) => {
        const cps = Array.from(String(c || ""));
        let a = 0;
        let b = cps.length;
        while (a < b && PY_SPACE.test(cps[a])) a += 1;
        while (b > a && PY_SPACE.test(cps[b - 1])) b -= 1;
        const len = b - a;
        for (const [s, e] of spans) {
          const x = Math.max(s, pos);
          const y = Math.min(e, pos + len);
          if (x < y) out[ri][ci].push([x - pos + a, y - pos + a]);
        }
        pos += len + (ci < r.length - 1 ? 3 : 0);
      });
      pos += 1;
    });
    return out;
  }

  // Marks per character: found values (hl), masked personal data (mask, wins over hl), and the part read by OCR
  // (`ocrSpans` in code points of `text`; underlined around whatever else the character carries).
  function markRanges(text, raws, ocrSpans) {
    text = String(text || "");
    const n = text.length;
    const hl = new Uint8Array(n);
    const mask = new Int32Array(n).fill(-1);
    const ocr = new Uint8Array(n);
    for (const raw of raws || []) {
      if (!raw || raw.length < 2) continue;
      let i = text.indexOf(raw);
      while (i >= 0) {
        hl.fill(1, i, i + raw.length);
        i = text.indexOf(raw, i + raw.length);
      }
    }
    let m;
    let masked = 0;
    MASK_RE.lastIndex = 0;
    while ((m = MASK_RE.exec(text))) {
      mask.fill(masked, m.index, m.index + m[0].length);
      masked += 1;
    }
    for (const [s, e] of unitSpans(text, ocrSpans)) ocr.fill(1, Math.max(0, s), Math.min(n, e));
    let out = "";
    let i = 0;
    while (i < n) {
      let j = i + 1;
      while (j < n && hl[j] === hl[i] && mask[j] === mask[i] && ocr[j] === ocr[i]) j += 1;
      let part = esc(text.slice(i, j));
      if (mask[i] >= 0) part = `<span class="rv-mask" title="개인정보 가림">${part}</span>`;
      else if (hl[i]) part = `<mark>${part}</mark>`;
      if (ocr[i]) part = `<span class="rv-ocrspan" title="스캔에서 읽은 부분">${part}</span>`;
      out += part;
      i = j;
    }
    return { html: out, masked };
  }

  // «원본 확인함» / «원문 대조 확인함»: exactly the documents the gate's blocker named, with the input revision the
  // opinion view was drawn at (server: judge.verify_documents). null when the screen shows no such blocker.
  function verifyBody(gate, code, rev) {
    const b = ((gate && gate.blockers) || []).find((x) => x.code === code);
    if (!b || !Array.isArray(b.docs) || !b.docs.length) return null;
    return { doc_ids: b.docs.slice(), rev };
  }

  // The files a gate blocker acknowledges, as the pane lists them: every one, the first three shown and the
  // rest behind «더 보기» (here, so tests render it in node instead of reading the source)
  function gateFiles(files) {
    const li = (f) => `<li>${esc(f.filename)}</li>`;
    const rest = files.slice(3);
    return `<ul class="op-files">${files.slice(0, 3).map(li).join("")}</ul>${rest.length
      ? `<details class="op-more"><summary>더 보기 (${rest.length}건)</summary><ul class="op-files">${rest.map(li).join("")}</ul></details>`
      : ""}`;
  }

  const api = { esc, unitSpans, cellSpans, markRanges, verifyBody, gateFiles };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root && root.DA) root.DA.text = api;
})(typeof window !== "undefined" ? window : globalThis);
